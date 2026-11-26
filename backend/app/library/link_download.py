"""
app/library/link_download.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"Upload from a link": fetch a URL into a folder library and index it like any other file,
flagged `origin = 'link'` with the address kept in the source's metadata.

  video site (YouTube, Vimeo, …)   → the video, through yt-dlp
  direct file (PDF, image, doc…)   → downloaded as is
  web page / news article          → the PDF the page points to (citation_pdf_url,
                                     <link rel=alternate type=application/pdf>) when it
                                     has one, otherwise the page printed to PDF by a
                                     headless Chrome/Edge; saved as .html when no
                                     browser is installed

Downloads run as background jobs the UI polls. A failure carries a plain-language reason,
the failing step and the source address — nothing fails silently.
"""
from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urljoin, urlparse

import httpx

from app.core.files import is_within, safe_join, sanitize_filename, unique_path
from app.library.fingerprint import file_fingerprint
from app.library.manager import UPLOADS_LIBRARY_ID, LibraryError, LibraryManager
from app.library.sources import PRIORITY_UPLOAD, add_or_update_source, file_kind
from app.library.uploads import find_by_fingerprint

LINK_DIRNAME = "Downloaded links"
MAX_REDIRECTS = 6
MAX_HTML_BYTES = 8 * 1024 * 1024
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36 SmartFinder/1.0")
VIDEO_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "vimeo.com", "dailymotion.com",
               "twitch.tv", "facebook.com/watch", "fb.watch", "tiktok.com", "x.com", "twitter.com",
               "instagram.com", "reddit.com")
KEEP_JOBS = 100


class LinkError(Exception):
    """A download failed; `reason` is shown to the user as is."""

    def __init__(self, reason: str, step: str = "download"):
        super().__init__(reason)
        self.reason = reason
        self.step = step


# ── jobs ─────────────────────────────────────────────────────────────────────
_jobs: Dict[str, Dict[str, Any]] = {}
_jobs_lock = threading.Lock()


def _public(job: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in job.items() if k != "owner"}


def _update(job_id: str, **fields: Any) -> None:
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id].update(fields)


def get_job(job_id: str, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job or (job["owner"] != user.get("id") and user.get("role") != "admin"):
            return None
        return _public(job)


def start_link_job(manager: LibraryManager, user: Dict[str, Any], url: str,
                   library_id: Optional[str], on_queued: Callable[[], None]) -> Dict[str, Any]:
    url = (url or "").strip()
    if not url:
        raise LinkError("Paste a link first.", "check")
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LinkError("Only http:// and https:// links can be downloaded.", "check")

    job_id = uuid.uuid4().hex
    job = {"id": job_id, "owner": user.get("id"), "url": url, "host": parsed.hostname,
           "state": "running", "stage": "Checking the link", "progress": None,
           "type": None, "error": None, "result": None, "startedAt": time.time()}
    with _jobs_lock:
        _jobs[job_id] = job
        for old in sorted(_jobs.values(), key=lambda j: j["startedAt"])[:-KEEP_JOBS]:
            if old["state"] != "running":
                _jobs.pop(old["id"], None)
    threading.Thread(target=_run, args=(manager, user, job_id, url, library_id, on_queued),
                     name=f"link-{job_id[:6]}", daemon=True).start()
    return _public(job)


def _run(manager: LibraryManager, user: Dict[str, Any], job_id: str, url: str,
         library_id: Optional[str], on_queued: Callable[[], None]) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="smartfind-link-"))
    try:
        result = _download_and_register(manager, user, job_id, url, library_id, tmp)
        _update(job_id, state=result.get("status", "done"), stage="Finished", progress=1.0, result=result)
        if result.get("status") == "queued":
            on_queued()
    except LinkError as e:
        _update(job_id, state="error", stage=e.step, error=e.reason)
    except Exception as e:  # never leave a job running forever
        _update(job_id, state="error", stage="download", error=f"Unexpected error: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── URL safety ───────────────────────────────────────────────────────────────
def _check_host(host: str) -> None:
    """Refuse addresses that only make sense for attacking this machine (loopback, link-local)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise LinkError(f"The address '{host}' could not be found (DNS lookup failed). "
                        f"Check the spelling of the link and your internet connection.", "connect")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise LinkError("This link points at this computer itself or a reserved network address, "
                            "which is not allowed.", "check")


def _is_video_site(url: str) -> bool:
    p = urlparse(url)
    host = (p.hostname or "").lower().removeprefix("www.")
    full = host + p.path
    for h in VIDEO_HOSTS:
        if "/" in h:
            if full.startswith(h):
                return True
        elif host == h or host.endswith("." + h):
            if h in ("x.com", "twitter.com", "instagram.com", "reddit.com", "tiktok.com"):
                # only post pages carry video; profile pages do not
                return bool(re.search(r"/(status|p|reel|tv|comments|video)/", p.path))
            return True
    return False


# ── http ─────────────────────────────────────────────────────────────────────
def _describe_http(status: int, host: str) -> str:
    if status in (401, 403):
        return (f"{host} refused the download (HTTP {status}). The page is probably behind a login, "
                f"a paywall, or blocks automatic downloads.")
    if status == 404:
        return "The link leads nowhere (HTTP 404 — page not found). It may have been removed or mistyped."
    if status == 410:
        return "The content at this link has been permanently removed (HTTP 410)."
    if status == 429:
        return f"{host} is limiting requests (HTTP 429, too many requests). Try again later."
    if status >= 500:
        return f"{host} had a server error (HTTP {status}). Try again later."
    return f"{host} answered with HTTP {status}."


def _describe_exc(e: Exception, host: str) -> str:
    if isinstance(e, httpx.ConnectTimeout):
        return f"Could not connect to {host} in time."
    if isinstance(e, httpx.ReadTimeout):
        return f"{host} stopped sending data (read timed out)."
    if isinstance(e, httpx.ConnectError):
        text = str(e)
        if "CERTIFICATE" in text.upper() or "SSL" in text.upper():
            return f"{host} has an invalid or untrusted security certificate."
        return f"Could not connect to {host}: {text or 'connection refused'}."
    if isinstance(e, httpx.TooManyRedirects):
        return "The link redirects in a loop."
    if isinstance(e, httpx.RemoteProtocolError):
        return f"{host} closed the connection unexpectedly."
    return f"Network error while contacting {host}: {e}"


class _Response:
    """An open, validated streaming response (redirects followed by hand, each hop checked)."""

    def __init__(self, client: httpx.Client, resp: httpx.Response, url: str):
        self.client, self.resp, self.url = client, resp, url

    def close(self) -> None:
        self.resp.close()
        self.client.close()


def _open(url: str, accept: str = "*/*") -> _Response:
    client = httpx.Client(timeout=httpx.Timeout(20.0, read=60.0), headers={
        "User-Agent": USER_AGENT, "Accept": accept, "Accept-Language": "en-US,en;q=0.8"})
    try:
        for _ in range(MAX_REDIRECTS + 1):
            host = urlparse(url).hostname or ""
            _check_host(host)
            resp = client.send(client.build_request("GET", url), stream=True)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                resp.close()
                if urlparse(url).scheme not in ("http", "https"):
                    raise LinkError("The link redirects to an unsupported address.", "connect")
                continue
            if resp.status_code >= 400:
                resp.close()
                raise LinkError(_describe_http(resp.status_code, host), "connect")
            return _Response(client, resp, url)
        raise LinkError("The link redirects too many times.", "connect")
    except LinkError:
        client.close()
        raise
    except httpx.HTTPError as e:
        client.close()
        raise LinkError(_describe_exc(e, urlparse(url).hostname or url), "connect")


def _filename_from(resp: httpx.Response, url: str) -> str:
    cd = resp.headers.get("content-disposition", "")
    m = re.search(r"filename\*\s*=\s*[\w-]+''([^;]+)", cd, re.I) or re.search(r'filename\s*=\s*"?([^";]+)"?', cd, re.I)
    if m:
        return sanitize_filename(unquote(m.group(1)))
    name = unquote(Path(urlparse(url).path).name)
    return sanitize_filename(name, default="download")


def _stream_to(r: _Response, dest: Path, job_id: str, free_check_dir: Path) -> int:
    total = int(r.resp.headers.get("content-length") or 0)
    if total and shutil.disk_usage(free_check_dir).free < total:
        raise LinkError(f"Not enough free space: the file needs {total / 2**30:.2f} GB.", "save")
    done = 0
    try:
        with open(dest, "wb") as f:
            for chunk in r.resp.iter_bytes(1024 * 256):
                f.write(chunk)
                done += len(chunk)
                _update(job_id, progress=(done / total) if total else None, bytes=done)
    except httpx.HTTPError as e:
        raise LinkError(f"The download was interrupted: {_describe_exc(e, urlparse(r.url).hostname or '')}", "download")
    return done


# ── the three kinds of download ──────────────────────────────────────────────
def _download_video(url: str, tmp: Path, job_id: str) -> Tuple[Path, Dict[str, Any]]:
    try:
        import yt_dlp
    except ImportError:
        raise LinkError("Video downloading needs the 'yt-dlp' package, which is not installed on the server "
                        "(pip install yt-dlp).", "download")

    def hook(d: Dict[str, Any]) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            _update(job_id, stage="Downloading video",
                    progress=(d.get("downloaded_bytes", 0) / total) if total else None)
        elif d.get("status") == "finished":
            _update(job_id, stage="Processing video", progress=None)

    have_ffmpeg = shutil.which("ffmpeg") is not None
    opts = {
        "outtmpl": str(tmp / "%(title).150B [%(id)s].%(ext)s"),
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b" if have_ffmpeg else "b[ext=mp4]/b",
        "merge_output_format": "mp4",
        "noplaylist": True, "quiet": True, "no_warnings": True, "noprogress": True,
        "restrictfilenames": False, "windowsfilenames": True,
        "progress_hooks": [hook], "retries": 5, "socket_timeout": 30,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as e:
        raise LinkError(_describe_ytdlp(e, urlparse(url).hostname or url), "download")
    files = [p for p in tmp.iterdir() if p.is_file() and not p.name.endswith((".part", ".ytdl"))]
    if not files:
        raise LinkError("The video site returned no downloadable video for this link.", "download")
    out = max(files, key=lambda p: p.stat().st_size)
    info = info or {}
    return out, {"title": info.get("title"), "uploader": info.get("uploader"),
                 "duration": info.get("duration"), "videoId": info.get("id")}


def _describe_ytdlp(e: Exception, host: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
    low = text.lower()
    if "private video" in low or "sign in" in low or "login" in low or "log in" in low:
        return f"This video needs a sign-in (private, age-restricted or members-only): {text}"
    if "not available in your country" in low or "geo" in low:
        return f"This video is not available in your country: {text}"
    if "unsupported url" in low:
        return f"{host} is not a video page that can be downloaded: {text}"
    if "video unavailable" in low or "is unavailable" in low or "removed" in low or "does not exist" in low:
        return f"The video is unavailable or has been removed: {text}"
    if "getaddrinfo" in low or "timed out" in low or "unable to download" in low:
        return f"Could not reach {host}: {text}"
    return f"The video could not be downloaded: {text}"


def _find_pdf_link(html: str, base_url: str) -> Optional[str]:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.find("meta", attrs={"name": re.compile(r"^citation_pdf_url$", re.I)})
    if meta and meta.get("content"):
        return urljoin(base_url, meta["content"])
    for link in soup.find_all("link", attrs={"type": re.compile(r"application/pdf", re.I)}):
        if link.get("href"):
            return urljoin(base_url, link["href"])
    return None


def _page_title(html: str, fallback: str) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    for key in ({"property": "og:title"}, {"name": "twitter:title"}):
        tag = soup.find("meta", attrs=key)
        if tag and tag.get("content", "").strip():
            return tag["content"].strip()
    if soup.title and soup.title.get_text(strip=True):
        return soup.title.get_text(strip=True)
    return fallback


def _find_browser() -> Optional[str]:
    env = os.environ.get("SMARTFINDER_BROWSER")
    if env and Path(env).exists():
        return env
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge",
                 "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found
    roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    for root in filter(None, roots):
        for rel in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
            p = Path(root) / rel
            if p.exists():
                return str(p)
    return None


def _print_pdf(url: str, out: Path) -> bool:
    browser = _find_browser()
    if not browser:
        return False
    with tempfile.TemporaryDirectory(prefix="smartfind-browser-") as profile:
        cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
               "--no-pdf-header-footer", "--run-all-compositor-stages-before-draw",
               "--virtual-time-budget=20000", f"--user-data-dir={profile}",
               f"--user-agent={USER_AGENT}", f"--print-to-pdf={out}", url]
        try:
            subprocess.run(cmd, capture_output=True, timeout=120, check=False)
        except (subprocess.TimeoutExpired, OSError):
            return False
    return out.exists() and out.stat().st_size > 1024


def _download_page(r: _Response, tmp: Path, job_id: str) -> Tuple[Path, Dict[str, Any], str]:
    """An HTML page: its own PDF if it advertises one, else a printed PDF, else the saved HTML."""
    raw = bytearray()
    for chunk in r.resp.iter_bytes(65536):
        raw += chunk
        if len(raw) > MAX_HTML_BYTES:
            break
    r.resp.close()
    html = raw.decode(r.resp.encoding or "utf-8", errors="replace")
    host = urlparse(r.url).hostname or ""
    title = _page_title(html, host)
    meta: Dict[str, Any] = {"title": title}
    base = sanitize_filename(title[:120] or host, default="page")

    pdf_url = _find_pdf_link(html, r.url)
    if pdf_url:
        _update(job_id, stage="Downloading the article's PDF")
        try:
            pr = _open(pdf_url, "application/pdf,*/*")
            try:
                ctype = pr.resp.headers.get("content-type", "").lower()
                dest = tmp / f"{base}.pdf"
                if "pdf" in ctype or pr.url.lower().split("?")[0].endswith(".pdf"):
                    _stream_to(pr, dest, job_id, tmp)
                    if dest.read_bytes()[:5] == b"%PDF-":
                        meta["pdfSource"] = pr.url
                        return dest, meta, "article-pdf"
            finally:
                pr.close()
        except LinkError:
            pass  # fall through to printing the page

    _update(job_id, stage="Saving the page as PDF", progress=None)
    out = tmp / f"{base}.pdf"
    if _print_pdf(r.url, out):
        return out, meta, "page-pdf"

    saved = tmp / f"{base}.html"
    saved.write_text(html, encoding="utf-8")
    meta["note"] = "No Chrome/Edge browser was found to print the page to PDF, so the HTML was saved instead."
    return saved, meta, "page-html"


# ── orchestration ────────────────────────────────────────────────────────────
def _download_and_register(manager: LibraryManager, user: Dict[str, Any], job_id: str, url: str,
                           library_id: Optional[str], tmp: Path) -> Dict[str, Any]:
    try:
        lib = manager.require(library_id or UPLOADS_LIBRARY_ID)
    except LibraryError as e:
        raise LinkError(str(e), "check")
    if lib.is_linked or lib.root is None:
        raise LinkError("Links can only be saved into a folder library, not a linked one.", "check")
    dest_dir = safe_join(lib.root, LINK_DIRNAME)
    dest_dir.mkdir(parents=True, exist_ok=True)
    meta: Dict[str, Any]

    if _is_video_site(url):
        _update(job_id, type="video", stage="Downloading video")
        _check_host(urlparse(url).hostname or "")
        file, meta = _download_video(url, tmp, job_id)
        kind = "video"
    else:
        r = _open(url, "text/html,application/pdf,application/xhtml+xml,*/*;q=0.8")
        try:
            ctype = r.resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype in ("text/html", "application/xhtml+xml"):
                _update(job_id, type="page", stage="Reading the page")
                file, meta, kind = _download_page(r, tmp, job_id)
            else:
                name = _filename_from(r.resp, r.url)
                ext = Path(name).suffix.lower()
                if file_kind(name) == "unsupported":
                    guessed = mimetypes.guess_extension(ctype) if ctype not in ("", "application/octet-stream") else None
                    if guessed and file_kind("x" + guessed) != "unsupported":
                        name += guessed
                    else:
                        shown = ext or ctype or "unknown"
                        raise LinkError(f"This link is a '{shown}' file, a type the library cannot index. "
                                        f"Supported: documents (PDF, Word, Excel, PowerPoint, text…), images, "
                                        f"videos and audio.", "check")
                kind = file_kind(name)
                _update(job_id, type=kind, stage="Downloading file")
                file = tmp / name
                _stream_to(r, file, job_id, dest_dir)
                meta = {}
        finally:
            r.close()

    if file_kind(file.name) == "unsupported":
        raise LinkError(f"The downloaded file '{file.name}' is a type the library cannot index.", "check")
    _update(job_id, stage="Adding to the library", progress=None)
    size = file.stat().st_size
    if size == 0:
        raise LinkError("The link returned an empty file.", "download")
    fingerprint = file_fingerprint(file)
    dup = find_by_fingerprint(manager, fingerprint, size)
    if dup:
        dlib, row = dup
        return {"status": "exists", "sourceId": row["id"], "libraryId": dlib.id, "libraryName": dlib.name,
                "relPath": row["rel_path"], "fileName": row["name"], "kind": kind}

    if shutil.disk_usage(dest_dir).free < size:
        raise LinkError(f"Not enough free space on the destination drive for {size / 2**20:.0f} MB.", "save")
    target = unique_path(dest_dir, sanitize_filename(file.name))
    staging = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.smartfind-part")
    shutil.move(str(file), staging)
    for _ in range(50):
        if target.exists():
            target = unique_path(target.parent, target.name)
        try:
            os.rename(staging, target)
            break
        except FileExistsError:
            continue
    else:
        raise LinkError("Could not find a free file name.", "save")
    if not is_within(target, lib.root):
        raise LinkError("The file ended up outside its library.", "save")

    st = target.stat()
    rel = lib.rel_path(target)
    flag = {"downloadedFromLink": True, "sourceUrl": url, "downloadKind": kind,
            "downloadedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), **{k: v for k, v in meta.items() if v}}
    source_id = add_or_update_source(lib, rel, st.st_size, st.st_mtime, origin="link",
                                     priority=PRIORITY_UPLOAD, uploaded_by=user.get("id"),
                                     fingerprint=fingerprint, meta=flag)
    if source_id:
        # the file watcher may have registered it first as a plain folder file: make sure the flag sticks
        lib.db.execute("UPDATE sources SET origin = 'link', meta_json = ? WHERE id = ?",
                       (json.dumps(flag), source_id))
    return {"status": "queued" if source_id else "saved", "sourceId": source_id, "libraryId": lib.id,
            "libraryName": lib.name, "relPath": rel, "fileName": target.name, "kind": kind,
            "size": st.st_size, **({} if source_id else {"note": "Saved, but this folder is excluded from indexing"})}
