from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from PIL import Image, ImageSequence

from .errors import UnreadableFile
from .layout import PageLayout, Word
from .ocr import ocr_readings

pymupdf.TOOLS.mupdf_display_errors(False)
Image.MAX_IMAGE_PIXELS = 120_000_000
OCR_DPI = 250


@dataclass(slots=True)
class PageResult:
    page_no: int
    method: str  # digital | ocr | failed
    layout: PageLayout | None = None
    ocr_confidence: float | None = None
    error: str | None = None
    others: list[PageLayout] = field(default_factory=list)  # more readings of a poor scan


def _open(path: Path) -> pymupdf.Document:
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception:
        raise UnreadableFile("The PDF is corrupted and can't be opened.") from None
    if doc.needs_pass:
        raise UnreadableFile("The PDF is password protected.")
    if doc.page_count == 0:
        raise UnreadableFile("The PDF has no readable pages.")
    return doc


def count_pages(path: Path, kind: str) -> int:
    if kind == "pdf":
        with _open(path) as doc:
            return doc.page_count
    try:
        with Image.open(path) as im:
            frames = getattr(im, "n_frames", 1)
            im.load()  # a truncated image fails here, not halfway through processing
            return frames
    except Exception:
        raise UnreadableFile("The image is corrupted and can't be opened.") from None


def read_pages(path: Path, kind: str, first: int, last: int, again: bool = False) -> list[PageResult]:
    """Read pages first..last (1-based). A bad page is reported, not raised. `again`: read poor scans several times."""
    results = []
    if kind == "pdf":
        with _open(path) as doc:
            for number in range(first, last + 1):
                try:
                    results.append(_read_pdf_page(doc[number - 1], number, again))
                except Exception as e:
                    results.append(PageResult(number, "failed", error=f"Page can't be read: {type(e).__name__}"))
        return results
    with Image.open(path) as im:
        for number, frame in enumerate(ImageSequence.Iterator(im), start=1):
            if number < first or number > last:
                continue
            try:
                layout, conf, others = ocr_readings(frame, again)
                results.append(PageResult(number, "ocr", layout, conf, others=others))
            except Exception as e:
                results.append(PageResult(number, "failed", error=f"Page can't be read: {type(e).__name__}"))
    return results


def _read_pdf_page(page: pymupdf.Page, number: int, again: bool) -> PageResult:
    words = [Word(*w[:4], w[4]) for w in page.get_text("words") if w[4].strip()]
    if _usable(words, page):
        matrix = page.rotation_matrix
        if page.rotation:
            words = [Word(*(pymupdf.Rect(w.x0, w.y0, w.x1, w.y1) * matrix), w.text) for w in words]
        return PageResult(number, "digital", PageLayout(page.rect.width, page.rect.height, words))
    if not words and not page.get_images() and not page.get_drawings():
        return PageResult(number, "digital", PageLayout(page.rect.width, page.rect.height))
    dpi = min(OCR_DPI, int(72 * 6000 / max(page.rect.width, page.rect.height, 1)))
    pix = page.get_pixmap(dpi=max(dpi, 36), colorspace=pymupdf.csGRAY, alpha=False)
    layout, conf, others = ocr_readings(Image.frombytes("L", (pix.width, pix.height), pix.samples), again)
    return PageResult(number, "ocr", layout, conf, others=others)


def _usable(words: list[Word], page: pymupdf.Page) -> bool:
    """False for scans, and for PDFs whose fonts decode to garbage."""
    text = "".join(w.text for w in words)
    if len(text) < 20:
        return False
    readable = sum(c.isalnum() or c in ".,:;/-$€£%#()&'\"@+*_" for c in text)
    if readable / len(text) < 0.8:
        return False
    if len(text) < 150:  # a stamp or footer on top of a scanned page
        area = abs(page.rect) or 1
        return not any(abs(pymupdf.Rect(i["bbox"]) & page.rect) > 0.5 * area for i in page.get_image_info())
    return True


def render_page(path: Path, kind: str, number: int, width: int = 1100) -> bytes:
    """PNG preview of one page for the review screen."""
    if kind == "pdf":
        with _open(path) as doc:
            page = doc[number - 1]
            zoom = min(width / max(page.rect.width, 1), 5)
            return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")
    import io

    with Image.open(path) as im:
        im.seek(number - 1)
        frame = im.convert("RGB")
        frame.thumbnail((width, width * 3))
        out = io.BytesIO()
        frame.save(out, "PNG")
        return out.getvalue()
