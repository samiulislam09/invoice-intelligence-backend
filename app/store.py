"""Reading and writing invoices."""

import datetime as dt

from psycopg.types.json import Jsonb

from .config import settings
from .extract.types import FIELDS, Invoice, Item, Value
from .validate import find_duplicates, is_printed, is_receipt, number_key, status_for, supplier_key, validate

SUGGESTED = 0.65  # below the review threshold

# Two documents holding the same invoice must not be checked at the same moment,
# or neither would see the other.
_DUPLICATE_LOCK = "SELECT pg_advisory_xact_lock(727002)"


def _evidence(invoice: Invoice) -> dict:
    evidence = {name: v.evidence() for name, v in invoice.fields.items()}
    if invoice.date_options and "invoice_date" not in invoice.fields:
        evidence["invoice_date"] = {
            "confidence": 0,
            "source": "rule",
            "page": invoice.page_from,
            "raw": invoice.date_raw,
            "bbox": None,
            "options": [d.isoformat() for d in invoice.date_options],
        }
    return evidence


def insert_invoice(conn, document_id, seq: int, invoice: Invoice):
    row = conn.execute(
        "INSERT INTO invoices (document_id, seq, page_from, page_to) VALUES (%s, %s, %s, %s) RETURNING id",
        (document_id, seq, invoice.page_from, invoice.page_to),
    ).fetchone()
    write_invoice(conn, row["id"], invoice)
    return row["id"]


def write_invoice(conn, invoice_id, invoice: Invoice) -> None:
    assignments = ", ".join(f"{f} = %({f})s" for f in FIELDS)  # names from our own constant
    conn.execute(
        f"""UPDATE invoices SET {assignments}, number_key = %(number_key)s, supplier_key = %(supplier_key)s,
              evidence = %(evidence)s, updated_at = now() WHERE id = %(id)s""",
        {f: invoice.get(f) for f in FIELDS}
        | {
            "number_key": number_key(invoice.get("invoice_number")),
            "supplier_key": supplier_key(invoice.get("supplier_name")),
            "evidence": Jsonb(_evidence(invoice)),
            "id": invoice_id,
        },
    )
    conn.execute("DELETE FROM line_items WHERE invoice_id = %s", (invoice_id,))
    if invoice.items:
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO line_items (invoice_id, position, description, quantity, unit_price, amount)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [(invoice_id, n, i.description, i.quantity, i.unit_price, i.amount) for n, i in enumerate(invoice.items, 1)],
            )
    conn.execute(
        """UPDATE invoices i SET embedding = NULL, search_text = concat_ws(E'\\n',
             i.invoice_number, i.supplier_name, i.customer_name, i.invoice_date, i.currency, i.total,
             (SELECT string_agg(concat_ws(' ', description, amount), E'\\n' ORDER BY position)
              FROM line_items WHERE invoice_id = i.id),
             (SELECT string_agg(p.text, E'\\n' ORDER BY p.page_no) FROM pages p
              WHERE p.document_id = i.document_id AND p.page_no BETWEEN i.page_from AND i.page_to AND p.method <> 'sheet'))
           WHERE i.id = %s""",
        (invoice_id,),
    )


def load_invoice(conn, invoice_id) -> tuple[dict, Invoice] | None:
    row = conn.execute("SELECT * FROM invoices WHERE id = %s", (invoice_id,)).fetchone()
    if not row:
        return None
    invoice = Invoice(row["page_from"], row["page_to"])
    for name in FIELDS:
        e = row["evidence"].get(name) or {}
        if row[name] is not None:
            value = Value(row[name], e.get("confidence", 1), e.get("source", "manual"), e.get("page"), e.get("raw") or "")
            value.bbox = e.get("bbox")
            invoice.fields[name] = value
        elif e.get("options"):
            invoice.date_options = [dt.date.fromisoformat(d) for d in e["options"]]
            invoice.date_raw = e["raw"]
    items = conn.execute(
        "SELECT description, quantity, unit_price, amount FROM line_items WHERE invoice_id = %s ORDER BY position", (invoice_id,)
    )
    invoice.items = [Item(**i) for i in items]
    return row, invoice


def check_invoice(conn, invoice_id, invoice: Invoice, keep_approval: bool = False) -> None:
    """Validate, look for duplicates and store the outcome."""
    conn.execute(_DUPLICATE_LOCK)
    printed = is_printed(conn, invoice_id)
    receipt = printed and invoice.get("customer_name") is None and is_receipt(conn, invoice_id)
    issues = validate(invoice, settings.review_confidence, printed=printed, receipt=receipt)
    issues += find_duplicates(conn, invoice_id, invoice, printed)
    conn.execute("DELETE FROM validation_issues WHERE invoice_id = %s", (invoice_id,))
    if issues:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO validation_issues (invoice_id, code, severity, field, message) VALUES (%s, %s, %s, %s, %s)",
                [(invoice_id, i.code, i.severity, i.field, i.message) for i in issues],
            )
    conn.execute(
        "UPDATE invoices SET status = CASE WHEN %s AND status = 'approved' THEN status ELSE %s END WHERE id = %s",
        (keep_approval, status_for(issues), invoice_id),
    )


def corrected_suppliers(conn, owner_id) -> dict[str, str]:
    """What this user changed supplier names to, by the name as it was read. The latest correction counts."""
    rows = conn.execute(
        """SELECT c.old_value, c.new_value FROM corrections c JOIN invoices i ON i.id = c.invoice_id
             JOIN documents d ON d.id = i.document_id
           WHERE d.owner_id = %s AND c.field = 'supplier_name' AND jsonb_typeof(c.old_value) = 'string'
             AND jsonb_typeof(c.new_value) = 'string' ORDER BY c.id""",
        (owner_id,),
    ).fetchall()
    return {supplier_key(r["old_value"]): r["new_value"] for r in rows}


def suggest_supplier(invoice: Invoice, corrected: dict[str, str]) -> None:
    """The same shop is misread the same way again. It is a suggestion, so a person still looks at it."""
    supplier = invoice.fields.get("supplier_name")
    if supplier and (name := corrected.get(supplier_key(supplier.value))) and name != supplier.value:
        supplier.value, supplier.confidence = name, min(supplier.confidence, SUGGESTED)


def duplicate_keys(conn, document_id) -> tuple[set, set]:
    """Invoice numbers and suppliers in a document, to recheck others with after it is gone."""
    rows = conn.execute(
        "SELECT DISTINCT number_key, supplier_key FROM invoices WHERE document_id = %s", (document_id,)
    ).fetchall()
    return {r["number_key"] for r in rows} - {None}, {r["supplier_key"] for r in rows} - {None}


def recheck_flagged_duplicates(conn, owner_id, numbers: set[str], suppliers: set[str]) -> set:
    """After an invoice changed or was deleted, others may no longer be duplicates. Returns affected documents."""
    if not numbers and not suppliers:
        return set()
    rows = conn.execute(
        """SELECT DISTINCT i.id, i.document_id FROM invoices i JOIN validation_issues v ON v.invoice_id = i.id
             JOIN documents d ON d.id = i.document_id
           WHERE d.owner_id = %s AND ((v.code = 'duplicate_invoice' AND i.number_key = ANY(%s))
             OR (v.code = 'possible_duplicate' AND i.supplier_key = ANY(%s))) LIMIT 500""",
        (owner_id, list(numbers), list(suppliers)),
    ).fetchall()
    for r in rows:
        check_invoice(conn, r["id"], load_invoice(conn, r["id"])[1], keep_approval=True)
    documents = {r["document_id"] for r in rows}
    for d in documents:
        refresh_document_status(conn, d)
    return documents


def refresh_document_status(conn, document_id) -> str:
    row = conn.execute(
        """UPDATE documents d SET status = CASE WHEN d.error IS NOT NULL
             OR NOT EXISTS (SELECT 1 FROM invoices WHERE document_id = d.id)
             OR EXISTS (SELECT 1 FROM invoices WHERE document_id = d.id AND status = 'needs_review')
             THEN 'needs_review' ELSE 'completed' END
           WHERE d.id = %s AND d.status IN ('processing', 'completed', 'needs_review') RETURNING status""",
        (document_id,),
    ).fetchone()
    return row["status"] if row else ""
