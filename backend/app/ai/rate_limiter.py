"""
app/ai/rate_limiter.py
~~~~~~~~~~~~~~~~~~~~~~
Keeps Groq calls inside the free tier.

Each API key has its own limits (GROQ_RPM, GROQ_TPM, GROQ_RPD, GROQ_TPD). Before a call, a key
with room for it is reserved; when no key has room the caller waits until one does (up to
GROQ_MAX_WAIT_SECONDS) instead of being refused with HTTP 429. After the call the estimate is
replaced by the real usage the response reports. A 429 still happens now and then (the limits are
per organisation and estimates are estimates): the key then rests for as long as Groq's
`retry-after` header says.
"""
from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Tuple

from app.core.config import settings

MINUTE = 60.0
DAY = 86400.0


class GroqBudgetExceeded(RuntimeError):
    """No key will have room for the call soon enough (the message says "rate limit")."""


class _Entry:
    __slots__ = ("t", "tokens")

    def __init__(self, t: float, tokens: int):
        self.t = t
        self.tokens = tokens


class _KeyWindow:
    def __init__(self):
        self.minute: Deque[_Entry] = deque()
        self.day: Deque[_Entry] = deque()
        self.cooldown_until = 0.0

    def prune(self, now: float) -> None:
        while self.minute and now - self.minute[0].t >= MINUTE:
            self.minute.popleft()
        while self.day and now - self.day[0].t >= DAY:
            self.day.popleft()


def _wait_for(window: Deque[_Entry], span: float, now: float, limit: int, need: int,
              weigh: Callable[[_Entry], int]) -> float:
    """Seconds until `need` more fits under `limit` in the sliding `window` (0 = fits now)."""
    if limit <= 0:
        return 0.0
    used = sum(weigh(e) for e in window)
    if used + need <= limit or not window:
        return 0.0                       # an empty window always admits one call, however big
    for e in window:                     # oldest first: wait until enough of it has expired
        used -= weigh(e)
        if used + need <= limit:
            return max(0.0, e.t + span - now)
    return max(0.0, window[-1].t + span - now)


class KeyBudget:
    """Per-key sliding windows. Thread-safe; the async and sync callers share it."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: Dict[int, _KeyWindow] = {}

    def _key(self, idx: int) -> _KeyWindow:
        if idx not in self._keys:
            self._keys[idx] = _KeyWindow()
        return self._keys[idx]

    def wait_time(self, idx: int, tokens: int, now: Optional[float] = None) -> float:
        now = self._clock() if now is None else now
        k = self._key(idx)
        k.prune(now)
        return max(
            max(0.0, k.cooldown_until - now),
            _wait_for(k.minute, MINUTE, now, settings.GROQ_RPM, 1, lambda e: 1),
            _wait_for(k.minute, MINUTE, now, settings.GROQ_TPM, tokens, lambda e: e.tokens),
            _wait_for(k.day, DAY, now, settings.GROQ_RPD, 1, lambda e: 1),
            _wait_for(k.day, DAY, now, settings.GROQ_TPD, tokens, lambda e: e.tokens),
        )

    def try_reserve(self, n_keys: int, start: int, tokens: int) -> Tuple[Optional[int], Optional[_Entry], float]:
        """(key index, reservation, 0) when a key has room now, else (None, None, shortest wait)."""
        with self._lock:
            now = self._clock()
            shortest = float("inf")
            for offset in range(max(1, n_keys)):
                idx = (start + offset) % max(1, n_keys)
                wait = self.wait_time(idx, tokens, now)
                if wait <= 0:
                    entry = _Entry(now, max(0, int(tokens)))
                    k = self._key(idx)
                    k.minute.append(entry)
                    k.day.append(entry)
                    return idx, entry, 0.0
                shortest = min(shortest, wait)
            return None, None, shortest

    @staticmethod
    def settle(entry: Optional[_Entry], actual_tokens: Optional[int]) -> None:
        """Replace the estimate with what the call really used."""
        if entry is not None and actual_tokens is not None and actual_tokens >= 0:
            entry.tokens = int(actual_tokens)

    def cooldown(self, idx: int, seconds: float) -> None:
        with self._lock:
            k = self._key(idx)
            k.cooldown_until = max(k.cooldown_until, self._clock() + max(0.0, seconds))

    @staticmethod
    def _too_long(waited: float, wait: float, max_wait: float) -> bool:
        return wait == float("inf") or waited + wait > max_wait

    def reserve_sync(self, n_keys: int, start: int, tokens: int,
                     max_wait: Optional[float] = None) -> Tuple[int, _Entry]:
        max_wait = settings.GROQ_MAX_WAIT_SECONDS if max_wait is None else max_wait
        waited = 0.0
        while True:
            idx, entry, wait = self.try_reserve(n_keys, start, tokens)
            if idx is not None:
                return idx, entry
            if self._too_long(waited, wait, max_wait):
                raise GroqBudgetExceeded(_exceeded_message(wait))
            pause = min(wait, 5.0) + 0.05
            time.sleep(pause)
            waited += pause

    async def reserve_async(self, n_keys: int, start: int, tokens: int,
                            max_wait: Optional[float] = None) -> Tuple[int, _Entry]:
        max_wait = settings.GROQ_MAX_WAIT_SECONDS if max_wait is None else max_wait
        waited = 0.0
        while True:
            idx, entry, wait = self.try_reserve(n_keys, start, tokens)
            if idx is not None:
                return idx, entry
            if self._too_long(waited, wait, max_wait):
                raise GroqBudgetExceeded(_exceeded_message(wait))
            pause = min(wait, 5.0) + 0.05
            await asyncio.sleep(pause)
            waited += pause

    def snapshot(self) -> List[Dict[str, float]]:
        """Use per key, for diagnostics."""
        with self._lock:
            now = self._clock()
            out = []
            for idx in sorted(self._keys):
                k = self._keys[idx]
                k.prune(now)
                out.append({"key": idx, "requestsLastMinute": len(k.minute),
                            "tokensLastMinute": sum(e.tokens for e in k.minute),
                            "requestsToday": len(k.day), "tokensToday": sum(e.tokens for e in k.day),
                            "coolingFor": max(0.0, k.cooldown_until - now)})
            return out


def _exceeded_message(wait: float) -> str:
    if wait == float("inf") or wait > 3600:
        return "Groq rate limit: the free-tier daily allowance of every key is used up"
    return f"Groq rate limit: no key has room for this call for another {int(wait)} s"


_budget = KeyBudget()


def get_key_budget() -> KeyBudget:
    return _budget
