"""
app/chat/context_engine.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Turns a chat's sources into notes that fit one answer call, however much the sources hold.

Two depths:
  snippet   a direct question: the passages of each source that match it (no LLM calls)
  full      summaries, key points, events: each source is read whole. Text that fits is used as
            it is; longer text (a two-hour transcript, a book) is cut into parts at line
            boundaries, so every [m:ss] / [p.N] marker survives, and each part is condensed
            to key points (map); the key points of one source are then merged (reduce).

Every call is sized to LLM_MAX_INPUT_TOKENS and a question makes at most AGENT_MAX_LLM_CALLS
calls; when a source has more parts than its share of calls, parts are sampled evenly from
start to end and the answer says so. A call that fails falls back to the part's first sentences.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from app.ai.completion import complete, failure_reason
from app.ai.tokens import chars_for, estimate_tokens, fit_text
from app.chat.sources import ChatSource, Piece, expand_local_context, full_pieces, mmss, source_location
from app.core.config import settings
from app.search.insights import extractive_summary

Progress = Callable[[str], Awaitable[None]]

ANSWER_OVERHEAD_TOKENS = 900     # system prompt, question and layout of the answer call
HISTORY_TOKENS = 600             # earlier turns sent with the answer call
CALL_OVERHEAD_TOKENS = 450       # instructions of a map / reduce call
MIN_SHARE_TOKENS = 150
SNIPPET_SOURCES = 12             # sources sent for a direct question

SUMMARY_WORDS = re.compile(
    r"\b(summar\w*|overview|key ?points?|highlights?|events?|attended|timeline|report|"
    r"everything|whole|entire|complete|all (?:the )?(?:details|points|topics))\b", re.IGNORECASE)

MAP_SYSTEM = (
    "You extract key points from one part of a source, for a research question. "
    "Write 3 to 10 short bullet points with the facts that matter for the question: events, people, "
    "dates, places, numbers, decisions and conclusions. Start each bullet with the [m:ss] or [p.N] "
    "marker of the line it comes from, when the text has one. If nothing in the part is about the "
    "question, give the part's 1 or 2 main points. Write only the bullets."
)
REDUCE_SYSTEM = (
    "You merge key points taken from consecutive parts of the same source into one list of at most "
    "12 bullet points, in order. Keep the [m:ss] / [p.N] markers, drop repetition, keep every distinct "
    "fact that matters for the question. Write only the bullets."
)
CONDENSE_SYSTEM = (
    "You condense research notes about several numbered sources. Keep each source's number in "
    "square brackets, like [3], in front of its points, keep [m:ss] / [p.N] markers, and keep every "
    "fact that matters for the question; drop repetition. Write only the condensed notes."
)


def wants_full_reading(question: str) -> bool:
    return bool(SUMMARY_WORDS.search(question or ""))


@dataclass
class Reading:
    """The numbered sources of an answer and the notes the answer call reads."""
    sources: List[ChatSource] = field(default_factory=list)
    locations: Dict[str, Optional[str]] = field(default_factory=dict)
    body: str = ""
    warnings: List[str] = field(default_factory=list)
    parts_read: int = 0
    parts_total: int = 0

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)


class CallBudget:
    """LLM calls one question may still make, and the tokens they used."""

    def __init__(self, max_calls: int, usage: Dict[str, int]):
        self.max_calls = max(1, max_calls)
        self.reserved = 0
        self.usage = usage

    @property
    def left(self) -> int:
        return self.max_calls - self.reserved

    def take(self, n: int = 1) -> bool:
        if self.left < n:
            return False
        self.reserved += n
        return True


def notes_budget(question: str) -> int:
    """Tokens the notes may take in the answer call."""
    room = settings.LLM_MAX_INPUT_TOKENS - ANSWER_OVERHEAD_TOKENS - HISTORY_TOKENS - estimate_tokens(question)
    return max(800, room)


def chunk_tokens(question: str) -> int:
    """Size of one part read by a map call."""
    room = settings.LLM_MAX_INPUT_TOKENS - CALL_OVERHEAD_TOKENS - estimate_tokens(question)
    return max(500, min(settings.LLM_CHUNK_TOKENS, room))


def chunk_pieces(pieces: List[Piece], max_tokens: int) -> List[str]:
    """Pieces packed into parts of at most `max_tokens`, split only between pieces (a piece
    longer than a part is cut into slices that each keep its label)."""
    max_chars = chars_for(max_tokens)
    parts: List[str] = []
    current: List[str] = []
    used = 0
    for p in pieces:
        line = p.render()
        if len(line) > max_chars:
            prefix = f"[{p.label}] " if p.label else ""
            step = max(1, max_chars - len(prefix) - 2)
            lines = [prefix + p.text[i:i + step] for i in range(0, len(p.text), step)]
        else:
            lines = [line]
        for ln in lines:
            if current and used + len(ln) + 1 > max_chars:
                parts.append("\n".join(current))
                current, used = [], 0
            current.append(ln)
            used += len(ln) + 1
    if current:
        parts.append("\n".join(current))
    return parts


def _sample(parts: List[str], n: int) -> List[str]:
    """`n` parts spread evenly from the first to the last."""
    if n >= len(parts):
        return parts
    if n <= 1:
        return [parts[0]]
    return [parts[round(i * (len(parts) - 1) / (n - 1))] for i in range(n)]


def _header(n: int, s: ChatSource, location: Optional[str]) -> str:
    kind = "USER ATTACHED FILE" if s.is_attachment else s.type.upper()
    bits = [f"[{n}] {kind}: {s.title}"]
    if location:
        bits.append(f"folder: {location}")
    if s.meta.get("url"):
        bits.append(str(s.meta["url"]))
    if s.start is not None and not s.is_attachment:
        bits.append(f"matched at {mmss(s.start)}")
    return " — ".join(bits)


class _Reader:
    def __init__(self, question: str, user: Optional[Dict[str, Any]], budget: CallBudget,
                 progress: Optional[Progress], reading: Reading):
        self.q = question
        self.user = user
        self.budget = budget
        self.progress = progress
        self.reading = reading
        self.gate = asyncio.Semaphore(max(1, settings.SUMMARY_CONCURRENCY))

    async def _say(self, text: str) -> None:
        if self.progress is not None:
            await self.progress(text)

    async def _call(self, system: str, user: str, max_tokens: int) -> str:
        async with self.gate:
            # A thinking sink: a model that only thought gives "" (the caller then falls back to
            # extracted sentences) instead of its reasoning posing as notes
            return await complete(system, user, max_tokens, usage=self.budget.usage, temperature=0.1,
                                  thinking=[])

    async def _map(self, s: ChatSource, part: str, i: int, n: int) -> str:
        prompt = f"Question: {self.q}\nSource: {s.title} ({s.type})\nPart {i} of {n}:\n{part}"
        try:
            out = await self._call(MAP_SYSTEM, prompt, settings.LLM_MAP_OUTPUT_TOKENS)
            if len(out) < 8:
                raise ValueError("empty key points")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.reading.warn(f"Some parts were shortened to their first sentences because {failure_reason(e)}.")
            out = extractive_summary(part, sentences=4, limit=900)
        self.reading.parts_read += 1
        await self._say(f"Read {self.reading.parts_read} of {self.reading.parts_total} parts")
        return out

    async def _merge(self, system: str, texts: List[str], heading: str, out_tokens: int) -> str:
        """Texts merged by calls, in groups that fit one call, until one text is left."""
        room = settings.LLM_MAX_INPUT_TOKENS - CALL_OVERHEAD_TOKENS - estimate_tokens(self.q)
        while len(texts) > 1:
            groups: List[List[str]] = [[]]
            used = 0
            for t in texts:
                cost = estimate_tokens(t) + 4
                if groups[-1] and used + cost > room:
                    groups.append([])
                    used = 0
                groups[-1].append(t)
                used += cost
            if len(groups) == len(texts) and len(groups) > 1:
                # Every text fills a call on its own: shorten them instead of looping
                share = max(MIN_SHARE_TOKENS, room // len(texts))
                texts = [fit_text(t, share) for t in texts]
                continue
            merged = []
            for g in groups:
                if len(g) == 1:
                    merged.append(g[0])
                    continue
                joined = "\n\n".join(g)
                if not self.budget.take():
                    merged.append(fit_text(joined, out_tokens))
                    continue
                try:
                    out = await self._call(system, f"Question: {self.q}\n{heading}\n\n{joined}", out_tokens)
                    merged.append(out if len(out) >= 8 else fit_text(joined, out_tokens))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.reading.warn(f"Some notes were shortened instead of merged because {failure_reason(e)}.")
                    merged.append(fit_text(joined, out_tokens))
            texts = merged
        return texts[0] if texts else ""

    async def condense(self, blocks: List[str], target: int) -> str:
        """The notes of all sources shortened to about `target` tokens, a group of sources per call,
        each group keeping its share of the room."""
        room = settings.LLM_MAX_INPUT_TOKENS - CALL_OVERHEAD_TOKENS - estimate_tokens(self.q)
        room_chars = chars_for(room)
        blocks = [b if len(b) <= room_chars else fit_text(b, room) for b in blocks]
        groups: List[List[str]] = [[]]
        used = 0
        for b in blocks:
            cost = estimate_tokens(b) + 4
            if groups[-1] and used + cost > room:
                groups.append([])
                used = 0
            groups[-1].append(b)
            used += cost
        total = sum(estimate_tokens(b) for b in blocks) or 1
        out: List[str] = []
        for g in groups:
            joined = "\n\n".join(g)
            share = max(MIN_SHARE_TOKENS, int(target * estimate_tokens(joined) / total))
            out_tokens = min(settings.LLM_MAX_OUTPUT_TOKENS, share)
            if estimate_tokens(joined) <= share or not self.budget.take():
                out.append(fit_text(joined, share))
                continue
            try:
                text = await self._call(CONDENSE_SYSTEM, f"Question: {self.q}\nNotes:\n\n{joined}", out_tokens)
                out.append(text if len(text) >= 8 else fit_text(joined, share))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.reading.warn(f"Some notes were shortened instead of condensed because {failure_reason(e)}.")
                out.append(fit_text(joined, share))
        body = "\n\n".join(out)
        return body if estimate_tokens(body) <= target else fit_text(body, target)

    async def deep(self, s: ChatSource, share: int, calls: int) -> str:
        """Notes from the whole of one source, in at most `calls` LLM calls."""
        pieces = await asyncio.to_thread(full_pieces, s, self.user)
        if not pieces:
            return await self.quick(s, share)
        text = "\n".join(p.render() for p in pieces)
        if estimate_tokens(text) <= share:
            return text
        if not s.is_attachment and wants_full_reading(self.q):
            cached = await asyncio.to_thread(_cached_summary, s.source_id)
            if cached:
                return cached
        parts = chunk_pieces(pieces, chunk_tokens(self.q))
        maps = max(1, calls - (1 if len(parts) > 1 else 0))
        if len(parts) > maps:
            bigger = chunk_pieces(pieces, settings.LLM_MAX_INPUT_TOKENS - CALL_OVERHEAD_TOKENS - estimate_tokens(self.q))
            if len(bigger) < len(parts):
                parts = bigger
        if len(parts) > maps:
            self.reading.warn(f"'{s.title}' is long: {maps} of its {len(parts)} parts were read, "
                              "spread evenly from start to end.")
            parts = _sample(parts, maps)
        granted = sum(1 for _ in parts if self.budget.take())
        if granted < len(parts):
            parts = _sample(parts, max(1, granted))
        self.reading.parts_total += len(parts)
        notes = await asyncio.gather(*(self._map(s, p, i + 1, len(parts)) for i, p in enumerate(parts)))
        if len(notes) == 1:
            return notes[0]
        labelled = [f"Part {i + 1}:\n{n}" for i, n in enumerate(notes)]
        return await self._merge(REDUCE_SYSTEM, labelled, f"Source: {s.title}", settings.LLM_MAP_OUTPUT_TOKENS + 200)

    async def quick(self, s: ChatSource, share: int) -> str:
        """The passages of a source that match the question, within `share` tokens."""
        limit = chars_for(share)
        if s.is_attachment:
            text = "\n".join(p.render() for p in await asyncio.to_thread(full_pieces, s, self.user))
        elif s.is_internet:
            text = s.snippet
        else:
            text = await asyncio.to_thread(expand_local_context, s.ref_id, s.meta, self.q, self.user, limit)
        return fit_text(text or s.snippet or str(s.meta.get("extractedSnippet") or ""), share)


def _cached_summary(source_id: str) -> Optional[str]:
    from app.library.manager import get_library_manager
    from app.search import insights
    found = get_library_manager().find_source(source_id) if source_id else None
    if not found:
        return None
    lib, src = found
    cached = insights.cached_llm_summary(lib, src["id"])
    if not cached or not cached.get("summary"):
        return None
    extra = []
    if cached.get("events"):
        extra.append("Events: " + "; ".join(cached["events"]))
    if cached.get("topics"):
        extra.append("Topics: " + ", ".join(cached["topics"]))
    return "\n".join([cached["summary"], *extra])


async def gather_notes(question: str, sources: List[ChatSource], depth: str, *,
                       user: Optional[Dict[str, Any]], budget: CallBudget,
                       progress: Optional[Progress] = None) -> Reading:
    """
    Notes on `sources` for answering `question`, sized for the answer call. One call of the
    budget is always left for the answer itself.
    """
    reading = Reading()
    if not sources:
        return reading
    full = depth == "full"
    attachments = [s for s in sources if s.is_attachment]
    others = [s for s in sources if not s.is_attachment]
    chosen = (attachments + others)[:max(SNIPPET_SOURCES, len(attachments))]
    reading.sources = chosen
    reading.locations = {
        s.ctx_id: (None if s.is_attachment or s.is_internet else
                   await asyncio.to_thread(source_location, s.ref_id, s.meta, user))
        for s in chosen
    }

    budget_tokens = notes_budget(question)
    if full:
        deep = [s for s in chosen if not s.is_internet][:max(1, settings.AGENT_MAX_DEEP_SOURCES)]
    else:
        deep = attachments     # a quick answer still reads the user's own files properly
    rest = [s for s in chosen if s not in deep]
    if len(chosen) > len(deep) and full:
        skipped = [s for s in rest if not s.is_internet]
        if skipped:
            reading.warn(f"{len(skipped)} further source(s) were used through their matching passages only.")

    # Deep sources share most of the notes budget; the rest get what is left
    deep_share_total = int(budget_tokens * (0.8 if rest else 1.0)) if deep else 0
    deep_share = max(MIN_SHARE_TOKENS, deep_share_total // max(1, len(deep)))
    rest_share = max(MIN_SHARE_TOKENS, (budget_tokens - deep_share_total) // max(1, len(rest))) if rest else 0

    budget.take()                        # the answer call
    condense_kept = budget.take()        # room to condense the notes of several sources at the end
    calls_each = max(1, budget.left // max(1, len(deep))) if deep else 0

    reader = _Reader(question, user, budget, progress, reading)
    if deep and progress is not None:
        await progress(f"Reading {len(deep)} source{'s' if len(deep) != 1 else ''} in full")
    texts = await asyncio.gather(
        *(reader.deep(s, deep_share, calls_each) for s in deep),
        *(reader.quick(s, rest_share) for s in rest),
    )
    by_id = {s.ctx_id: t for s, t in zip(deep + rest, texts)}

    blocks = []
    for n, s in enumerate(chosen, 1):
        text = (by_id.get(s.ctx_id) or "").strip() or s.snippet or "(no text available)"
        blocks.append(f"{_header(n, s, reading.locations.get(s.ctx_id))}\n{text}")
    body = "\n\n".join(blocks)

    if estimate_tokens(body) > budget_tokens:
        if condense_kept:
            budget.reserved -= 1         # the call kept for this step
        if progress is not None:
            await progress("Condensing notes")
        body = await reader.condense(blocks, budget_tokens)
    reading.body = body
    return reading
