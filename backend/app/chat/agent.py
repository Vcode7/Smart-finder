"""
app/chat/agent.py
~~~~~~~~~~~~~~~~~
Answers one chat message. The user just asks (with files, if any); the agent decides the rest:

  1. read    attached files become text (stored with the chat for follow-ups)
  2. plan    one small LLM call decides whether to search the user's repository, whether to
             search the internet (only when the user switched it on), with what words, and
             whether the answer needs whole files (summaries, events) or matching passages
  3. search  local libraries, every attached file included in the query (a photo finds the
             same face), plus the internet when allowed; results become the chat's sources,
             next to the sources the user added by hand
  4. read    context_engine turns the sources into notes that fit the answer call
  5. write   one answer call, citing sources by number

`regenerate` answers the last question again from the sources the chat has now (the user may
have removed some or added others): no planning, no search.

Progress is reported through `emit` as it happens; the route streams it to the browser.
"""
from __future__ import annotations

import datetime
import json
import re
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi.concurrency import run_in_threadpool

from app.ai.completion import complete, extract_json, failure_reason, new_usage
from app.ai.tokens import estimate_tokens, fit_text
from app.chat.attachments import Attachment, read_attachment, save_attachment
from app.chat.context_engine import CallBudget, HISTORY_TOKENS, Reading, gather_notes, wants_full_reading
from app.chat.sources import context_fields, context_rows, load_sources
from app.core.config import settings
from app.database.session import db_all, db_get, db_run, get_db_context

Emit = Callable[[Dict[str, Any]], Awaitable[None]]
Upload = Tuple[str, str, bytes]       # (file name, mime type, bytes)

PLAN_MAX_TOKENS = 300
CATALOG_SOURCES = 4          # Koha / DSpace records kept as sources (best first)
ANSWER_TIMEOUT = 90.0

GREETING = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|ok|okay|bye|good (morning|evening|night))\b[\s!.?]*$",
                      re.IGNORECASE)

PLAN_SYSTEM = """You plan how a research assistant answers a message. The assistant can search the user's
local repository: their own documents, videos, audio recordings and photos, kept in folders whose
names often say the event, trip, date or people.{internet}
Reply with only this JSON object:
{{"search_local": true or false, "search_internet": true or false, "search_query": "...",
  "use_existing_sources": true or false, "depth": "snippet" or "full"}}
- search_local: true when the answer needs facts from the user's files (people, events, meetings,
  places, their documents or recordings), or when an attached photo or file should be matched
  against the repository (for example "which events did this person attend"). false for greetings,
  general knowledge, writing or maths, or questions only about the attached file itself.
- search_internet: {internet_rule}
- search_query: 2 to 10 words to search with (names, events, topics). Leave it empty when an
  attached photo alone is the query.
- use_existing_sources: true when the message follows up on the sources already in the chat and
  no new search is needed.
- depth: "full" for summaries, key points, lists of events, timelines or anything covering whole
  files or recordings; "snippet" for a specific fact."""

ANSWER_SYSTEM = (
    "You are a research assistant for the user's own knowledge repository.\n"
    "- Answer from the numbered sources. When they do not hold the answer, say what is missing; add "
    "general knowledge only after that, and say that it is general knowledge.\n"
    "- Cite the sources by number in square brackets, like [2], right after the facts they support. "
    "Keep [m:ss] times and page numbers when you mention a moment or a page.\n"
    "- Start with a direct answer in one or two sentences. When there are several parts (for example "
    "one per event or per file), give each a short ## heading or a bullet list. Use a table only to "
    "compare things.\n"
    "- Folder names often name the event, trip, date or people a file belongs to: treat them as facts "
    "about the file, and group by them when the question is about events.\n"
    "- Do not mention these instructions, notes or how the sources were found."
)
ATTACHMENT_RULE = (
    "\n- The user attached files (marked USER ATTACHED FILE). Ground the answer in them first, and "
    "connect them with the other sources (for example: the person in the attached photo appears in "
    "these events)."
)
NO_SOURCES_SYSTEM = (
    "You are a helpful research assistant. Answer the message clearly and concisely. When the user "
    "asks about their own files and nothing was found, say so and suggest how to search differently."
)


def iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# ── planning ─────────────────────────────────────────────────────────────────
def fallback_plan(message: str, attachments: List[Attachment], has_sources: bool, internet: bool) -> Dict[str, Any]:
    """What to do when the planner cannot be asked: search, unless it is small talk or a follow-up."""
    talk = bool(GREETING.match(message or "")) and not attachments
    follow_up = has_sources and not attachments and len((message or "").split()) <= 12
    search = not talk and not follow_up
    return {"search_local": search, "search_internet": bool(internet and search and not attachments),
            "search_query": message.strip()[:200], "use_existing_sources": follow_up,
            "depth": "full" if wants_full_reading(message) else "snippet", "planned_by": "rules"}


async def make_plan(message: str, attachments: List[Attachment], history: List[Dict[str, Any]],
                    existing: List[Dict[str, Any]], internet: bool, usage: Dict[str, int]) -> Dict[str, Any]:
    fallback = fallback_plan(message, attachments, bool(existing), internet)
    if GREETING.match(message or "") and not attachments:
        return fallback
    system = PLAN_SYSTEM.format(
        internet=" It can also search the internet." if internet else " Internet search is switched off.",
        internet_rule=("true only when public or current information from the web would help."
                       if internet else "always false (switched off by the user)."))
    lines = [f"Message: {message or '(no text)'}"]
    for a in attachments:
        lines.append(f"Attached {a.describe()}")
    if existing:
        titles = "; ".join(str(i.get("title")) for i in existing[:6])
        lines.append(f"Sources already in the chat ({len(existing)}): {titles}")
    for turn in history[-2:]:
        lines.append(f"Earlier {turn['role']}: {fit_text(turn['content'], 80)}")
    try:
        raw = await complete(system, "\n".join(lines), PLAN_MAX_TOKENS, usage=usage, temperature=0.0, timeout=25.0)
        data = extract_json(raw, "search_local")
        if not data:
            raise ValueError("no plan in the answer")
    except Exception as e:
        print(f"[ChatAgent] planner unavailable ({type(e).__name__}: {e}); using rules")
        return fallback

    def flag(key: str) -> bool:
        v = data.get(key)
        return v is True or str(v).lower() == "true"

    depth = str(data.get("depth") or "").lower()
    plan = {
        "search_local": flag("search_local"),
        "search_internet": flag("search_internet") and internet,
        "search_query": str(data.get("search_query") or "").strip()[:200],
        "use_existing_sources": flag("use_existing_sources") and bool(existing),
        "depth": depth if depth in ("snippet", "full") else fallback["depth"],
        "planned_by": "llm",
    }
    if wants_full_reading(message):
        plan["depth"] = "full"
    return plan


# ── search results → chat sources ────────────────────────────────────────────
def _clean_sid(item: Dict[str, Any]) -> str:
    return str(item.get("sourceId") or item.get("id") or "").removeprefix("src-")


def search_context_items(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Results of run_smart_search as chat context items (local first, by relevance)."""
    local, net = data.get("local") or {}, data.get("internet") or {}
    items: List[Dict[str, Any]] = []
    for d in local.get("documents") or []:
        sid = _clean_sid(d)
        items.append({"id": d.get("id") or f"doc-{sid}", "type": "document", "title": d.get("title") or "Document",
                      "snippet": d.get("snippet") or "", "relevanceScore": d.get("relevanceScore"),
                      "metadata": {"sourceId": sid, "fileType": d.get("fileType"), "page": d.get("pageNum"),
                                   "relPath": d.get("relPath"), "libraryName": d.get("libraryName"),
                                   "thumbnail": d.get("thumbnail")}})
    for kind, bucket in (("video", "videos"), ("audio", "audio")):
        for v in local.get(bucket) or []:
            sid = _clean_sid(v)
            items.append({"id": v.get("id") or f"{kind}-{sid}", "type": kind,
                          "title": v.get("title") or ("Video" if kind == "video" else "Audio Recording"),
                          "snippet": v.get("snippet") or "", "relevanceScore": v.get("relevanceScore"),
                          "metadata": {"sourceId": sid, "timestamp": v.get("startTime"), "fileType": v.get("fileType"),
                                       "relPath": v.get("relPath"), "libraryName": v.get("libraryName"),
                                       "isFaceMatch": v.get("isFaceMatch"), "thumbnail": v.get("thumbnail")}})
    for img in local.get("images") or []:
        sid = _clean_sid(img)
        items.append({"id": img.get("id") or f"image-{sid}", "type": "image", "title": img.get("title") or "Image",
                      "snippet": img.get("snippet") or "", "relevanceScore": img.get("relevanceScore"),
                      "metadata": {"sourceId": sid, "fileType": img.get("fileType"), "relPath": img.get("relPath"),
                                   "libraryName": img.get("libraryName"), "isFaceMatch": img.get("isFaceMatch"),
                                   "thumbnail": img.get("thumbnail")}})
    items.sort(key=lambda i: -(i.get("relevanceScore") or 0.0))

    def web(entries: List[Dict[str, Any]], ctype: str, default_title: str, prefix: str) -> None:
        for w in entries or []:
            items.append({"id": w.get("id") or f"{prefix}-{uuid.uuid4().hex[:8]}", "type": ctype,
                          "title": w.get("title") or default_title, "snippet": w.get("snippet") or "",
                          "relevanceScore": w.get("relevanceScore") or 0.9,
                          "metadata": {"url": w.get("url"), "domain": w.get("domain"), "author": w.get("author"),
                                       "publishedDate": w.get("publishedDate"), "thumbnail": w.get("thumbnail"),
                                       "isInternet": True}})
    for r in ((data.get("catalog") or {}).get("records") or [])[:CATALOG_SOURCES]:
        # Koha / DSpace records: part of the user's repository, read through their metadata
        text = "\n".join(p for p in (r.get("abstract"), r.get("snippet")) if p)
        items.append({"id": r.get("id") or f"rec-{uuid.uuid4().hex[:8]}", "type": "document",
                      "title": r.get("title") or "Catalog record", "snippet": text[:1500],
                      "relevanceScore": r.get("relevanceScore") or 0.5,
                      "metadata": {"url": r.get("recordUrl"), "catalog": r.get("source"), "year": r.get("year"),
                                   "fileType": r.get("itemType") or r.get("source")}})
    web(net.get("videos"), "video", "Online video", "yt")
    web(net.get("web"), "web", "Web page", "web")
    web(net.get("news"), "web", "News article", "news")
    web(net.get("papers"), "document", "Paper", "paper")
    web(net.get("images"), "image", "Online image", "img")
    return items


def replace_search_context(chat_id: str, items: List[Dict[str, Any]], attachments: List[Dict[str, Any]],
                           replace: bool) -> None:
    """
    New search results (and this turn's attachments) become the chat's sources. Sources the user
    added by hand stay; with `replace` the previous search results and attachments go.
    """
    now = iso_now()
    with get_db_context() as conn:
        cur = conn.cursor()
        existing = cur.execute("SELECT id, context_ref_id, metadata_json FROM chat_context WHERE chat_id = ?",
                               (chat_id,)).fetchall()
        keep_refs = set()
        for row in existing:
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except Exception:
                meta = {}
            manual = isinstance(meta, dict) and meta.get("manual")
            if replace and not manual:
                cur.execute("DELETE FROM chat_context WHERE id = ?", (row["id"],))
            else:
                keep_refs.add(row["context_ref_id"])
        for it in [*attachments, *items]:
            ctx_id = str(uuid.uuid4())
            ctype, ref_id, score, snippet, meta_json = context_fields(it, ctx_id)
            if ref_id in keep_refs:
                continue
            keep_refs.add(ref_id)
            cur.execute("INSERT INTO chat_context (id, chat_id, context_type, context_ref_id, relevance_score, snippet, "
                        "metadata_json, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (ctx_id, chat_id, ctype, ref_id, score, snippet, meta_json, now))
        conn.commit()


# ── the answer ───────────────────────────────────────────────────────────────
def _history(chat_id: str, before: Optional[str]) -> List[Dict[str, Any]]:
    """Earlier turns, newest last, within HISTORY_TOKENS."""
    rows = db_all("SELECT role, content, created_at FROM chat_messages WHERE chat_id = ? "
                  + ("AND created_at < ? " if before else "") + "ORDER BY created_at DESC LIMIT 6",
                  (chat_id, before) if before else (chat_id,))
    out, used = [], 0
    for r in rows:
        content = fit_text((r.get("content") or "").strip(), 220)
        cost = estimate_tokens(content) + 4
        if used + cost > HISTORY_TOKENS:
            break
        out.append({"role": r["role"], "content": content})
        used += cost
    return list(reversed(out))


def citations_for(reading: Reading) -> List[Dict[str, Any]]:
    cites = []
    for n, s in enumerate(reading.sources, 1):
        cite: Dict[str, Any] = {"index": n, "title": s.title, "url": s.meta.get("url"), "type": s.type,
                                "sourceId": None if s.is_attachment else (s.meta.get("sourceId") or s.ref_id)}
        if reading.locations.get(s.ctx_id):
            cite["folder"] = reading.locations[s.ctx_id]
        if s.start is not None and not s.is_attachment:
            cite["timestamp"] = s.start
        if s.meta.get("page"):
            cite["page"] = s.meta.get("page")
        if s.is_attachment:
            cite["attachment"] = True
        cites.append(cite)
    return cites


THINKING_CHARS = 12000      # reasoning kept with an answer (shown folded under "Thinking Process")


async def write_answer(message: str, reading: Reading, history: List[Dict[str, Any]],
                       usage: Dict[str, int]) -> Tuple[str, str]:
    """(answer, the model's thinking). A model that only thought gives an empty answer."""
    if reading.sources:
        system = ANSWER_SYSTEM + (ATTACHMENT_RULE if any(s.is_attachment for s in reading.sources) else "")
        user = f"SOURCES:\n{reading.body}\n\nQUESTION: {message}"
    else:
        system, user = NO_SOURCES_SYSTEM, message
    messages = [{"role": "system", "content": system}, *history, {"role": "user", "content": user}]
    thinking: List[str] = []
    answer = await complete("", "", settings.LLM_MAX_OUTPUT_TOKENS, messages=messages, usage=usage,
                            temperature=0.3, timeout=ANSWER_TIMEOUT, thinking=thinking)
    return answer, "\n\n".join(thinking)[:THINKING_CHARS]


def _message_out(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["createdAt"] = row.get("created_at")
    return out


async def run_ask(*, chat: Dict[str, Any], user: Dict[str, Any], message: str, internet: bool,
                  regenerate: bool, uploads: List[Upload], emit: Emit) -> Dict[str, Any]:
    """Answers the message; returns the `done` event (also emitted)."""
    from app.api.v1.search import run_smart_search     # the search module imports a lot: load it late

    chat_id = chat["id"]
    usage = new_usage()
    warnings: List[str] = []

    async def status(step: str, detail: str) -> None:
        await emit({"type": "status", "step": step, "detail": detail})

    replaced: List[str] = []
    previous_meta: Dict[str, Any] = {}
    attachments: List[Attachment] = []
    if regenerate:
        last_user = db_get("SELECT id, content, created_at FROM chat_messages WHERE chat_id = ? AND role = 'user' "
                           "ORDER BY created_at DESC LIMIT 1", (chat_id,))
        if not last_user:
            raise ValueError("There is no question in this chat to answer again.")
        old = db_all("SELECT id, meta_json FROM chat_messages WHERE chat_id = ? AND role = 'assistant' AND created_at > ?",
                     (chat_id, last_user["created_at"]))
        for o in old:
            try:
                previous_meta = json.loads(o.get("meta_json") or "{}") or previous_meta
            except Exception:
                pass
        message = last_user["content"]
        user_msg = {"id": last_user["id"], "role": "user", "content": message, "created_at": last_user["created_at"]}
        replaced = [o["id"] for o in old]
    else:
        now = iso_now()
        user_msg = {"id": str(uuid.uuid4()), "role": "user", "content": message.strip(), "created_at": now}
        if uploads:
            await status("reading", f"Reading {len(uploads)} attached file{'s' if len(uploads) != 1 else ''}")
            for name, mime, data in uploads:
                attachments.append(await read_attachment(name, mime, data))
        if not user_msg["content"]:
            user_msg["content"] = ("Summarise the attached file" + ("s" if len(attachments) > 1 else "") + "."
                                   if attachments else "")
        message = user_msg["content"]
        meta = {"attachments": [{"id": a.id, "name": a.name, "kind": a.kind, "size": a.size} for a in attachments]}
        db_run("INSERT INTO chat_messages (id, chat_id, role, content, created_at, meta_json) VALUES (?, ?, 'user', ?, ?, ?)",
               (user_msg["id"], chat_id, message, now, json.dumps(meta)))
        user_msg["meta"] = meta
        for a in attachments:
            await run_in_threadpool(save_attachment, a, chat_id, user_msg["id"], now)

    history = await run_in_threadpool(_history, chat_id, user_msg["created_at"])
    existing = await run_in_threadpool(context_rows, chat_id)

    # 2. plan
    if regenerate:
        plan = {"search_local": False, "search_internet": False, "search_query": "",
                "use_existing_sources": True, "regenerated": True,
                "depth": previous_meta.get("plan", {}).get("depth") or ("full" if wants_full_reading(message) else "snippet")}
    else:
        await status("planning", "Deciding how to answer")
        plan = await make_plan(message, attachments, history, existing, internet, usage)

    # 3. search
    attachment_items = [a.context_item() for a in attachments]
    searched = False
    if plan["search_local"] or plan["search_internet"]:
        where = "your libraries and the internet" if plan["search_internet"] and plan["search_local"] else \
            "the internet" if plan["search_internet"] else "your libraries"
        await status("searching", f"Searching {where}")
        files = [(a.data, a.name, a.mime) for a in attachments if a.data and a.kind in ("image", "document", "audio", "video")]
        query = plan["search_query"] or (message if not files else "")
        try:
            if not plan["search_local"]:
                data = await run_smart_search(query or message, [], True, user, sources_field=[], record_history=False)
            else:
                data = await run_smart_search(query, files, bool(plan["search_internet"]), user, record_history=False)
            found = search_context_items(data)
            searched = True
            await status("searching", f"Found {len(found)} source{'s' if len(found) != 1 else ''}")
        except Exception as e:
            print(f"[ChatAgent] search failed: {type(e).__name__}: {e}")
            detail = getattr(e, "detail", None) or failure_reason(e)
            warnings.append(f"The search could not run ({detail}); the answer uses the chat's current sources.")
            found = []
        await run_in_threadpool(replace_search_context, chat_id, found, attachment_items, searched)
    elif attachment_items:
        await run_in_threadpool(replace_search_context, chat_id, [], attachment_items, False)

    use_sources = searched or plan.get("use_existing_sources") or bool(attachments) or regenerate
    sources = await run_in_threadpool(load_sources, chat_id) if use_sources else []
    if not regenerate and not searched and attachments and not plan.get("use_existing_sources"):
        ids = {a.id for a in attachments}
        sources = [s for s in sources if s.meta.get("attachmentId") in ids]
    await emit({"type": "sources", "items": await run_in_threadpool(context_rows, chat_id)})

    # 4. read
    budget = CallBudget(settings.AGENT_MAX_LLM_CALLS - usage["calls"], usage)

    async def reading_progress(detail: str) -> None:
        await status("reading", detail)

    if sources:
        await status("reading", f"Reading {min(len(sources), 12)} source{'s' if len(sources) != 1 else ''}")
    reading = await gather_notes(message, sources, plan["depth"], user=user, budget=budget, progress=reading_progress)
    warnings += reading.warnings

    # 5. write
    await status("writing", "Writing the answer")
    thinking = ""
    try:
        content, thinking = await write_answer(message, reading, history, usage)
    except Exception as e:
        print(f"[ChatAgent] answer failed: {type(e).__name__}: {e}")
        content = ""
        warnings.append(f"The answer could not be written because {failure_reason(e)}.")
    if not content and thinking:
        warnings.append("The model used its whole answer length thinking and wrote no answer; "
                        "its thinking is shown above.")
    if not content:
        content = ("I could not write an answer just now. " +
                   ("Please try again in a minute." if warnings else "Please rephrase the question."))

    citations = citations_for(reading)
    meta = {"plan": plan, "warnings": warnings, "usage": usage,
            "partsRead": reading.parts_read, "sourcesUsed": len(reading.sources)}
    if thinking:
        meta["thinking"] = thinking
    assistant_now = iso_now()
    assistant = {"id": str(uuid.uuid4()), "role": "assistant", "content": content, "citations": citations,
                 "meta": meta, "created_at": assistant_now}
    with get_db_context() as conn:
        cur = conn.cursor()
        for mid in replaced:
            cur.execute("DELETE FROM chat_messages WHERE id = ?", (mid,))
        cur.execute("INSERT INTO chat_messages (id, chat_id, role, content, citations_json, created_at, meta_json) "
                    "VALUES (?, ?, 'assistant', ?, ?, ?, ?)",
                    (assistant["id"], chat_id, content, json.dumps(citations), assistant_now, json.dumps(meta)))
        title = chat.get("title")
        if title in ("New Chat", "", None):
            title = " ".join(message.split()[:6]) or "New Chat"
            cur.execute("UPDATE chats SET title = ?, updated_at = ? WHERE id = ?", (title, assistant_now, chat_id))
        else:
            cur.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (assistant_now, chat_id))
        conn.commit()

    print(f"[ChatAgent] chat {chat_id}: plan={plan.get('planned_by', 'regenerate')} depth={plan['depth']} "
          f"searched={searched} sources={len(reading.sources)} parts={reading.parts_read} "
          f"calls={usage['calls']} tokens={usage['promptTokens'] + usage['completionTokens']}", flush=True)
    done = {
        "type": "done",
        "chat": {"id": chat_id, "title": title, "updatedAt": assistant_now},
        "userMessage": _message_out(user_msg),
        "assistantMessage": _message_out(assistant),
        "replacedMessageIds": replaced,
        "contextItems": await run_in_threadpool(context_rows, chat_id),
    }
    await emit(done)
    return done

