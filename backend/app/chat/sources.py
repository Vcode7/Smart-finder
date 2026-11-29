"""
app/chat/sources.py
~~~~~~~~~~~~~~~~~~~
What a chat source (a row of chat_context) says: a few matching passages for a quick answer, or
its whole text, in labelled pieces ([p.3], [12:40]), for a summary. Access is checked against the
asking user on every read.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional

from app.core.access import can_access_library, can_access_source
from app.database.session import db_all, db_get
from app.search.constants import tokenize

CONTEXT_ITEM_CHARS = 1800     # passages kept per item for a quick answer
FULL_TEXT_ROWS = 20000        # most rows read for a whole file


@dataclass
class Piece:
    """A labelled part of a source: a page, a transcript line, a caption."""
    label: str
    text: str

    def render(self) -> str:
        return f"[{self.label}] {self.text}" if self.label else self.text


@dataclass
class ChatSource:
    """One row of chat_context, ready to be read."""
    ctx_id: str
    type: str
    ref_id: str
    title: str
    snippet: str
    score: float
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_attachment(self) -> bool:
        return bool(self.meta.get("isUserAttachment") or self.title.startswith("[Attached"))

    @property
    def is_internet(self) -> bool:
        return bool(self.meta.get("isInternet") or self.type == "web" or self.meta.get("url"))

    @property
    def source_id(self) -> str:
        return str(self.meta.get("sourceId") or self.ref_id or "").removeprefix("src-")

    @property
    def start(self) -> Any:
        return self.meta.get("startTime", self.meta.get("timestamp"))


def mmss(seconds: Any) -> str:
    try:
        t = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    h, rem = divmod(t, 3600)
    return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"


def load_sources(chat_id: str) -> List[ChatSource]:
    """The chat's sources: attachments first, then by relevance."""
    rows = db_all(
        "SELECT id, context_type, context_ref_id, relevance_score, snippet, metadata_json FROM chat_context "
        "WHERE chat_id = ? ORDER BY relevance_score DESC, added_at DESC", (chat_id,))
    out = []
    for r in rows:
        try:
            meta = json.loads(r.get("metadata_json") or "{}")
        except Exception:
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        out.append(ChatSource(
            ctx_id=r["id"], type=r["context_type"], ref_id=r.get("context_ref_id") or "",
            title=str(meta.get("title") or meta.get("sourceName") or "Source"),
            snippet=(r.get("snippet") or "").strip(), score=float(r.get("relevance_score") or 0.0), meta=meta))
    # Attachments lead; local before internet (internet scores are fixed placeholders)
    out.sort(key=lambda s: (0 if s.is_attachment else 2 if s.is_internet else 1, -s.score))
    return out


# ── where a local file lives ─────────────────────────────────────────────────
def source_location(ref_id: str, meta: Dict[str, Any], user: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """'<library> › <folder>' of a local item (folder names often say the event or place)."""
    from app.library.manager import get_library_manager
    source_id = str(meta.get("sourceId") or ref_id or "").removeprefix("src-")
    found = get_library_manager().find_source(source_id) if source_id else None
    if found and user is not None and not can_access_library(user, found[0].id):
        return None
    if found:
        lib, src = found
        library, rel = lib.name, src["rel_path"]
    elif meta.get("relPath"):
        library, rel = meta.get("libraryName") or "", str(meta["relPath"])
    else:
        return None
    folder = str(PurePosixPath(rel.replace("\\", "/")).parent)
    folder = "" if folder == "." else folder
    if not folder:
        return f"{library} (top level)" if library else None
    return f"{library} › {folder}" if library else folder


# ── quick answers: the passages that match the question ─────────────────────
def pick_passages(rows: List[Dict[str, Any]], question: str, limit: int = CONTEXT_ITEM_CHARS) -> str:
    """The passages sharing most words with the question, in document order on ties."""
    q_tokens = set(tokenize(question))

    def overlap(text: str) -> int:
        return len(q_tokens & set(tokenize(text))) if q_tokens else 0

    ranked = sorted(enumerate(rows), key=lambda ir: (-overlap(ir[1]["text"] or ""), ir[0]))
    picked, used = [], 0
    for _, r in ranked[:6]:
        text = (r["text"] or "").strip()
        if used + len(text) > limit and picked:
            break
        page = f"(page {r['page']}) " if r.get("page") else ""
        picked.append(page + text)
        used += len(text)
    return "\n".join(picked)[:limit]


def _library_passages(source_id: str, start: Any, question: str, limit: int) -> Optional[str]:
    """Passages of a folder-library source; None when the source isn't in one."""
    from app.library.manager import get_library_manager
    found = get_library_manager().find_source(source_id)
    if not found:
        return None
    lib, src = found
    if start is not None:
        try:
            t = float(start)
            segs = lib.db.all(
                "SELECT text FROM transcript_segments WHERE source_id = ? AND ts_end >= ? AND ts_start <= ? "
                "ORDER BY ts_start", (src["id"], max(0.0, t - 30.0), t + 90.0))
            if segs:
                return " ".join(s["text"] for s in segs)[:limit]
        except (TypeError, ValueError):
            pass
    rows = lib.db.all(
        "SELECT text, page FROM chunks WHERE source_id = ? AND kind != 'title' ORDER BY ord LIMIT 400", (src["id"],))
    return pick_passages(rows, question, limit) if rows else ""


def expand_local_context(ref_id: str, meta: Dict[str, Any], question: str,
                         user: Optional[Dict[str, Any]] = None, limit: int = CONTEXT_ITEM_CHARS) -> str:
    """
    Fuller text for a local knowledge-base item: the source's passages that best match the
    question (documents/images) or the transcript window around the matched time (audio/video).
    Returns "" for internet items, unknown sources, or sources not shared with `user`.
    """
    source_id = str(meta.get("sourceId") or ref_id or "").removeprefix("src-")
    if not source_id:
        return ""
    if user is not None and not can_access_source(user, source_id):
        return ""
    start = meta.get("startTime", meta.get("timestamp"))
    library_text = _library_passages(source_id, start, question, limit)
    if library_text is not None:
        return library_text
    if not db_get("SELECT 1 FROM knowledge_sources WHERE id = ?", (source_id,)):
        return ""

    if start is not None:
        try:
            start_f = float(start)
            transcripts = db_all(
                "SELECT text FROM video_transcripts WHERE source_id = ? AND end_time >= ? AND start_time <= ? "
                "ORDER BY start_time ASC", (source_id, max(0.0, start_f - 30.0), start_f + 90.0))
            if transcripts:
                return " ".join(t["text"] for t in transcripts)[:limit]
        except (TypeError, ValueError):
            pass
    rows = [{"text": r["chunk_text"], "page": r["page_num"]} for r in db_all(
        "SELECT chunk_text, page_num FROM document_chunks WHERE source_id = ? ORDER BY chunk_order ASC LIMIT 400",
        (source_id,))]
    if not rows:
        rows = [{"text": r["text"], "page": None} for r in db_all(
            "SELECT text FROM video_transcripts WHERE source_id = ? ORDER BY start_time ASC LIMIT 400", (source_id,))]
    return pick_passages(rows, question, limit) if rows else ""


# ── summaries: the whole text, in labelled pieces ────────────────────────────
def _library_pieces(source_id: str) -> Optional[List[Piece]]:
    from app.library.manager import get_library_manager
    found = get_library_manager().find_source(source_id)
    if not found:
        return None
    lib, src = found
    sid = src["id"]
    segs = lib.db.all("SELECT ts_start, text FROM transcript_segments WHERE source_id = ? ORDER BY ts_start LIMIT ?",
                      (sid, FULL_TEXT_ROWS))
    if segs:
        return [Piece(mmss(s["ts_start"]), (s["text"] or "").strip()) for s in segs if (s["text"] or "").strip()]
    chunks = lib.db.all(
        "SELECT kind, page, ts_start, text FROM chunks WHERE source_id = ? AND kind != 'title' ORDER BY ord LIMIT ?",
        (sid, FULL_TEXT_ROWS))
    pieces = []
    for c in chunks:
        text = (c["text"] or "").strip()
        if not text:
            continue
        if c.get("ts_start") is not None:
            label = mmss(c["ts_start"])
        elif c.get("page"):
            label = f"p.{c['page']}"
        else:
            label = ""
        pieces.append(Piece(label, text))
    if pieces:
        return pieces
    visual = lib.db.all("SELECT ts, caption, ocr_text FROM visual_items WHERE source_id = ? ORDER BY id LIMIT 200",
                        (sid,))
    return [Piece(mmss(v["ts"]) if v.get("ts") is not None else "picture",
                  " ".join(x for x in (v["caption"], v["ocr_text"]) if x)) for v in visual
            if v.get("caption") or v.get("ocr_text")]


def full_pieces(source: ChatSource, user: Optional[Dict[str, Any]] = None) -> List[Piece]:
    """Everything a source says, in reading order. Empty for internet items and unknown files."""
    if source.is_attachment:
        return attachment_pieces(str(source.meta.get("attachmentId") or ""), source)
    if source.is_internet:
        return [Piece("", source.snippet)] if source.snippet else []
    sid = source.source_id
    if not sid or (user is not None and not can_access_source(user, sid)):
        return []
    lib_pieces = _library_pieces(sid)
    if lib_pieces is not None:
        return lib_pieces
    if not db_get("SELECT 1 FROM knowledge_sources WHERE id = ?", (sid,)):
        return []
    rows = db_all("SELECT start_time, text FROM video_transcripts WHERE source_id = ? ORDER BY start_time LIMIT ?",
                  (sid, FULL_TEXT_ROWS))
    if rows:
        return [Piece(mmss(r["start_time"]), r["text"]) for r in rows if r.get("text")]
    rows = db_all("SELECT page_num, chunk_text FROM document_chunks WHERE source_id = ? ORDER BY chunk_order LIMIT ?",
                  (sid, FULL_TEXT_ROWS))
    return [Piece(f"p.{r['page_num']}" if r.get("page_num") else "", r["chunk_text"]) for r in rows if r.get("chunk_text")]


def attachment_pieces(attachment_id: str, source: Optional[ChatSource] = None) -> List[Piece]:
    """An attachment's stored text, split back into its labelled lines."""
    row = db_get("SELECT text FROM chat_attachments WHERE id = ?", (attachment_id,)) if attachment_id else None
    text = (row or {}).get("text") or ""
    if not text and source is not None:
        text = str(source.meta.get("extractedSnippet") or source.snippet or "")
    return split_labelled(text)


def split_labelled(text: str) -> List[Piece]:
    """Lines written as '[label] text' (see attachments.py) back into pieces."""
    pieces = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("[") and "] " in line[:24]:
            label, rest = line[1:].split("] ", 1)
            pieces.append(Piece(label, rest))
        else:
            pieces.append(Piece("", line))
    return pieces


# ── chat_context rows ────────────────────────────────────────────────────────
CONTEXT_TYPES = ("document", "video", "image", "audio", "web")


def context_type(raw: Any) -> str:
    ctype = str(raw or "document")
    return ctype if ctype in CONTEXT_TYPES else "document"


def context_fields(it: Dict[str, Any], fallback_id: str) -> tuple:
    """(type, ref_id, score, snippet, metadata_json) of a client-sent context item."""
    ctype = context_type(it.get("type"))
    ref_id = str(it.get("refId") or it.get("sourceId") or it.get("id") or fallback_id)
    meta = it.get("metadata")
    meta = dict(meta) if isinstance(meta, dict) else {}
    if "title" not in meta and it.get("title"):
        meta["title"] = it.get("title")
    try:
        score = float(it.get("relevanceScore"))
    except (TypeError, ValueError):
        score = 0.8
    snippet = it.get("snippet")
    return ctype, ref_id, score, snippet if isinstance(snippet, str) else "", json.dumps(meta)


def context_rows(chat_id: str) -> List[Dict[str, Any]]:
    """The chat's context items as the frontend reads them."""
    rows = db_all(
        "SELECT id, context_type, context_ref_id, relevance_score, snippet, metadata_json, added_at "
        "FROM chat_context WHERE chat_id = ?", (chat_id,))
    items = []
    for cr in rows:
        try:
            meta = json.loads(cr.get("metadata_json") or "{}")
        except Exception:
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        items.append({
            "id": cr["id"], "type": cr["context_type"], "refId": cr["context_ref_id"],
            "title": meta.get("title") or meta.get("sourceName") or "Source Document",
            "snippet": cr["snippet"], "relevanceScore": cr["relevance_score"], "metadata": meta,
        })

    def rank(i: Dict[str, Any]) -> tuple:
        m = i["metadata"]
        group = 0 if m.get("isUserAttachment") else 2 if (m.get("isInternet") or i["type"] == "web") else 1
        return group, -(i["relevanceScore"] or 0.0)
    return sorted(items, key=rank)
