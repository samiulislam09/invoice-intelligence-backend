"""Small documents built in memory for tests."""

import io

import numpy as np
import pymupdf
from PIL import Image, ImageFilter

INVOICE = {
    "number": "INV-2041",
    "date": "14 March 2026",
    "supplier": "Northwind Supplies Ltd",
    "customer": "Acme Retail Inc",
    "items": [
        ("Copper pipe 15mm", "10", "12.50", "125.00"),
        ("Pipe clamp", "40", "0.75", "30.00"),
        ("Delivery box", "3", "15.00", "45.00"),
    ],
    "subtotal": "200.00",
    "tax": "20.00",
    "total": "220.00",
}


def draw_invoice(page: pymupdf.Page, **overrides) -> None:
    d = INVOICE | overrides

    def put(x, y, text, size=10):
        page.insert_text((x, y), text, fontsize=size)

    put(50, 60, d["supplier"], 18)
    put(400, 60, "INVOICE", 16)
    if d["number"]:
        put(50, 110, "Invoice No:")
        put(130, 110, d["number"])
    put(50, 128, "Invoice Date:")
    put(130, 128, d["date"])
    put(50, 170, "Bill To:")
    put(50, 185, d["customer"])
    put(50, 198, "12 Market Street")
    for x, label in ((50, "Description"), (300, "Qty"), (370, "Unit Price"), (480, "Amount")):
        put(x, 240, label)
    y = 260
    for name, qty, price, amount in d["items"]:
        for x, v in ((50, name), (300, qty), (370, price), (480, amount)):
            put(x, y, v)
        y += 18
    for label, v in (("Subtotal", d["subtotal"]), ("VAT (10%)", d["tax"]), ("Total", d["total"])):
        y += 18
        put(370, y, label)
        put(480, y, f"£{v}")


def pdf_bytes(*pages: dict) -> bytes:
    doc = pymupdf.open()
    for overrides in pages or ({},):
        draw_invoice(doc.new_page(width=595, height=842), **overrides)
    return doc.tobytes()


def invoice_image(dpi: int = 150, angle: float = 0, blur: float = 0, noise: float = 0, **overrides) -> Image.Image:
    with pymupdf.open(stream=pdf_bytes(overrides), filetype="pdf") as doc:
        pix = doc[0].get_pixmap(dpi=dpi)
    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    if angle:
        im = im.rotate(angle, expand=True, fillcolor="white", resample=Image.Resampling.BICUBIC)
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    if noise:
        a = np.asarray(im).astype(float) + np.random.default_rng(1).normal(0, noise, (im.height, im.width, 1))
        im = Image.fromarray(a.clip(0, 255).astype("uint8"))
    return im


def image_bytes(im: Image.Image, fmt: str = "PNG", **kw) -> bytes:
    out = io.BytesIO()
    im.save(out, fmt, **kw)
    return out.getvalue()


def scanned_pdf(*images: Image.Image) -> bytes:
    doc = pymupdf.open()
    for im in images:
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=image_bytes(im))
    return doc.tobytes()


def text_pdf(*lines: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=400)
    for n, line in enumerate(lines):
        page.insert_text((20, 30 + n * 20), line)
    return doc.tobytes()
