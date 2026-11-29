"""
app/ai/completion.py
~~~~~~~~~~~~~~~~~~~~
One LLM call, done carefully: rate limits are retried after a pause (the key manager switches keys
but cannot wait out a limit shared by all of them), `<think>` blocks are removed, and the tokens
used are added to the caller's usage counter. Shared by the chat agent and the Summary tab.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.ai.groq_client import is_groq_rate_limit_error, retry_after_seconds, robust_json_loads
from app.ai.tokens import estimate_messages_tokens, estimate_tokens

_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.IGNORECASE | re.DOTALL)
_DECODER = json.JSONDecoder()


def strip_think(text: str) -> str:
    return _THINK.sub("", text or "").strip()


def extract_json(raw: str, key: str) -> Dict[str, Any]:
    """
    The JSON object holding `key` in a model answer, or {}. Models sometimes think out loud, wrap
    the answer in code fences or return a list; the answer is the last object that has the key.
    """
    data = robust_json_loads(raw, default={})
    if isinstance(data, list):
        data = next((x for x in data if isinstance(x, dict)), {})
    if isinstance(data, dict) and key in data:
        return data
    found: Dict[str, Any] = {}
    text = raw or ""
    for m in re.finditer(r"\{", text):
        try:
            obj, _end = _DECODER.raw_decode(text[m.start():])
        except ValueError:
            continue
        if isinstance(obj, dict) and key in obj:
            found = obj
    return found


def usage_of(completion: Any, messages: List[Dict[str, Any]], answer: str) -> Tuple[int, int]:
    """(prompt tokens, completion tokens): reported by the provider, else estimated."""
    usage = getattr(completion, "usage", None)
    pt = getattr(usage, "prompt_tokens", None) if usage is not None else None
    ct = getattr(usage, "completion_tokens", None) if usage is not None else None
    return (int(pt if pt is not None else estimate_messages_tokens(messages)),
            int(ct if ct is not None else estimate_tokens(answer)))


def new_usage() -> Dict[str, int]:
    return {"calls": 0, "promptTokens": 0, "completionTokens": 0}


async def complete(system: str, user: str, max_tokens: int, *,
                   messages: Optional[List[Dict[str, Any]]] = None,
                   client: Any = None,
                   usage: Optional[Dict[str, int]] = None,
                   should_stop: Optional[Callable[[], bool]] = None,
                   temperature: float = 0.2,
                   timeout: float = 60.0,
                   retries: int = 2,
                   max_wait: float = 20.0) -> str:
    """
    The model's answer to `system` + `user` (or to `messages`, when given). Raises when the call
    fails after its retries; an empty answer is returned as "".
    """
    if client is None:
        from app.ai import groq_client       # looked up per call, so tests can swap the client
        client = groq_client.get_async_groq_client()
    msgs = messages or [{"role": "system", "content": system}, {"role": "user", "content": user}]
    delay = 2.0
    for attempt in range(retries + 1):
        if should_stop is not None and should_stop():
            raise asyncio.CancelledError()
        try:
            completion = await client.chat.completions.create(
                messages=msgs, max_tokens=max_tokens, temperature=temperature, stream=False, timeout=timeout)
            answer = strip_think(completion.choices[0].message.content or "")
            if usage is not None:
                pt, ct = usage_of(completion, msgs, answer)
                usage["calls"] = usage.get("calls", 0) + 1
                usage["promptTokens"] = usage.get("promptTokens", 0) + pt
                usage["completionTokens"] = usage.get("completionTokens", 0) + ct
            return answer
        except asyncio.CancelledError:
            raise
        except Exception as e:
            limited, _reason = is_groq_rate_limit_error(e)
            if limited and attempt < retries:
                await asyncio.sleep(min(retry_after_seconds(e) or delay, max_wait))
                delay *= 2
                continue
            raise
    raise RuntimeError("unreachable")


def failure_reason(e: Exception) -> str:
    """Why a call failed, in words for the user."""
    if isinstance(e, ValueError) and "API_KEY" in str(e):
        return "no AI service is set up (add a Groq key or choose an Ollama model in Settings)"
    if isinstance(e, ValueError):
        return "the AI did not return a usable answer"
    limited, _reason = is_groq_rate_limit_error(e)
    return "the AI service is rate limited" if limited else f"the AI service failed ({type(e).__name__})"
