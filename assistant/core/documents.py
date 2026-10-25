"""Documents in the headset: a PDF (or a picture) fetched once, its pages rendered on demand.

Jack, 2026-10-11: at work he'll look at a device and say "give me a wiring diagram" -- the
document has to appear in front of him, and the in-headset browser can't show PDFs. So Jarvis
fetches the file (a manufacturer's manual, a drawing an agent points at, a local PDF), keeps it
only in a temp folder and memory -- work documents aren't filed anywhere -- and renders pages as
JPEGs at the size the headset asks for (pypdfium2: no external tools).

Documents expire after EXPIRE seconds or when more than KEEP are open.
"""
import hashlib
import io
import json
import logging
import re
import tempfile
import threading
import time
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

MAX_BYTES = 80 * 1024 * 1024
KEEP = 12
EXPIRE = 6 * 3600
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

# One folder both services share (they run as the same account): a document the brain opened in
# JarvisCore (a local-model turn) must still serve its pages from JarvisWeb, where the headset asks.
_dir = Path(tempfile.gettempdir()) / "jarvis-docs"
_lock = threading.Lock()
_pdf_lock = threading.Lock()            # pdfium isn't thread-safe; one document operation at a time
_docs: dict[str, dict] = {}            # id -> {"title", "kind", "path", "pages", "at"}
_pages: dict[tuple, bytes] = {}         # (id, page, width) -> jpeg


class DocumentError(ValueError):
    """Why a document can't be shown; fit to say to Jack."""


def _forget(doc_id: str, path: str | None):
    _docs.pop(doc_id, None)
    for f in [path, str(_dir / f"{doc_id}.json")]:
        try:
            if f:
                Path(f).unlink()
        except OSError:
            pass
    for key in [k for k in _pages if k[0] == doc_id]:
        _pages.pop(key, None)


def _evict():
    now = time.time()
    for doc_id, d in sorted(_docs.items(), key=lambda kv: kv[1]["at"]):
        if len(_docs) <= KEEP and now - d["at"] < EXPIRE:
            continue
        _forget(doc_id, d["path"])
    for side in _dir.glob("*.json"):              # the other process's leftovers
        try:
            if now - side.stat().st_mtime > EXPIRE:
                _forget(side.stem, json.loads(side.read_text(encoding="utf-8")).get("path"))
        except (OSError, ValueError):
            pass


def _get(doc_id: str) -> dict | None:
    """A document by id: this process's, or one the other service opened (from its sidecar)."""
    d = _docs.get(doc_id)
    if d is not None or not re.fullmatch(r"[0-9a-f]{16}", doc_id or ""):
        return d
    side = _dir / f"{doc_id}.json"
    try:
        if time.time() - side.stat().st_mtime > EXPIRE:
            return None
        meta = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not Path(meta.get("path") or "").is_file():
        return None
    d = _docs[doc_id] = {**meta, "at": time.time()}
    return d


def _sniff_image(data: bytes) -> str | None:
    """The picture's extension from its first bytes (links often have none)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _register(data: bytes, title: str, suffix: str) -> dict:
    is_pdf = data[:5] == b"%PDF-"
    if not is_pdf:
        suffix = _sniff_image(data) or suffix
    if not is_pdf and suffix.lower() not in IMAGE_TYPES:
        if data.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
            raise DocumentError("that's a web page, not a document -- open it in the browser instead")
        raise DocumentError("that isn't a PDF or a picture")
    doc_id = hashlib.sha256(data).hexdigest()[:16]
    with _lock:
        if _get(doc_id) is not None:
            _docs[doc_id]["at"] = time.time()
            if title:
                _docs[doc_id]["title"] = title
            return describe(doc_id)
        _dir.mkdir(parents=True, exist_ok=True)
        path = _dir / (doc_id + (".pdf" if is_pdf else suffix.lower()))
        path.write_bytes(data)
        if is_pdf:
            import pypdfium2 as pdfium
            try:
                with _pdf_lock:
                    pdf = pdfium.PdfDocument(str(path))
                    pages = len(pdf)
                    pdf.close()
            except Exception as e:  # noqa: BLE001
                path.unlink(missing_ok=True)
                raise DocumentError(f"the PDF wouldn't open ({type(e).__name__})") from None
        else:
            pages = 1
        meta = {"title": title, "kind": "pdf" if is_pdf else "image", "path": str(path), "pages": pages}
        (_dir / f"{doc_id}.json").write_text(json.dumps(meta), encoding="utf-8")
        _docs[doc_id] = {**meta, "at": time.time()}
        _evict()
    logger.info("document opened: %s, %d page(s), %d KB", "pdf" if is_pdf else "image", pages, len(data) // 1024)
    return describe(doc_id)


def open_url(url: str, title: str | None = None) -> dict:
    if not url.lower().startswith(("http://", "https://")):
        raise DocumentError("that isn't a web address")
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(60.0, connect=10.0),
                          headers={"User-Agent": "Mozilla/5.0 (Jarvis document viewer)"}) as resp:
            if resp.status_code >= 400:
                raise DocumentError(f"the site answered {resp.status_code}")
            chunks, size = [], 0
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise DocumentError("that document is over 80 MB")
                chunks.append(chunk)
    except httpx.HTTPError as e:
        raise DocumentError(f"couldn't fetch it ({type(e).__name__})") from None
    name = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or "document"
    return _register(b"".join(chunks), title or name, Path(name).suffix or ".pdf")


def open_file(path: str, roots: list[str], title: str | None = None) -> dict:
    full = Path(path).expanduser().resolve()
    allowed = [Path(r).resolve() for r in roots if r]
    if not any(full == r or r in full.parents for r in allowed):
        raise DocumentError("that file isn't somewhere Jarvis shows documents from")
    if not full.is_file():
        raise DocumentError("there's no such file")
    if full.stat().st_size > MAX_BYTES:
        raise DocumentError("that document is over 80 MB")
    return _register(full.read_bytes(), title or full.stem, full.suffix)


def describe(doc_id: str) -> dict:
    d = _get(doc_id)
    if d is None:
        raise DocumentError("that document has closed -- open it again")
    return {"doc": doc_id, "title": d["title"], "pages": d["pages"], "kind": d["kind"]}


def page_jpeg(doc_id: str, page: int, width: int = 1400) -> bytes:
    width = max(300, min(int(width), 2400))
    with _lock:
        d = _get(doc_id)
        if d is None:
            raise DocumentError("that document has closed -- open it again")
        d["at"] = time.time()
        key = (doc_id, page, width)
        if key in _pages:
            return _pages[key]
    if not 0 <= page < d["pages"]:
        raise DocumentError("no such page")
    from PIL import Image
    if d["kind"] == "pdf":
        import pypdfium2 as pdfium
        with _pdf_lock:
            pdf = pdfium.PdfDocument(d["path"])
            try:
                p = pdf[page]
                img = p.render(scale=width / max(1.0, p.get_width())).to_pil()
            finally:
                pdf.close()
    else:
        with Image.open(d["path"]) as src:
            img = src.convert("RGB")
        img.thumbnail((width, width * 4))
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=88)
    data = out.getvalue()
    with _lock:
        if len(_pages) > 200:
            _pages.clear()
        _pages[key] = data
    return data
