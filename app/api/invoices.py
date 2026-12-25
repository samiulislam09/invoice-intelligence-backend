import datetime as dt
import uuid
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from psycopg.types.json import Jsonb

from .. import jobs
from ..db import log_event, tx
from ..extract.types import FIELDS, Item, Value
from ..store import check_invoice, load_invoice, recheck_flagged_duplicates, refresh_document_status, write_invoice
from ..validate import number_key, supplier_key
from .schemas import Correction
from .security import Owner

router = APIRouter(prefix="/invoices", tags=["invoices"])


def _plain(value):
    return str(value) if isinstance(value, (Decimal, dt.date)) else value


def invoice_json(conn, rows: list[dict]) -> list[dict]:
    """Amounts are strings, so no precision is lost in JSON."""
    ids = [r["id"] for r in rows]
    items: dict = {i: [] for i in ids}
    issues: dict = {i: [] for i in ids}
    for r in conn.execute("SELECT * FROM line_items WHERE invoice_id = ANY(%s) ORDER BY position", (ids,)):
        items[r["invoice_id"]].append({k: _plain(r[k]) for k in ("description", "quantity", "unit_price", "amount")})
    for r in conn.execute("SELECT * FROM validation_issues WHERE invoice_id = ANY(%s) ORDER BY id", (ids,)):
        issues[r["invoice_id"]].append({k: r[k] for k in ("code", "severity", "field", "message")})
    return [
        {
            "id": r["id"],
            "document_id": r["document_id"],
            "seq": r["seq"],
            "page_from": r["page_from"],
            "page_to": r["page_to"],
            "status": r["status"],
            **{f: _plain(r[f]) for f in FIELDS},
            "line_items": items[r["id"]],
            "issues": issues[r["id"]],
            "evidence": r["evidence"],
        }
        for r in rows
    ]


_OWNED = "document_id IN (SELECT id FROM documents WHERE owner_id = %(owner)s)"


def _one(conn, owner: uuid.UUID, invoice_id: uuid.UUID) -> dict:
    row = conn.execute(f"SELECT * FROM invoices WHERE id = %(id)s AND {_OWNED}", {"id": invoice_id, "owner": owner}).fetchone()
    if not row:
        raise HTTPException(404, "Invoice not found.")
    return invoice_json(conn, [row])[0]


@router.get("")
def list_invoices(
    owner: Owner,
    status: Literal["valid", "needs_review", "approved"] | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict:
    where = f"{_OWNED} AND (%(status)s::text IS NULL OR status = %(status)s)"
    args = {"owner": owner, "status": status, "limit": limit, "offset": offset}
    with tx() as conn:
        total = conn.execute(f"SELECT count(*) AS n FROM invoices WHERE {where}", args).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM invoices WHERE {where} ORDER BY created_at DESC, seq LIMIT %(limit)s OFFSET %(offset)s", args
        ).fetchall()
        return {"total": total, "invoices": invoice_json(conn, rows)}


@router.get("/{invoice_id}")
def get_invoice(owner: Owner, invoice_id: uuid.UUID) -> dict:
    with tx() as conn:
        invoice = _one(conn, owner, invoice_id)
        history = conn.execute(
            "SELECT field, old_value, new_value, created_at FROM corrections WHERE invoice_id = %s ORDER BY id DESC",
            (invoice_id,),
        ).fetchall()
    return invoice | {"corrections": history}


@router.patch("/{invoice_id}")
def correct_invoice(owner: Owner, invoice_id: uuid.UUID, correction: Correction) -> dict:
    """Correct values by hand. The invoice is validated again and the old values are kept as history."""
    sent = correction.model_dump(exclude_unset=True)
    with tx() as conn:
        mine = conn.execute(
            f"SELECT 1 FROM invoices WHERE id = %(id)s AND {_OWNED} FOR UPDATE", {"id": invoice_id, "owner": owner}
        ).fetchone()
        loaded = load_invoice(conn, invoice_id) if mine else None
        if not loaded:
            raise HTTPException(404, "Invoice not found.")
        row, invoice = loaded
        changes = []
        for name, value in sent.items():
            if name == "line_items":
                new_items = [Item(**i) for i in value or []]
                if new_items != invoice.items:
                    changes.append((name, _items_json(invoice.items), _items_json(new_items)))
                    invoice.items = new_items
                continue
            old = invoice.fields.get(name)
            if (old.value if old else None) != value:
                changes.append((name, _plain(old.value) if old else None, _plain(value)))
            if value is None:
                invoice.fields.pop(name, None)
            elif old and old.value == value:
                old.confidence = 1.0  # sent back unchanged: a person confirmed it
            else:
                page, bbox = (old.page, old.bbox) if old else (None, None)
                invoice.fields[name] = Value(value, 1.0, "manual", page, "", bbox)
            if name == "invoice_date":
                invoice.date_options = []
        write_invoice(conn, invoice_id, invoice)
        for name, old, new in changes:
            conn.execute(
                "INSERT INTO corrections (invoice_id, field, old_value, new_value) VALUES (%s, %s, %s, %s)",
                (invoice_id, name, Jsonb(old), Jsonb(new)),
            )
        check_invoice(conn, invoice_id, invoice)
        numbers = {row["number_key"], number_key(invoice.get("invoice_number"))} - {None}
        suppliers = {row["supplier_key"], supplier_key(invoice.get("supplier_name"))} - {None}
        recheck_flagged_duplicates(conn, owner, numbers, suppliers)
        refresh_document_status(conn, row["document_id"])
        run = conn.execute("SELECT run FROM documents WHERE id = %s", (row["document_id"],)).fetchone()["run"]
        jobs.enqueue(conn, row["document_id"], run, "index", priority=4)
        if changes:
            names = ", ".join(c[0].replace("_", " ") for c in changes)
            log_event(conn, row["document_id"], "correction", f"Corrected by hand: {names}.")
        return _one(conn, owner, invoice_id)


def _items_json(items: list[Item]) -> list[dict]:
    return [{k: _plain(getattr(i, k)) for k in ("description", "quantity", "unit_price", "amount")} for i in items]


@router.post("/{invoice_id}/approve")
def approve_invoice(owner: Owner, invoice_id: uuid.UUID) -> dict:
    """Accept the invoice as it is, even if issues remain."""
    with tx() as conn:
        row = conn.execute(
            f"""UPDATE invoices SET status = 'approved', updated_at = now() WHERE id = %(id)s AND {_OWNED}
                RETURNING document_id, invoice_number""",
            {"id": invoice_id, "owner": owner},
        ).fetchone()
        if not row:
            raise HTTPException(404, "Invoice not found.")
        log_event(conn, row["document_id"], "review", f"Approved invoice {row['invoice_number'] or 'without a number'}.")
        refresh_document_status(conn, row["document_id"])
        return _one(conn, owner, invoice_id)
