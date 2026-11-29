import asyncio
import uuid
import json
import datetime
from typing import Dict, Any, List, Set
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import Response, StreamingResponse

from fastapi.concurrency import run_in_threadpool

from app.database.session import db_get, db_all, db_run, get_db_context
from app.api.deps import require_auth
from app.schemas.chat import ChatCreate, ChatUpdate, MessageCreate, ReportExport
from app.chat.sources import (
    CONTEXT_ITEM_CHARS, context_fields, context_rows, expand_local_context, source_location,
)

router = APIRouter(prefix="/chats", tags=["chats"])

HISTORY_MESSAGES = 8          # most recent turns sent to the LLM
CONTEXT_TOTAL_CHARS = 9000    # all context items together

_context_fields = context_fields
_expand_local_context = expand_local_context
_source_location = source_location


def iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _chat_row(chat: Dict[str, Any]) -> Dict[str, Any]:
    """Chat row with camelCase aliases for the fields the frontend reads."""
    out = dict(chat)
    out["searchMode"] = chat.get("search_mode")
    out["createdAt"] = chat.get("created_at")
    out["updatedAt"] = chat.get("updated_at")
    return out


@router.get("")
async def list_chats(user: Dict[str, Any] = Depends(require_auth)):
    chats = db_all(
        "SELECT id, title, search_mode, created_at, updated_at FROM chats WHERE user_id = ? ORDER BY updated_at DESC",
        (user["id"],)
    )
    return {"chats": [_chat_row(c) for c in chats]}

@router.post("")
async def create_chat(req: ChatCreate, user: Dict[str, Any] = Depends(require_auth)):
    chat_id = str(uuid.uuid4())
    now = iso_now()
    db_run(
        "INSERT INTO chats (id, user_id, title, search_mode, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (chat_id, user["id"], req.title or "New Chat", req.searchMode or "internet", now, now)
    )
    return {
        "chat": _chat_row({
            "id": chat_id,
            "user_id": user["id"],
            "title": req.title or "New Chat",
            "search_mode": req.searchMode or "internet",
            "created_at": now,
            "updated_at": now,
        })
    }

def _own_chat(chat_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    chat = db_get("SELECT * FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"]))
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat


def _message_rows(chat_id: str) -> List[Dict[str, Any]]:
    messages = db_all(
        "SELECT id, role, content, citations_json, meta_json, created_at FROM chat_messages WHERE chat_id = ? "
        "ORDER BY created_at ASC", (chat_id,))
    for m in messages:
        for key, out, default in (("citations_json", "citations", []), ("meta_json", "meta", {})):
            try:
                m[out] = json.loads(m.get(key) or "null") or default
            except Exception:
                m[out] = default
            m.pop(key, None)
        m["createdAt"] = m.get("created_at")
    return messages


@router.get("/{chat_id}")
async def get_chat(chat_id: str, user: Dict[str, Any] = Depends(require_auth)):
    chat = _own_chat(chat_id, user)
    return {
        "chat": _chat_row(chat),
        "messages": _message_rows(chat_id),
        "contextItems": context_rows(chat_id),
    }


@router.post("/{chat_id}/context")
async def add_chat_context(chat_id: str, req: Dict[str, Any], user: Dict[str, Any] = Depends(require_auth)):
    """Adds sources the user picked (they stay when a later question searches again)."""
    _own_chat(chat_id, user)
    items = req.get("contextItems") or []
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="contextItems must be a list")
    now = iso_now()
    added = 0
    with get_db_context() as conn:
        cursor = conn.cursor()
        known = {r["context_ref_id"] for r in cursor.execute(
            "SELECT context_ref_id FROM chat_context WHERE chat_id = ?", (chat_id,)).fetchall()}
        for it in items:
            if not isinstance(it, dict):
                continue
            meta = it.get("metadata") if isinstance(it.get("metadata"), dict) else {}
            it = {**it, "metadata": {**meta, "manual": True}}
            ctx_id = str(uuid.uuid4())
            ctype, ref_id, score, snippet, meta_json = _context_fields(it, ctx_id)
            if ref_id in known:
                continue
            known.add(ref_id)
            cursor.execute(
                "INSERT INTO chat_context (id, chat_id, context_type, context_ref_id, relevance_score, snippet, "
                "metadata_json, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ctx_id, chat_id, ctype, ref_id, score, snippet, meta_json, now))
            added += 1
        cursor.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
        conn.commit()
    return {"success": True, "added": added, "contextItems": context_rows(chat_id)}


@router.put("/{chat_id}/context")
async def update_chat_context(chat_id: str, req: Dict[str, Any], user: Dict[str, Any] = Depends(require_auth)):
    chat = db_get("SELECT id FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"]))
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    items = req.get("contextItems") or []
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="contextItems must be a list")
    now = iso_now()
    with get_db_context() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM chat_context WHERE chat_id = ?", (chat_id,))
        for it in items:
            if not isinstance(it, dict):
                continue
            ctx_id = str(uuid.uuid4())
            ctype, ref_id, score, snippet, meta_json = _context_fields(it, ctx_id)
            cursor.execute(
                "INSERT INTO chat_context (id, chat_id, context_type, context_ref_id, relevance_score, snippet, metadata_json, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ctx_id, chat_id, ctype, ref_id, score, snippet, meta_json, now)
            )
        cursor.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
        conn.commit()

    return {"success": True, "count": len(items)}

@router.delete("/{chat_id}/context/{context_id}")
async def delete_chat_context_item(chat_id: str, context_id: str, user: Dict[str, Any] = Depends(require_auth)):
    chat = db_get("SELECT id FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"]))
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    db_run("DELETE FROM chat_context WHERE chat_id = ? AND (id = ? OR context_ref_id = ?)", (chat_id, context_id, context_id))
    return {"success": True, "deleted": context_id}

@router.patch("/{chat_id}")
async def update_chat(chat_id: str, req: ChatUpdate, user: Dict[str, Any] = Depends(require_auth)):
    chat = db_get("SELECT id FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"]))
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    title = req.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title cannot be empty")
    now = iso_now()
    db_run(
        "UPDATE chats SET title = ?, updated_at = ? WHERE id = ?",
        (title, now, chat_id)
    )
    return {"success": True, "title": title}

@router.delete("/{chat_id}")
async def delete_chat(chat_id: str, user: Dict[str, Any] = Depends(require_auth)):
    chat = db_get("SELECT id FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"]))
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    with get_db_context() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
        cursor.execute("DELETE FROM chat_context WHERE chat_id = ?", (chat_id,))
        cursor.execute("DELETE FROM chat_attachments WHERE chat_id = ?", (chat_id,))
        cursor.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        conn.commit()

    return {"success": True, "deleted": chat_id}

@router.post("/{chat_id}/messages")
async def send_message(chat_id: str, req: MessageCreate, user: Dict[str, Any] = Depends(require_auth)):
    chat = db_get("SELECT * FROM chats WHERE id = ? AND user_id = ?", (chat_id, user["id"]))
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    msg_text = (req.message or "").strip()
    if not msg_text:
        if req.contextItems:
            msg_text = "Synthesize the provided research context and summarize key findings."
        else:
            raise HTTPException(status_code=400, detail="Message cannot be empty")

    now = iso_now()
    user_msg_id = str(uuid.uuid4())
    db_run(
        "INSERT INTO chat_messages (id, chat_id, role, content, created_at) VALUES (?, ?, 'user', ?, ?)",
        (user_msg_id, chat_id, msg_text, now)
    )

    # Store any new context items attached to chat
    if req.contextItems:
        for it in req.contextItems:
            ctx_id = str(uuid.uuid4())
            ctype, ref_id, score, snippet, meta_json = _context_fields(it, ctx_id)

            # avoid duplicate insertions if ref_id already exists in this chat's context
            existing = db_get(
                "SELECT id FROM chat_context WHERE chat_id = ? AND context_ref_id = ?",
                (chat_id, ref_id)
            )
            if not existing:
                try:
                    db_run(
                        "INSERT INTO chat_context (id, chat_id, context_type, context_ref_id, relevance_score, snippet, metadata_json, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (ctx_id, chat_id, ctype, ref_id, score, snippet, meta_json, now)
                    )
                except Exception:
                    pass

    # Build conversation context: the most recent turns, newest last
    recent_messages = list(reversed(db_all(
        "SELECT role, content FROM chat_messages WHERE chat_id = ? ORDER BY created_at DESC LIMIT ?",
        (chat_id, HISTORY_MESSAGES)
    )))
    context_rows = db_all(
        "SELECT context_type, context_ref_id, snippet, metadata_json, relevance_score FROM chat_context WHERE chat_id = ? ORDER BY relevance_score DESC, added_at DESC",
        (chat_id,)
    )

    def _build_context():
        snippets = []
        cites = []
        attached = False
        has_local = False
        for idx, cr in enumerate(context_rows[:12]):
            try:
                m = json.loads(cr.get("metadata_json") or "{}")
            except Exception:
                m = {}
            title = m.get("title") or m.get("sourceName") or f"Source {idx + 1}"
            url = m.get("url")
            is_user_att = bool(m.get("isUserAttachment") or "[Attached" in title)
            attached = attached or is_user_att

            raw_snip = (cr.get("snippet") or "").strip()
            if not raw_snip and m.get("extractedSnippet"):
                raw_snip = str(m.get("extractedSnippet")).strip()
            expanded = "" if is_user_att else _expand_local_context(cr.get("context_ref_id") or "", m, msg_text, user)
            body = expanded or raw_snip
            limit = 1500 if is_user_att else CONTEXT_ITEM_CHARS
            body = (body[:limit] + "...") if len(body) > limit else body
            location = None if is_user_att or url else _source_location(cr.get("context_ref_id") or "", m, user)
            has_local = has_local or location is not None

            prefix = "USER ATTACHED FILE" if is_user_att else cr["context_type"].upper()
            where = f" — folder: {location}" if location else ""
            entry = f"[{prefix}] {title}{where}:\n{body}"
            if is_user_att:
                snippets.insert(0, entry)
            else:
                snippets.append(entry)
            cite = {"title": title, "url": url, "type": cr["context_type"],
                    "sourceId": m.get("sourceId") or cr.get("context_ref_id")}
            if location:
                cite["folder"] = location
            cites.append(cite)
        return snippets, cites, attached, has_local

    context_snippets, citations, has_attached_file, has_local_files = await run_in_threadpool(_build_context)

    system_prompt = (
        "You are an elite research AI assistant. "
        "Answer the user's inquiry thoroughly, objectively, and accurately using provided research context. "
        "Cite specific facts, entities, dates, and details from the sources when available. Do not include <think> tags."
    )
    if has_attached_file:
        system_prompt += (
            "\n\nCRITICAL INSTRUCTION: The user has attached a reference document or image (marked as [USER ATTACHED FILE]). "
            "You MUST carefully analyze, interpret, and ground your response in the attached document/image's contents and visual details, "
            "synthesizing it with any relevant external knowledge sources."
        )
    if has_local_files:
        system_prompt += (
            "\n\nThe user's own files show the folder they are stored in (\"folder: <library> › <path>\"). "
            "Folder names often name the event, trip, date or people a file belongs to: treat them as facts "
            "about the file, and mention the folder when it helps the user find it."
        )

    if context_snippets:
        joined_context = "\n\n".join(context_snippets)[:CONTEXT_TOTAL_CHARS]
        system_prompt += f"\n\n### RESEARCH CONTEXT:\n{joined_context}"

    messages_payload = [{"role": "system", "content": system_prompt}]
    for m in recent_messages:
        content = (m.get("content") or "").strip()
        if len(content) > 1500:
            content = content[:1500] + "..."
        messages_payload.append({"role": m["role"], "content": content})

    assistant_content = ""
    try:
        from app.ai.groq_client import get_async_groq_client
        # The LLM router picks the model: the selected Ollama model, else the Groq model.
        completion = await get_async_groq_client().chat.completions.create(
            messages=messages_payload,
            max_tokens=2048,
            temperature=0.3,
            timeout=60.0,
        )
        raw_text = (completion.choices[0].message.content or "").strip()
        if "<think>" in raw_text:
            import re
            raw_text = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", raw_text).strip()
        assistant_content = raw_text
    except Exception as e:
        print(f"[ChatAPI] LLM generation failed: {e}")

    if not assistant_content:
        assistant_content = "I was unable to generate a response at this time. Please check your query or API quota."

    assistant_msg_id = str(uuid.uuid4())
    assistant_now = iso_now()
    citations_json = json.dumps(citations)
    db_run(
        "INSERT INTO chat_messages (id, chat_id, role, content, citations_json, created_at) VALUES (?, ?, 'assistant', ?, ?, ?)",
        (assistant_msg_id, chat_id, assistant_content, citations_json, assistant_now)
    )

    # Auto-generate title if chat was "New Chat"
    title = chat.get("title")
    if title in ("New Chat", "", None):
        title = " ".join(msg_text.split()[:6])
        db_run("UPDATE chats SET title = ?, updated_at = ? WHERE id = ?", (title, assistant_now, chat_id))
    else:
        db_run("UPDATE chats SET updated_at = ? WHERE id = ?", (assistant_now, chat_id))

    return {
        "chat": {"id": chat_id, "title": title, "updatedAt": assistant_now},
        "userMessage": {
            "id": user_msg_id,
            "role": "user",
            "content": msg_text,
            "created_at": now,
        },
        "assistantMessage": {
            "id": assistant_msg_id,
            "role": "assistant",
            "content": assistant_content,
            "citations": citations,
            "created_at": assistant_now,
        }
    }


# ── agent: the user asks, the AI decides what to search and read ─────────────
_running: Set[asyncio.Task] = set()     # answers keep being written if the browser goes away


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


@router.post("/{chat_id}/ask")
async def ask(chat_id: str, request: Request, user: Dict[str, Any] = Depends(require_auth)):
    """
    Multipart: message, internet (bool), regenerate (bool), files (any number).
    Streams newline-delimited JSON events: status, sources, done, error.
    """
    from app.chat.agent import run_ask
    chat = _own_chat(chat_id, user)
    form = await request.form()
    message = str(form.get("message") or "")
    internet = _truthy(form.get("internet"))
    regenerate = _truthy(form.get("regenerate"))
    uploads = []
    for f in form.getlist("files"):
        if hasattr(f, "filename") and f.filename:
            uploads.append((f.filename, f.content_type or "", await f.read()))
    if not regenerate and not message.strip() and not uploads:
        raise HTTPException(status_code=400, detail="Ask a question or attach a file.")

    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event: Dict[str, Any]) -> None:
        await queue.put(event)

    async def runner() -> None:
        try:
            await run_ask(chat=chat, user=user, message=message, internet=internet, regenerate=regenerate,
                          uploads=uploads, emit=emit)
        except Exception as e:
            print(f"[ChatAPI] ask failed: {type(e).__name__}: {e}")
            detail = getattr(e, "detail", None) or str(e) or type(e).__name__
            await queue.put({"type": "error", "detail": detail})
        finally:
            await queue.put(None)

    task = asyncio.create_task(runner())
    _running.add(task)
    task.add_done_callback(_running.discard)

    async def stream():
        while True:
            event = await queue.get()
            if event is None:
                break
            yield json.dumps(event, ensure_ascii=False, default=str) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ── report PDF of chosen answers ─────────────────────────────────────────────
@router.post("/{chat_id}/export/pdf")
async def export_pdf(chat_id: str, req: ReportExport, user: Dict[str, Any] = Depends(require_auth)):
    """The chosen answers as one report: a title, one section per answer, sources. No questions."""
    from app.chat.report_pdf import Section, cited_sources, clean_answer, render_report, report_outline, slug
    chat = _own_chat(chat_id, user)
    wanted = list(dict.fromkeys(req.messageIds or []))
    if not wanted:
        raise HTTPException(status_code=400, detail="Choose at least one answer to export.")
    messages = _message_rows(chat_id)
    answers_by_id = {m["id"]: m for m in messages if m["role"] == "assistant"}
    chosen = [m for m in messages if m["id"] in answers_by_id and m["id"] in wanted]
    if not chosen:
        raise HTTPException(status_code=404, detail="Those answers are not in this chat.")
    answers = [clean_answer(m["content"]) for m in chosen]
    title, headings = await report_outline(answers, chat.get("title") or "")
    if (req.title or "").strip():
        title = req.title.strip()[:160]
    sections = [Section(h, a, cited_sources(a, [c for c in (m.get("citations") or []) if isinstance(c, dict)]))
                for h, a, m in zip(headings, answers, chosen)]
    pdf = await run_in_threadpool(render_report, title, sections, user.get("username") or "")
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{slug(title)}.pdf"'})
