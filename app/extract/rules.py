"""Find invoice fields from labels and positions. No model calls.

A label's value is looked for in the same cell, then to the right, then below. Totals are
chosen so that they add up, and a sum that adds up raises confidence.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from itertools import product

from ..reading.layout import Cell, Line, PageLayout, Word
from .types import Invoice, Item, Value
from .values import CODES, find_currency, infer_day_first, parse_amount, parse_date, uses_comma_decimal

NUMBER_LABEL = re.compile(
    r"\b(?:tax\s+|sales\s+|commercial\s+)?(?:invoice|inv|bill|receipt)\s*(?:(?:no|num|number|nr|id|ref)\b\.?|#|№)"
    r"\s*[:#.]?|\binvoice\s*:|^invoice\s+(?=[A-Z]{0,5}[-/]?\d)",
    re.I,
)
BARE_NUMBER_LABEL = re.compile(r"^(?:document\s+(?:no|number)\b\.?|reference(?:\s+no)?\b\.?|no\.|#)\s*:?", re.I)
NUMBER_VALUE = re.compile(r"^[:#\s]*((?=[A-Z0-9/_.-]*\d)[A-Z0-9][A-Z0-9/_.-]*[A-Z0-9]|\d)(?=$|[\s,;|)])", re.I)
DATE_LABEL = re.compile(
    r"\b(?:invoice|bill|billing|receipt)\s*date\b|\bdate\s+of\s+(?:issue|invoice)\b|\bissued?\s*(?:date|on)\b|"
    r"\bdate\s+issued\b|\bissued\s*:",
    re.I,
)
BARE_DATE_LABEL = re.compile(r"^(?:date|dated)\b", re.I)
OTHER_DATE = re.compile(r"\b(due|delivery|order|ship|payment|period|expir\w*|valid)\b", re.I)
SUPPLIER_LABEL = re.compile(
    r"^(?:seller|supplier|vendor|from|issued\s+by|sold\s+by|bill(?:ed)?\s+from|service\s+provider|merchant)"
    r"(?:\s+(?:name|details))?\s*(?::|$)",
    re.I,
)
CUSTOMER_LABEL = re.compile(
    r"^(?:bill(?:ed)?\s+to|client|customer|buyer|sold\s+to|invoiced?\s+to|recipient|purchaser)"
    r"(?:\s+(?:name|details))?\s*(?::|$)",
    re.I,
)
WEAK_CUSTOMER_LABEL = re.compile(r"^(?:ship(?:ped)?\s+to|deliver(?:ed|y)?\s+to|to|attention|attn)\s*(?::|$)", re.I)

_PAREN = r"(?:\s*\(?\s*(?:@\s*)?\d{1,2}(?:[.,]\d+)?\s*%\s*\)?)?"
_CCY = rf"(?:\s*\(?\s*(?:\b(?:{'|'.join(CODES)})\b|[€£₹$])\s*\)?)?"
# (field, priority, pattern). Lower priority wins when nothing else decides.
AMOUNT_LABELS = [
    (
        "subtotal",
        0,
        re.compile(
            r"^(?:sub\s*-?\s*total|net\s+(?:total|amount|worth|value)|total\s+net|"
            r"(?:total|amount)\s+(?:before|excl\w*\.?|ex)\s+(?:tax|vat|gst)|taxable\s+(?:amount|value))" + _CCY,
            re.I,
        ),
    ),
    (
        "tax",
        1,
        re.compile(
            r"^(?:total\s+)?(?:sales\s+tax|tax(?:es)?|vat|gst|hst|igst)(?:\s+(?:amount|total))?"
            r"(?!\s*(?:id|no|number|reg|invoice|in\b|payer|code|rate|#|:?\s*[A-Z]{2}\d))" + _PAREN + _CCY,
            re.I,
        ),
    ),
    ("discount", 0, re.compile(r"^(?:less\s*:?\s*)?(?:discount|rebate)" + _PAREN + _CCY, re.I)),
    (
        "shipping",
        0,
        re.compile(
            r"^(?:shipping(?:\s*(?:&|and)\s*handling)?|freight|delivery(?:\s+(?:fee|charge))?|"
            r"carriage|postage)(?!\s+(?:to|address|date|terms|method))" + _CCY,
            re.I,
        ),
    ),
    (
        "total",
        0,
        re.compile(
            r"^(?:grand\s+total|invoice\s+total|total\s+(?:amount\s+)?(?:due|payable)|"
            r"total\s+(?:incl\w*\.?|including)(?:\s+(?:tax|vat|gst))?|gross\s+(?:total|amount|worth))" + _CCY,
            re.I,
        ),
    ),
    (
        "total",
        1,
        re.compile(r"^total(?:\s+amount)?(?!\s*(?:net|tax|vat|items|qty|quantity|pages|discount|before|excl))" + _CCY, re.I),
    ),
    ("total", 2, re.compile(r"^(?:amount|balance)\s+(?:due|payable)" + _CCY, re.I)),
]


def amount_label(text: str, exclude: str = "") -> tuple[str, int, re.Match] | None:
    """The totals label a cell starts with. "Delivery box" is a product, not a delivery charge."""
    for name, priority, pattern in AMOUNT_LABELS:
        if name != exclude and (m := pattern.match(text)):
            rest = text[m.end() :].strip(" :.*")
            if not rest or not re.match(r"[a-z]", rest, re.I) or parse_amount(rest) is not None:
                return name, priority, m
    return None


PAGE_OF = re.compile(r"\bpage\s*:?\s*(\d+)\s*(?:of|/)\s*(\d+)\b", re.I)

COLUMN_ROLES: list[tuple[str, re.Pattern]] = [
    (role, re.compile(rf"^(?:{p})\.?$", re.I))
    for role, p in [
        ("index", r"no|#|sl|s/?n|sr|sl\s*no|line|pos"),
        (
            "description",
            r"descriptions?|items?|item\s+description|products?(?:\s*/?\s*services?)?|services?|particulars|"
            r"details|goods|product\s+name|item\s+name",
        ),
        ("quantity", r"qty|quantity|units|hours|hrs|pcs|qnty"),
        ("unit_price", r"(?:unit|net|item)\s*(?:price|cost|rate)|price|rate|cost|unit\s+value|price\s*/\s*unit|price\s+each"),
        (
            "amount",
            r"amount|(?:line|item|sub|net)\s*-?\s*(?:total|amount|worth|value)|extended|ext\s+price|value|total|"
            r"total\s+(?:price|amount)",
        ),
        ("gross", r"gross(?:\s+(?:worth|amount|total|value))?|total\s+incl.*"),
        ("tax", r"(?:vat|tax|gst)(?:\s*(?:\[%\]|\(%\)|%|rate|amount|amt))?|\[%\]"),
        ("other", r"um|uom|unit|sku|code|item\s+(?:code|no|#)|product\s+code|hsn(?:/sac)?|disc(?:ount)?(?:\s*%)?|date"),
    ]
]
NOT_A_NAME = re.compile(
    r"^(?:(?:tax\s+|commercial\s+|sales\s+|pro\s?forma\s+)?(?:invoice|receipt|bill|statement)|original|copy|duplicate|"
    r"page\b.*|date\b.*|tel\b.*|phone\b.*|email\b.*|www\..*|http.*|vat\b.*|tax\b.*|gst.*|paid|unpaid|logo|"
    r"thank you.*|cash receipt|welcome.*|(?:invoice|due|order|delivery)\s+(?:date|no|number)\b.*)\W*$",
    re.I,
)
# When OCR loses a faint name, the address is the next line. It must not be taken for the name.
STREET = re.compile(
    r"^\d{1,5}[a-z]?[\s,]+(?:[\w'.-]+\s+){0,4}(?:street|st|road|rd|lane|ln|avenue|ave|way|court|ct|drive|dr|boulevard|blvd|"
    r"square|place|highway|parkway)\.?(?:\s*,.*)?$",
    re.I,
)
COMPANY = re.compile(
    r"\b(?:inc|llc|ltd|limited|corp|corporation|gmbh|plc|co|company|group|pvt|llp|sarl|s\.?a|bv|ag|"
    r"supplies|solutions|services|traders|trading|enterprises?|industries|store|shop|and sons)\b\.?",
    re.I,
)


@dataclass(slots=True)
class Page:
    number: int
    layout: PageLayout
    lines: list[Line]
    text: str

    @classmethod
    def of(cls, number: int, layout: PageLayout) -> "Page":
        lines = layout.lines()
        return cls(number, layout, lines, "\n".join(line.text for line in lines))


@dataclass(slots=True)
class Column:
    role: str
    x0: float
    x1: float


def _trust(base: float, words: list[Word]) -> float:
    """Lower the confidence when the OCR engine was unsure of the characters."""
    return base * (0.55 + 0.45 * min((w.conf for w in words), default=1.0))


# ---------------------------------------------------------------- label lookup


def _below(page: Page, line_index: int, cell: Cell, depth: int = 3) -> list[Cell]:
    """Cells under a label, nearest first, staying inside the label's column."""
    line = page.lines[line_index]
    height = cell.y1 - cell.y0
    next_x = min((c.x0 for c in line.cells if c.x0 > cell.x1), default=float("inf"))
    found = []
    previous_bottom = cell.y1
    for below in page.lines[line_index + 1 : line_index + 1 + depth]:
        for c in below.cells:
            overlaps = c.x0 < cell.x1 and c.x1 > cell.x0
            starts_in_column = cell.x0 - 2 * height <= c.x0 < min(next_x - height, cell.x1 + 3 * height)
            if (overlaps or starts_in_column) and starts_in_column and c.y0 - previous_bottom < 3.5 * height:
                found.append(c)
                previous_bottom = c.y1
                break
    return found


def _lookup(
    page: Page, label: re.Pattern, parse: Callable[[str], object], skip: re.Pattern | None = None, base: float = 0.97
) -> list[tuple[object, float, list[Word], str]]:
    hits = []
    for i, line in enumerate(page.lines):
        for j, cell in enumerate(line.cells):
            m = label.search(cell.text)
            if not m or (skip and skip.search(cell.text[: m.end()])):
                continue
            rest = cell.text[m.end() :].strip(" :#-\t")
            if rest:
                if (value := parse(rest)) is not None:
                    hits.append((value, _trust(base, cell.words), cell.words, rest))
                    continue
                if len(rest) > 25:
                    continue  # a sentence that mentions the label
            if j + 1 < len(line.cells):
                right = line.cells[j + 1]
                if (value := parse(right.text)) is not None:
                    hits.append((value, _trust(base - 0.02, right.words), right.words, right.text))
                    continue
            for c in _below(page, i, cell, 1):
                if (value := parse(c.text)) is not None:
                    hits.append((value, _trust(base - 0.08, c.words), c.words, c.text))
    return hits


def _parse_number(text: str) -> str | None:
    m = NUMBER_VALUE.match(text)
    if not m:
        return None
    value = m[1]
    if parse_date(value)[2] == value or re.fullmatch(r"\d+[.,]\d{2}", value):
        return None  # a date or an amount
    return value


def find_number(page: Page) -> Value | None:
    hits = _lookup(page, NUMBER_LABEL, _parse_number) or _lookup(page, BARE_NUMBER_LABEL, _parse_number, base=0.78)
    if not hits:
        return None
    value, conf, words, raw = max(hits, key=lambda h: h[1])
    if re.match(rf"^\W*{re.escape(value)}\s+\d+$", raw):
        conf = min(conf, 0.55)  # OCR may have split one number in two: ask, don't join
    return Value(value, conf, "rule", page.number, raw, page.layout.bbox(words))


def _find_date(pages: list[Page], day_first: bool | None, invoice: Invoice) -> None:
    def parse(text: str):
        date, options, raw = parse_date(text, day_first)
        return (date, options, raw) if raw else None

    for label, base in ((DATE_LABEL, 0.97), (BARE_DATE_LABEL, 0.93)):
        for page in pages:
            for (date, options, raw), conf, words, _ in _lookup(page, label, parse, OTHER_DATE, base):
                if date:
                    invoice.fields["invoice_date"] = Value(date, conf, "rule", page.number, raw, page.layout.bbox(words))
                    invoice.date_options = []
                    return
                if options and not invoice.date_options:
                    invoice.date_options, invoice.date_raw = options, raw
        if invoice.date_options:
            return
    # No label: accept a date only if it is the only one on the first page.
    dates = {}
    for line in pages[0].lines:
        for cell in line.cells:
            date, _, raw = parse_date(cell.text, day_first)
            if date and not OTHER_DATE.search(line.text):
                dates[date] = (cell, raw)
    if len(dates) == 1:
        date, (cell, raw) = next(iter(dates.items()))
        invoice.fields["invoice_date"] = Value(
            date, _trust(0.72, cell.words), "rule", pages[0].number, raw, pages[0].layout.bbox(cell.words)
        )


# ---------------------------------------------------------------- parties


def _clean_name(text: str) -> str | None:
    text = re.sub(r"\s+", " ", text).strip(" :|-,")
    letters = sum(c.isalpha() for c in text)
    if letters < 2 or len(text) > 120 or NOT_A_NAME.match(text) or STREET.match(text) or letters < len(text) * 0.4:
        return None
    if SUPPLIER_LABEL.match(text) or CUSTOMER_LABEL.match(text) or parse_date(text)[2]:
        return None
    return text


def _find_party(pages: list[Page], label: re.Pattern, base: float) -> Value | None:
    for page in pages:
        for i, line in enumerate(page.lines):
            for j, cell in enumerate(line.cells):
                m = label.match(cell.text)
                if not m:
                    continue
                options = [(cell.text[m.end() :], cell, base)]
                below = [(c.text, c, base - 0.02) for c in _below(page, i, cell, 2)[:1]]
                right = [(c.text, c, base - 0.05) for c in line.cells[j + 1 : j + 2] if ":" not in c.text]
                # "Seller:   Client:" has a label to its right, so the names are below.
                options += below + right if not right or not _clean_name(right[0][0]) else right + below
                for text, c, conf in options:
                    if name := _clean_name(text):
                        return Value(name, _trust(conf, c.words), "rule", page.number, c.text, page.layout.bbox(c.words))
    return None


def _letterhead(page: Page) -> Value | None:
    """The supplier is often only named at the top of the page, usually in the largest type."""
    limit = max((line.y1 for line in page.lines), default=0) * 0.3
    best: tuple[float, Cell, str, float] | None = None
    for order, line in enumerate(page.lines[:12]):
        if line.y0 > limit:
            break
        if any(CUSTOMER_LABEL.match(c.text) or WEAK_CUSTOMER_LABEL.match(c.text) for c in line.cells):
            break
        for cell in line.cells:
            name = _clean_name(cell.text)
            if not name or NUMBER_LABEL.search(name) or ":" in name or sum(c.isdigit() for c in name) > 3:
                continue
            height = sorted(w.y1 - w.y0 for w in cell.words)[len(cell.words) // 2]
            company = bool(COMPANY.search(name))
            score = height * (1.4 if company else 1.0) * (1.0 - 0.04 * order)
            if best is None or score > best[0]:
                best = (score, cell, name, 0.85 if company else 0.72)
    if not best:
        return None
    _, cell, name, conf = best
    return Value(name, _trust(conf, cell.words), "rule", page.number, cell.text, page.layout.bbox(cell.words))


# ---------------------------------------------------------------- line items


@lru_cache(20_000)
def _column_role(text: str) -> str | None:
    return next((role for role, pattern in COLUMN_ROLES if pattern.match(text)), None)


def _header_columns(line: Line) -> list[Column] | None:
    if line.header is False:
        line.header = _find_columns(line)
    return line.header


def _find_columns(line: Line) -> list[Column] | None:
    words = [w for c in line.cells for w in c.words]
    if len(words) > 30:
        return None
    columns: list[Column] = []
    i = matched = 0
    while i < len(words):
        for n in (3, 2, 1):
            group = words[i : i + n]
            if len(group) < n:
                continue
            text = " ".join(w.text for w in group).strip(":|")
            role = _column_role(text)
            if role:
                columns.append(Column(role, group[0].x0, group[-1].x1))
                matched += n
                i += n
                break
        else:
            columns.append(Column("other", words[i].x0, words[i].x1))
            i += 1
    if matched < len(words) * 0.6:
        return None
    _settle_roles(columns)
    roles = {c.role for c in columns}
    if "amount" in roles and ("description" in roles or {"quantity", "unit_price"} <= roles):
        return columns
    return None


def _settle_roles(columns: list[Column]) -> None:
    """One column per role. With several amount columns the last one is the line amount."""
    amounts = [c for c in columns if c.role == "amount"]
    if not amounts:
        gross = [c for c in columns if c.role == "gross"]
        if gross:
            gross[-1].role = "amount"
    for c in amounts[:-1]:
        c.role = "other"
    for role in ("description", "quantity", "unit_price"):
        same = [c for c in columns if c.role == role]
        for extra in same[1:]:
            extra.role = "other"
    if not any(c.role == "description" for c in columns):
        first = next((c for c in columns if c.role == "other"), None)
        if first and first is columns[0]:
            first.role = "description"


def _ends_table(line: Line) -> bool:
    first = line.cells[0].text
    if re.match(r"^(?:summary|payment|notes?|terms|bank|thank)\b", first, re.I):
        return True
    if amount_label(first):
        return True
    has_amount = parse_amount(line.cells[-1].text) is not None
    return has_amount and any(amount_label(c.text, exclude="shipping") for c in line.cells[1:-1])


def _read_items(pages: list[Page], comma: bool) -> list[Item]:
    items: list[Item] = []
    columns: list[Column] | None = None
    for page in pages:
        carried, in_table, pending = columns, columns is not None, ""
        if in_table and any(_header_columns(line) for line in page.lines):
            in_table = False  # the header is repeated on this page
        for line in page.lines:
            if header := _header_columns(line):
                columns, in_table, pending = header, True, ""
                continue
            if not in_table or not columns:
                continue
            if _ends_table(line):
                if items:
                    columns, in_table = None, False
                continue
            row = _read_row(line, columns, comma)
            if row is None:
                continue
            description, item = row
            if item is None:
                if carried is columns and not items:
                    continue
                if items and not pending:
                    last = items[-1]
                    if len(last.description or "") < 400:
                        last.description = f"{last.description or ''} {description}".strip()
                else:
                    pending = f"{pending} {description}".strip()
            else:
                item.description = f"{pending} {description}".strip() or None
                pending = ""
                items.append(item)
        if columns is None:
            continue
    return items


def _read_row(line: Line, columns: list[Column], comma: bool) -> tuple[str, Item | None] | None:
    numeric = [c for c in columns if c.role in ("quantity", "unit_price", "amount", "gross", "tax")]
    description = next((c for c in columns if c.role == "description"), None)
    after = min((c.x0 for c in columns if description and c.x0 > description.x0), default=float("inf"))
    values: dict[str, Decimal] = {}
    text: list[str] = []
    for cell in line.cells:
        for part in _split_by_columns(cell, columns, description, after):
            amount = parse_amount(part.text, comma)
            in_description = (
                description
                and part.x0 < after
                and part.x1 > description.x0 - 4
                and (amount is None or part.x1 < after and part.x0 <= description.x1)
            )
            if in_description:
                text.append(part.text)
            elif amount is not None and numeric:
                nearest = min(
                    columns,
                    key=lambda c: min(abs(c.x1 - part.x1), abs(c.x0 - part.x0), abs((c.x0 + c.x1) - (part.x0 + part.x1)) / 2),
                )
                if nearest in numeric:
                    values.setdefault(nearest.role, amount)
    joined = " ".join(text)
    if "amount" in values and (joined or "quantity" in values or "unit_price" in values):
        return joined, Item(None, values.get("quantity"), values.get("unit_price"), values["amount"])
    if joined and {"quantity", "unit_price"} <= values.keys():
        return joined, Item(None, values["quantity"], values["unit_price"], None)  # amount unreadable
    return (joined, None) if joined and not values else None


def _split_by_columns(cell: Cell, columns: list[Column], description: Column | None, after: float) -> list[Cell]:
    """Split a cell that runs across several columns because the gaps are narrow."""
    if len(cell.words) == 1 or cell.x1 <= after:
        return [cell]
    spanned = [c for c in columns if c.x0 < cell.x1 and c.x1 > cell.x0]
    if len(spanned) < 2:
        return [cell]
    head = [w for w in cell.words if description and w.x0 < after and w.x1 <= after + (w.x1 - w.x0)]
    tail = cell.words[len(head) :] if head == cell.words[: len(head)] else cell.words
    return ([Cell(head)] if head and tail is not cell.words else []) + [Cell([w]) for w in tail]


# ---------------------------------------------------------------- totals


def _amount_candidates(pages: list[Page], comma: bool) -> dict[str, list[tuple[Decimal, float, int, Value]]]:
    found: dict[str, list] = {}

    def add(name: str, amount: Decimal, base: float, priority: int, page: Page, words: list[Word], raw: str):
        value = Value(amount, _trust(base, words), "rule", page.number, raw, page.layout.bbox(words))
        found.setdefault(name, []).append((amount, value.confidence, priority, value))

    for page in pages:
        for line in page.lines:
            if _header_columns(line):
                continue
            for j, cell in enumerate(line.cells):
                hit = amount_label(cell.text)
                if not hit:
                    continue
                name, priority, m = hit
                rest = cell.text[m.end() :].strip(" :\t")
                if rest and (amount := parse_amount(rest, comma)) is not None:
                    add(name, amount, 0.93, priority, page, cell.words, cell.text)
                    continue
                if rest and len(rest) > 12:
                    continue
                numbers = []
                for c in line.cells[j + 1 :]:
                    if amount_label(c.text):
                        break
                    if (amount := parse_amount(c.text, comma)) is not None:
                        numbers.append((amount, c))
                if len(numbers) == 1 or (numbers and name != "total"):
                    amount, c = numbers[-1]
                    add(name, amount, 0.93, priority, page, c.words, f"{cell.text} {c.text}")
        _totals_table(page, comma, add)
    return found


_TABLE_LABELS = [
    ("subtotal", re.compile(r"^(?:sub\s*total|net(?:\s+(?:worth|amount|total|value))?|taxable\s+(?:amount|value))$", re.I)),
    ("tax", re.compile(r"^(?:vat|tax|gst)(?:\s+amount)?$", re.I)),
    ("total", re.compile(r"^(?:gross(?:\s+(?:worth|amount|total|value))?|(?:grand\s+)?total(?:\s+due)?)$", re.I)),
]


def _totals_table(page: Page, comma: bool, add) -> None:
    """Totals laid out as a table: labels in a row, amounts underneath."""
    for i, line in enumerate(page.lines):
        labelled = [(name, c) for c in line.cells for name, rx in _TABLE_LABELS if rx.match(c.text)]
        if len({n for n, _ in labelled}) < 2 or _header_columns(line):
            continue
        rows = []
        for below in page.lines[i + 1 : i + 12]:
            amounts = [(a, c) for c in below.cells if (a := parse_amount(c.text, comma)) is not None]
            if len(amounts) < 2:
                break
            rows.append((below, amounts))
        if not rows:
            continue
        # Several tax rates give several rows; the row marked Total, or the last one, sums them.
        below, amounts = next((r for r in rows if re.match(r"^total\b", r[0].cells[0].text, re.I)), rows[-1])
        for name, label in labelled:
            amount, cell = min(amounts, key=lambda a: min(abs(a[1].x1 - label.x1), abs(a[1].x0 - label.x0)))
            add(name, amount, 0.93, 0, page, cell.words, f"{label.text} {cell.text}")


def balances(subtotal, discount, shipping, tax, total) -> bool:
    expected = subtotal - abs(discount or 0) + (shipping or 0) + (tax or 0)
    return abs(expected - total) <= Decimal("0.02")


def _choose_totals(found: dict[str, list], items: list[Item], invoice: Invoice) -> None:
    def ranked(name: str) -> list:
        unique: dict[Decimal, tuple] = {}
        for c in sorted(found.get(name, []), key=lambda c: (c[2], -c[1])):
            unique.setdefault(c[0], c)
        return list(unique.values())[:5]

    subtotals, totals = ranked("subtotal"), ranked("total")
    taxes, discounts, shippings = ranked("tax"), ranked("discount"), ranked("shipping")
    chosen = {}
    for combo in product(totals, subtotals, taxes or [None], discounts or [None], shippings or [None]):
        t, s, x, d, h = combo
        if balances(s[0], d and d[0], h and h[0], x and x[0], t[0]):
            chosen = {"total": t, "subtotal": s, "tax": x, "discount": d, "shipping": h}
            break
    if not chosen:
        chosen = {
            n: (r[0] if r else None)
            for n, r in (
                ("total", totals),
                ("subtotal", subtotals),
                ("tax", taxes),
                ("discount", discounts),
                ("shipping", shippings),
            )
        }
        if len(totals) > 1 and totals[0][2] == totals[1][2]:
            chosen["total"][3].confidence *= 0.7  # two different totals, nothing to tell them apart
    else:
        confirmed = chosen["tax"] is not None
        for c in chosen.values():
            if c and confirmed:
                c[3].confidence = max(c[3].confidence, 0.97)
    for name, c in chosen.items():
        if c:
            value = c[3]
            if name == "discount":
                value.value = abs(value.value)
            invoice.fields[name] = value


# ---------------------------------------------------------------- whole invoice


def split_invoices(pages: list[Page]) -> list[list[Page]]:
    """Group pages of a long file into invoices."""
    groups: list[list[Page]] = []
    current_number = None
    seen_total = anchored = False  # anchored: the group already looks like an invoice
    for page in pages:
        found = find_number(page)
        number = found.value if found and found.confidence >= 0.6 else None
        page_of = PAGE_OF.search(page.text)
        page_index = int(page_of[1]) if page_of and int(page_of[2]) < 200 else None
        has_total = any((hit := amount_label(c.text)) and hit[0] == "total" for line in page.lines for c in line.cells)
        dated = bool(DATE_LABEL.search(page.text))
        if number:
            starts = not _same_number(number, current_number) if current_number else seen_total or not anchored
        else:
            starts = seen_total and has_total and dated
        if page_index == 1 and groups and (number is None or not _same_number(number, current_number)):
            starts = True
        if not groups or starts:
            groups.append([page])
            current_number, seen_total, anchored = number, has_total, bool(number or has_total or dated)
        else:
            groups[-1].append(page)
            current_number = current_number or number
            seen_total = seen_total or has_total
            anchored = anchored or bool(number or has_total or dated)
    return groups


def _same_number(a: str | None, b: str | None) -> bool:
    def key(s: str | None) -> str:
        return re.sub(r"[^A-Z0-9]", "", (s or "").upper()).translate(str.maketrans("OIL", "011"))

    return key(a) == key(b)


def extract_invoice(pages: list[Page], day_first: bool | None = None) -> Invoice:
    text = "\n".join(p.text for p in pages)
    comma = uses_comma_decimal(text)
    invoice = Invoice(pages[0].number, pages[-1].number)
    numbers = [n for p in pages if (n := find_number(p))]
    if numbers:
        invoice.fields["invoice_number"] = max(numbers, key=lambda n: n.confidence)
    if day_first is None:
        day_first = infer_day_first([text])
    _find_date(pages, day_first, invoice)
    if supplier := _find_party(pages, SUPPLIER_LABEL, 0.95) or _letterhead(pages[0]):
        invoice.fields["supplier_name"] = supplier
    if customer := _find_party(pages, CUSTOMER_LABEL, 0.95) or _find_party(pages, WEAK_CUSTOMER_LABEL, 0.75):
        invoice.fields["customer_name"] = customer
    if currency := find_currency(text):
        code, conf, raw = currency
        invoice.fields["currency"] = Value(code, conf, "rule", pages[0].number, raw)
    invoice.items = _read_items(pages, comma)
    _choose_totals(_amount_candidates(pages, comma), invoice.items, invoice)
    return invoice


def extract_document(pages: list[Page]) -> list[Invoice]:
    groups = split_invoices(pages)
    return [invoice for g in groups if not (invoice := extract_invoice(g)).is_empty()]
