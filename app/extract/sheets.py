"""Invoices from spreadsheets.

Two shapes are supported: a register (one row per invoice or per line item) and a sheet laid
out like a printed invoice, which goes through the same rules as a PDF page.
"""

import re
from decimal import Decimal

from ..reading.layout import PageLayout, Word
from .rules import Page, extract_document
from .types import AMOUNT_FIELDS, Invoice, Item, Value
from .values import find_currency, infer_day_first, parse_amount, parse_date, uses_comma_decimal

_HEADERS: dict[str, str] = {
    "invoice_number": r"(?:invoice|inv|bill|receipt)\s*(?:no|num|number|nr|id|ref|#)|invoice|(?:document|doc)\s*(?:no|number)",
    "invoice_date": r"(?:invoice|inv|bill|issue|receipt)\s*date|date(?:\s*of\s*issue)?|issued(?:\s*on)?",
    "supplier_name": r"(?:supplier|vendor|seller|merchant)(?:\s*name)?|from",
    "customer_name": r"(?:customer|client|buyer|bill\s*to)(?:\s*name)?",
    "currency": r"currency(?:\s*code)?|ccy|curr",
    "subtotal": r"sub\s*total|net(?:\s*(?:amount|total))?|(?:amount|total)\s*(?:before|excl\w*)\s*(?:tax|vat)|taxable(?:\s*amount)?",
    "tax": r"(?:total\s*)?(?:sales\s*)?(?:tax|vat|gst)(?:\s*(?:amount|amt|total))?",
    "discount": r"discount(?:\s*amount)?",
    "shipping": r"shipping(?:\s*(?:cost|fee))?|freight|delivery(?:\s*(?:fee|charge))?",
    "total": r"(?:grand\s*|invoice\s*|gross\s*)?total(?:\s*(?:amount|due|incl\w*(?:\s*(?:tax|vat))?))?|gross(?:\s*amount)?|amount\s*due|invoice\s*amount",
    "description": r"(?:item\s*|product\s*|line\s*)?(?:description|name)|item|product|service|particulars|details",
    "quantity": r"qty|quantity|units|hours",
    "unit_price": r"(?:unit|item)\s*(?:price|cost|rate)|price|rate",
    "amount": r"(?:line\s*|item\s*)(?:total|amount)|amount|extended(?:\s*price)?",
}
_PATTERNS = [(name, re.compile(rf"^(?:{p})$", re.I)) for name, p in _HEADERS.items()]
_ITEM_FIELDS = ("description", "quantity", "unit_price", "amount")


def extract_sheet(name: str, rows: list[list[str]], pages: list[tuple[int, int]]) -> list[Invoice]:
    """`pages` maps row ranges to stored pages: (page number, first row index), in order."""
    header = _find_header(rows)
    if header:
        return _from_register(name, rows, *header, pages)
    page_no = pages[0][0]
    words = [
        Word(x * 100, y * 20, x * 100 + 88, y * 20 + 8, cell)
        for y, row in enumerate(rows[:2000])
        for x, cell in enumerate(row)
        if cell
    ]
    layout = PageLayout(max((w.x1 for w in words), default=1), max((w.y1 for w in words), default=1), words)
    invoices = extract_document([Page.of(page_no, layout)])
    for invoice in invoices:
        for value in invoice.fields.values():
            value.source, value.bbox = "sheet", None
    return invoices


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    for index, row in enumerate(rows[:30]):
        columns: dict[str, int] = {}
        for x, cell in enumerate(row):
            text = re.sub(r"[\s_]+", " ", re.sub(r"\([^)]*\)|[.:*]", "", cell)).strip()
            name = next((n for n, p in _PATTERNS if p.match(text)), None)
            if name:
                columns.setdefault(name, x)
        if "amount" in columns and "total" not in columns and not {"quantity", "unit_price"} & columns.keys():
            columns["total"] = columns.pop("amount")
        if "invoice_number" in columns and len(columns) >= 3 and {"total", "amount", "subtotal"} & columns.keys():
            return index, columns
    return None


def _from_register(
    sheet: str, rows: list[list[str]], header: int, columns: dict[str, int], pages: list[tuple[int, int]]
) -> list[Invoice]:
    body = rows[header + 1 :]
    sample = "\n".join(" ".join(r) for r in body[:500])
    comma = uses_comma_decimal(sample)
    date_column = columns.get("invoice_date")
    day_first = infer_day_first(r[date_column] for r in body if date_column is not None and date_column < len(r))
    has_items = len(set(_ITEM_FIELDS) & columns.keys()) >= 2
    sheet_currency = find_currency(" ".join(rows[header]) + "\n" + sample)

    invoices: list[Invoice] = []
    by_number: dict[str, Invoice] = {}
    page_index = 0
    for offset, row in enumerate(body):
        index = header + 1 + offset
        while page_index + 1 < len(pages) and pages[page_index + 1][1] <= index:
            page_index += 1
        page = pages[page_index][0]

        def cell(name: str, row: list[str] = row) -> str:
            x = columns.get(name)
            return row[x] if x is not None and x < len(row) else ""

        if not any(row) or re.match(r"^(?:grand\s+|sub\s*)?totals?\b", next(c for c in row if c), re.I):
            continue
        number = cell("invoice_number")
        if has_items and invoices and (not number or number in by_number):
            invoice = by_number.get(number, invoices[-1])
        else:
            invoice = Invoice(page, page)
            invoices.append(invoice)
            if number:
                by_number[number] = invoice
        invoice.page_to = max(invoice.page_to, page)
        _read_header_cells(invoice, cell, columns, sheet, index, page, comma, day_first)
        if has_items:
            item = Item(cell("description") or None, *(parse_amount(cell(f), comma) for f in _ITEM_FIELDS[1:]))
            if item.description or item.amount is not None:
                invoice.items.append(item)
        if "currency" not in invoice.fields and sheet_currency:
            code, conf, raw = sheet_currency
            invoice.fields["currency"] = Value(code, conf, "sheet", page, raw)
    return [i for i in invoices if not i.is_empty()]


def _read_header_cells(
    invoice: Invoice, cell, columns: dict[str, int], sheet: str, index: int, page: int, comma: bool, day_first: bool | None
) -> None:
    for name, x in columns.items():
        raw = cell(name)
        if name in _ITEM_FIELDS or not raw:
            continue
        value: object = raw
        if name == "invoice_date":
            date, options, _ = parse_date(raw, day_first)
            if date is None:
                if options:
                    invoice.date_options, invoice.date_raw = options, raw
                continue
            value = date
        elif name in AMOUNT_FIELDS:
            value = parse_amount(raw, comma)
            if value is None:
                continue
            value = abs(value) if name == "discount" else value.quantize(Decimal("0.01"))
        elif name == "currency":
            found = find_currency(raw.upper())
            if not found:
                continue
            value = found[0]
        where = f"{sheet}!{_column_letter(x)}{index + 1}: {raw}"
        known = invoice.fields.get(name)
        if known is None:
            invoice.fields[name] = Value(value, 0.98, "sheet", page, where)
        elif known.value != value:
            known.confidence = 0.5  # rows of the same invoice disagree
            known.raw = f"{known.raw} | {where}"[:300]


def _column_letter(x: int) -> str:
    letters = ""
    x += 1
    while x:
        x, r = divmod(x - 1, 26)
        letters = chr(65 + r) + letters
    return letters
