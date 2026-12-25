import uuid

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb

from ..crosscheck import compare
from ..db import tx
from .schemas import CrosscheckIn
from .security import Owner

router = APIRouter(prefix="/crosschecks", tags=["cross-verification"])


def _invoices(conn, owner: uuid.UUID, document_id: uuid.UUID) -> list[dict]:
    document = conn.execute(
        "SELECT filename, status FROM documents WHERE id = %s AND owner_id = %s", (document_id, owner)
    ).fetchone()
    if not document:
        raise HTTPException(404, "Document not found.")
    if document["status"] not in ("completed", "needs_review"):
        raise HTTPException(409, f"{document['filename']} has not been processed yet.")
    rows = conn.execute("SELECT * FROM invoices WHERE document_id = %s ORDER BY seq", (document_id,)).fetchall()
    by_id = {r["id"]: r | {"items": []} for r in rows}
    items = conn.execute(
        """SELECT l.* FROM line_items l JOIN invoices i ON i.id = l.invoice_id
           WHERE i.document_id = %s ORDER BY l.invoice_id, l.position""",
        (document_id,),
    )
    for item in items:
        by_id[item["invoice_id"]]["items"].append(item)
    return list(by_id.values())


@router.post("", status_code=201)
def create_crosscheck(owner: Owner, body: CrosscheckIn) -> dict:
    """Compare two processed documents invoice by invoice."""
    if body.left_document_id == body.right_document_id:
        raise HTTPException(422, "Choose two different documents.")
    with tx() as conn:
        outcome = compare(_invoices(conn, owner, body.left_document_id), _invoices(conn, owner, body.right_document_id))
        row = conn.execute(
            "INSERT INTO crosschecks (left_id, right_id, summary, result) VALUES (%s, %s, %s, %s) RETURNING id",
            (body.left_document_id, body.right_document_id, Jsonb(outcome["summary"]), Jsonb(outcome["results"])),
        ).fetchone()
        return _load(conn, owner, row["id"])


def _load(conn, owner: uuid.UUID, crosscheck_id: uuid.UUID) -> dict:
    row = conn.execute(
        """SELECT c.id, c.left_id, c.right_id, l.filename AS left_name, r.filename AS right_name, c.summary, c.result AS results,
             c.created_at FROM crosschecks c JOIN documents l ON l.id = c.left_id JOIN documents r ON r.id = c.right_id
           WHERE c.id = %s AND l.owner_id = %s AND r.owner_id = %s""",
        (crosscheck_id, owner, owner),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Cross-check not found.")
    return row


@router.get("")
def list_crosschecks(owner: Owner) -> list[dict]:
    with tx() as conn:
        return conn.execute(
            """SELECT c.id, l.filename AS left_name, r.filename AS right_name, c.summary, c.created_at
               FROM crosschecks c JOIN documents l ON l.id = c.left_id JOIN documents r ON r.id = c.right_id
               WHERE l.owner_id = %s AND r.owner_id = %s ORDER BY c.created_at DESC LIMIT 50""",
            (owner, owner),
        ).fetchall()


@router.get("/{crosscheck_id}")
def get_crosscheck(owner: Owner, crosscheck_id: uuid.UUID) -> dict:
    with tx() as conn:
        return _load(conn, owner, crosscheck_id)
