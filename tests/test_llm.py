"""Shared LLM module: JSON parsing, retry rules, switch, cache.  No network calls."""
import pytest

from src.common import llm, llm_guard


@pytest.mark.parametrize("raw,expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('```\n[1, 2]\n```', [1, 2]),
    ('Here you go:\n{"a": 1}\nThanks', {"a": 1}),
    ('{\n  "a": 1,   // revenue\n  "b": null  // PAT\n}', {"a": 1, "b": None}),
    ('{"url": "https://example.invalid/x"}', {"url": "https://example.invalid/x"}),
])
def test_parse_json(raw, expected):
    assert llm.parse_json(raw) == expected


def test_parse_json_failure():
    assert llm.parse_json("not json", default=None) is None
    with pytest.raises(ValueError):
        llm.parse_json("not json")


def test_retry_rules():
    assert llm.is_retryable("503 UNAVAILABLE. This model is currently experiencing high demand")
    assert llm.is_retryable("429 RESOURCE_EXHAUSTED")
    assert not llm.is_retryable("404 NOT_FOUND models/x")
    assert llm.retry_delay("... 'retryDelay': '7s' ...", 0) == 9
    assert llm.retry_delay("no hint", 0) == 15 and llm.retry_delay("no hint", 2) == 60
    assert llm.retry_delay("no hint", 10) == 120          # capped


class _FakeModels:
    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    def generate_content(self, model, contents, config):
        self.calls += 1
        if self.errors:
            raise RuntimeError(self.errors.pop(0))
        return type("R", (), {"text": f"reply to {contents}"})()


@pytest.fixture
def fake_gemini(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("FINSENT_USE_LLM", "1")
    monkeypatch.setattr(llm_guard, "_disabled_reason", None)
    monkeypatch.setattr(llm.config, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    def install(errors=()):
        models = _FakeModels(errors)
        monkeypatch.setattr(llm, "_gemini_client", type("C", (), {"models": models})())
        return models
    return install


def test_gemini_retries_then_succeeds(fake_gemini):
    models = fake_gemini(["503 UNAVAILABLE", "429 RESOURCE_EXHAUSTED"])
    assert llm.gemini("hi") == "reply to hi"
    assert models.calls == 3


def test_gemini_permanent_error_trips_breaker(fake_gemini):
    fake_gemini(["404 NOT_FOUND models/x is no longer available"])
    with pytest.raises(RuntimeError):
        llm.gemini("hi")
    with pytest.raises(llm.LLMUnavailable):
        llm.gemini("hi again")


def test_gemini_switch_off(fake_gemini, monkeypatch):
    fake_gemini()
    monkeypatch.setenv("FINSENT_USE_LLM", "0")
    with pytest.raises(llm.LLMUnavailable):
        llm.gemini("hi")


def test_gemini_cache(fake_gemini):
    models = fake_gemini()
    assert llm.gemini("same", cache=True) == llm.gemini("same", cache=True)
    assert models.calls == 1
    llm.gemini("same", cache=True, max_tokens=50)        # different request → new call
    assert models.calls == 2


def test_claude_messages_retry_and_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude-key")
    monkeypatch.setenv("FINSENT_USE_LLM", "1")
    monkeypatch.setattr(llm.config, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    calls = []

    class _FakeMessages:
        def __init__(self):
            self.errors = ["429 rate limit"]

        def create(self, **kw):
            calls.append(kw)
            if self.errors:
                raise RuntimeError(self.errors.pop(0))
            block = type("B", (), {"type": "text", "text": "ok"})()
            return type("M", (), {"stop_reason": "end_turn", "content": [block]})()

    fake_msgs = _FakeMessages()
    fake_client = type("C", (), {"messages": fake_msgs, "beta": type("B", (), {"messages": fake_msgs})()})()
    monkeypatch.setattr(llm, "_claude_client", fake_client)

    msgs = [{"role": "user", "content": "hi"}, {"role": "model", "content": "hello"}, {"role": "user", "content": "q"}]
    assert llm.claude(msgs, cache=True) == "ok"
    assert len(calls) == 2
    assert calls[0]["messages"][1]["role"] == "assistant"
    # Second identical call hits disk cache
    assert llm.claude(msgs, cache=True) == "ok"
    assert len(calls) == 2


def test_agent_chat_falls_back_to_gemini(fake_gemini, monkeypatch):
    fake_gemini()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude-key")
    monkeypatch.setattr(llm, "claude", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    out = llm.agent_chat([{"role": "user", "content": "hello"}])
    assert "reply to" in out
