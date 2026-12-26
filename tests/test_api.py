import json
import threading

import httpx
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import jobs, pipeline
from app.api.security import BodyLimit
from app.config import settings
from app.db import tx
from app.extract import llm

from .conftest import sign_up
from .samples import image_bytes, invoice_image, pdf_bytes, scanned_pdf, text_pdf


def upload(client, *files):
    r = client.post("/api/documents", files=[("files", f) for f in files])
    assert r.status_code == 202, r.text
    return r.json()


def process(client, work, name="a.pdf", data=None):
    (result,) = upload(client, (name, pdf_bytes() if data is None else data))
    work()
    return result["document_id"]


def invoices(client, document_id):
    return client.get(f"/api/documents/{document_id}/result").json()["invoices"]


# ---- access


@pytest.mark.parametrize("key", ["", "wrong"])
def test_requests_need_the_api_key(client, key):
    assert client.get("/api/documents", headers={"X-API-Key": key}).status_code == 401
    assert client.get("/health", headers={"X-API-Key": ""}).status_code == 200


# ---- upload to result


def test_every_format_from_upload_to_result(client, work):
    csv = b"Invoice No,Invoice Date,Supplier,Customer,Currency,Net,VAT,Total\nC-1,2026-01-31,Foo Ltd,Acme,EUR,10.00,2.00,12.00\n"
    results = upload(
        client,
        ("digital.pdf", pdf_bytes({"number": "D-100"})),
        ("scan.pdf", scanned_pdf(invoice_image(number="S-2002"))),
        ("photo.jpg", image_bytes(invoice_image(number="P-3003"), "JPEG", quality=85)),
        ("register.csv", csv),
    )
    assert [r["status"] for r in results] == ["queued"] * 4
    work()
    found = {r["filename"]: invoices(client, r["document_id"])[0] for r in results}
    assert {k: v["invoice_number"] for k, v in found.items()} == {
        "digital.pdf": "D-100", "scan.pdf": "S-2002", "photo.jpg": "P-3003", "register.csv": "C-1"}  # fmt: skip
    pdf = found["digital.pdf"]
    assert pdf["total"] == "220.00" and pdf["invoice_date"] == "2026-03-14" and len(pdf["line_items"]) == 3
    assert pdf["evidence"]["total"]["page"] == 1 and pdf["status"] == "valid"
    listing = client.get("/api/documents", params={"q": "SCAN"}).json()
    assert listing["total"] == 1 and listing["documents"][0]["pages_done"] == 1


def test_excel_files_from_upload_to_result(client, work):
    from eval.generate import xls, xlsx

    rows = [["Invoice No", "Supplier", "Total"], ["E-1", "Foo", 12.5]]
    results = upload(client, ("a.xlsx", xlsx({"S": rows})), ("b.xls", xls([*rows[:1], ["E-2", "Foo", 7]])))
    work()
    assert [invoices(client, r["document_id"])[0]["total"] for r in results] == ["12.50", "7.00"]


def test_progress_and_history(client, work):
    (r,) = upload(client, ("long.pdf", pdf_bytes(*[{"number": f"L-{n}"} for n in range(25)])))
    url = f"/api/documents/{r['document_id']}"
    assert client.get(url).json()["status"] == "queued"
    work(2)  # ingest and the first batch of pages
    half = client.get(url).json()
    assert (half["status"], half["pages_done"], half["page_count"]) == ("processing", 10, 25)
    work()
    done = client.get(url).json()
    assert done["pages_done"] == 25 and done["invoice_count"] == 25
    assert [e["stage"] for e in done["events"]] == ["extract", "ingest", "upload"]


def test_bad_files_do_not_affect_good_ones(client, work):
    results = upload(
        client, ("ok.pdf", pdf_bytes()), ("empty.pdf", b""), ("virus.exe", b"MZ\x00"), ("../../etc/x.pdf", pdf_bytes({}))
    )
    assert [r["status"] for r in results] == ["queued", "rejected", "rejected", "queued"]
    assert results[3]["filename"] == "x.pdf"
    assert results[1]["message"] == "The file is empty."


def test_same_file_is_not_processed_twice(client, work):
    data = pdf_bytes()
    first = process(client, work, data=data)
    (again,) = upload(client, ("copy.pdf", data))
    assert again["status"] == "duplicate" and again["document_id"] == first
    assert work() == 0


def test_upload_size_limit(client, monkeypatch):
    before = set(settings.files_dir.glob("*"))
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    (r,) = upload(client, ("a.pdf", pdf_bytes()))
    assert r["status"] == "rejected" and "larger than" in r["message"]
    assert set(settings.files_dir.glob("*")) == before  # nothing is left behind


@pytest.mark.parametrize("chunked", [False, True])
def test_oversized_request_is_cut_off(chunked):
    app = FastAPI()
    app.add_middleware(BodyLimit, max_bytes=1000)

    @app.post("/")
    def receive(body: dict):
        return "ok"

    body = b'{"a":"' + b"x" * 5000 + b'"}'
    content = iter([body[:600], body[600:]]) if chunked else body
    r = TestClient(app).post("/", content=content, headers={"content-type": "application/json"})
    assert r.status_code == 413


# ---- failures


def test_corrupted_pdf_fails_with_a_reason_and_can_be_reprocessed(client, work):
    document = process(client, work, data=b"%PDF-1.4 broken")
    body = client.get(f"/api/documents/{document}").json()
    assert body["status"] == "failed" and "corrupted" in body["error"]
    pipeline.file_path(document).write_bytes(pdf_bytes())
    assert client.post(f"/api/documents/{document}/reprocess").status_code == 202
    work()
    assert client.get(f"/api/documents/{document}").json()["status"] == "completed"


def test_one_failing_batch_loses_only_its_pages(client, work, monkeypatch):
    real = pipeline.read_pages

    def flaky(path, kind, first, last, again):
        if first == 11:
            raise RuntimeError("boom")
        return real(path, kind, first, last)

    monkeypatch.setattr(pipeline, "read_pages", flaky)
    monkeypatch.setattr(jobs, "retry", _retry_now(jobs.retry))
    document = process(client, work, data=pdf_bytes(*[{"number": f"L-{n}"} for n in range(25)]))
    body = client.get(f"/api/documents/{document}").json()
    assert body["status"] == "needs_review" and body["invoice_count"] == 15
    assert body["error"] == "10 of 25 pages could not be read: 11-20."


def _retry_now(real):
    return lambda job, delay, error, count_attempt=True: real(job, 0, error, count_attempt)


def test_job_of_a_dead_worker_is_taken_over_and_counted_once(client, work):
    (r,) = upload(client, ("a.pdf", pdf_bytes()))
    work(1)
    lost = jobs.claim()  # a worker takes the page job and dies
    assert lost["type"] == "pages" and jobs.claim() is None
    with tx() as conn:
        conn.execute("UPDATE jobs SET lease_until = now() - interval '1 second' WHERE id = %s", (lost["id"],))
    work()
    pipeline.run_job(lost)  # it was only slow and finishes after all
    body = client.get(f"/api/documents/{r['document_id']}").json()
    assert (body["pages_done"], body["invoice_count"]) == (1, 1)


def test_results_of_an_old_run_are_dropped(client, work):
    (r,) = upload(client, ("a.pdf", pdf_bytes()))
    work(1)
    old = jobs.claim()
    client.post(f"/api/documents/{r['document_id']}/reprocess")
    pipeline.run_job(old)
    assert client.get(f"/api/documents/{r['document_id']}").json()["pages_done"] == 0
    work()
    assert client.get(f"/api/documents/{r['document_id']}").json()["status"] == "completed"


# ---- review


def test_duplicate_invoice_is_flagged_and_cleared_when_the_other_is_deleted(client, work):
    first = process(client, work, "one.pdf", pdf_bytes({}))
    second = process(client, work, "two.pdf", pdf_bytes({"customer": "Someone Else"}))
    (inv,) = invoices(client, second)
    assert inv["status"] == "needs_review"
    assert [i["code"] for i in inv["issues"]] == ["duplicate_invoice"] and "one.pdf" in inv["issues"][0]["message"]
    assert client.delete(f"/api/documents/{first}").status_code == 204
    assert client.get(f"/api/documents/{second}").json()["status"] == "completed"
    assert client.get(f"/api/documents/{first}").status_code == 404 and not pipeline.file_path(first).exists()


def test_possible_duplicate_is_cleared_when_the_other_changes_or_is_gone(client, work):
    first = process(client, work, "one.pdf", pdf_bytes({}))
    second = process(client, work, "two.pdf", pdf_bytes({"number": "INV-9999"}))
    (inv,) = invoices(client, second)
    assert [i["code"] for i in inv["issues"]] == ["possible_duplicate"]
    (other,) = invoices(client, first)
    client.patch(f"/api/invoices/{other['id']}", json={"invoice_date": "2026-03-01"})
    assert invoices(client, second)[0]["status"] == "valid"
    client.patch(f"/api/invoices/{other['id']}", json={"invoice_date": "2026-03-14"})
    third = process(client, work, "three.pdf", pdf_bytes({"number": "INV-7777"}))
    for document in (first, second):
        client.delete(f"/api/documents/{document}")
    assert invoices(client, third)[0]["status"] == "valid"


def test_reprocessing_one_of_two_copies_flags_only_one(client, work):
    first = process(client, work, "one.pdf", pdf_bytes({}))
    second = process(client, work, "two.pdf", pdf_bytes({"customer": "Someone Else"}))
    client.post(f"/api/documents/{first}/reprocess")
    work()
    assert sorted(invoices(client, d)[0]["status"] for d in (first, second)) == ["needs_review", "valid"]


def test_export_has_every_invoice(client, work):
    rows = "\n".join(f"E-{n},Foo Ltd,{n}.00" for n in range(1, 1103))
    document = process(client, work, "många.csv", f"Invoice No,Supplier,Total\n{rows}\n".encode())
    r = client.get(f"/api/documents/{document}/export")
    assert r.headers["content-disposition"] == "attachment; filename*=UTF-8''m%C3%A5nga.json"
    body = r.json()
    assert [i["invoice_number"] for i in body["invoices"]] == [f"E-{n}" for n in range(1, 1103)]
    assert body["document"]["id"] == document and body["invoices"][0]["issues"]
    sign_up(client, "two@example.com")
    assert client.get(f"/api/documents/{document}/export").status_code == 404


def test_documents_can_be_listed_by_several_statuses(client, work):
    process(client, work, "good.pdf")
    process(client, work, "bad.pdf", pdf_bytes({"number": "X-1", "total": "999.00"}))
    upload(client, ("waiting.pdf", pdf_bytes({"number": "X-2"})))

    def names(*status):
        return {d["filename"] for d in client.get("/api/documents", params={"status": status}).json()["documents"]}

    assert names("queued", "processing") == {"waiting.pdf"}
    assert names("completed", "needs_review") == {"good.pdf", "bad.pdf"}
    assert names() == {"good.pdf", "bad.pdf", "waiting.pdf"}
    assert client.get("/api/documents", params={"status": "nonsense"}).status_code == 422


def test_register_listing_a_pdf_invoice_is_not_a_duplicate(client, work):
    pdf = process(client, work)
    register = (
        b"Invoice No,Supplier,Total,Invoice Date,Customer,Currency\nINV-2041,Northwind Supplies Ltd,220.00,2026-03-14,Acme,GBP\n"
    )
    sheet = process(client, work, "register.csv", register)
    assert [invoices(client, d)[0]["status"] for d in (pdf, sheet)] == ["valid", "valid"]
    again = process(client, work, "copy.csv", register + b"\n")
    assert invoices(client, again)[0]["issues"][0]["code"] == "duplicate_invoice"


def test_correcting_a_value_revalidates_and_keeps_history(client, work):
    document = process(client, work, data=pdf_bytes({"total": "999.00"}))
    (inv,) = invoices(client, document)
    assert {i["code"] for i in inv["issues"]} == {"total_mismatch"}
    r = client.patch(f"/api/invoices/{inv['id']}", json={"total": "220.00"})
    assert r.status_code == 200 and r.json()["status"] == "valid" and r.json()["evidence"]["total"]["source"] == "manual"
    history = client.get(f"/api/invoices/{inv['id']}").json()["corrections"]
    assert [(h["field"], h["old_value"], h["new_value"]) for h in history] == [("total", "999.00", "220.00")]
    assert client.get(f"/api/documents/{document}").json()["status"] == "completed"


def test_choosing_a_date_reading(client, work):
    (inv,) = invoices(client, process(client, work, data=pdf_bytes({"date": "03/04/2026"})))
    assert inv["invoice_date"] is None and inv["evidence"]["invoice_date"]["options"] == ["2026-04-03", "2026-03-04"]
    fixed = client.patch(f"/api/invoices/{inv['id']}", json={"invoice_date": "2026-04-03"}).json()
    assert fixed["status"] == "valid"


@pytest.mark.parametrize(
    "body", [{"total": "abc"}, {"currency": "euro"}, {"status": "approved"}, {"total": "1.234"}, {"invoice_number": ""}]
)
def test_bad_corrections_are_refused(client, work, body):
    (inv,) = invoices(client, process(client, work))
    assert client.patch(f"/api/invoices/{inv['id']}", json=body).status_code == 422


def test_approve(client, work):
    document = process(client, work, data=pdf_bytes({"total": "999.00"}))
    (inv,) = invoices(client, document)
    assert client.post(f"/api/invoices/{inv['id']}/approve").json()["status"] == "approved"
    assert client.get(f"/api/documents/{document}").json()["status"] == "completed"


# ---- pages and cross-verification


def test_page_text_image_and_download(client, work):
    data = pdf_bytes()
    url = f"/api/documents/{process(client, work, data=data)}"
    assert "INV-2041" in client.get(f"{url}/pages").json()[0]["text"]
    assert client.get(f"{url}/pages/1/image").content.startswith(b"\x89PNG")
    assert client.get(f"{url}/pages/9/image").status_code == 404
    download = client.get(f"{url}/file")
    assert download.content == data and "attachment" in download.headers["content-disposition"]


def test_later_parts_of_a_sheet_keep_their_row_numbers(client, work):
    rows = "".join(f'N-{i},Foo,2026-01-02,"{i}\n",{i}\n' for i in range(2, 604))
    document_id = process(client, work, "long.csv", f"Invoice No,Vendor,Date,Net,Total\n{rows}".encode())
    first, second = client.get(f"/api/documents/{document_id}/pages").json()
    assert (first["first_row"], second["first_row"]) == (1, 501)
    late = client.get(f"/api/documents/{document_id}/result?limit=1&offset=550").json()["invoices"][0]
    raw = late["evidence"]["invoice_number"]["raw"]
    row = int(raw.split(":")[0].split("!A")[1])
    assert late["page_from"] == 2 and second["text"].split("\n")[row - 501].startswith(f"N-{row}\t")


def test_crosscheck_pdf_with_spreadsheet(client, work):
    pdf = process(client, work, data=pdf_bytes({"number": "A-100"}, {"number": "A-200"}))
    csv = b"Invoice No,Supplier,Total\nA-100,Northwind Supplies,220.00\nA-200,Northwind Supplies,230.00\nA-300,Northwind Supplies,1.00\n"
    sheet = process(client, work, "r.csv", csv)
    r = client.post("/api/crosschecks", json={"left_document_id": pdf, "right_document_id": sheet})
    assert r.status_code == 201 and r.json()["summary"] == {"match": 1, "mismatch": 1, "left_only": 0, "right_only": 1}
    assert client.get(f"/api/crosschecks/{r.json()['id']}").json()["results"][0]["differences"][0]["delta"] == "10.00"
    same = client.post("/api/crosschecks", json={"left_document_id": pdf, "right_document_id": pdf})
    assert same.status_code == 422


def test_crosscheck_pdf_with_pdf(client, work):
    """A digital PDF against a scan of the same invoices, in another order, with one changed and one missing."""
    left = process(client, work, "sent.pdf", pdf_bytes({"number": "A-100"}, {"number": "A-200"}, {"number": "A-300"}))
    scans = [invoice_image(dpi=200, number="A-200", total="321.00"), invoice_image(dpi=200, number="A-100")]
    right = process(client, work, "received.pdf", scanned_pdf(*scans))
    r = client.post("/api/crosschecks", json={"left_document_id": left, "right_document_id": right}).json()
    assert r["summary"] == {"match": 1, "mismatch": 1, "left_only": 1, "right_only": 0}
    changed = next(x for x in r["results"] if x["status"] == "mismatch")
    assert changed["left"]["invoice_number"] == "A-200" and changed["differences"][0]["field"] == "total"
    assert next(x for x in r["results"] if x["status"] == "left_only")["left"]["invoice_number"] == "A-300"


# ---- Gemini step


def gemini(monkeypatch, handler):
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    monkeypatch.setattr(jobs, "retry", _retry_now(jobs.retry))
    fake = httpx.Client(transport=httpx.MockTransport(handler))
    real = llm.ask
    monkeypatch.setattr(llm, "ask", lambda requests, provider: real(requests, fake, provider))


def reply(request, **fields):
    prompt = json.loads(request.content)["input"][1]["text"]
    document = {
        "id": prompt.split('"')[1],
        "line_items": [],
        **{k: {"value": v, "quote": q, "page": 1} for k, (v, q) in fields.items()},
    }
    text = json.dumps({"documents": [document]})
    return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}]})


def test_gemini_fills_a_gap(client, work, monkeypatch):
    # "Order ref" is not a label the rules know.
    gemini(monkeypatch, lambda r: reply(r, invoice_number=("ZX-9", "ZX-9"), customer_name=("Invented Corp", "Invented Corp")))
    document = process(client, work, data=pdf_bytes({"number": "", "supplier": "Order ref ZX-9"}))
    (inv,) = invoices(client, document)
    assert inv["invoice_number"] == "ZX-9" and inv["evidence"]["invoice_number"]["source"] == "llm"
    assert inv["customer_name"] == "Acme Retail Inc"
    assert client.get(f"/api/documents/{document}").json()["llm_status"] == "done"


def test_clear_invoices_never_reach_gemini(client, work, monkeypatch):
    gemini(monkeypatch, lambda r: pytest.fail("called"))
    assert client.get(f"/api/documents/{process(client, work)}").json()["llm_status"] == "none"


def test_gemini_outage_keeps_the_rule_results(client, work, monkeypatch):
    gemini(monkeypatch, lambda r: httpx.Response(503))
    document = process(client, work, data=pdf_bytes({"number": ""}))
    body = client.get(f"/api/documents/{document}").json()
    assert body["llm_status"] == "failed" and body["status"] == "needs_review"
    assert invoices(client, document)[0]["total"] == "220.00"


def test_gemini_daily_quota(client, work, monkeypatch):
    gemini(monkeypatch, lambda r: pytest.fail("called"))
    monkeypatch.setattr(settings, "llm_requests_per_day", 0)
    document = process(client, work, data=pdf_bytes({"number": ""}))
    assert client.get(f"/api/documents/{document}").json()["llm_status"] == "skipped"


def with_groq(monkeypatch, on_gemini, on_groq):
    """Both keys are set. Returns the list of hosts that were called."""
    called = []

    def handler(request):
        called.append(request.url.host)
        return on_groq(request) if request.url.host == "api.groq.com" else on_gemini(request)

    gemini(monkeypatch, handler)
    monkeypatch.setattr(settings, "groq_api_key", "g")
    monkeypatch.setattr(settings, "groq_requests_per_minute", 100)
    return called


def groq_reply(request, number="ZX-9"):
    prompt = json.loads(request.content)["messages"][1]["content"][0]["text"]
    found = {"value": number, "quote": number, "page": 1}
    text = json.dumps({"documents": [{"id": prompt.split('"')[1], "line_items": [], "invoice_number": found}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


GEMINI, GROQ = "generativelanguage.googleapis.com", "api.groq.com"
GAP = {"number": "", "supplier": "Order ref ZX-9"}


@pytest.mark.parametrize("status", [400, 429, 503])
def test_groq_takes_over_when_gemini_fails(client, work, monkeypatch, status):
    called = with_groq(monkeypatch, lambda r: httpx.Response(status), groq_reply)
    document = process(client, work, data=pdf_bytes(GAP))
    assert called == [GEMINI, GROQ]
    assert invoices(client, document)[0]["invoice_number"] == "ZX-9"
    assert client.get(f"/api/documents/{document}").json()["llm_status"] == "done"


def test_groq_takes_over_when_the_gemini_quota_is_used_up(client, work, monkeypatch):
    called = with_groq(monkeypatch, lambda r: pytest.fail("called"), groq_reply)
    monkeypatch.setattr(settings, "llm_requests_per_day", 0)
    document = process(client, work, data=pdf_bytes(GAP))
    assert called == [GROQ] and invoices(client, document)[0]["invoice_number"] == "ZX-9"


def test_groq_is_not_called_while_gemini_works(client, work, monkeypatch):
    called = with_groq(monkeypatch, lambda r: reply(r, invoice_number=("ZX-9", "ZX-9")), groq_reply)
    process(client, work, data=pdf_bytes(GAP))
    assert called == [GEMINI]


def test_groq_works_without_a_gemini_key(client, work, monkeypatch):
    called = with_groq(monkeypatch, lambda r: pytest.fail("called"), groq_reply)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    document = process(client, work, data=pdf_bytes(GAP))
    assert called == [GROQ] and invoices(client, document)[0]["invoice_number"] == "ZX-9"


def test_groq_gets_one_invoice_per_request(client, work, monkeypatch):
    called = with_groq(monkeypatch, lambda r: httpx.Response(503), groq_reply)
    monkeypatch.setattr(llm, "needs_llm", lambda *a: True)
    document = process(client, work, data=pdf_bytes({"number": "M-1"}, {"number": "M-2"}, {"number": "M-3"}))
    assert called == [GEMINI, GROQ, GROQ, GROQ]
    assert client.get(f"/api/documents/{document}").json()["llm_status"] == "done"


def test_rule_results_stay_when_both_services_fail(client, work, monkeypatch):
    called = with_groq(monkeypatch, lambda r: httpx.Response(503), lambda r: httpx.Response(503))
    document = process(client, work, data=pdf_bytes({"number": ""}))
    body = client.get(f"/api/documents/{document}").json()
    assert called == [GEMINI, GROQ, GROQ, GROQ]
    assert body["llm_status"] == "failed" and body["status"] == "needs_review"
    assert invoices(client, document)[0]["total"] == "220.00"


def test_each_service_has_its_own_quota(client, monkeypatch):
    monkeypatch.setattr(settings, "llm_requests_per_minute", 1)
    assert jobs.reserve_llm_call("gemini") == 0 and jobs.reserve_llm_call("groq") == 0
    assert jobs.reserve_llm_call("gemini") > 0 and jobs.reserve_llm_call("groq") > 0


def test_gemini_minute_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "llm_requests_per_minute", 2)
    assert [jobs.reserve_llm_call() == 0 for _ in range(3)] == [True, True, False]
    assert 1 <= jobs.reserve_llm_call() <= 60


def test_indexing_does_not_wait_for_an_invoice_that_is_being_edited(client, work):
    """It holds the document meanwhile, which the edit needs too: each would wait for the other."""
    document = process(client, work, "one.pdf", pdf_bytes({}))
    with tx() as conn:
        conn.execute("UPDATE invoices SET embedding = NULL")
        run = conn.execute("SELECT run FROM documents WHERE id = %s", (document,)).fetchone()["run"]
        jobs.enqueue(conn, document, run, "index")
    job = jobs.claim()
    indexing = threading.Thread(target=pipeline.run_job, args=(job,))
    with tx() as edit:
        edit.execute("SELECT 1 FROM invoices FOR UPDATE")
        indexing.start()
        indexing.join(10)
        waited = indexing.is_alive()
    indexing.join(10)
    assert not waited
    work()
    with tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM invoices WHERE embedding IS NULL").fetchone()["n"] == 0


@pytest.mark.parametrize("action", ["correct", "delete"])
def test_a_clash_with_a_worker_asks_to_try_again(client, work, monkeypatch, action):
    document = process(client, work, "one.pdf", pdf_bytes({}))
    (inv,) = invoices(client, document)

    def clash(*_):
        raise psycopg.errors.DeadlockDetected

    monkeypatch.setattr("app.api.invoices.recheck_flagged_duplicates", clash)
    monkeypatch.setattr("app.api.documents.recheck_flagged_duplicates", clash)
    if action == "correct":
        r = client.patch(f"/api/invoices/{inv['id']}", json={"total": "1.00"})
    else:
        r = client.delete(f"/api/documents/{document}")
    assert r.status_code == 409 and "Try again" in r.json()["detail"]
    assert invoices(client, document)[0]["total"] == inv["total"] and pipeline.file_path(document).exists()


def test_a_corrected_supplier_is_suggested_next_time(client, work):
    first = process(client, work, "one.pdf", pdf_bytes({}))
    (inv,) = invoices(client, first)
    client.patch(f"/api/invoices/{inv['id']}", json={"supplier_name": "Northwind Trading"})
    (inv,) = invoices(client, process(client, work, "two.pdf", pdf_bytes({"number": "INV-2"})))
    assert inv["supplier_name"] == "Northwind Trading" and inv["status"] == "needs_review"
    sign_up(client, "two@example.com")
    (inv,) = invoices(client, process(client, work, "one.pdf", pdf_bytes({})))
    assert inv["supplier_name"] == "Northwind Supplies Ltd"  # another user's corrections stay private


def test_a_poor_scan_is_read_again(client, work):
    photo = image_bytes(invoice_image(70, angle=1.5, noise=30))
    document = process(client, work, "poor.png", photo)
    with tx() as conn:
        (page,) = conn.execute("SELECT ocr_confidence, other_layouts FROM pages WHERE document_id = %s", (document,)).fetchall()
    assert page["ocr_confidence"] < 0.9 and len(page["other_layouts"]) == 3
    assert invoices(client, document)[0]["total"] is not None


def test_a_shop_receipt_needs_no_customer(client, work):
    receipt = text_pdf(
        "CORNER SHOP LTD",
        "Receipt No: R-100",
        "Date: 14/03/2026",
        "Tea        1    5.00    5.00",
        "Total   GBP 5.00",
        "Cash    10.00",
        "Change  5.00",
    )
    (inv,) = invoices(client, process(client, work, "till.pdf", receipt))
    (issue,) = [i for i in inv["issues"] if i["field"] == "customer_name"]
    assert issue["severity"] == "info"


def test_a_browser_can_upload_with_a_ticket(client, work, monkeypatch):
    assert client.post("/api/documents/ticket").json() == {"url": None, "ticket": None}  # off unless configured
    monkeypatch.setattr(settings, "public_url", "https://api.example.com")
    monkeypatch.setattr(settings, "web_origin", "https://app.example.com")
    answer = client.post("/api/documents/ticket").json()
    assert answer["url"] == "https://api.example.com/upload"

    browser = TestClient(client.app)  # no API key, no session
    files = [("files", ("a.pdf", pdf_bytes()))]

    def upload_with(ticket):
        return browser.post("/upload", files=files, headers={"Authorization": f"Bearer {ticket}"})

    (result,) = upload_with(answer["ticket"]).json()
    work()
    assert client.get(f"/api/documents/{result['document_id']}").json()["status"] == "completed"
    owner, until, signature = answer["ticket"].split(".")
    later = f"{owner}.{int(until) + 999}.{signature}"
    for bad in (later, f"{owner}.{until}.", "x", "a.b.c", f"{owner}.{until}.é".encode()):
        header = bad if isinstance(bad, bytes) else bad.encode()
        r = browser.post("/upload", files=files, headers={"Authorization": b"Bearer " + header})
        assert r.status_code == 401
    assert browser.post("/upload", files=files).status_code == 401
    assert browser.get("/api/documents", headers={"Authorization": f"Bearer {answer['ticket']}"}).status_code == 401
    monkeypatch.setattr("app.api.security.TICKET_SECONDS", -1)
    assert upload_with(client.post("/api/documents/ticket").json()["ticket"]).status_code == 401
