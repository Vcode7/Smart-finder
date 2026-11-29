"""
Free-tier guard for Groq: per-key windows, waiting instead of 429s, prompt clamping.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.ai.rate_limiter import GroqBudgetExceeded, KeyBudget
from app.ai.tokens import clamp_messages, estimate_messages_tokens, estimate_tokens, fit_text
from app.core.config import settings


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def limits(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_RPM", 2)
    monkeypatch.setattr(settings, "GROQ_TPM", 1000)
    monkeypatch.setattr(settings, "GROQ_RPD", 0)
    monkeypatch.setattr(settings, "GROQ_TPD", 0)


def test_requests_per_minute_block_then_release(limits):
    clock = Clock()
    b = KeyBudget(clock)
    assert b.try_reserve(1, 0, 10)[0] == 0
    assert b.try_reserve(1, 0, 10)[0] == 0
    idx, _entry, wait = b.try_reserve(1, 0, 10)
    assert idx is None and 59 < wait <= 60
    clock.t += 60
    assert b.try_reserve(1, 0, 10)[0] == 0


def test_tokens_per_minute_and_real_usage(limits):
    clock = Clock()
    b = KeyBudget(clock)
    _idx, entry, _ = b.try_reserve(1, 0, 900)
    assert b.try_reserve(1, 0, 200)[0] is None          # 900 + 200 > 1000
    b.settle(entry, 300)                                  # the call used less than estimated
    assert b.try_reserve(1, 0, 200)[0] == 0


def test_a_full_key_is_skipped_for_one_with_room(limits):
    clock = Clock()
    b = KeyBudget(clock)
    b.try_reserve(2, 0, 950)
    idx, _entry, _ = b.try_reserve(2, 0, 200)
    assert idx == 1


def test_cooldown_after_a_429(limits):
    clock = Clock()
    b = KeyBudget(clock)
    b.cooldown(0, 30)
    idx, _entry, wait = b.try_reserve(1, 0, 10)
    assert idx is None and wait == pytest.approx(30)


def test_a_call_bigger_than_the_minute_still_runs_alone(limits):
    b = KeyBudget(Clock())
    assert b.try_reserve(1, 0, 5000)[0] == 0              # an empty window admits it


def test_waiting_gives_up_after_max_wait(limits):
    b = KeyBudget(Clock())
    b.cooldown(0, 3600)
    with pytest.raises(GroqBudgetExceeded) as e:
        asyncio.run(b.reserve_async(1, 0, 10, max_wait=1))
    assert "rate limit" in str(e.value).lower()           # so callers treat it as a rate limit


def test_clamp_keeps_prompts_inside_the_input_cap():
    big = "word " * 20000
    msgs = [{"role": "system", "content": "rules"}, {"role": "user", "content": big}]
    out = clamp_messages(msgs, 1000)
    assert estimate_messages_tokens(out) <= 1000
    assert out[0]["content"] == "rules"
    assert out[1]["content"].endswith("[trimmed]")
    assert msgs[1]["content"] == big                      # the caller's list is untouched


def test_fit_text():
    assert fit_text("short", 100) == "short"
    cut = fit_text("x" * 10000, 100)
    assert estimate_tokens(cut) <= 101


def test_router_caps_groq_calls(monkeypatch):
    from app.ai.llm_router import LLMRouter
    monkeypatch.setattr(settings, "LLM_MAX_INPUT_TOKENS", 500)
    monkeypatch.setattr(settings, "LLM_MAX_OUTPUT_TOKENS", 300)
    # A model without thinking: gpt-oss gets GROQ_REASONING_TOKENS on top (test_llm_router)
    monkeypatch.setattr(settings, "GROQ_MODEL", "llama-3.3-70b-versatile")
    kwargs, est = LLMRouter._groq_kwargs({
        "messages": [{"role": "user", "content": "a " * 5000}], "max_tokens": 2048, "service_tier": "flex"})
    assert kwargs["max_tokens"] == 300
    assert "service_tier" not in kwargs
    assert estimate_messages_tokens(kwargs["messages"]) <= 500
    assert est <= 800


def test_key_manager_records_usage_and_rotates(monkeypatch, limits):
    from app.ai import groq_client
    from app.ai import rate_limiter
    monkeypatch.setattr(settings, "GROQ_API_KEY", "k1")
    monkeypatch.setattr(settings, "GROQ_API_KEY_FALLBACK1", "k2")
    monkeypatch.setattr(settings, "GROQ_API_KEY_FALLBACK2", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY_FALLBACK3", "")
    budget = KeyBudget(Clock())
    monkeypatch.setattr(rate_limiter, "_budget", budget)
    km = groq_client.GroqKeyManager()
    seen = []

    class Limited(Exception):
        status_code = 429
        response = SimpleNamespace(headers={"retry-after": "7"})

    def call(client):
        seen.append(client.api_key)
        if len(seen) == 1:
            raise Limited("rate limit")
        return SimpleNamespace(usage=SimpleNamespace(total_tokens=42))

    km.execute_with_fallback(call, est_tokens=100)
    assert seen == ["k1", "k2"]
    assert budget.wait_time(0, 1) == pytest.approx(7)     # retry-after honoured on the limited key
    assert budget.snapshot()[1]["tokensLastMinute"] == 42
