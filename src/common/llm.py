"""
One place to call language models.

Every Gemini / Claude call in the project goes through this module:

* one client per provider, built lazily;
* retries with backoff on rate limits and overload (429 / 503), honouring the
  delay the API suggests;
* the run-wide switch and circuit breaker in `llm_guard` (FINSENT_USE_LLM=0,
  or a permanent error such as an unknown model ID, turns Gemini off);
* an optional on-disk response cache, so reruns cost nothing;
* `parse_json`, which removes code fences and comments from JSON replies.

    from src.common.llm import gemini, parse_json
    data = parse_json(gemini(prompt, json_mode=True))
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from .. import config
from .llm_guard import gemini_enabled, note_error

Messages = Sequence[Dict[str, str]]          # [{"role": "user"|"assistant", "content": str}]

_RETRYABLE = ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE", "quota", "rate limit", "overloaded")
_BASE_DELAY = 15.0
_MAX_DELAY = 120.0

_gemini_client = None
_claude_client = None


class LLMUnavailable(RuntimeError):
    """Raised when no model can be called (disabled, no key, or breaker tripped)."""


# ── Clients ───────────────────────────────────────────────────────────────────

def _gemini():
    global _gemini_client
    if _gemini_client is None:
        from google import genai
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise LLMUnavailable("GEMINI_API_KEY is not set (system environment or .env)")
        _gemini_client = genai.Client(api_key=key)
    return _gemini_client


def _claude():
    global _claude_client
    if _claude_client is None:
        import anthropic
        _claude_client = anthropic.Anthropic()      # reads ANTHROPIC_API_KEY
    return _claude_client


def claude_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY")) and _llm_switch_on()


def _llm_switch_on() -> bool:
    return os.environ.get("FINSENT_USE_LLM", "1").strip().lower() not in ("0", "false", "no", "off")


# ── Retry ─────────────────────────────────────────────────────────────────────

def retry_delay(err: str, attempt: int) -> float:
    """Seconds to wait before retry `attempt` (0-based): the API's hint if it gave one."""
    m = (re.search(r"retryDelay['\"\s:]+(\d+(?:\.\d+)?)s", err)
         or re.search(r"retry in (\d+(?:\.\d+)?)\s*s", err, re.I))
    if m:
        return min(float(m.group(1)) + 2, _MAX_DELAY)
    return min(_BASE_DELAY * (2 ** attempt), _MAX_DELAY)


def is_retryable(err: str) -> bool:
    low = err.lower()
    return any(m.lower() in low for m in _RETRYABLE)


# ── Cache ─────────────────────────────────────────────────────────────────────

def _cache_path(model: str, payload: Any) -> Path:
    h = hashlib.sha256(json.dumps([model, payload], sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return config.CACHE_DIR / "llm" / f"{h.hexdigest()[:32]}.json"


def _cache_get(model: str, payload: Any) -> Optional[str]:
    p = _cache_path(model, payload)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))["text"]
        except (ValueError, KeyError):
            return None
    return None


def _cache_put(model: str, payload: Any, text: str) -> None:
    p = _cache_path(model, payload)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"model": model, "text": text}, ensure_ascii=False), encoding="utf-8")


# ── Gemini ────────────────────────────────────────────────────────────────────

def _gemini_contents(prompt: Union[str, Messages]):
    if isinstance(prompt, str):
        return prompt
    from google.genai import types
    return [types.Content(role="user" if m["role"] == "user" else "model",
                          parts=[types.Part(text=m["content"])]) for m in prompt]


def gemini(prompt: Union[str, Messages], *, model: Optional[str] = None, agent: bool = False,
           max_tokens: Optional[int] = None, json_mode: bool = False, retries: int = 3,
           cache: bool = False, label: str = "") -> str:
    """
    One Gemini call; returns the reply text.

    model     : explicit model ID; default GEMINI_AGENT_MODEL when `agent`, else GEMINI_FAST_MODEL
    json_mode : ask for application/json output
    cache     : reuse an identical earlier reply from data/financial/cache/llm/
    label     : shown in retry messages, e.g. "TCS FY2025 qualitative"

    Raises LLMUnavailable when Gemini is switched off or the breaker has tripped,
    and re-raises the API error after the last retry.
    """
    if not gemini_enabled():
        raise LLMUnavailable("Gemini is disabled for this run")
    model = model or (config.GEMINI_AGENT_MODEL if agent else config.GEMINI_FAST_MODEL)
    payload = {"prompt": prompt if isinstance(prompt, str) else list(prompt),
               "max_tokens": max_tokens, "json": json_mode}
    if cache:
        hit = _cache_get(model, payload)
        if hit is not None:
            return hit

    from google.genai import types
    cfg = types.GenerateContentConfig(
        max_output_tokens=max_tokens,
        response_mime_type="application/json" if json_mode else None,
    )
    contents = _gemini_contents(prompt)
    for attempt in range(retries):
        try:
            text = _gemini().models.generate_content(model=model, contents=contents, config=cfg).text or ""
            break
        except LLMUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 — SDK raises several error types
            err = str(exc)
            if is_retryable(err) and attempt < retries - 1:
                delay = retry_delay(err, attempt)
                tag = f" {label}" if label else ""
                print(f"  [Gemini]{tag} busy or rate-limited — retrying in {delay:.0f}s "
                      f"({attempt + 1}/{retries - 1})", flush=True)
                time.sleep(delay)
                continue
            note_error(exc, model)
            raise
    if cache and text:
        _cache_put(model, payload, text)
    return text


# ── Claude ────────────────────────────────────────────────────────────────────

# Models that accept output_config.effort and server-side refusal fallbacks.
_CLAUDE_CURRENT = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
                   "claude-fable-5-2", "claude-fable-5-1"}


def _claude_messages(prompt: Union[str, Messages]) -> List[Dict[str, str]]:
    if isinstance(prompt, str):
        return [{"role": "user", "content": prompt}]
    return [{"role": "user" if m["role"] == "user" else "assistant", "content": m["content"]} for m in prompt]


def claude(prompt: Union[str, Messages], *, max_tokens: int = 2048, model: Optional[str] = None,
           retries: int = 3, cache: bool = False) -> str:
    """
    One Claude call; returns the concatenated text blocks.

    Current models think before answering and thinking shares max_tokens, so the
    floor is 16k.  On current models a refused request is retried server-side on
    a fallback model.  Retries transient 429/503 errors and optionally caches
    identical prompts to disk.
    """
    if not claude_available():
        raise LLMUnavailable("ANTHROPIC_API_KEY is not set or LLM calls are switched off")
    model = model or config.CLAUDE_MODEL
    msgs = _claude_messages(prompt)
    payload = {"prompt": msgs, "max_tokens": max_tokens}
    if cache:
        hit = _cache_get(model, payload)
        if hit is not None:
            return hit
    kwargs: Dict[str, Any] = dict(model=model, max_tokens=max(max_tokens, 16000), messages=msgs)
    client = _claude()
    text = ""
    for attempt in range(retries):
        try:
            if model in _CLAUDE_CURRENT:
                msg = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                                  fallbacks="default",
                                                  output_config={"effort": "medium"}, **kwargs)
            else:
                msg = client.messages.create(**kwargs)
            if msg.stop_reason == "refusal":
                raise RuntimeError("Claude declined the request (stop_reason=refusal)")
            text = "".join(b.text for b in msg.content if b.type == "text")
            break
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
            if is_retryable(err) and attempt < retries - 1:
                delay = retry_delay(err, attempt)
                print(f"  [Claude] busy or rate-limited — retrying in {delay:.0f}s "
                      f"({attempt + 1}/{retries - 1})", flush=True)
                time.sleep(delay)
                continue
            raise
    if cache and text:
        _cache_put(model, payload, text)
    return text


def agent_call(prompt: str, *, max_tokens: int = 1200, cache: bool = True) -> str:
    """Claude when ANTHROPIC_API_KEY is set (Gemini on failure); otherwise Gemini in JSON mode."""
    if claude_available():
        try:
            return claude(prompt, max_tokens=max_tokens, cache=cache)
        except Exception as exc:  # noqa: BLE001
            if not gemini_enabled():
                raise
            print(f"  [Claude] {exc} — falling back to Gemini", flush=True)
    return gemini(prompt, agent=True, max_tokens=max_tokens, json_mode=True, cache=cache)


def agent_chat(messages: Messages, *, max_tokens: int = 1024, label: str = "") -> str:
    """Multi-turn chat: Claude when ANTHROPIC_API_KEY is set (Gemini on failure), otherwise Gemini."""
    if claude_available():
        try:
            return claude(messages, max_tokens=max_tokens)
        except Exception as exc:  # noqa: BLE001
            if not gemini_enabled():
                raise
            print(f"  [Claude] {exc} — falling back to Gemini", flush=True)
    return gemini(messages, agent=True, max_tokens=max_tokens, label=label)


# ── JSON replies ──────────────────────────────────────────────────────────────

_FENCE_START = re.compile(r"^```(?:json)?\s*", re.I)
_FENCE_END = re.compile(r"\s*```$")
_LINE_COMMENT = re.compile(r"(?m)(?<![:\"'\w])//[^\n]*")


def strip_fences(text: str) -> str:
    text = (text or "").strip()
    return _FENCE_END.sub("", _FENCE_START.sub("", text)).strip()


def parse_json(text: str, *, default: Any = ValueError) -> Any:
    """
    Parse a model's JSON reply.

    Removes ``` fences and // comments; if the whole text is not valid JSON,
    tries the outermost {...} or [...] inside it.  On failure returns `default`,
    or raises ValueError when no default is given.
    """
    raw = strip_fences(text)
    candidates: List[str] = [raw, _LINE_COMMENT.sub("", raw)]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        s, e = raw.find(open_ch), raw.rfind(close_ch)
        if s != -1 and e > s:
            candidates.append(raw[s:e + 1])
            candidates.append(_LINE_COMMENT.sub("", raw[s:e + 1]))
    for c in candidates:
        try:
            return json.loads(c)
        except ValueError:
            continue
    if default is ValueError:
        raise ValueError(f"Model reply is not valid JSON: {raw[:120]!r}")
    return default
