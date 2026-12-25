"""Validation rules. `error` and `warning` send an invoice to manual review, `info` does not."""

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from .extract.rules import TILL, balances
from .extract.types import AMOUNT_FIELDS, REQUIRED, Invoice

CENT = Decimal("0.02")
LABELS = {
    "invoice_number": "Invoice number",
    "invoice_date": "Invoice date",
    "supplier_name": "Supplier",
    "customer_name": "Customer",
    "currency": "Currency",
    "subtotal": "Subtotal",
    "discount": "Discount",
    "shipping": "Shipping",
    "tax": "Tax",
    "total": "Total",
}


@dataclass(slots=True, frozen=True)
class Issue:
    code: str
    severity: str
    field: str | None
    message: str


@lru_cache(20_000)
def number_key(number: str | None) -> str | None:
    """INV-001, inv 001 and INV001 are the same number."""
    return re.sub(r"[^A-Z0-9]", "", number.upper()) or None if number else None


_COMPANY_SUFFIX = re.compile(
    r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|gmbh|plc|co|company|pvt|private|llp|sarl|bv|ag|sa)\b"
)


@lru_cache(20_000)
def supplier_key(name: str | None) -> str | None:
    if not name:
        return None
    text = re.sub(r"[^\w\s]", " ", name.lower().replace(".", ""))
    short = re.sub(r"\s+", "", _COMPANY_SUFFIX.sub(" ", text))
    return short or re.sub(r"\s+", "", text) or None


def validate(
    invoice: Invoice, threshold: float, today: dt.date | None = None, printed: bool = True, receipt: bool = False
) -> list[Issue]:
    """`printed` is false for spreadsheets, where a list of invoices often has nothing but totals.
    A `receipt` from a shop doesn't name its customer."""
    issues: list[Issue] = []
    today = today or dt.date.today()

    def add(code: str, severity: str, field: str | None, message: str) -> None:
        issues.append(Issue(code, severity, field, message))

    # Missing or uncertain
    for name in REQUIRED:
        if invoice.get(name) is None:
            if name == "invoice_date" and invoice.date_options:
                a, b = (d.strftime("%-d %B %Y") for d in invoice.date_options)
                add("ambiguous_date", "error", name, f'"{invoice.date_raw}" can mean {a} or {b}.')
            else:
                add("missing_field", "error", name, f"{LABELS[name]} was not found.")
    for name in ("customer_name", "currency"):
        if invoice.get(name) is None:
            expected = name == "customer_name" and receipt
            add("missing_field", "info" if expected else "warning", name, f"{LABELS[name]} was not found.")
    for name, value in invoice.fields.items():
        if value.confidence < threshold:
            add("low_confidence", "warning", name, f"{LABELS[name]} was read with low confidence. Please check it.")
        elif name == "currency" and value.confidence < 0.8:
            add("assumed_currency", "info", name, f'Only "{value.raw}" is printed, so {value.value} is assumed.')

    # Numbers that can't be right
    amounts = {name: invoice.get(name) for name in AMOUNT_FIELDS}
    total, subtotal, tax = amounts["total"], amounts["subtotal"], amounts["tax"]
    credit_note = total is not None and total < 0
    for name, amount in amounts.items():
        if amount is not None and amount < 0 and not credit_note:
            add("negative_amount", "error", name, f"{LABELS[name]} is negative ({amount}).")
    if credit_note:
        add("credit_note", "info", "total", "The total is negative, so this looks like a credit note.")
    if tax is not None and subtotal is not None and abs(tax) > abs(subtotal) * Decimal("0.5") and tax:
        add("unusual_tax", "warning", "tax", f"Tax ({tax}) is more than half of the subtotal ({subtotal}).")

    date = invoice.get("invoice_date")
    if date and date > today + dt.timedelta(days=1):
        add("future_date", "error", "invoice_date", f"Invoice date {date} is in the future.")
    elif date and date.year < today.year - 20:
        add("old_date", "warning", "invoice_date", f"Invoice date {date} is more than 20 years ago.")

    # Amounts that don't agree
    if total is not None and subtotal is not None:
        discount, shipping = amounts["discount"], amounts["shipping"]
        if not balances(subtotal, discount, shipping, tax, total):
            expected = subtotal - abs(discount or 0) + (shipping or 0) + (tax or 0)
            add("total_mismatch", "error", "total", f"The amounts add up to {expected}, but the total is {total}.")
        elif tax is None and total != subtotal:
            add("missing_field", "warning", "tax", "Tax was not found.")
    elif total is not None and tax is not None and subtotal is None:
        add("missing_field", "warning", "subtotal", "Subtotal was not found, so the total can't be checked.")
    elif total is not None and printed and not invoice.items:
        add("unverified_total", "warning", "total", "Only the total was found, so it can't be checked against other amounts.")

    for position, item in enumerate(invoice.items, start=1):
        if item.amount is None:
            add("line_amount_missing", "warning", "line_items", f"Line {position} has no readable amount.")
        elif item.quantity is not None and item.unit_price is not None:
            # Printed unit prices are rounded, so allow for that times the quantity.
            decimals = max(2, -item.unit_price.as_tuple().exponent)
            tolerance = CENT + abs(item.quantity) * Decimal(5).scaleb(-decimals - 1)
            expected = item.quantity * item.unit_price
            if abs(expected - item.amount) > tolerance:
                sum_text = f"{item.quantity.normalize():f} x {item.unit_price} = {expected:.2f}"
                add("line_mismatch", "warning", "line_items", f"Line {position}: {sum_text}, not {item.amount}.")
    amounts_read = [i.amount for i in invoice.items if i.amount is not None]
    if amounts_read and len(amounts_read) == len(invoice.items):
        lines = sum(amounts_read, Decimal(0))
        tolerance = max(CENT, Decimal("0.01") * len(amounts_read))
        # Some invoices print line amounts including tax, so either sum may match.
        targets = [t for t in (subtotal, total) if t is not None]
        if targets and all(abs(lines - t) > tolerance for t in targets):
            name = "subtotal" if subtotal is not None else "total"
            add("line_sum_mismatch", "error", name, f"The line items add up to {lines}, but the {name} is {targets[0]}.")
    return issues


def status_for(issues: list[Issue]) -> str:
    return "needs_review" if any(i.severity != "info" for i in issues) else "valid"


def is_printed(conn, invoice_id) -> bool:
    """PDFs and images, as opposed to spreadsheets."""
    return conn.execute(
        "SELECT d.kind IN ('pdf', 'image') AS printed FROM invoices i JOIN documents d ON d.id = i.document_id WHERE i.id = %s",
        (invoice_id,),
    ).fetchone()["printed"]


def find_duplicates(conn, invoice_id, invoice: Invoice, printed: bool) -> list[Issue]:
    """Compare with every other invoice in the database.

    A register in Excel lists invoices that also exist as PDFs. That is what cross-checking is for, not a
    duplicate, so spreadsheets are compared with spreadsheets, and PDFs and images with each other.
    """
    number, supplier = number_key(invoice.get("invoice_number")), supplier_key(invoice.get("supplier_name"))
    total, date = invoice.get("total"), invoice.get("invoice_date")
    issues = []
    if number:
        row = conn.execute(
            """SELECT d.filename, i.page_from FROM invoices i JOIN documents d ON d.id = i.document_id
               WHERE d.owner_id IS NOT DISTINCT FROM (
                   SELECT o.owner_id FROM invoices x JOIN documents o ON o.id = x.document_id WHERE x.id = %(id)s)
                 AND i.number_key = %(n)s AND i.id <> %(id)s AND (d.kind IN ('pdf', 'image')) = %(printed)s
                 AND (i.supplier_key = %(s)s OR i.supplier_key IS NULL OR %(s)s::text IS NULL)
               ORDER BY i.created_at, i.seq LIMIT 1""",
            {"n": number, "id": invoice_id, "s": supplier, "printed": printed},
        ).fetchone()
        if row:
            message = f"The same invoice number and supplier are in {row['filename']}, page {row['page_from']}."
            issues.append(Issue("duplicate_invoice", "error", "invoice_number", message))
            return issues
    if supplier and total is not None and date:
        row = conn.execute(
            """SELECT d.filename, i.invoice_number FROM invoices i JOIN documents d ON d.id = i.document_id
               WHERE d.owner_id IS NOT DISTINCT FROM (
                   SELECT o.owner_id FROM invoices x JOIN documents o ON o.id = x.document_id WHERE x.id = %s)
                 AND i.supplier_key = %s AND i.total = %s AND i.invoice_date = %s AND i.id <> %s
                 AND i.number_key IS DISTINCT FROM %s AND (d.kind IN ('pdf', 'image')) = %s
               ORDER BY i.created_at LIMIT 1""",
            (invoice_id, supplier, total, date, invoice_id, number, printed),
        ).fetchone()
        if row:
            message = f"Same supplier, date and total as {row['invoice_number'] or 'an invoice'} in {row['filename']}."
            issues.append(Issue("possible_duplicate", "warning", None, message))
    return issues


def is_receipt(conn, invoice_id) -> bool:
    """One page that shows how it was paid at the till."""
    row = conn.execute(
        """SELECT p.text FROM invoices i JOIN pages p ON p.document_id = i.document_id AND p.page_no = i.page_from
           WHERE i.id = %s AND i.page_from = i.page_to AND p.method IN ('digital', 'ocr')""",
        (invoice_id,),
    ).fetchone()
    return bool(row and TILL.search(row["text"]))
