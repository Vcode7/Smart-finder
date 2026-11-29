"""
app/chat/attachments.py
~~~~~~~~~~~~~~~~~~~~~~~
Reads files attached to a chat message into text the LLM can use:
  documents   their whole text, one line per block, labelled with the page ([p.3] ...)
  images      faces found, a description, the text in the picture, names (vision model)
  audio/video a transcript, one line per sentence, labelled with the time ([12:40] ...)

The text is stored with the chat (chat_attachments); the file itself is only kept in memory for
this request, where it also becomes part of the search (a photo finds the same face).
"""
from __future__ import annotations

import asyncio
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from app.chat.sources import mmss
from app.database.session import db_run
from app.search.constants import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, classify_extension

MAX_TEXT_CHARS = 600_000     # about 170k tokens: a long book; anything beyond is dropped


@dataclass
class Attachment:
    id: str
    name: str
    mime: str
    kind: str                # document | image | audio | video | other
    size: int
    text: str
    data: Optional[bytes] = None     # this request only

    def describe(self, chars: int = 300) -> str:
        """A short line about the file for the planner."""
        body = " ".join(self.text.split())[:chars]
        return f"{self.kind} '{self.name}': {body}" if body else f"{self.kind} '{self.name}' (no text found)"

    def context_item(self) -> Dict[str, Any]:
        """The chat_context row that makes the file a source of the answer."""
        ctype = self.kind if self.kind in ("document", "image", "audio", "video") else "document"
        label = {"image": "Image", "audio": "Audio", "video": "Video"}.get(self.kind, "Document")
        return {
            "id": f"att-{self.id}", "refId": f"att-{self.id}", "type": ctype,
            "title": f"[Attached {label}] {self.name}",
            "snippet": " ".join(self.text.split())[:300] or f"User attached {self.kind}: {self.name}",
            "relevanceScore": 1.0,
            "metadata": {"isUserAttachment": True, "attachmentId": self.id, "fileName": self.name,
                         "fileSize": self.size, "fileType": self.mime, "kind": self.kind,
                         "extractedSnippet": self.text[:1500]},
        }


def kind_of(name: str, mime: str) -> str:
    ext = Path(name or "").suffix.lstrip(".").lower()
    mime = (mime or "").lower()
    if mime.startswith("image/") or ext in IMAGE_EXTENSIONS:
        return "image"
    if mime.startswith("video/") or ext in VIDEO_EXTENSIONS:
        return "video"
    if mime.startswith("audio/") or ext in AUDIO_EXTENSIONS:
        return "audio"
    if classify_extension(ext) == "document" or mime.startswith("text/") or mime == "application/pdf":
        return "document"
    return "other"


def _document_text(data: bytes, name: str) -> str:
    from app.ingest.extract import extract
    ext = Path(name).suffix.lstrip(".").lower() or "txt"
    lines = []
    used = 0
    with tempfile.TemporaryDirectory(prefix="sf_chat_") as tmp:
        path = Path(tmp) / f"attachment.{ext}"
        path.write_bytes(data)
        ex = extract("document", path, ext, Path(tmp) / "cache")
        try:
            for block in ex.iter_blocks():
                text = " ".join((block.text or "").split())
                if not text:
                    continue
                label = f"[p.{block.page}] " if block.page else ""
                lines.append(label + text)
                used += len(text)
                if used >= MAX_TEXT_CHARS:
                    break
        finally:
            ex.cleanup()
    return "\n".join(lines)


def _media_text(data: bytes, name: str) -> str:
    from app.search import model_pipeline as mp
    ext = Path(name).suffix or ".bin"
    with tempfile.TemporaryDirectory(prefix="sf_chat_") as tmp:
        path = Path(tmp) / f"attachment{ext}"
        path.write_bytes(data)
        result = mp.transcribe_media(str(path))
    lines = [f"[{mmss(s.get('start'))}] {(s.get('text') or '').strip()}"
             for s in result.get("segments") or [] if (s.get("text") or "").strip()]
    return "\n".join(lines)[:MAX_TEXT_CHARS]


async def _image_text(data: bytes, name: str) -> str:
    from app.search.face_detector import detect_faces_in_image
    res = await detect_faces_in_image(data, {"sourceId": "query"})
    parts = []
    faces = res.get("faces") or []
    if faces:
        parts.append(f"Faces in the picture: {len(faces)}")
    if res.get("identifiedNames"):
        parts.append("People or things named: " + ", ".join(res["identifiedNames"]))
    if res.get("visualDescription"):
        parts.append("Description: " + str(res["visualDescription"]).strip())
    if res.get("ocrText"):
        parts.append("Text in the picture: " + str(res["ocrText"]).strip())
    return "\n".join(parts)


async def read_attachment(name: str, mime: str, data: bytes) -> Attachment:
    """The file's text; a file that cannot be read gets a note instead (never raises)."""
    name = Path(name or "attachment").name
    kind = kind_of(name, mime)
    try:
        if kind == "document":
            text = await asyncio.to_thread(_document_text, data, name)
        elif kind == "image":
            text = await _image_text(data, name)
        elif kind in ("audio", "video"):
            text = await asyncio.to_thread(_media_text, data, name)
        else:
            text = ""
    except Exception as e:
        print(f"[ChatAttachment] '{name}' could not be read: {type(e).__name__}: {e}")
        text = ""
    return Attachment(id=str(uuid.uuid4()), name=name, mime=mime or "", kind=kind, size=len(data),
                      text=text[:MAX_TEXT_CHARS], data=data)


def save_attachment(att: Attachment, chat_id: str, message_id: str, now: str) -> None:
    db_run("INSERT INTO chat_attachments (id, chat_id, message_id, name, mime, kind, size, text, created_at) "
           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
           (att.id, chat_id, message_id, att.name, att.mime, att.kind, att.size, att.text, now))
