"""
app/chat/report_pdf.py
~~~~~~~~~~~~~~~~~~~~~~
Chat answers as a report PDF: cover page, contents with page numbers, one numbered section per
answer (its text as written, under a heading), the section's sources, and an appendix of every
source. The questions themselves never appear.

Rendered with PyMuPDF's Story (HTML + CSS); a second pass adds the running header, the footer
with "Page X of Y" and the PDF bookmarks.
"""
from __future__ import annotations

import datetime
import html
import io
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import markdown as md
import pymupdf

from app.ai.completion import complete, extract_json
from app.ai.tokens import fit_text
from app.chat.sources import mmss

PAGE = pymupdf.paper_rect("a4")
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 56, 70, 64
BODY = pymupdf.Rect(MARGIN_X, MARGIN_TOP, PAGE.width - MARGIN_X, PAGE.height - MARGIN_BOTTOM)
COVER = pymupdf.Rect(MARGIN_X, 210, PAGE.width - MARGIN_X, PAGE.height - 90)

NAVY = "#1e3a8a"
MAROON = "#7b1e1e"
INK = "#1f2937"
MUTED = "#6b7280"
RULE = "#d1d5db"

CSS = f"""
* {{ font-family: sans-serif; }}
body {{ font-size: 10.5px; line-height: 1.5; color: {INK}; }}
p {{ margin: 0 0 7px 0; }}
h1 {{ font-size: 27px; line-height: 1.2; color: {NAVY}; margin: 0 0 10px 0; }}
h2 {{ font-size: 16px; color: {NAVY}; margin: 18px 0 8px 0; padding-bottom: 4px;
      border-bottom: 1px solid {RULE}; }}
h3 {{ font-size: 12.5px; color: {MAROON}; margin: 12px 0 5px 0; }}
h4 {{ font-size: 11px; color: {INK}; margin: 10px 0 4px 0; }}
ul, ol {{ margin: 0 0 7px 0; padding-left: 16px; }}
li {{ margin: 0 0 3px 0; }}
blockquote {{ margin: 6px 0; padding: 4px 10px; color: {MUTED}; border-left: 3px solid {RULE}; }}
code {{ font-family: monospace; font-size: 9.5px; }}
pre {{ font-family: monospace; font-size: 9px; background: #f3f4f6; padding: 6px; }}
table {{ border-collapse: collapse; margin: 6px 0 10px 0; width: 100%; }}
th {{ background: #eef2ff; color: {NAVY}; font-weight: bold; text-align: left; padding: 4px 6px;
      border: 1px solid {RULE}; font-size: 9.5px; }}
td {{ padding: 4px 6px; border: 1px solid {RULE}; font-size: 9.5px; vertical-align: top; }}
.kicker {{ font-size: 10px; letter-spacing: 2px; color: {MAROON}; font-weight: bold; margin-bottom: 14px; }}
.subtitle {{ font-size: 13px; color: {MUTED}; margin-bottom: 40px; }}
.fk {{ font-size: 8.5px; letter-spacing: 1px; color: {MUTED}; font-weight: bold; margin: 0; }}
.fv {{ font-size: 11.5px; color: {INK}; margin: 0 0 12px 0; }}
.srclabel {{ font-size: 9px; letter-spacing: 1px; color: {MUTED}; font-weight: bold; margin: 12px 0 3px 0; }}
.src {{ font-size: 9px; color: {MUTED}; margin: 0 0 2px 0; }}
.appendix td {{ font-size: 9px; }}
"""


@dataclass
class Section:
    heading: str
    markdown: str
    sources: List[Dict[str, Any]] = field(default_factory=list)


# ── title and headings ──────────────────────────────────────────────────────
_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.IGNORECASE | re.DOTALL)
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)


def clean_answer(text: str) -> str:
    return _THINK.sub("", text or "").strip()


def _plain(text: str) -> str:
    text = re.sub(r"[*_`>#\[\]]", "", text or "")
    return " ".join(text.split())


def fallback_heading(answer: str, n: int) -> str:
    m = _MD_HEADING.search(answer or "")
    if m:
        return _plain(m.group(1))[:90]
    first = re.split(r"(?<=[.!?])\s", _plain(answer), maxsplit=1)[0]
    words = first.split()
    return (" ".join(words[:10]) + ("…" if len(words) > 10 else "")) if words else f"Finding {n}"


OUTLINE_SYSTEM = (
    "You name the parts of a report. You get the opening of each finding. Reply with only this JSON: "
    '{"title": "report title, at most 10 words", "headings": ["heading of finding 1", ...]}. '
    "One heading per finding, in order, each at most 8 words, saying what the finding is about "
    "(a topic, not a question). Use the same language as the findings."
)


async def report_outline(answers: List[str], chat_title: str) -> Tuple[str, List[str]]:
    """A report title and one heading per answer; falls back to the chat title and first lines."""
    fallback = [fallback_heading(a, i + 1) for i, a in enumerate(answers)]
    title = chat_title if chat_title and chat_title != "New Chat" else (fallback[0] if fallback else "Research Report")
    openings = "\n\n".join(f"Finding {i + 1}: {fit_text(_plain(a), 170)}" for i, a in enumerate(answers))
    try:
        raw = await complete(OUTLINE_SYSTEM, openings, 300, temperature=0.2, timeout=30.0)
        data = extract_json(raw, "headings")
        heads = [(_plain(str(h)))[:90] for h in data.get("headings") or []]
        if len(heads) == len(answers) and all(heads):
            fallback = heads
        if _plain(str(data.get("title") or "")):
            title = _plain(str(data["title"]))[:120]
    except Exception as e:
        print(f"[Report] outline call failed ({type(e).__name__}: {e}); using first lines")
    return title, fallback


# ── html ────────────────────────────────────────────────────────────────────
def _md_html(text: str) -> str:
    out = md.markdown(clean_answer(text), extensions=["tables", "sane_lists", "fenced_code"])
    # The section heading is the h2: the answer's own headings sit below it
    out = re.sub(r"<(/?)h[34]>", r"<\1h4>", out)
    out = re.sub(r"<(/?)h[12]>", r"<\1h3>", out)
    out = re.sub(r"<(/?)h[56]>", r"<\1h4>", out)
    return out


def _source_line(s: Dict[str, Any]) -> str:
    bits = [f"<b>{html.escape(str(s.get('title') or 'Source'))}</b>"]
    kind = str(s.get("type") or "").lower()
    if s.get("attachment"):
        bits.append("attached file")
    elif kind:
        bits.append(kind)
    if s.get("folder"):
        bits.append(html.escape(str(s["folder"])))
    if s.get("timestamp") not in (None, ""):
        bits.append(f"at {mmss(s['timestamp'])}")
    if s.get("page"):
        bits.append(f"page {html.escape(str(s['page']))}")
    if s.get("url"):
        bits.append(html.escape(str(s["url"])))
    return " · ".join(bits)


_CITE = re.compile(r"\[(\d{1,3})\]")


def cited_sources(answer: str, sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The sources an answer cites by number; all of them when it cites none."""
    used = {int(n) for n in _CITE.findall(answer or "")}
    picked = [s for n, s in enumerate(sources, 1) if (s.get("index") or n) in used]
    return picked or sources


def _source_key(s: Dict[str, Any]) -> str:
    return str(s.get("url") or s.get("sourceId") or s.get("title") or "").lower()


def _cover_html(title: str, subtitle: str, facts: List[Tuple[str, str]]) -> str:
    rows = "".join(f'<p class="fk">{html.escape(k.upper())}</p><p class="fv">{html.escape(v)}</p>' for k, v in facts)
    return (f'<p class="kicker">RESEARCH REPORT</p><h1>{html.escape(title)}</h1>'
            f'<p class="subtitle">{html.escape(subtitle)}</p>{rows}')


def _latin(text: str) -> bool:
    try:
        text.encode("latin-1")
        return True
    except UnicodeEncodeError:
        return False


def _draw_text(page: pymupdf.Page, rect: pymupdf.Rect, text: str, size: float, color: str,
               align: str = "left") -> None:
    """One line of text in `rect`, any script (laid out like the body, with its fallback fonts)."""
    css = (f"* {{font-family: sans-serif; font-size: {size}px; color: {color}; margin: 0; padding: 0;"
           f" text-align: {align}; white-space: nowrap;}}")
    page.insert_htmlbox(rect, html.escape(text), css=css, scale_low=1)


def _fit_width(text: str, width: float, size: float) -> str:
    """`text` shortened with '...' to fit `width` points (base-font drawing has no ellipsis glyph)."""
    if pymupdf.get_text_length(text, fontsize=size) <= width:
        return text
    while text and pymupdf.get_text_length(text + "...", fontsize=size) > width:
        text = text[:-1]
    return text.rstrip() + "..." if text else ""


TOC_ROW = 22          # points per contents line
TOC_TOP = MARGIN_TOP + 46


def _toc_rows_per_page() -> int:
    return max(1, int((BODY.y1 - TOC_TOP) // TOC_ROW))


def _draw_toc(doc: pymupdf.Document, first_page: int, entries: List[Tuple[str, str, int]]) -> None:
    """Contents drawn line by line: number, title, dotted leader, page number on the right."""
    navy, maroon, muted, ink = (0.118, 0.227, 0.541), (0.48, 0.12, 0.12), (0.42, 0.45, 0.5), (0.12, 0.16, 0.22)
    per_page = _toc_rows_per_page()
    right = PAGE.width - MARGIN_X
    for i, (num, text, page_no) in enumerate(entries):
        page = doc[first_page + i // per_page]
        if i % per_page == 0:
            page.insert_text((MARGIN_X, MARGIN_TOP + 16), "Contents", fontsize=16, fontname="hebo", color=navy)
            page.draw_line((MARGIN_X, MARGIN_TOP + 26), (right, MARGIN_TOP + 26), color=(0.82, 0.84, 0.86), width=0.7)
        y = TOC_TOP + (i % per_page) * TOC_ROW
        if num:
            page.insert_text((MARGIN_X, y), num, fontsize=11, fontname="hebo", color=maroon)
        x_text = MARGIN_X + 26
        pno = str(page_no)
        pno_w = pymupdf.get_text_length(pno, fontsize=11)
        room = right - pno_w - 24 - x_text
        if _latin(text):
            label = _fit_width(text, room, 11)
            page.insert_text((x_text, y), label, fontsize=11, color=ink)
            lead_x = x_text + pymupdf.get_text_length(label, fontsize=11) + 6
            dots = "." * max(0, int((right - pno_w - 6 - lead_x) / pymupdf.get_text_length(".", fontsize=9)))
            page.insert_text((lead_x, y), dots, fontsize=9, color=(0.75, 0.77, 0.8))
        else:
            _draw_text(page, pymupdf.Rect(x_text, y - 12, x_text + room, y + 6), text, 11, INK)
        page.insert_text((right - pno_w, y), pno, fontsize=11, color=muted)


def _body_html(sections: List[Section], appendix: List[Dict[str, Any]]) -> str:
    parts = []
    for i, s in enumerate(sections, 1):
        parts.append(f'<h2 id="sec{i}">{i}. {html.escape(s.heading)}</h2>')
        parts.append(_md_html(s.markdown))
        if s.sources:
            # Numbered as the answer cites them ([2] in the text is [2] here)
            items = "".join(f'<p class="src">[{x.get("index") or n}] {_source_line(x)}</p>'
                            for n, x in enumerate(s.sources, 1))
            parts.append(f'<p class="srclabel">SOURCES FOR THIS SECTION</p>{items}')
    if appendix:
        rows = "".join(f"<tr><td>{i}</td><td>{_source_line(x)}</td></tr>" for i, x in enumerate(appendix, 1))
        parts.append(f'<h2 id="sources">Sources</h2><p>All sources consulted for this report.</p>'
                     f'<table class="appendix"><tr><th>#</th><th>Source</th></tr>{rows}</table>')
    return "".join(parts)


# ── layout ──────────────────────────────────────────────────────────────────
def _place(writer: pymupdf.DocumentWriter, html_text: str, first: pymupdf.Rect,
           headings: Optional[Dict[str, int]] = None, page_offset: int = 0) -> int:
    """Lays `html_text` out on new pages; returns the pages used. Records the page of each h2."""
    story = pymupdf.Story(html=f"<body>{html_text}</body>", user_css=CSS)
    pages = 0
    more = True
    rect = first
    while more:
        dev = writer.begin_page(PAGE)
        more, _ = story.place(rect)
        if headings is not None:
            def record(pos):
                if pos.open_close & 1 and pos.heading == 2 and pos.id and pos.id not in headings:
                    headings[pos.id] = pos.page_no
            story.element_positions(record, {"page_no": page_offset + pages + 1})
        story.draw(dev)
        writer.end_page()
        pages += 1
        rect = BODY
    return pages


def _count_pages(html_text: str, first: pymupdf.Rect, headings: Optional[Dict[str, int]] = None) -> int:
    buf = io.BytesIO()
    w = pymupdf.DocumentWriter(buf)
    n = _place(w, html_text, first, headings)
    w.close()
    return n


def render_report(title: str, sections: List[Section], prepared_for: str = "",
                  date: Optional[datetime.date] = None) -> bytes:
    date = date or datetime.date.today()
    date_text = date.strftime("%d %B %Y").lstrip("0")
    appendix: List[Dict[str, Any]] = []
    seen = set()
    for s in sections:
        for src in s.sources:
            key = _source_key(src)
            if key and key not in seen:
                seen.add(key)
                appendix.append(src)

    n = len(sections)
    subtitle = f"{n} finding{'s' if n != 1 else ''} from the research chat"
    facts = [("Date", date_text), ("Sections", str(n)), ("Sources", str(len(appendix)))]
    if prepared_for:
        facts.insert(0, ("Prepared for", prepared_for))

    body = _body_html(sections, appendix)
    positions: Dict[str, int] = {}
    _count_pages(body, BODY, positions)       # page of each section within the body

    def toc_entries(offset: int) -> List[Tuple[str, str, int]]:
        out = [(f"{i}.", s.heading, offset + positions.get(f"sec{i}", 1)) for i, s in enumerate(sections, 1)]
        if appendix:
            out.append(("", "Sources", offset + positions.get("sources", 1)))
        return out

    entries_count = len(sections) + (1 if appendix else 0)
    toc_pages = -(-entries_count // _toc_rows_per_page())
    offset = 1 + toc_pages                    # cover, then contents, then the body

    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    _place(writer, _cover_html(title, subtitle, facts), COVER)
    for _ in range(toc_pages):                # drawn after layout, see _draw_toc
        writer.begin_page(PAGE)
        writer.end_page()
    _place(writer, body, BODY)
    writer.close()

    doc = pymupdf.open("pdf", buf.getvalue())
    _draw_toc(doc, 1, toc_entries(offset))
    total = doc.page_count
    short_title = _fit_width(title, PAGE.width / 2 - MARGIN_X, 8)
    for i, page in enumerate(doc):
        if i == 0:
            # The cover: a band of brand colour at the top
            page.draw_rect(pymupdf.Rect(0, 0, PAGE.width, 12), color=None, fill=(0.118, 0.227, 0.541))
            page.draw_rect(pymupdf.Rect(0, 12, PAGE.width, 16), color=None, fill=(0.48, 0.12, 0.12))
            continue
        y_head = MARGIN_TOP - 26
        if _latin(short_title):
            page.insert_text((MARGIN_X, y_head), short_title, fontsize=8, color=(0.42, 0.45, 0.5))
        else:
            _draw_text(page, pymupdf.Rect(MARGIN_X, y_head - 9, PAGE.width / 2, y_head + 4), title, 8, MUTED)
        page.insert_text((PAGE.width - MARGIN_X - pymupdf.get_text_length(date_text, fontsize=8), y_head),
                         date_text, fontsize=8, color=(0.42, 0.45, 0.5))
        page.draw_line((MARGIN_X, y_head + 6), (PAGE.width - MARGIN_X, y_head + 6), color=(0.82, 0.84, 0.86), width=0.5)
        label = f"Page {i + 1} of {total}"
        y_foot = PAGE.height - MARGIN_BOTTOM + 34
        page.draw_line((MARGIN_X, y_foot - 14), (PAGE.width - MARGIN_X, y_foot - 14), color=(0.82, 0.84, 0.86), width=0.5)
        page.insert_text(((PAGE.width - pymupdf.get_text_length(label, fontsize=8)) / 2, y_foot), label,
                         fontsize=8, color=(0.42, 0.45, 0.5))
    toc = [[1, "Contents", 2]]
    toc += [[1, f"{i}. {s.heading}", offset + positions.get(f"sec{i}", 1)] for i, s in enumerate(sections, 1)]
    if appendix:
        toc.append([1, "Sources", offset + positions.get("sources", 1)])
    try:
        doc.set_toc(toc)
    except Exception as e:
        print(f"[Report] bookmarks skipped: {e}")
    doc.set_metadata({"title": title, "author": prepared_for or "", "creator": "Smart Find",
                      "subject": "Research report"})
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out


def slug(title: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", title or "").strip("-").lower()
    return (s[:60] or "report")
