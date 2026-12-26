"""What each job does. ingest -> pages (in parallel) -> extract -> enrich (only if needed).
index runs last and only adds semantic search."""

import logging
from pathlib import Path

from . import jobs
from .config import settings
from .db import log_event, tx
from .extract import llm
from .extract.rules import Page, extract_document
from .extract.sheets import extract_sheet
from .extract.types import Invoice
from .extract.vote import vote
from .reading.errors import UnreadableFile
from .reading.layout import PageLayout, pack_rows, unpack_rows
from .reading.ocr import UNSURE
from .reading.pdf import count_pages, read_pages, render_page
from .reading.sheets import read_sheets
from .search import embed_passages
from .store import (
    check_invoice,
    corrected_suppliers,
    insert_invoice,
    load_invoice,
    refresh_document_status,
    suggest_supplier,
    write_invoice,
)
from .validate import is_receipt

log = logging.getLogger("docintel")
SHEETS = ("xlsx", "xls", "csv")
ROWS_PER_PAGE = 500
MAX_PAGES_FOR_IMAGES = 2
MAX_PAGES_TO_READ_AGAIN = 2
EMBED_BATCH = 100


def file_path(document_id) -> Path:
    return settings.files_dir / str(document_id)


def run_job(job: dict) -> None:
    """Run one claimed job. Failures are recorded on the job and the document."""
    if job["attempts"] > settings.job_max_attempts:
        _give_up(job, job["error"] or "The worker stopped unexpectedly while processing this part.")
        return
    try:
        HANDLERS[job["type"]](job)
    except jobs.StaleJob:
        pass
    except UnreadableFile as e:
        _give_up(job, str(e))
    except Exception as e:
        log.exception("job %s (%s) failed", job["id"], job["type"])
        if job["attempts"] >= settings.job_max_attempts:
            _give_up(job, f"Unexpected error: {type(e).__name__}")
        else:
            jobs.retry(job, 2 ** job["attempts"], type(e).__name__)


def _give_up(job: dict, message: str) -> None:
    try:
        with tx() as conn:
            jobs.finish(conn, job, "failed", message)
            document_id = job["document_id"]
            log_event(conn, document_id, job["type"], message)
            if job["type"] == "pages":
                # Lose these pages, not the whole document.
                first, last = job["payload"]["first"], job["payload"]["last"]
                rows = [(document_id, n, None, "failed", "", None, None, message, None) for n in range(first, last + 1)]
                _store_pages(conn, job, rows)
            elif job["type"] == "enrich":
                conn.execute("UPDATE documents SET llm_status = 'failed' WHERE id = %s", (document_id,))
            elif job["type"] in ("ingest", "extract"):
                conn.execute(
                    "UPDATE documents SET status = 'failed', error = %s, finished_at = now() WHERE id = %s",
                    (message, document_id),
                )
    except jobs.StaleJob:
        pass


def _document(conn, job: dict) -> dict:
    row = conn.execute("SELECT * FROM documents WHERE id = %s", (job["document_id"],)).fetchone()
    if not row or row["run"] != job["run"]:
        raise jobs.StaleJob
    return row


def _store_pages(conn, job: dict, rows: list[tuple]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO pages (document_id, page_no, label, method, text, layout, ocr_confidence, error, other_layouts)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            rows,
        )
    d = conn.execute(
        "UPDATE documents SET pages_done = pages_done + %s WHERE id = %s RETURNING pages_done, page_count",
        (len(rows), job["document_id"]),
    ).fetchone()
    if d["pages_done"] >= d["page_count"]:
        jobs.enqueue(conn, job["document_id"], job["run"], "extract", priority=2)


def ingest(job: dict) -> None:
    with tx() as conn:
        document = _document(conn, job)
        conn.execute("UPDATE documents SET status = 'processing', started_at = now() WHERE id = %s", (document["id"],))
    path, kind = file_path(document["id"]), document["kind"]

    if kind in SHEETS:
        rows, number = [], 0
        for name, cells in read_sheets(path, kind, settings.max_sheet_rows):
            for start in range(0, len(cells), ROWS_PER_PAGE):
                chunk = cells[start : start + ROWS_PER_PAGE]
                number += 1
                text = "\n".join("\t".join(" ".join(c.split()) for c in r) for r in chunk)  # one line per row
                rows.append((document["id"], number, name, "sheet", text, pack_rows(chunk), None, None, None))
        with tx() as conn:
            jobs.finish(conn, job)
            conn.execute("UPDATE documents SET page_count = %s WHERE id = %s", (number, document["id"]))
            log_event(conn, document["id"], "ingest", f"Read {len({r[2] for r in rows})} sheet(s).")
            _store_pages(conn, job, rows)
        return

    pages = count_pages(path, kind)
    if pages > settings.max_pages:
        raise UnreadableFile(f"The file has {pages:,} pages. The limit is {settings.max_pages:,}.")
    size = settings.pages_per_job
    priority = 3 if pages <= size else 5  # a 1,000-page file must not hold up a single receipt
    with tx() as conn:
        jobs.finish(conn, job)
        conn.execute("UPDATE documents SET page_count = %s WHERE id = %s", (pages, document["id"]))
        for first in range(1, pages + 1, size):
            payload = {"first": first, "last": min(first + size - 1, pages)}
            jobs.enqueue(conn, document["id"], job["run"], "pages", payload, priority)
        log_event(conn, document["id"], "ingest", f"Found {pages:,} page(s).")


def pages(job: dict) -> None:
    with tx() as conn:
        document = _document(conn, job)
    again = document["page_count"] <= MAX_PAGES_TO_READ_AGAIN
    results = read_pages(file_path(document["id"]), document["kind"], job["payload"]["first"], job["payload"]["last"], again)
    rows = [
        (document["id"], r.page_no, None, r.method, r.layout.text().replace("\x00", "") if r.layout else "",
         r.layout.pack() if r.layout else None, r.ocr_confidence, r.error, [o.pack() for o in r.others] or None)
        for r in results
    ]  # fmt: skip
    with tx() as conn:
        jobs.finish(conn, job)
        _store_pages(conn, job, rows)


def extract(job: dict) -> None:
    with tx() as conn:
        document = _document(conn, job)
        rows = conn.execute(
            "SELECT page_no, label, method, layout, other_layouts FROM pages WHERE document_id = %s ORDER BY page_no",
            (document["id"],),
        ).fetchall()
    failed = [r["page_no"] for r in rows if r["method"] == "failed"]
    if len(failed) == len(rows):
        raise UnreadableFile("None of the pages could be read.")
    invoices = _extract_sheets(rows) if document["kind"] in SHEETS else _extract_pages(rows)
    found = len(invoices)
    if not invoices:
        invoices = [Invoice(1, rows[-1]["page_no"])]  # gives a person something to fill in

    providers = llm.providers()
    with tx() as conn:
        jobs.finish(conn, job)
        conn.execute("DELETE FROM invoices WHERE document_id = %s", (document["id"],))
        unclear = []
        corrected = corrected_suppliers(conn, document["owner_id"])
        for seq, invoice in enumerate(invoices, start=1):
            suggest_supplier(invoice, corrected)
            invoice_id = insert_invoice(conn, document["id"], seq, invoice)
            check_invoice(conn, invoice_id, invoice)
            # A register holds exactly what its cells say; there is nothing for a model to find.
            if document["kind"] not in SHEETS and llm.needs_llm(
                invoice, settings.review_confidence, is_receipt(conn, invoice_id)
            ):
                unclear.append(str(invoice_id))
        error = f"{len(failed)} of {len(rows)} pages could not be read: {_ranges(failed)}." if failed else None
        llm_status = "none" if not unclear else "pending" if providers else "skipped"
        conn.execute(
            "UPDATE documents SET error = %s, llm_status = %s, finished_at = now() WHERE id = %s",
            (error, llm_status, document["id"]),
        )
        status = refresh_document_status(conn, document["id"])
        log_event(conn, document["id"], "extract", f"Found {found} invoice(s). Status: {status.replace('_', ' ')}.")
        if error:
            log_event(conn, document["id"], "extract", error)
        jobs.enqueue(conn, document["id"], job["run"], "index", priority=7)
        if providers:
            _enqueue_enrich(conn, job, unclear, providers[0])
        elif unclear:
            log_event(conn, document["id"], "extract", f"{len(unclear)} invoice(s) were unclear. No Gemini or Groq key is set.")


def _extract_pages(rows: list[dict]) -> list[Invoice]:
    rows = [r for r in rows if r["layout"]]
    invoices = extract_document([Page.of(r["page_no"], PageLayout.unpack(r["layout"])) for r in rows])
    again = max((len(r["other_layouts"] or []) for r in rows), default=0)
    if not again or len(invoices) > 1:
        return invoices
    readings = [invoices]
    for n in range(again):
        pages = [Page.of(r["page_no"], PageLayout.unpack((r["other_layouts"] or {n: r["layout"]})[n])) for r in rows]
        readings.append(extract_document(pages))
    single = [r[0] for r in readings if len(r) == 1]
    return [vote(single)] if len(single) >= 2 else invoices


def _extract_sheets(rows: list[dict]) -> list[Invoice]:
    sheets: dict[str, tuple[list, list]] = {}
    for r in rows:
        cells, starts = sheets.setdefault(r["label"], ([], []))
        starts.append((r["page_no"], len(cells)))
        cells.extend(unpack_rows(r["layout"]))
    return [invoice for name, (cells, starts) in sheets.items() for invoice in extract_sheet(name, cells, starts)]


def _ranges(numbers: list[int]) -> str:
    out: list[list[int]] = []
    for n in numbers:
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    text = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out[:10])
    return text + (" and more" if len(out) > 10 else "")


def _enqueue_enrich(conn, job: dict, invoices: list[str], provider: str) -> None:
    step = llm.batch_size(provider)
    for i in range(0, len(invoices), step):
        payload = {"invoices": invoices[i : i + step], "provider": provider}
        jobs.enqueue(conn, job["document_id"], job["run"], "enrich", payload, 6)


def _fall_back(job: dict, provider: str, reason: str) -> bool:
    """Hand the job over to Groq. False when Groq has no key or is the one that failed."""
    if provider == "groq" or "groq" not in llm.providers():
        return False
    with tx() as conn:
        jobs.finish(conn, job, "failed", reason)
        _enqueue_enrich(conn, job, job["payload"]["invoices"], "groq")
        log_event(conn, job["document_id"], "enrich", f"{reason} Groq takes over.")
    return True


def enrich(job: dict) -> None:
    provider = job["payload"].get("provider", "gemini")
    name = llm.NAMES[provider]
    wait = jobs.reserve_llm_call(provider)
    if wait > 0:
        jobs.retry(job, wait, f"Waiting for the {name} rate limit.", count_attempt=False)
        return
    if wait < 0:
        reason = f"Daily {name} quota used up."
        if _fall_back(job, provider, reason):
            return
        with tx() as conn:
            jobs.finish(conn, job, "failed", reason)
            conn.execute("UPDATE documents SET llm_status = 'skipped' WHERE id = %s", (job["document_id"],))
            log_event(conn, job["document_id"], "enrich", f"{reason} Reprocess tomorrow to try again.")
        return

    requests, images, scanned = [], set(), set()
    with tx() as conn:
        document = _document(conn, job)
        for invoice_id in job["payload"]["invoices"]:
            row = conn.execute("SELECT page_from, page_to FROM invoices WHERE id = %s", (invoice_id,)).fetchone()
            if not row:
                continue
            found = conn.execute(
                """SELECT page_no, text, ocr_confidence, other_layouts FROM pages
                   WHERE document_id = %s AND page_no BETWEEN %s AND %s ORDER BY page_no""",
                (document["id"], row["page_from"], row["page_to"]),
            ).fetchall()
            request = llm.Request(invoice_id, {p["page_no"]: p["text"] for p in found})
            for p in found:
                request.others += [{p["page_no"]: PageLayout.unpack(o).text()} for o in p["other_layouts"] or []]
            if any(p["ocr_confidence"] is not None for p in found):
                scanned.add(invoice_id)
            unsure = [p for p in found if p["ocr_confidence"] is not None and p["ocr_confidence"] < UNSURE]
            if unsure and len(found) <= MAX_PAGES_FOR_IMAGES:
                request.image = render_page(file_path(document["id"]), document["kind"], unsure[0]["page_no"], 1600)
                images.add(invoice_id)
            requests.append(request)
    try:
        answers = llm.ask(requests, provider=provider) if requests else {}
    except llm.LLMError as e:
        if _fall_back(job, provider, str(e)):
            return
        if e.retry_after is not None and job["attempts"] < settings.job_max_attempts:
            jobs.retry(job, e.retry_after, str(e))
        else:
            _give_up(job, str(e))
        return

    with tx() as conn:
        jobs.finish(conn, job)
        filled = 0
        for request in requests:
            answer = answers.get(request.id)
            loaded = load_invoice(conn, request.id)
            if not answer or not loaded:
                continue
            row, invoice = loaded
            edited = conn.execute("SELECT 1 FROM corrections WHERE invoice_id = %s LIMIT 1", (request.id,)).fetchone()
            if edited or row["status"] == "approved":
                continue  # a person already worked on it
            changed = llm.merge(
                invoice,
                answer,
                request.pages,
                settings.review_confidence,
                request.id in images,
                request.id in scanned,
                request.others,
            )
            filled += len(changed)
            write_invoice(conn, request.id, invoice)
            check_invoice(conn, request.id, invoice)
        log_event(conn, document["id"], "enrich", f"{name} checked {len(requests)} invoice(s) and filled {filled} field(s).")
        left = conn.execute(
            "SELECT 1 FROM jobs WHERE document_id = %s AND run = %s AND type = 'enrich' AND status IN ('queued','running')",
            (document["id"], job["run"]),
        ).fetchone()
        if not left:
            conn.execute("UPDATE documents SET llm_status = 'done' WHERE id = %s AND llm_status = 'pending'", (document["id"],))
            jobs.enqueue(conn, document["id"], job["run"], "index", priority=7)
        refresh_document_status(conn, document["id"])


def index(job: dict) -> None:
    """Add embeddings, a batch at a time."""
    with tx() as conn:
        document = _document(conn, job)
        rows = conn.execute(
            # What was bought and from whom. Addresses and payment terms would only blur the meaning.
            """SELECT i.id, i.updated_at, coalesce(
                 (SELECT string_agg(l.description, '; ' ORDER BY l.position) FROM line_items l WHERE l.invoice_id = i.id)
                 || '. Supplier: ' || coalesce(i.supplier_name, 'unknown'), left(i.search_text, 1000)) AS meaning
               FROM invoices i WHERE i.document_id = %s AND i.embedding IS NULL ORDER BY i.seq LIMIT %s""",
            (document["id"], EMBED_BATCH),
        ).fetchall()
    vectors = embed_passages([r["meaning"] for r in rows]) if rows else []
    with tx() as conn:
        jobs.finish(conn, job)
        # An invoice that is being edited is left for the next job. Waiting for it while holding the document is a deadlock.
        free = conn.execute(
            "SELECT id FROM invoices WHERE id = ANY(%s) FOR UPDATE SKIP LOCKED", ([r["id"] for r in rows],)
        ).fetchall()
        free = {r["id"] for r in free}
        for r, vector in zip(rows, vectors, strict=True):
            if r["id"] not in free:
                continue
            # Skipped when the invoice was corrected meanwhile: that queued its own index job.
            conn.execute(
                "UPDATE invoices SET embedding = %s WHERE id = %s AND updated_at = %s", (vector, r["id"], r["updated_at"])
            )
        if len(rows) == EMBED_BATCH or len(free) < len(rows):
            jobs.enqueue(conn, document["id"], job["run"], "index", priority=7)


HANDLERS = {"ingest": ingest, "pages": pages, "extract": extract, "enrich": enrich, "index": index}
