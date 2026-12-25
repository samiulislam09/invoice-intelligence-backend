import datetime as dt
import io
import zipfile

import openpyxl
import pymupdf
import pytest
import xlwt

from app.reading.detect import detect_kind
from app.reading.errors import UnreadableFile
from app.reading.formulas import fill_missing
from app.reading.layout import PageLayout
from app.reading.ocr import fix_capital_i
from app.reading.pdf import count_pages, read_pages, render_page
from app.reading.sheets import read_sheets

from .samples import image_bytes, invoice_image, pdf_bytes, scanned_pdf


def save(tmp_path, data: bytes, name="f"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


# ---- file detection


@pytest.mark.parametrize(
    "name,data,kind",
    [
        ("a.pdf", pdf_bytes(), "pdf"),
        ("wrong-extension.jpg", pdf_bytes(), "pdf"),
        ("a.csv", b"a,b\n1,2\n", "csv"),
    ],
)
def test_detects_kind_from_content(tmp_path, name, data, kind):
    assert detect_kind(save(tmp_path, data), name) == kind


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "TIFF"])
def test_detects_images(tmp_path, fmt):
    assert detect_kind(save(tmp_path, image_bytes(invoice_image(50), fmt)), "x") == "image"


@pytest.mark.parametrize(
    "name,data",
    [
        ("empty.pdf", b""),
        ("fake.pdf", b"not a pdf at all"),
        ("prog.csv", b"MZ\x00\x00binary"),
        ("page.html", b"<html>"),
    ],
)
def test_rejects_unsupported_files(tmp_path, name, data):
    with pytest.raises(UnreadableFile):
        detect_kind(save(tmp_path, data), name)


def test_rejects_zip_that_is_not_a_workbook(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "hi")
    with pytest.raises(UnreadableFile, match="not an Excel"):
        detect_kind(save(tmp_path, buf.getvalue()), "a.xlsx")


def test_rejects_zip_bomb(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", b"0" * 60_000_000)
    with pytest.raises(UnreadableFile, match="unsafe size"):
        detect_kind(save(tmp_path, buf.getvalue()), "a.xlsx")


# ---- PDF and images


def test_digital_pdf_is_read_without_ocr(tmp_path):
    path = save(tmp_path, pdf_bytes({}, {"number": "INV-2"}))
    assert count_pages(path, "pdf") == 2
    first, second = read_pages(path, "pdf", 1, 2)
    assert first.method == second.method == "digital"
    assert "INV-2041" in first.layout.text()
    assert "Invoice No:   INV-2\n" in second.layout.text()


def test_reads_only_requested_pages(tmp_path):
    path = save(tmp_path, pdf_bytes({}, {}, {}))
    assert [p.page_no for p in read_pages(path, "pdf", 2, 3)] == [2, 3]


@pytest.mark.parametrize("read,expected", [
    ("lronbridge", "Ironbridge"), ("lnvoice", "Invoice"), ("lamp", "lamp"), ("lbs", "lbs"), ("ltrs", "ltrs"), ("l5000", "l5000"),
])  # fmt: skip
def test_capital_i_read_as_l(read, expected):
    assert fix_capital_i(read) == expected


def test_scanned_pdf_uses_ocr(tmp_path):
    page = read_pages(save(tmp_path, scanned_pdf(invoice_image())), "pdf", 1, 1)[0]
    assert page.method == "ocr"
    assert page.ocr_confidence > 0.8
    assert "INV-2041" in page.layout.text() and "220.00" in page.layout.text()


@pytest.mark.parametrize(
    "bad",
    [dict(angle=4), dict(noise=45), dict(dpi=85), dict(blur=1.2), dict(angle=90)],
    ids=["skewed", "noisy", "low-resolution", "blurred", "sideways"],
)
def test_poor_images_are_still_read(tmp_path, bad):
    text = read_pages(save(tmp_path, image_bytes(invoice_image(**bad))), "image", 1, 1)[0].layout.text()
    assert "2041" in text and "220.00" in text


def test_word_boxes_point_at_the_original_image(tmp_path):
    """Straightening the image must not move the highlight on the page the user sees."""
    straight = read_pages(save(tmp_path, image_bytes(invoice_image())), "image", 1, 1)[0].layout
    turned = read_pages(save(tmp_path, image_bytes(invoice_image(angle=90))), "image", 1, 1)[0].layout

    def box(layout):
        return layout.bbox([next(w for w in layout.words if "2041" in w.text)])

    x0, y0, _, _ = box(straight)
    assert 0.2 < x0 < 0.25 and 0.11 < y0 < 0.14
    # Turned 90 degrees counter-clockwise: left edge is the old top, bottom is the old left.
    tx0, _, _, ty1 = box(turned)
    assert tx0 == pytest.approx(y0, abs=0.02) and ty1 == pytest.approx(1 - x0, abs=0.02)


def test_multi_page_tiff(tmp_path):
    a, b = invoice_image(120), invoice_image(120, number="INV-777")
    path = save(tmp_path, image_bytes(a, "TIFF", save_all=True, append_images=[b]))
    assert count_pages(path, "image") == 2
    assert "INV-777" in read_pages(path, "image", 2, 2)[0].layout.text()


def test_blank_page_is_not_an_error(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    page = read_pages(save(tmp_path, doc.tobytes()), "pdf", 1, 1)[0]
    assert page.method == "digital" and page.layout.words == []


def test_corrupted_and_encrypted_pdfs(tmp_path):
    with pytest.raises(UnreadableFile):
        count_pages(save(tmp_path, b"%PDF-1.7\n" + b"garbage" * 50), "pdf")
    doc = pymupdf.open(stream=pdf_bytes(), filetype="pdf")
    locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    with pytest.raises(UnreadableFile, match="password"):
        count_pages(save(tmp_path, locked), "pdf")


def test_truncated_image(tmp_path):
    data = image_bytes(invoice_image())
    with pytest.raises(UnreadableFile):
        count_pages(save(tmp_path, data[: len(data) // 2]), "image")


def test_layout_survives_storage(tmp_path):
    layout = read_pages(save(tmp_path, pdf_bytes()), "pdf", 1, 1)[0].layout
    assert PageLayout.unpack(layout.pack()).text() == layout.text()


def test_page_preview(tmp_path):
    assert render_page(save(tmp_path, pdf_bytes()), "pdf", 1).startswith(b"\x89PNG")


# ---- spreadsheets


def test_xlsx_with_several_sheets(tmp_path):
    book = openpyxl.Workbook()
    book.active.title = "Jan"
    book.active.append(["Invoice No", "Date", "Total"])
    book.active.append(["A-1", dt.datetime(2026, 1, 5), 1200.5])
    book.create_sheet("Feb").append(["A-2", None, 7.0])
    book.create_sheet("Empty")
    book.save(tmp_path / "b.xlsx")
    sheets = read_sheets(tmp_path / "b.xlsx", "xlsx", 100)
    assert sheets == [("Jan", [["Invoice No", "Date", "Total"], ["A-1", "2026-01-05", "1200.5"]]), ("Feb", [["A-2", "", "7"]])]


def test_xls(tmp_path):
    book = xlwt.Workbook()
    sheet = book.add_sheet("Old")
    sheet.write(0, 0, "A-9")
    sheet.write(0, 1, dt.date(2026, 2, 1), xlwt.easyxf(num_format_str="YYYY-MM-DD"))
    book.save(str(tmp_path / "b.xls"))
    assert read_sheets(tmp_path / "b.xls", "xls", 100) == [("Old", [["A-9", "2026-02-01"]])]


@pytest.mark.parametrize(
    "data",
    [
        "No;Name;Total\n1;Café;1,50\n".encode("cp1252"),
        "No;Name;Total\n1;Café;1,50\n".encode("utf-8-sig"),
        "No\tName\tTotal\n1\tCafé\t1,50\n".encode("utf-16"),
    ],
)
def test_csv_encodings_and_delimiters(tmp_path, data):
    assert read_sheets(save(tmp_path, data), "csv", 100) == [("CSV", [["No", "Name", "Total"], ["1", "Café", "1,50"]])]


def test_formulas_saved_without_results(tmp_path):
    book = openpyxl.Workbook()
    for row in (
        ["Qty", "Price", "Amount"],
        [2, 5, "=A2*B2"],
        [3, 10, "=A3*B3"],
        [None, "Sum", "=SUM(C2:C3)"],
        [None, "VAT", "=ROUND(C4*7.5%,1)"],
    ):
        book.active.append(row)
    book.save(tmp_path / "f.xlsx")
    assert [r[2] for r in read_sheets(tmp_path / "f.xlsx", "xlsx", 100)[0][1]] == ["Amount", "10", "30", "40", "3"]


@pytest.mark.parametrize(
    "formula", ["=B1", "=A1+1", "=1/0", "=VLOOKUP(1,B1:B2,1)", "=Other!B1", "=2^3", '="5"', "=(1", "=" + "(" * 400 + "1"]
)
def test_formulas_that_are_not_understood_stay_empty(formula):
    values = [[None, "text"]]
    fill_missing(values, [[formula, "text"]])
    assert values == [[None, "text"]]


def test_csv_quoted_newline(tmp_path):
    rows = read_sheets(save(tmp_path, b'a,b\n"line one\nline two",2\n'), "csv", 100)[0][1]
    assert rows[1] == ["line one\nline two", "2"]


def test_spreadsheet_limits_and_corruption(tmp_path):
    with pytest.raises(UnreadableFile, match="more than"):
        read_sheets(save(tmp_path, b"a,b\n" * 50), "csv", 10)
    with pytest.raises(UnreadableFile, match="corrupted"):
        read_sheets(save(tmp_path, b"PK\x03\x04broken"), "xlsx", 10)
