"""
app/ai/tokens.py
~~~~~~~~~~~~~~~~
Token arithmetic shared by every LLM caller.

No tokenizer is loaded: the count is estimated from characters, on the safe side (3.5 characters
per token; English averages about 4), so a prompt sized with it stays under a real limit.
"""
from __future__ import annotations

from typing import Any, Dict, List

CHARS_PER_TOKEN = 3.5
MESSAGE_OVERHEAD = 4        # role and separators of one chat message
IMAGE_TOKENS = 800          # what an attached image is counted as

TRIM_MARK = " …[trimmed]"


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / CHARS_PER_TOKEN) + 1)


def chars_for(tokens: int) -> int:
    """How many characters fit in `tokens`."""
    return max(0, int(tokens * CHARS_PER_TOKEN))


def fit_text(text: str, tokens: int) -> str:
    """`text` cut to fit `tokens`, marked when cut."""
    text = text or ""
    limit = chars_for(tokens)
    if len(text) <= limit:
        return text
    return text[:max(0, limit - len(TRIM_MARK))].rstrip() + TRIM_MARK


def _content_tokens(content: Any) -> int:
    if isinstance(content, str):
        return estimate_tokens(content)
    if isinstance(content, list):            # OpenAI-style parts: text and image_url
        total = 0
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                total += estimate_tokens(str(part.get("text") or ""))
            else:
                total += IMAGE_TOKENS
        return total
    return 0


def estimate_messages_tokens(messages: List[Dict[str, Any]]) -> int:
    return sum(_content_tokens(m.get("content")) + MESSAGE_OVERHEAD for m in messages or [])


def clamp_messages(messages: List[Dict[str, Any]], max_input_tokens: int) -> List[Dict[str, Any]]:
    """
    A copy of `messages` whose estimated size fits `max_input_tokens`: the longest text message is
    trimmed first, repeatedly. Callers are expected to size their prompts; this is the safety net
    that keeps an oversized prompt from being rejected (or billed) by the provider.
    """
    out = [dict(m) for m in messages or []]
    if max_input_tokens <= 0:
        return out
    for _ in range(len(out) * 2):
        over = estimate_messages_tokens(out) - max_input_tokens
        if over <= 0:
            break
        texts = [i for i, m in enumerate(out) if isinstance(m.get("content"), str) and m["content"]]
        if not texts:
            break
        i = max(texts, key=lambda k: len(out[k]["content"]))
        content = out[i]["content"]
        keep = max(200, estimate_tokens(content) - over - 8)
        trimmed = fit_text(content, keep)
        if trimmed == content:
            break
        out[i]["content"] = trimmed
    return out
