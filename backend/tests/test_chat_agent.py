"""
Chat agent: the AI decides whether to search, long content is map-reduced within the call budget,
regenerating skips the search, skills are private, and answers export as a report PDF.
"""
import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from app.ai.tokens import estimate_messages_tokens
from app.core.config import settings


# ── fake LLM ────────────────────────────────────────────────────────────────
class FakeLLM:
    """Answers by prompt kind; records every call."""

    def __init__(self, plan=None):
        self.calls = []
        self.plan = plan or {"search_local": True, "search_internet": False, "search_query": "goa trip",
                             "use_existing_sources": False, "depth": "snippet"}
        self.chat = SimpleNamespace(completions=self)
        self.answer = "Here is the answer [1]."
        self.answer_reasoning = None      # what a reasoning model thought before the answer

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        system = kwargs["messages"][0]["content"]
        if system.startswith("You plan how"):
            text = json.dumps(self.plan)
        elif system.startswith("You extract key points"):
            text = "- [0:10] a key point from this part"
        elif system.startswith("You merge key points"):
            text = "- merged key points"
        elif system.startswith("You condense"):
            text = "[1] condensed notes"
        elif system.startswith("You name the parts"):
            n = len(re.findall(r"^Finding \d+:", kwargs["messages"][1]["content"], re.MULTILINE))
            text = json.dumps({"title": "Goa Trip Findings", "headings": [f"Heading {i + 1}" for i in range(n)]})
        else:
            text = self.answer
            reasoning = self.answer_reasoning
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, reasoning=reasoning))],
                                   usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                               usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))

    def kinds(self):
        out = []
        for c in self.calls:
            s = c["messages"][0]["content"]
            out.append("plan" if s.startswith("You plan") else "map" if s.startswith("You extract")
                       else "reduce" if s.startswith("You merge") else "condense" if s.startswith("You condense")
                       else "outline" if s.startswith("You name") else "answer")
        return out


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    import app.ai.groq_client as groq_client
    monkeypatch.setattr(groq_client, "get_async_groq_client", lambda: fake)
    return fake


@pytest.fixture
def searches(monkeypatch):
    """Stands in for the smart search; records its calls."""
    calls = []

    async def fake_search(query, files, enable_internet, user, relative_threshold=0.2, sources_field=None,
                          record_history=True):
        calls.append({"query": query, "files": [f[1] for f in files], "internet": enable_internet,
                      "sources": sources_field})
        return {"local": {"documents": [{"id": "src-doc1", "sourceId": "doc1", "title": "goa.txt",
                                         "snippet": "We walked on the beach", "relevanceScore": 0.9}],
                          "videos": [], "audio": [], "images": []},
                "internet": {"web": [{"id": "web-1", "title": "Goa guide", "url": "https://example.org/goa",
                                      "snippet": "Beaches of Goa"}] if enable_internet else []}}
    import app.api.v1.search as search
    monkeypatch.setattr(search, "run_smart_search", fake_search)
    return calls


def ask(client, chat_id, **fields):
    files = fields.pop("files", None)
    data = {k: str(v).lower() if isinstance(v, bool) else v for k, v in fields.items()}
    res = client.post(f"/api/chats/{chat_id}/ask", data=data, files=files)
    assert res.status_code == 200, res.text
    events = [json.loads(line) for line in res.text.splitlines() if line.strip()]
    assert events[-1]["type"] == "done", events
    return events


def new_chat(client):
    return client.post("/api/chats", json={"title": "New Chat"}).json()["chat"]["id"]


# ── agent ───────────────────────────────────────────────────────────────────
def test_the_ai_searches_when_the_plan_says_so(admin_client, llm, searches):
    chat_id = new_chat(admin_client)
    events = ask(admin_client, chat_id, message="what did we do on the goa trip?")
    steps = [e.get("step") for e in events if e["type"] == "status"]
    assert "planning" in steps and "searching" in steps and "writing" in steps
    assert searches == [{"query": "goa trip", "files": [], "internet": False, "sources": None}]
    done = events[-1]
    assert done["assistantMessage"]["content"] == "Here is the answer [1]."
    assert done["assistantMessage"]["citations"][0]["title"] == "goa.txt"
    assert done["chat"]["title"] == "what did we do on the"
    # The answer prompt names the source; history comes back with the plan
    answer_call = llm.calls[llm.kinds().index("answer")]
    assert "goa.txt" in answer_call["messages"][-1]["content"]
    msgs = admin_client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert msgs[1]["meta"]["plan"]["search_local"] is True


def test_thinking_is_kept_apart_from_the_answer(admin_client, llm, searches):
    llm.answer = "<think>check the tags too</think>Here is the answer [1]."
    llm.answer_reasoning = "Thinking Process: read source 1 first."
    chat_id = new_chat(admin_client)
    done = ask(admin_client, chat_id, message="what did we do on the goa trip?")[-1]
    msg = done["assistantMessage"]
    assert msg["content"] == "Here is the answer [1]."
    assert "read source 1 first" in msg["meta"]["thinking"] and "check the tags too" in msg["meta"]["thinking"]
    stored = admin_client.get(f"/api/chats/{chat_id}").json()["messages"][1]
    assert "read source 1 first" in stored["meta"]["thinking"]


def test_a_model_that_only_thought_does_not_show_its_thinking_as_the_answer(admin_client, llm, searches):
    # Ollama's router puts the reasoning in content when the model spent its budget thinking
    llm.answer = llm.answer_reasoning = "Thinking Process: Analyze the Request ..."
    chat_id = new_chat(admin_client)
    msg = ask(admin_client, chat_id, message="what did we do on the goa trip?")[-1]["assistantMessage"]
    assert "Thinking Process" not in msg["content"]
    assert msg["content"].startswith("I could not write an answer")
    assert msg["meta"]["thinking"].startswith("Thinking Process")
    assert any("thinking" in w for w in msg["meta"]["warnings"])


def test_no_search_for_small_talk(admin_client, llm, searches):
    chat_id = new_chat(admin_client)
    ask(admin_client, chat_id, message="thanks!")
    assert searches == []
    assert llm.kinds() == ["answer"]          # greetings skip the planner too


def test_internet_stays_off_unless_switched_on(admin_client, llm, searches):
    llm.plan = {**llm.plan, "search_internet": True}
    chat_id = new_chat(admin_client)
    ask(admin_client, chat_id, message="goa beaches", internet=False)
    assert searches[-1]["internet"] is False
    ask(admin_client, chat_id, message="goa beaches today", internet=True)
    assert searches[-1]["internet"] is True
    items = admin_client.get(f"/api/chats/{chat_id}").json()["contextItems"]
    assert any(i["metadata"].get("isInternet") for i in items)


def test_every_attachment_reaches_the_search_and_the_answer(admin_client, llm, searches):
    chat_id = new_chat(admin_client)
    files = [("files", ("notes one.txt", b"The meeting was on Friday in Panaji.", "text/plain")),
             ("files", ("notes two.txt", b"Budget approved for the beach festival.", "text/plain"))]
    events = ask(admin_client, chat_id, message="summarise these and find related files", files=files)
    assert searches[0]["files"] == ["notes one.txt", "notes two.txt"]
    done = events[-1]
    assert [a["name"] for a in done["userMessage"]["meta"]["attachments"]] == ["notes one.txt", "notes two.txt"]
    answer = llm.calls[llm.kinds().index("answer")]["messages"][-1]["content"]
    assert "Panaji" in answer and "beach festival" in answer
    assert "USER ATTACHED FILE" in answer


def test_regenerate_skips_search_and_replaces_the_answer(admin_client, llm, searches):
    chat_id = new_chat(admin_client)
    first = ask(admin_client, chat_id, message="what did we do on the goa trip?")[-1]
    # The user removes the search result and adds a source of their own
    items = admin_client.get(f"/api/chats/{chat_id}").json()["contextItems"]
    admin_client.delete(f"/api/chats/{chat_id}/context/{items[0]['id']}")
    added = admin_client.post(f"/api/chats/{chat_id}/context", json={"contextItems": [
        {"id": "web-x", "type": "web", "title": "Hand-picked page", "snippet": "Sunset at Baga beach",
         "metadata": {"url": "https://example.org/baga", "isInternet": True}}]}).json()
    assert added["added"] == 1 and added["contextItems"][0]["metadata"]["manual"] is True

    before = len(searches)
    done = ask(admin_client, chat_id, regenerate=True)[-1]
    assert len(searches) == before                         # no new search
    assert "plan" not in llm.kinds()[-1:]
    assert done["replacedMessageIds"] == [first["assistantMessage"]["id"]]
    assert done["assistantMessage"]["citations"][0]["title"] == "Hand-picked page"
    msgs = admin_client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]


def test_hand_picked_sources_survive_a_new_search(admin_client, llm, searches):
    chat_id = new_chat(admin_client)
    admin_client.post(f"/api/chats/{chat_id}/context", json={"contextItems": [
        {"id": "keep-me", "type": "web", "title": "Mine", "metadata": {"url": "https://example.org/m", "isInternet": True}}]})
    ask(admin_client, chat_id, message="what did we do on the goa trip?")
    titles = [i["title"] for i in admin_client.get(f"/api/chats/{chat_id}").json()["contextItems"]]
    assert "Mine" in titles and "goa.txt" in titles


def test_a_planner_failure_falls_back_to_rules(admin_client, llm, searches, monkeypatch):
    llm.plan = "not json"
    chat_id = new_chat(admin_client)
    ask(admin_client, chat_id, message="meeting notes from the budget review")
    assert searches and searches[0]["query"] == "meeting notes from the budget review"


# ── large content ───────────────────────────────────────────────────────────
def _attachment_source(chat_id, text):
    from app.chat.attachments import Attachment, save_attachment
    from app.chat.sources import ChatSource
    att = Attachment(id="a1", name="talk.mp4", mime="video/mp4", kind="video", size=1, text=text)
    save_attachment(att, chat_id, "m1", "2026-01-01T00:00:00")
    item = att.context_item()
    return ChatSource(ctx_id="c1", type="video", ref_id=item["refId"], title=item["title"], snippet="",
                      score=1.0, meta=item["metadata"])


def test_a_long_transcript_is_map_reduced_within_the_input_cap(admin_client, llm, monkeypatch):
    from app.chat.context_engine import CallBudget, gather_notes
    monkeypatch.setattr(settings, "LLM_MAX_INPUT_TOKENS", 3000)
    monkeypatch.setattr(settings, "LLM_CHUNK_TOKENS", 1500)
    chat_id = new_chat(admin_client)
    # Two hours of speech, one line per 5 s
    lines = [f"[{t // 60}:{t % 60:02d}] sentence number {t} about the project budget and the schedule"
             for t in range(0, 7200, 5)]
    src = _attachment_source(chat_id, "\n".join(lines))
    usage = {"calls": 0, "promptTokens": 0, "completionTokens": 0}
    budget = CallBudget(8, usage)                          # fewer calls than the talk has parts
    reading = asyncio.run(gather_notes("summarise the talk", [src], "full", user=None, budget=budget))

    kinds = llm.kinds()
    assert kinds.count("map") >= 2 and "reduce" in kinds
    assert usage["calls"] <= 7                             # one call is left for the answer
    for c in llm.calls:
        assert estimate_messages_tokens(c["messages"]) <= 3000
    maps = [c for c, k in zip(llm.calls, kinds) if k == "map"]
    assert re.search(r"\[\d+:\d\d\]", maps[0]["messages"][1]["content"])   # timestamps reach the model
    assert "merged key points" in reading.body
    assert reading.warnings                                # not every part fit the call budget


def test_short_attachments_are_read_without_extra_calls(admin_client, llm):
    from app.chat.context_engine import CallBudget, gather_notes
    chat_id = new_chat(admin_client)
    src = _attachment_source(chat_id, "[0:05] hello everyone\n[0:10] the budget is approved")
    reading = asyncio.run(gather_notes("summarise", [src], "full", user=None,
                                       budget=CallBudget(30, {"calls": 0, "promptTokens": 0, "completionTokens": 0})))
    assert llm.calls == []
    assert "[0:10] the budget is approved" in reading.body


def test_chunks_keep_labels_and_size():
    from app.chat.context_engine import chunk_pieces
    from app.chat.sources import Piece
    from app.ai.tokens import estimate_tokens
    pieces = [Piece(f"p.{i}", "text " * 200) for i in range(30)] + [Piece("p.31", "y" * 20000)]
    parts = chunk_pieces(pieces, 800)
    assert all(estimate_tokens(p) <= 810 for p in parts)
    assert all(line.startswith("[p.") for p in parts for line in p.splitlines())


# ── skills ──────────────────────────────────────────────────────────────────
def test_skills_are_private(admin_client):
    made = admin_client.post("/api/skills", json={"name": "Event digest", "prompt": "List the events {{input}} attended",
                                                  "internet": True}).json()["skill"]
    assert made["internet"] is True
    assert admin_client.patch(f"/api/skills/{made['id']}", json={"name": "Events", "used": True}).json()["skill"]["lastUsedAt"]
    assert [s["name"] for s in admin_client.get("/api/skills").json()["skills"]] == ["Events"]

    from app.database.session import db_run
    db_run("INSERT INTO users (id, email, username, password_hash, role) VALUES ('u2', 'b@x.dev', 'b', 'x', 'user')")
    db_run("INSERT INTO chat_skills (id, user_id, name, prompt, created_at, updated_at) "
           "VALUES ('s2', 'u2', 'Theirs', 'p', 'now', 'now')")
    assert [s["name"] for s in admin_client.get("/api/skills").json()["skills"]] == ["Events"]
    assert admin_client.delete("/api/skills/s2").status_code == 404
    assert admin_client.post("/api/skills", json={"name": " ", "prompt": "x"}).status_code == 400
    assert admin_client.delete(f"/api/skills/{made['id']}").status_code == 200


# ── report pdf ──────────────────────────────────────────────────────────────
def test_report_pdf_has_title_sections_and_sources_but_no_prompts(admin_client, llm, searches):
    import pymupdf
    chat_id = new_chat(admin_client)
    a1 = ask(admin_client, chat_id, message="SECRET QUESTION ONE about goa")[-1]["assistantMessage"]["id"]
    a2 = ask(admin_client, chat_id, message="SECRET QUESTION TWO about the beach")[-1]["assistantMessage"]["id"]
    res = admin_client.post(f"/api/chats/{chat_id}/export/pdf", json={"messageIds": [a2, a1]})
    assert res.status_code == 200, res.text
    assert res.content.startswith(b"%PDF")
    assert res.headers["content-disposition"].endswith('goa-trip-findings.pdf"')
    doc = pymupdf.open("pdf", res.content)
    text = "".join(p.get_text() for p in doc)
    assert "Goa Trip Findings" in text and "Heading 1" in text and "Heading 2" in text
    assert "Contents" in text and "Sources" in text and "goa.txt" in text
    assert "SECRET QUESTION" not in text
    assert [t[1] for t in doc.get_toc()][:3] == ["Contents", "1. Heading 1", "2. Heading 2"]

    own = admin_client.post(f"/api/chats/{chat_id}/export/pdf", json={"messageIds": [a1], "title": "My Title"})
    assert "My Title" in pymupdf.open("pdf", own.content)[0].get_text()
    assert admin_client.post(f"/api/chats/{chat_id}/export/pdf", json={"messageIds": []}).status_code == 400


def test_report_lists_only_the_sources_an_answer_cites():
    from app.chat.report_pdf import cited_sources
    srcs = [{"index": 1, "title": "a"}, {"index": 2, "title": "b"}, {"index": 3, "title": "c"}]
    assert [s["title"] for s in cited_sources("Fact [3] and fact [1].", srcs)] == ["a", "c"]
    assert cited_sources("No citations.", srcs) == srcs
