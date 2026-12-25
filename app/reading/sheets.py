"""Excel and CSV files as plain rows of strings, one entry per sheet."""

import csv
import datetime as dt
import itertools
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path

import openpyxl
import xlrd

from .errors import UnreadableFile
from .formulas import fill_missing

MAX_COLUMNS = 200
MAX_FORMULA_ROWS = 50_000
_UNSOLVED = re.compile(rb"</f>\s*(?:<v\s*/>|<v>\s*</v>|</c>)")


def read_sheets(path: Path, kind: str, max_rows: int) -> list[tuple[str, list[list[str]]]]:
    readers = {"xlsx": _xlsx, "xls": _xls, "csv": _csv}
    try:
        sheets = []
        total = 0
        for name, rows in readers[kind](path):
            kept = []
            for row in rows:
                cells = [_text(v) for v in row[:MAX_COLUMNS]]
                while cells and not cells[-1]:
                    cells.pop()
                kept.append(cells)
                total += 1
                if total > max_rows:
                    raise UnreadableFile(f"The file has more than {max_rows:,} rows.")
            while kept and not kept[-1]:
                kept.pop()
            if any(kept):
                sheets.append((name, kept))
    except UnreadableFile:
        raise
    except Exception:
        raise UnreadableFile("The spreadsheet is corrupted and can't be read.") from None
    if not sheets:
        raise UnreadableFile("The spreadsheet has no data.")
    return sheets


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time() else value.isoformat(" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(round(value, 6))
    return str(value).replace("\x00", "").strip()


def _xlsx(path: Path) -> Iterator[tuple[str, Iterator]]:
    # Given a path, openpyxl insists on an .xlsx extension, which stored files don't have.
    with path.open("rb") as f:
        book = openpyxl.load_workbook(f, read_only=True, data_only=True)
        formulas = openpyxl.load_workbook(f, read_only=True) if _has_unsolved_formulas(path) else None
        for sheet in book.worksheets:
            rows = sheet.iter_rows(values_only=True)
            if formulas:
                rows = _solved(rows, formulas[sheet.title].iter_rows(values_only=True))
            yield sheet.title, rows


def _solved(rows: Iterator, formulas: Iterator) -> Iterator:
    # Bounded, so that a huge sheet fails on the row limit and not on memory.
    values = [list(r[:MAX_COLUMNS]) for r in itertools.islice(rows, MAX_FORMULA_ROWS)]
    fill_missing(values, [r[:MAX_COLUMNS] for r in itertools.islice(formulas, MAX_FORMULA_ROWS)])
    yield from values
    yield from rows


def _has_unsolved_formulas(path: Path) -> bool:
    """Whether a formula was saved without its result."""
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                with z.open(name) as f:
                    tail = b""
                    while chunk := f.read(1 << 20):
                        if _UNSOLVED.search(tail + chunk):
                            return True
                        tail = chunk[-40:]
    return False


def _xls(path: Path) -> Iterator[tuple[str, Iterator]]:
    with xlrd.open_workbook(path, on_demand=True) as book:

        def value(cell):
            if cell.ctype == xlrd.XL_CELL_DATE:
                return xlrd.xldate_as_datetime(cell.value, book.datemode)
            return None if cell.ctype == xlrd.XL_CELL_ERROR else cell.value

        for sheet in book.sheets():
            yield sheet.name, ([value(c) for c in sheet.row(i)] for i in range(sheet.nrows))


def _csv(path: Path) -> Iterator[tuple[str, Iterator]]:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    sample = [line for line in text[:20000].splitlines() if line.strip()][:20]
    # The delimiter that splits the sample most consistently.
    delimiter = max(
        ",;\t|", key=lambda d: (min((line.count(d) for line in sample), default=0), sum(line.count(d) for line in sample))
    )
    csv.field_size_limit(1_000_000)
    yield "CSV", csv.reader(text.splitlines(keepends=True), delimiter=delimiter)
