import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Response, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, StreamingResponse

from .. import jobs
from ..config import settings
from ..db import log_event, tx
from ..pipeline import ROWS_PER_PAGE, SHEETS, file_path
from ..reading.detect import detect_kind
from ..reading.errors import UnreadableFile
from ..reading.pdf import render_page
from ..store import duplicate_keys, recheck_flagged_duplicates
from .invoices import invoice_json
from .schemas import UploadResult
from .security import Owner, TicketOwner, upload_ticket

router = APIRouter(prefix="/documents", tags=["documents"])
direct = APIRouter(tags=["documents"])  # without the API key: called by browsers
Status = Literal["queued", "processing", "completed", "needs_review", "failed"]

_COLUMNS = """d.id, d.filename, d.kind, d.size_bytes, d.status, d.llm_status, d.page_count, d.pages_done, d.error, d.created_at,
  d.started_at, d.finished_at, extract(epoch FROM d.finished_at - d.started_at)::float AS processing_seconds,
  (SELECT count(*) FROM invoices i WHERE i.document_id = d.id) AS invoice_count,
  (SELECT count(*) FROM invoices i WHERE i.document_id = d.id AND i.status = 'needs_review') AS review_count"""


def _get(conn, owner: uuid.UUID, document_id: uuid.UUID) -> dict:
    row = conn.execute(f"SELECT {_COLUMNS} FROM documents d WHERE d.id = %s AND d.owner_id = %s", (document_id, owner)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found.")
    return row


def _clean_filename(name: str | None) -> str:
    name = re.split(r"[/\\]", name or "")[-1]
    return re.sub(r"[\x00-\x1f\x7f]", "", name).strip()[-200:] or "unnamed"


@router.post("", status_code=202)
def upload_documents(files: list[UploadFile], owner: Owner) -> list[UploadResult]:
    """Accept files and queue them. One bad file does not affect the others."""
    if len(files) > settings.max_files_per_upload:
        raise HTTPException(413, f"Upload at most {settings.max_files_per_upload} files at a time.")
    return [_accept(f, owner) for f in files]


@router.post("/ticket")
def get_upload_ticket(owner: Owner) -> dict:
    """Where the browser should upload to. `url` is empty when it should go through the website."""
    if not settings.public_url or not settings.web_origin:
        return {"url": None, "ticket": None}
    return {"url": f"{settings.public_url.rstrip('/')}/upload", "ticket": upload_ticket(owner)}


@direct.post("/upload", status_code=202)
def upload_directly(owner: TicketOwner, files: list[UploadFile]) -> list[UploadResult]:
    """Like `POST /api/documents`, with a ticket as the bearer token."""
    return upload_documents(files, owner)


def _accept(upload: UploadFile, owner: uuid.UUID) -> UploadResult:
    name = _clean_filename(upload.filename)
    document_id = uuid.uuid4()
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    path = file_path(document_id)
    kept = False
    try:
        digest, size = hashlib.sha256(), 0
        with path.open("wb") as out:
            while chunk := upload.file.read(1 << 20):
                size += len(chunk)
                if size > settings.max_upload_mb * 1_000_000:
                    raise UnreadableFile(f"The file is larger than {settings.max_upload_mb} MB.")
                digest.update(chunk)
                out.write(chunk)
        kind = detect_kind(path, name)
        with tx() as conn:
            row = conn.execute(
                """INSERT INTO documents (id, owner_id, filename, sha256, kind, size_bytes) VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (owner_id, sha256) DO NOTHING RETURNING id""",
                (document_id, owner, name, digest.hexdigest(), kind, size),
            ).fetchone()
            if row is None:
                known = conn.execute(
                    "SELECT id, filename FROM documents WHERE owner_id = %s AND sha256 = %s", (owner, digest.hexdigest())
                ).fetchone()
                message = f"This file was already uploaded as {known['filename']}."
                return UploadResult(filename=name, document_id=known["id"], status="duplicate", message=message)
            jobs.enqueue(conn, document_id, 1, "ingest", priority=1)
            log_event(conn, document_id, "upload", f"Uploaded {name}.")
        kept = True
        return UploadResult(filename=name, document_id=document_id, status="queued")
    except UnreadableFile as e:
        return UploadResult(filename=name, status="rejected", message=str(e))
    finally:
        if not kept:
            path.unlink(missing_ok=True)


@router.get("")
def list_documents(
    owner: Owner,
    status: Annotated[list[Status] | None, Query(description="One or more")] = None,
    q: str = Query("", max_length=200, description="Part of the file name"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict:
    where = "d.owner_id = %(owner)s AND (%(status)s::text[] IS NULL OR d.status = ANY(%(status)s)) AND (%(q)s = '' OR position(lower(%(q)s) in lower(d.filename)) > 0)"
    args = {"owner": owner, "status": status, "q": q.strip(), "limit": limit, "offset": offset}
    with tx() as conn:
        total = conn.execute(f"SELECT count(*) AS n FROM documents d WHERE {where}", args).fetchone()["n"]
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM documents d WHERE {where} ORDER BY d.created_at DESC, d.id LIMIT %(limit)s OFFSET %(offset)s",
            args,
        ).fetchall()
    return {"total": total, "documents": rows}


@router.get("/{document_id}")
def get_document(owner: Owner, document_id: uuid.UUID) -> dict:
    """Status, progress and processing history."""
    with tx() as conn:
        document = _get(conn, owner, document_id)
        events = conn.execute(
            "SELECT stage, message, created_at FROM events WHERE document_id = %s ORDER BY id DESC LIMIT 100", (document_id,)
        ).fetchall()
    return document | {"events": events}


@router.get("/{document_id}/result")
def get_result(
    owner: Owner,
    document_id: uuid.UUID,
    status: Literal["valid", "needs_review", "approved"] | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    """Structured JSON for the invoices in this document."""
    where = "document_id = %(id)s AND (%(status)s::text IS NULL OR status = %(status)s)"
    args = {"id": document_id, "status": status, "limit": limit, "offset": offset}
    with tx() as conn:
        document = _get(conn, owner, document_id)
        total = conn.execute(f"SELECT count(*) AS n FROM invoices WHERE {where}", args).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM invoices WHERE {where} ORDER BY seq LIMIT %(limit)s OFFSET %(offset)s", args
        ).fetchall()
        invoices = invoice_json(conn, rows)
    return {"document": document, "total": total, "invoices": invoices}


@router.get("/{document_id}/export")
def export(owner: Owner, document_id: uuid.UUID) -> StreamingResponse:
    """All invoices of the document as one JSON file, however many there are."""
    with tx() as conn:
        document = _get(conn, owner, document_id)

    def parts():
        yield f'{{"document": {json.dumps(jsonable_encoder(document))}, "invoices": ['
        last = 0
        while True:
            with tx() as conn:
                rows = conn.execute(
                    "SELECT * FROM invoices WHERE document_id = %s AND seq > %s ORDER BY seq LIMIT 500", (document_id, last)
                ).fetchall()
                invoices = invoice_json(conn, rows)
            if not rows:
                break
            yield (", " if last else "") + ", ".join(json.dumps(jsonable_encoder(i)) for i in invoices)
            last = rows[-1]["seq"]
        yield "]}"

    name = quote(Path(document["filename"]).stem + ".json")
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{name}"}
    return StreamingResponse(parts(), media_type="application/json", headers=headers)


@router.get("/{document_id}/pages")
def get_pages(
    owner: Owner, document_id: uuid.UUID, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)
) -> list[dict]:
    """Extracted text. For a spreadsheet, `first_row` is the sheet row that the text starts at."""
    with tx() as conn:
        _get(conn, owner, document_id)
        return conn.execute(
            """SELECT page_no, label, method, text, ocr_confidence, error,
                      CASE WHEN method = 'sheet'
                           THEN (row_number() OVER (PARTITION BY label ORDER BY page_no) - 1) * %s + 1 END AS first_row
               FROM pages WHERE document_id = %s ORDER BY page_no LIMIT %s OFFSET %s""",
            (ROWS_PER_PAGE, document_id, limit, offset),
        ).fetchall()


@router.get("/{document_id}/pages/{page_no}/image", response_class=Response)
def get_page_image(owner: Owner, document_id: uuid.UUID, page_no: int) -> Response:
    with tx() as conn:
        document = _get(conn, owner, document_id)
    if document["kind"] in SHEETS or not 1 <= page_no <= (document["page_count"] or 0):
        raise HTTPException(404, "There is no image for this page.")
    try:
        image = render_page(file_path(document_id), document["kind"], page_no)
    except Exception:
        raise HTTPException(422, "This page can't be displayed.") from None
    return Response(image, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/{document_id}/file")
def download(owner: Owner, document_id: uuid.UUID) -> FileResponse:
    with tx() as conn:
        document = _get(conn, owner, document_id)
    path: Path = file_path(document_id)
    if not path.exists():
        raise HTTPException(404, "The stored file is missing.")
    # Always a download: an uploaded file is never rendered by the browser as part of this site.
    return FileResponse(path, filename=document["filename"], media_type="application/octet-stream")


@router.post("/{document_id}/reprocess", status_code=202)
def reprocess(owner: Owner, document_id: uuid.UUID) -> dict:
    """Start again from the stored file. Replaces earlier results, including corrections."""
    with tx() as conn:
        _get(conn, owner, document_id)
        keys = duplicate_keys(conn, document_id)
        row = conn.execute(
            """UPDATE documents SET run = run + 1, status = 'queued', llm_status = 'none', error = NULL, page_count = NULL,
                 pages_done = 0, started_at = NULL, finished_at = NULL WHERE id = %s RETURNING run""",
            (document_id,),
        ).fetchone()
        for table in ("jobs", "pages", "invoices"):
            conn.execute(f"DELETE FROM {table} WHERE document_id = %s", (document_id,))
        recheck_flagged_duplicates(conn, owner, *keys)
        jobs.enqueue(conn, document_id, row["run"], "ingest", priority=1)
        log_event(conn, document_id, "reprocess", "Processing started again.")
        return _get(conn, owner, document_id)


@router.delete("/{document_id}", status_code=204)
def delete_document(owner: Owner, document_id: uuid.UUID) -> None:
    with tx() as conn:
        _get(conn, owner, document_id)
        keys = duplicate_keys(conn, document_id)
        conn.execute("DELETE FROM documents WHERE id = %s", (document_id,))
        recheck_flagged_duplicates(conn, owner, *keys)
    file_path(document_id).unlink(missing_ok=True)
