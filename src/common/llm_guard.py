"""
Run-wide switch for LLM calls.

* `FINSENT_USE_LLM=0` in the environment (or .env) turns every Gemini call
  off, even when GEMINI_API_KEY is set, so report text is never sent out.
* After a permanent error (unknown model ID, invalid or unauthorised key) the
  first call site trips the breaker: Gemini is skipped for the rest of the
  run instead of failing once per report, and one clear message says why.
"""
from __future__ import annotations

import os
from typing import Optional

_disabled_reason: Optional[str] = None

_PERMANENT_MARKERS = ("NOT_FOUND", "404", "PERMISSION_DENIED", "403", "API_KEY_INVALID",
                      "UNAUTHENTICATED", "401", "INVALID_ARGUMENT")


def gemini_enabled() -> bool:
    if os.environ.get("FINSENT_USE_LLM", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return bool(os.environ.get("GEMINI_API_KEY")) and _disabled_reason is None


def note_error(exc: BaseException, model: str) -> bool:
    """
    Record a failed Gemini call.  Returns True when the error is permanent and
    Gemini has now been disabled for the rest of the run.
    """
    global _disabled_reason
    err = str(exc)
    if _disabled_reason is None and any(m in err for m in _PERMANENT_MARKERS):
        _disabled_reason = f"{model}: {err[:160]}"
        print(f"  [Gemini] Disabled for the rest of this run after a permanent error ({_disabled_reason}). "
              f"Set GEMINI_FAST_MODEL / GEMINI_AGENT_MODEL to a model ID your key can use, "
              f"or FINSENT_USE_LLM=0 to run without Gemini.", flush=True)
        return True
    return _disabled_reason is not None


def disabled_reason() -> Optional[str]:
    return _disabled_reason
