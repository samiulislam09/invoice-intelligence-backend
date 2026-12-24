"""Build the labelled synthetic dataset. The same seed always gives the same files.

python -m eval.generate            documents and labels in eval/data/synthetic
python -m eval.generate --large    1,000-page PDFs in eval/data/large
"""

import argparse
import csv
import datetime as dt
import io
import json
import random
import shutil
from decimal import Decimal
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import openpyxl
import pymupdf
import xlwt
from PIL import Image, ImageFilter

DATA = Path(__file__).parent / "data"
CENT = Decimal("0.01")

SUPPLIERS = """Northwind Supplies Ltd;Halden & Frost GmbH;Bluepeak Logistics Inc;Meridian Paper Co;Orchard Lane Foods;
Castellan Security Services;Tidewater Marine LLC;Juniper Print House;Redfern Electrical Ltd;Quarry Road Building Supplies;
Solstice Energy Partners;Pemberton Tools;Larkspur Catering;Ironbridge Steel Limited;Copperfield Interiors""".replace(
    "\n", ""
).split(";")
CUSTOMERS = """Acme Retail Inc;Westgate Hospital Trust;Fairview School District;Lumen Studio;Harcourt Hotels Ltd;
Pinecrest Dental;Oakfield Properties;Vantage Motors;Greenway Cafe;Stonehill Law LLP""".replace("\n", "").split(";")
STREETS = ["12 Market Street", "480 Harbour Road", "7 Elm Court", "2210 Industrial Way", "35 Station Lane"]
PRODUCTS = """Copper pipe 15mm;Pipe clamp;Office chair, black;A4 paper 80gsm;Site inspection;Delivery pallet;LED panel 600x600;
Safety gloves size L;Freight handling;Software licence;Coffee beans 1kg;Steel bracket M8;Tax advisory report;Network cable Cat6 50m;
Cleaning service;Wall paint white 10L;Printer toner;Hydraulic hose;Catering for 20 people;Oak shelf 120cm;Total station rental;
Desk lamp;Fire extinguisher;Packing tape""".replace("\n", "").split(";")
SYMBOL = {"EUR": "€", "GBP": "£", "USD": "$"}


def make(rng: random.Random, number: str, lines: int | None = None) -> dict:
    items = []
    for name in rng.sample(PRODUCTS, lines or rng.randint(1, 7)):
        qty, price = Decimal(rng.randint(1, 40)), Decimal(rng.randint(75, 48000)) / 100
        items.append({"description": name, "quantity": qty, "unit_price": price, "amount": (qty * price).quantize(CENT)})
    subtotal = sum(i["amount"] for i in items)
    rate = rng.choice([5, 10, 19, 20])
    tax = (subtotal * rate / 100).quantize(CENT)
    supplier = rng.choice(SUPPLIERS)
    return {
        "invoice_number": number,
        "invoice_date": dt.date(2025, 1, 1) + dt.timedelta(days=rng.randint(0, 500)),
        "supplier_name": supplier, "customer_name": rng.choice(CUSTOMERS), "currency": rng.choice(["EUR", "GBP", "USD"]),
        "subtotal": subtotal, "tax": tax, "total": subtotal + tax, "rate": rate, "items": items,
    }  # fmt: skip


# ---------------------------------------------------------------- page layouts


FONTS = {False: pymupdf.Font("helv"), True: pymupdf.Font("hebo")}  # the full fonts, which include the euro sign


class Pen:
    def __init__(self, page):
        self.page = page
        for bold, font in FONTS.items():
            page.insert_font(fontname=f"F{bold:d}", fontbuffer=font.buffer)

    def __call__(self, x, y, text, size=10, bold=False, right=False):
        text = str(text)
        if right:
            x -= FONTS[bold].text_length(text, fontsize=size)
        self.page.insert_text((x, y), text, fontsize=size, fontname=f"F{bold:d}")

    def rule(self, x0, x1, y):
        self.page.draw_line((x0, y), (x1, y), width=0.6)


def money(v: Decimal) -> str:
    return f"{v:,.2f}"


def euro(v: Decimal) -> str:
    return money(v).replace(",", " ").replace(".", ",").replace(" ", ".")


def classic(doc, d):
    put = Pen(doc.new_page(width=595, height=842))
    put(50, 60, d["supplier_name"], 18, True)
    put(50, 76, STREETS[len(d["supplier_name"]) % 5], 9)
    put(545, 60, "INVOICE", 20, True, True)
    for y, label, value in (
        (110, "Invoice No:", d["invoice_number"]),
        (126, "Invoice Date:", d["invoice_date"].strftime("%d %B %Y")),
        (142, "Due Date:", (d["invoice_date"] + dt.timedelta(30)).strftime("%d %B %Y")),
    ):
        put(360, y, label)
        put(545, y, value or "", right=True)
    put(50, 130, "Bill To:", 10, True)
    put(50, 146, d["customer_name"])
    put(50, 160, STREETS[len(d["customer_name"]) % 5])
    _table(
        put,
        d,
        215,
        [("Description", 50, "l"), ("Qty", 330, "r"), ("Unit Price", 430, "r"), ("Amount", 545, "r")],
        money,
        SYMBOL[d["currency"]],
    )


def _table(put, d, y, columns, fmt, symbol, labels=("Subtotal", "VAT ({rate}%)", "Total")):
    keys = ["description", "quantity", "unit_price", "amount"]
    for name, x, side in columns:
        put(x, y, name, 10, True, side == "r")
    put.rule(50, 545, y + 5)
    for item in d["items"]:
        y += 20
        for key, (_, x, side) in zip(keys, columns, strict=True):
            v = item[key]
            put(x, y, v if key == "description" else str(v) if key == "quantity" else fmt(v), right=side == "r")
    put.rule(50, 545, y + 8)
    y += 28
    for label, key in zip(labels, ("subtotal", "tax", "total"), strict=True):
        put(380, y, label.format(rate=d["rate"]), bold=key == "total")
        put(545, y, f"{symbol}{fmt(d[key])}", bold=key == "total", right=True)
        y += 17
    put(50, y + 30, "Payment within 30 days. Thank you for your business.", 9)


def sidebar(doc, d):
    """Labels above values, parties side by side."""
    put = Pen(doc.new_page(width=595, height=842))
    put(50, 58, "Tax Invoice", 22, True)
    for x, label, value in (
        (50, "INVOICE NUMBER", d["invoice_number"]),
        (220, "DATE OF ISSUE", d["invoice_date"].isoformat()),
        (390, "CURRENCY", d["currency"]),
    ):
        put(x, 95, label, 8, True)
        put(x, 109, value or "")
    for x, label, who in ((50, "FROM", d["supplier_name"]), (320, "BILLED TO", d["customer_name"])):
        put(x, 145, label, 8, True)
        put(x, 160, who, 11)
        put(x, 174, STREETS[len(who) % 5], 9)
    _table(
        put,
        d,
        225,
        [("Item", 50, "l"), ("Quantity", 340, "r"), ("Rate", 430, "r"), ("Line total", 545, "r")],
        money,
        "",
        ("Net amount", "Tax", "Amount due"),
    )


def continental(doc, d):
    """Decimal commas and dotted dates."""
    put = Pen(doc.new_page(width=595, height=842))
    put(50, 60, "Supplier:", 10, True)
    put(120, 60, d["supplier_name"])
    put(50, 78, "Customer:", 10, True)
    put(120, 78, d["customer_name"])
    put(50, 120, f"Invoice number: {d['invoice_number']}" if d["invoice_number"] else "", 12, True)
    put(50, 138, f"Date: {d['invoice_date'].strftime('%d.%m.%Y')}")
    _table(
        put,
        d,
        190,
        [("Product", 50, "l"), ("Qty", 330, "r"), ("Price", 430, "r"), ("Total", 545, "r")],
        euro,
        "",
        ("Total excl. VAT", "VAT {rate}%", "Total incl. VAT"),
    )
    put(50, 780, f"All amounts in {d['currency']}. VAT ID: DE123456789", 8)


def receipt(doc, d):
    """Narrow till receipt without a line-item header."""
    height = 260 + 15 * len(d["items"])
    put = Pen(doc.new_page(width=280, height=height))
    put(30, 40, d["supplier_name"], 13, True)
    put(30, 56, STREETS[len(d["supplier_name"]) % 5], 8)
    put(30, 80, f"Receipt No: {d['invoice_number']}" if d["invoice_number"] else "", 9)
    put(30, 93, f"Date: {d['invoice_date'].strftime('%d-%b-%Y')}", 9)
    put(30, 106, f"Customer: {d['customer_name']}", 9)
    put(30, 128, "Item", 9, True)
    put(170, 128, "Qty", 9, True, True)
    put(250, 128, "Amount", 9, True, True)
    y = 128
    for i in d["items"]:
        y += 15
        put(30, y, i["description"], 9)
        put(170, y, i["quantity"], 9, right=True)
        put(250, y, money(i["amount"]), 9, right=True)
    y += 24
    for label, key in (("Sub-total", "subtotal"), ("Sales tax", "tax"), ("TOTAL", "total")):
        put(30, y, label, 9, key == "total")
        put(250, y, f"{SYMBOL[d['currency']]}{money(d[key])}", 9, key == "total", True)
        y += 14


LAYOUTS = {"classic": classic, "sidebar": sidebar, "continental": continental, "receipt": receipt}


def pdf(*invoices: tuple[str, dict]) -> bytes:
    doc = pymupdf.open()
    for layout, d in invoices:
        LAYOUTS[layout](doc, d)
    return doc.tobytes(garbage=1, deflate=True)


def scan(data: bytes, rng: random.Random, quality: str) -> list[Image.Image]:
    """What a scanner or a phone makes of the page."""
    dpi, angle, blur, noise = {"good": (200, 0.6, 0.0, 6), "poor": (130, 2.5, 0.7, 22)}[quality]
    noise_rng = np.random.default_rng(rng.randint(0, 1 << 30))
    pages = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
            im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            im = im.rotate(rng.uniform(-angle, angle), fillcolor=255, resample=Image.Resampling.BICUBIC)
            if blur:
                im = im.filter(ImageFilter.GaussianBlur(blur))
            a = np.asarray(im, dtype=np.float32)
            if quality == "poor":  # uneven light
                a = a * np.linspace(0.78, 1.0, a.shape[1], dtype=np.float32)
            a = a + noise_rng.normal(0, noise, a.shape)
            pages.append(Image.fromarray(a.clip(0, 255).astype("uint8")))
    return pages


def image_file(pages: list[Image.Image], fmt: str) -> bytes:
    out = io.BytesIO()
    extra = (
        {"quality": 80}
        if fmt == "JPEG"
        else {"save_all": True, "append_images": pages[1:], "compression": "tiff_lzw"}
        if fmt == "TIFF"
        else {}
    )
    pages[0].save(out, fmt, **extra)
    return out.getvalue()


def scanned_pdf(pages: list[Image.Image]) -> bytes:
    return _pdf_of_jpegs([(image_file([im], "JPEG"), im.height / im.width) for im in pages])


def _pdf_of_jpegs(pages: list[tuple[bytes, float]]) -> bytes:
    doc = pymupdf.open()
    for jpeg, ratio in pages:
        page = doc.new_page(width=595, height=595 * ratio)
        page.insert_image(page.rect, stream=jpeg)
    return doc.tobytes()


def _scan_part(part: tuple[int, list[tuple[str, dict]]]) -> list[tuple[bytes, float]]:
    seed, invoices = part
    pages = scan(pdf(*invoices), random.Random(seed), "good")
    return [(image_file([im], "JPEG"), im.height / im.width) for im in pages]


# ---------------------------------------------------------------- spreadsheets

REGISTER = [
    ("Invoice No", "invoice_number"),
    ("Invoice Date", "invoice_date"),
    ("Supplier", "supplier_name"),
    ("Customer", "customer_name"),
    ("Currency", "currency"),
    ("Net Amount", "subtotal"),
    ("VAT", "tax"),
    ("Total", "total"),
]


def register_rows(invoices: list[dict]) -> list[list]:
    return [[h for h, _ in REGISTER]] + [[d[k] for _, k in REGISTER] for d in invoices]


def item_rows(invoices: list[dict]) -> list[list]:
    head = [
        "invoice_number",
        "invoice_date",
        "vendor",
        "customer",
        "currency",
        "description",
        "qty",
        "unit_price",
        "line_total",
        "subtotal",
        "tax",
        "total",
    ]
    return [head] + [
        [
            d["invoice_number"],
            d["invoice_date"],
            d["supplier_name"],
            d["customer_name"],
            d["currency"],
            i["description"],
            i["quantity"],
            i["unit_price"],
            i["amount"],
            d["subtotal"],
            d["tax"],
            d["total"],
        ]
        for d in invoices
        for i in d["items"]
    ]


def form_rows(d: dict) -> list[list]:
    rows = [
        [d["supplier_name"]],
        [],
        ["Invoice No", d["invoice_number"]],
        ["Invoice Date", d["invoice_date"]],
        ["Bill To", d["customer_name"]],
        ["Currency", d["currency"]],
        [],
        ["Description", "Qty", "Unit Price", "Amount"],
    ]
    rows += [[i["description"], i["quantity"], i["unit_price"], i["amount"]] for i in d["items"]]
    return rows + [["", "", "Subtotal", d["subtotal"]], ["", "", "Tax", d["tax"]], ["", "", "Total", d["total"]]]


def _cell(v):
    return float(v) if isinstance(v, Decimal) else v


def xlsx(sheets: dict[str, list[list]]) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append([_cell(v) for v in row])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def xls(rows: list[list]) -> bytes:
    book = xlwt.Workbook()
    sheet = book.add_sheet("Register")
    style = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    for y, row in enumerate(rows):
        for x, v in enumerate(row):
            sheet.write(y, x, _cell(v), style) if isinstance(v, dt.date) else sheet.write(y, x, _cell(v))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def csv_file(rows: list[list]) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode()


# ---------------------------------------------------------------- dataset


def build(seed: int = 7) -> list[tuple[str, bytes, dict]]:
    rng = random.Random(seed)
    counter = iter(range(1000, 10_000))
    out: list[tuple[str, bytes, dict]] = []

    def number() -> str:
        n = next(counter)
        return rng.choice([f"INV-{n}", f"{n}/25", f"A{n}", f"2025-{n}", str(n * 7)])

    def add(name: str, data: bytes, group: str, invoices: list[dict], **extra) -> None:
        labels = [{k: v for k, v in d.items() if k != "rate"} for d in invoices]
        out.append(
            (
                name,
                data,
                {"file": name, "group": group, "invoices": labels, "expect_failure": False, "expected_codes": []} | extra,
            )
        )

    names = list(LAYOUTS)
    for n in range(32):
        layout = names[n % 4]
        add(f"digital-{layout}-{n:02}.pdf", pdf((layout, d := make(rng, number()))), "PDF, digital", [d])
    for quality, count in (("good", 24), ("poor", 24)):
        for n in range(count):
            layout, d = names[n % 4], make(rng, number())
            pages = scan(pdf((layout, d)), rng, quality)
            ext = ("pdf", "jpg", "png", "tiff")[n // 4 % 4]
            data = scanned_pdf(pages) if ext == "pdf" else image_file(pages, {"jpg": "JPEG", "png": "PNG", "tiff": "TIFF"}[ext])
            add(f"scan-{quality}-{layout}-{n:02}.{ext}", data, f"Scan or photo, {quality} quality", [d])
    many = [make(rng, number()) for _ in range(20)]
    add("batch-20-invoices.pdf", pdf(*[(names[n % 3], d) for n, d in enumerate(many)]), "PDF, digital", many)
    three = [make(rng, number()) for _ in range(3)]
    add(
        "batch-3-pages.tiff",
        image_file(scan(pdf(*[("classic", d) for d in three]), rng, "good"), "TIFF"),
        "Scan or photo, good quality",
        three,
    )

    def some(n: int) -> list[dict]:
        return [make(rng, number()) for _ in range(n)]

    def flat(ds: list[dict]) -> list[dict]:
        return [d | {"items": []} for d in ds]

    a, b = some(15), some(12)
    add(
        "register-two-sheets.xlsx",
        xlsx({"January": register_rows(a), "February": register_rows(b)}),
        "Excel and CSV",
        flat(a + b),
    )
    add("line-items.xlsx", xlsx({"Lines": item_rows(c := some(10))}), "Excel and CSV", c)
    for n in range(4):
        add(f"form-{n}.xlsx", xlsx({"Invoice": form_rows(d := make(rng, number()))}), "Excel and CSV", [d])
    add("register-old.xls", xls(register_rows(c := some(20))), "Excel and CSV", flat(c))
    add("register.csv", csv_file(register_rows(c := some(25))), "Excel and CSV", flat(c))
    add("line-items.csv", csv_file(item_rows(c := some(8))), "Excel and CSV", c)

    # Planted mistakes: the right outcome is a flag, not a repaired value.
    group = "Planted mistakes"
    for n in range(5):
        d = make(rng, number())
        d["total"] += Decimal(10 * (n + 1))
        add(f"wrong-total-{n}.pdf", pdf((names[n % 4], d)), group, [d], expected_codes=["total_mismatch"])
        d = make(rng, number(), 3)
        d["items"][1]["amount"] += Decimal("7.50")
        add(f"wrong-line-{n}.pdf", pdf((names[n % 3], d)), group, [d], expected_codes=["line_mismatch"])
        d = make(rng, number()) | {"invoice_number": None}
        add(f"no-number-{n}.pdf", pdf((names[n % 4], d)), group, [d], expected_codes=["missing_field"])
        d = make(rng, number())
        add(f"original-{n}.pdf", pdf(("classic", d)), "PDF, digital", [d])
        add(f"resent-{n}.pdf", pdf(("sidebar", d)), group, [d], expected_codes=["duplicate_invoice"])

    # Files that can't be read: the right outcome is a clear failure.
    good = pdf(("classic", make(rng, "X-1")))
    locked = pymupdf.open(stream=good, filetype="pdf").tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="a", owner_pw="b")
    picture = image_file(scan(good, rng, "good"), "PNG")
    for name, data in (
        ("corrupt.pdf", b"%PDF-1.7\n" + bytes(range(256)) * 20),
        ("locked.pdf", locked),
        ("truncated.png", picture[: len(picture) // 3]),
        ("corrupt.xlsx", xlsx({"A": [["x"]]})[:900]),
        ("empty.csv", b""),
    ):
        add(name, data, "Unreadable files", [], expect_failure=True)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--large", action="store_true")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--folder", default="synthetic")
    args = parser.parse_args()
    if args.large:
        folder = DATA / "large"
        folder.mkdir(parents=True, exist_ok=True)
        rng = random.Random(99)
        invoices = [make(rng, f"L-{n:05}") for n in range(1000)]
        layouts = [("classic", "sidebar", "continental")[n % 3] for n in range(1000)]
        both = list(zip(layouts, invoices, strict=True))
        (folder / "digital-1000-pages.pdf").write_bytes(pdf(*both))
        with Pool(8) as processes:
            parts = processes.map(_scan_part, [(n, both[n : n + 25]) for n in range(0, 1000, 25)], chunksize=1)
        (folder / "scanned-1000-pages.pdf").write_bytes(_pdf_of_jpegs([page for part in parts for page in part]))
        changed = [dict(d) for d in invoices]
        for n in range(0, 1000, 100):
            changed[n]["total"] += 5
        (folder / "register-1000-rows.xlsx").write_bytes(xlsx({"Register": register_rows(changed[:-5])}))
        (folder / "labels.json").write_text(json.dumps(invoices, default=str))
        print(f"Wrote {folder}")
        return
    folder = DATA / args.folder
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    files = build(args.seed)
    for name, data, _ in files:
        (folder / name).write_bytes(data)
    (folder / "labels.json").write_text(json.dumps([label for _, _, label in files], default=str, indent=1))
    print(f"Wrote {len(files)} files with {sum(len(x['invoices']) for _, _, x in files)} invoices to {folder}")


if __name__ == "__main__":
    main()
