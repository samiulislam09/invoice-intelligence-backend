"""The whole backend for the browser tests in the frontend repository: an empty database, sample files, API and workers.

Started by Playwright. Everything is removed again when it stops.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg
import pymupdf

from app.config import settings
from eval.generate import xls, xlsx

from .samples import image_bytes, invoice_image, pdf_bytes, scanned_pdf

HEAD = ["Invoice No", "Invoice Date", "Supplier", "Customer", "Currency", "Net Amount", "VAT", "Total"]


def row(number: str, net: int, total: int | None = None) -> list:
    return [number, "2026-03-14", "Northwind Supplies Ltd", "Acme Retail Inc", "GBP", net, net // 10, total or net + net // 10]


def amounts(number: str, net: int, **more) -> dict:
    item = ("Copper pipe 15mm", "1", f"{net}.00", f"{net}.00")
    return {
        "number": number,
        "items": [item],
        "subtotal": f"{net}.00",
        "tax": f"{net // 10}.00",
        "total": f"{net * 11 // 10}.00",
    } | more


def with_letter(invoice: dict) -> bytes:
    doc = pymupdf.open(stream=pdf_bytes(invoice, amounts("MIX-2", 300)), filetype="pdf")
    doc.new_page().insert_text((50, 80), "Dear customer, our zeppelin museum is closed in August.")
    doc.move_page(2, 0)
    return doc.tobytes()


def files() -> dict[str, bytes]:
    gloves = amounts("GLV-7", 400, supplier="Halden Safety Ltd")
    gloves["items"] = [("Safety gloves size L", "4", "100.00", "400.00")]
    return {
        "digital.pdf": pdf_bytes(),
        "scan.pdf": scanned_pdf(invoice_image(number="SCN-11")),
        "photo.jpg": image_bytes(invoice_image(number="JPG-12"), "JPEG", quality=88),
        "photo.png": image_bytes(invoice_image(number="PNG-13")),
        "photo.tiff": image_bytes(invoice_image(number="TIF-14"), "TIFF"),
        "register.xlsx": xlsx({"March": [HEAD, row("XL-1", 100), row("XL-2", 200)], "April": [HEAD, row("XL-3", 300)]}),
        # Amounts differ between the registers, or the one that finishes last is a possible duplicate.
        "register.xls": xls([HEAD, row("OLD-1", 120)]),
        "register.csv": "\n".join(",".join(map(str, r)) for r in [HEAD, row("CSV-1", 110)]).encode(),
        "corrupt.pdf": b"%PDF-1.7\n" + b"\x00broken" * 200,
        "empty.pdf": b"",
        "notes.pdf": b"This is only text with the wrong ending.",
        "wrong-total.pdf": pdf_bytes(amounts("BAD-1", 200, total="230.00")),
        "no-number.pdf": pdf_bytes({"number": None}),
        "two-dates.pdf": pdf_bytes(amounts("DAT-1", 200, date="03/04/2026")),
        "resent.pdf": pdf_bytes({"customer": "Acme Retail Incorporated"}),
        "renumbered.pdf": pdf_bytes({"number": "INV-9999"}),
        "gloves.pdf": pdf_bytes(gloves),
        "letter.pdf": with_letter(amounts("MIX-1", 100)),
        "long.xlsx": xlsx(
            {"Register": [HEAD, *(row(f"L-{n}", n * 10, n * 11 + 5 if n <= 105 else None) for n in range(1, 621))]}
        ),
        "three.pdf": pdf_bytes(amounts("CMP-1", 100), amounts("CMP-2", 200), amounts("CMP-3", 300)),
        "three.xlsx": xlsx({"Sheet": [HEAD, row("CMP-1", 100), row("CMP-2", 200, 225), row("CMP-4", 400)]}),
        "thirty.pdf": pdf_bytes(*(amounts(f"MANY-{n}", n * 100) for n in range(1, 31))),
    }


def main() -> None:
    port, folder = os.environ["E2E_API_PORT"], Path(os.environ["E2E_FILES"])
    base = settings.test_database_url or sys.exit("TEST_DATABASE_URL is not set")
    name = f"{base.rsplit('/', 1)[1]}_e2e_{port}"
    folder.mkdir(parents=True, exist_ok=True)
    for file, data in files().items():
        (folder / file).write_bytes(data)
    data_dir = Path(tempfile.mkdtemp(prefix="docintel-e2e-"))
    for part in ("tessdata", "models"):
        (data_dir / part).symlink_to(settings.data_dir / part)
    env = os.environ | {
        "DATABASE_URL": f"{base.rsplit('/', 1)[0]}/{name}", "DATA_DIR": str(data_dir), "API_KEY": os.environ["E2E_API_KEY"],
        "GEMINI_API_KEY": "", "GROQ_API_KEY": "", "WORKERS": "4", "SIGNUPS_PER_HOUR": "10000", "ALLOW_SIGNUP": "true",
    }  # fmt: skip
    running = []

    def stop(*_):
        raise SystemExit

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        running.append(subprocess.Popen([sys.executable, "-m", "app.worker"], env=env, start_new_session=True))
        api = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", port, "--no-access-log"]
        running.append(subprocess.Popen(api, env=env, start_new_session=True))
        running[-1].wait()
    finally:
        for process in running:
            process.terminate()
        for process in running:
            process.wait(timeout=40)
        with psycopg.connect(base, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
