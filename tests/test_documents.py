"""Documents in the headset (core/documents.py): PDFs and pictures, pages rendered to JPEG."""
import io

import pytest
from PIL import Image

from assistant.core import documents


@pytest.fixture(autouse=True)
def _own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "_dir", tmp_path / "jarvis-docs")
    monkeypatch.setattr(documents, "_docs", {})
    monkeypatch.setattr(documents, "_pages", {})


def _pdf(pages=3) -> bytes:
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(612, 792)               # US Letter, in points
    out = io.BytesIO()
    pdf.save(out)
    pdf.close()
    return out.getvalue()


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (800, 400), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def test_pdf_pages_render_at_the_width_asked(tmp_path):
    path = tmp_path / "manual.pdf"
    path.write_bytes(_pdf(3))
    doc = documents.open_file(str(path), [str(tmp_path)], "Drive manual")
    assert doc["pages"] == 3 and doc["kind"] == "pdf" and doc["title"] == "Drive manual"
    jpeg = documents.page_jpeg(doc["doc"], 2, 1000)
    img = Image.open(io.BytesIO(jpeg))
    assert img.format == "JPEG" and img.width == 1000
    assert img.height == pytest.approx(1000 * 792 / 612, abs=2)
    with pytest.raises(documents.DocumentError):
        documents.page_jpeg(doc["doc"], 3)


def test_the_same_file_twice_is_one_document(tmp_path):
    data = _pdf(1)                           # (every new PDF gets its own random file id)
    (tmp_path / "a.pdf").write_bytes(data)
    (tmp_path / "b.pdf").write_bytes(data)
    a = documents.open_file(str(tmp_path / "a.pdf"), [str(tmp_path)])
    b = documents.open_file(str(tmp_path / "b.pdf"), [str(tmp_path)])
    assert a["doc"] == b["doc"]


def test_a_picture_without_an_extension_is_still_a_picture():
    doc = documents._register(_png(), "diagram", ".pdf")      # what open_url guesses for a bare link
    assert doc["kind"] == "image" and doc["pages"] == 1
    img = Image.open(io.BytesIO(documents.page_jpeg(doc["doc"], 0, 400)))
    assert img.width == 400


def test_web_pages_and_junk_are_refused():
    with pytest.raises(documents.DocumentError, match="web page"):
        documents._register(b"  <!DOCTYPE html><html>...", "x", ".html")
    with pytest.raises(documents.DocumentError, match="isn't a PDF"):
        documents._register(b"PK\x03\x04 a zip", "x", ".zip")
    with pytest.raises(documents.DocumentError, match="wouldn't open"):
        documents._register(b"%PDF-1.7 not really", "x", ".pdf")


def test_files_only_from_the_allowed_folders(tmp_path):
    inside, outside = tmp_path / "docs", tmp_path / "private"
    inside.mkdir()
    outside.mkdir()
    (outside / "secret.pdf").write_bytes(_pdf(1))
    with pytest.raises(documents.DocumentError, match="isn't somewhere"):
        documents.open_file(str(outside / "secret.pdf"), [str(inside)])
    with pytest.raises(documents.DocumentError, match="isn't somewhere"):
        documents.open_file(str(inside / ".." / "private" / "secret.pdf"), [str(inside)])
    with pytest.raises(documents.DocumentError, match="no such file"):
        documents.open_file(str(inside / "missing.pdf"), [str(inside)])


def test_only_web_addresses_are_fetched():
    with pytest.raises(documents.DocumentError, match="web address"):
        documents.open_url("file:///C:/Windows/win.ini")


def test_a_document_opened_by_the_other_service_still_serves(tmp_path, monkeypatch):
    """The brain may open it in JarvisCore; the headset asks JarvisWeb for the pages."""
    (tmp_path / "m.pdf").write_bytes(_pdf(2))
    doc = documents.open_file(str(tmp_path / "m.pdf"), [str(tmp_path)], "Manual")
    monkeypatch.setattr(documents, "_docs", {})           # a different process: nothing in memory
    assert documents.describe(doc["doc"]) == {"doc": doc["doc"], "title": "Manual", "pages": 2, "kind": "pdf"}
    assert documents.page_jpeg(doc["doc"], 1, 500)[:3] == b"\xff\xd8\xff"
    assert documents._get("../../etc") is None


def test_closed_documents_say_so():
    with pytest.raises(documents.DocumentError, match="closed"):
        documents.describe("0000000000000000")
    with pytest.raises(documents.DocumentError, match="closed"):
        documents.page_jpeg("0000000000000000", 0)
