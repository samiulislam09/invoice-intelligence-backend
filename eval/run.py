"""Measure the system on labelled documents, through the real API and worker processes.

  python -m eval.run synthetic | holdout | fresh | unseen | public-dev | public-test | receipts-dev | receipts-test | receipts-final | large

Uses its own database (docintel_eval) and data folder. Writes eval/results/<name>.json.
"""

import argparse
import datetime as dt
import hashlib
import io
import json
import multiprocessing as mp
import platform
import random
import re
import secrets
import statistics
import tempfile
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import psycopg

from app.config import settings
from app.extract.values import parse_amount
from app.validate import number_key, supplier_key

HERE = Path(__file__).parent
DATA, RESULTS = HERE / "data", HERE / "results"
FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total"]
KEY = "eval-key-0123456789"


# ---------------------------------------------------------------- datasets


def load_synthetic(name: str = "synthetic") -> list[tuple[str, bytes, dict]]:
    folder = DATA / name
    return [(x["file"], (folder / x["file"]).read_bytes(), x) for x in json.loads((folder / "labels.json").read_text())]


def load_public(split: str) -> list[tuple[str, bytes, dict]]:
    """katanaml-org/invoices-donut-data-v1 (MIT). Labels hold name and address together and lack some parts."""
    import pyarrow.parquet as pq

    out = []
    for n, row in enumerate(pq.read_table(DATA / "public" / f"{split}.parquet").to_pylist()):
        truth = json.loads(row["ground_truth"])["gt_parse"]
        header, summary = truth.get("header") or {}, truth.get("summary") or {}
        amount = {k: parse_amount(str(v), True) for k, v in summary.items()}
        month, day, year = (header.get("invoice_date") or "0/0/0").split("/")
        invoice = {
            "invoice_number": header.get("invoice_no"), "invoice_date": f"{year}-{month}-{day}" if year != "0" else None,
            "supplier_name": header.get("seller"), "customer_name": header.get("client"), "currency": None,
            "subtotal": amount.get("total_net_worth"), "tax": amount.get("total_vat"), "total": amount.get("total_gross_worth"),
        }  # fmt: skip
        items = [{"description": i.get("item_desc"), "quantity": parse_amount(str(i.get("item_qty", "")), True),
                  "unit_price": parse_amount(str(i.get("item_net_price", "")), True),
                  "amount": parse_amount(str(i.get("item_net_worth", "")), True)} for i in truth.get("items") or []]  # fmt: skip
        label = {"unlabelled": [f for f in FIELDS if invoice[f] is None], "name_with_address": True}
        if not items or any(i["amount"] is None for i in items):
            label["unlabelled"].append("items")
        out.append((f"public-{split}-{n:02}.jpg", _image(row["image"]["bytes"]),
                    label | {"group": "Public invoices", "invoices": [invoice | {"items": items}], "expect_failure": False, "expected_codes": []}))  # fmt: skip
    return out


def load_receipts(part: str) -> list[tuple[str, bytes, dict]]:
    """100 of the 361 test receipts of SROIE (ICDAR 2019), as packaged by jsdnrs/ICDAR2019-SROIE.

    `dev` was used to improve the rules. `test` checked the first round, `final` the second: neither was used for tuning.
    Only company, date and total are labelled.
    """
    import pyarrow.parquet as pq

    rows = {
        hashlib.sha256(r["image"]["bytes"]).hexdigest(): r for r in pq.read_table(DATA / "sroie" / "test.parquet").to_pylist()
    }
    names = sorted(rows)
    random.Random(20261229).shuffle(names)
    out = []
    start = {"dev": 0, "test": 100, "final": 200}[part]
    for name in names[start : start + 100]:
        truth = rows[name]["entities"]
        invoice = dict.fromkeys(FIELDS) | {
            "invoice_date": _day_first(truth["date"]), "supplier_name": truth["company"], "total": _plain_amount(truth["total"]),
        }  # fmt: skip
        label = {"unlabelled": [f for f in FIELDS if invoice[f] is None] + ["items"], "group": "Receipts from shops"}
        out.append((f"{rows[name]['key']}.jpg", rows[name]["image"]["bytes"],
                    label | {"invoices": [invoice | {"items": []}], "expect_failure": False, "expected_codes": []}))  # fmt: skip
    return out


def _plain_amount(text: str | None) -> Decimal | None:
    """Not read with the app's own parser, so that a gap there can't hide a miss."""
    m = re.fullmatch(r"\D*?(-?\d+(?:\.\d+)?)\D*", (text or "").replace(",", ""))
    return Decimal(m[1]) if m else None


def _day_first(text: str | None) -> str | None:
    """The receipts are from Malaysia, so 03/04/2018 is 3 April."""
    text = re.sub(r"\s*([-/.])\s*", r"\1", (text or "").strip().upper())
    for form in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%d.%m.%y", "%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%d%m%Y",
                 "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d-%b-%y", "%d/%b/%Y", "%d %b %y", "%b %d, %Y", "%b %d,%Y", "%d%b%Y"):  # fmt: skip
        try:
            return dt.datetime.strptime(text, form).date().isoformat()
        except ValueError:
            pass
    return None


def _image(data: bytes) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.open(io.BytesIO(data)).convert("RGB").save(out, "JPEG", quality=92)
    return out.getvalue()


def load_large() -> list[tuple[str, bytes, dict]]:
    labels = json.loads((DATA / "large" / "labels.json").read_text())
    return [(f"{kind}-1000-pages.pdf", (DATA / "large" / f"{kind}-1000-pages.pdf").read_bytes(),
             {"group": f"1,000 pages, {kind}", "invoices": labels, "expect_failure": False, "expected_codes": []})
            for kind in ("digital", "scanned")]  # fmt: skip


# ---------------------------------------------------------------- scoring


def _name(text: str | None) -> str:
    return re.sub(r"\W", "", (text or "").lower())


def same(field: str, truth, got, label: dict) -> bool:
    if truth is None or got is None:
        return truth is None and got is None
    if field in ("subtotal", "tax", "total"):
        return Decimal(str(truth)) == Decimal(got)
    if field in ("supplier_name", "customer_name"):
        if label.get("name_with_address"):
            return len(_name(got)) >= 3 and _name(truth).startswith(_name(got))
        return supplier_key(truth) == supplier_key(got)
    if field == "invoice_number":
        return number_key(str(truth)) == number_key(got)
    return str(truth) == str(got)


def pair_up(truth: list[dict], got: list[dict]) -> list[tuple[dict, dict | None]]:
    """By invoice number, then in order, so a misread number costs one field and not the whole invoice."""
    left = list(got)
    pairs: list = [None] * len(truth)
    for n, t in enumerate(truth):
        hit = next(
            (g for g in left if t["invoice_number"] and same("invoice_number", t["invoice_number"], g["invoice_number"], {})),
            None,
        )
        if hit:
            left.remove(hit)
            pairs[n] = (t, hit)
    for n, t in enumerate(truth):
        if pairs[n] is None:
            pairs[n] = (t, left.pop(0) if left else None)
    return pairs


def score(label: dict, document: dict | None, got: list[dict], tally: dict, misses: list) -> bool:
    """Adds to the tally. True when every labelled field of every invoice is right."""
    perfect = len(got) == len(label["invoices"])
    skip = label.get("unlabelled", [])
    for truth, found in pair_up(label["invoices"], got):
        flagged = bool(found and found["status"] == "needs_review")
        for field in FIELDS:
            if field in skip:
                continue
            value = found[field] if found else None
            right = same(field, truth[field], value, label)
            outcome = "correct" if right else "missing" if value is None else "wrong"
            tally[field][outcome] += 1
            if outcome == "wrong":
                tally["_wrong"]["flagged" if flagged else "silent"] += 1
            elif outcome == "missing":
                tally["_missing"]["flagged" if flagged else "silent"] += 1
            if not right:
                perfect = False
                misses.append(
                    {"file": label["name"], "field": field, "expected": str(truth[field]), "got": value, "flagged": flagged}
                )
        if truth["items"] and "items" not in skip:
            expected = [str(Decimal(str(i["amount"])).quantize(Decimal("0.01"))) for i in truth["items"]]
            actual = [i["amount"] for i in found["line_items"]] if found else []
            hits = len(expected) - len(_minus(expected, actual))
            tally["line_items"]["correct"] += hits
            tally["line_items"]["missing"] += len(expected) - hits
            tally["line_items"]["wrong"] += len(_minus(actual, expected))
            if expected != actual:
                perfect = False
                misses.append(
                    {"file": label["name"], "field": "line_items", "expected": expected, "got": actual, "flagged": flagged}
                )
    return perfect


def _minus(a: list, b: list) -> list:
    rest = list(b)
    out = []
    for x in a:
        if x in rest:
            rest.remove(x)
        else:
            out.append(x)
    return out


# ---------------------------------------------------------------- run


def run(name: str, files: list[tuple[str, bytes, dict]], workers: int, measure=None) -> dict:
    base = settings.database_url.rsplit("/", 1)[0]
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS docintel_eval WITH (FORCE)")
        conn.execute("CREATE DATABASE docintel_eval")
    with tempfile.TemporaryDirectory(prefix="docintel-eval-") as folder:
        real = settings.data_dir.resolve()
        for part in ("tessdata", "models"):
            (Path(folder) / part).symlink_to(real / part)
        env = {"DATABASE_URL": f"{base}/docintel_eval", "DATA_DIR": folder, "API_KEY": KEY}
        import os

        os.environ.update(env)
        settings.database_url, settings.data_dir, settings.api_key = env["DATABASE_URL"], Path(folder), KEY
        from fastapi.testclient import TestClient

        from app.db import migrate
        from app.main import app
        from app.worker import work

        migrate()
        ctx = mp.get_context("spawn")
        stop = ctx.Event()
        processes = [ctx.Process(target=work, args=(stop,)) for _ in range(workers)]
        for p in processes:
            p.start()
        try:
            with TestClient(app, headers={"X-API-Key": KEY}) as client:
                account = {"email": "eval@example.com", "password": secrets.token_urlsafe(16)}
                token = client.post("/api/auth/signup", json=account).json()["token"]
                client.headers["Authorization"] = f"Bearer {token}"
                return (measure or measure_extraction)(name, files, client, workers)
        finally:
            stop.set()
            for p in processes:
                p.join(30)


def measure_extraction(name: str, files: list, client, workers: int) -> dict:
    time.sleep(5)  # let the workers finish starting, so start-up is not counted
    ids = {}
    started = time.perf_counter()
    for i in range(0, len(files), 25):
        batch = files[i : i + 25]
        for (file, _, _), r in zip(
            batch, client.post("/api/documents", files=[("files", f[:2]) for f in batch]).json(), strict=True
        ):
            ids[file] = r
    uploaded = time.perf_counter() - started
    while (stats := client.get("/api/stats").json())["jobs_waiting"]:
        done = sum(v for k, v in stats["documents"].items() if k not in ("queued", "processing"))
        print(
            f"\r{time.perf_counter() - started:5.0f} s  {done}/{len(files)} documents, {stats['jobs_waiting']} jobs left ",
            end="",
            flush=True,
        )
        time.sleep(0.5)
    everything = time.perf_counter() - started
    print()

    groups: dict = defaultdict(lambda: {"documents": 0, "read": 0, "perfect": 0, "invoices": 0, "pages": 0, "seconds": [],
                                        "tally": defaultdict(lambda: defaultdict(int))})  # fmt: skip
    misses: list = []
    planted = {"expected": 0, "found": 0}
    false_flags = clean = refused = should_fail = unexpected = 0
    for file, _, label in files:
        label["name"] = file
        r = ids[file]
        document = client.get(f"/api/documents/{r['document_id']}").json() if r["document_id"] else None
        read = bool(document and document["status"] in ("completed", "needs_review"))
        if label["expect_failure"]:
            should_fail += 1
            refused += not read
            continue
        unexpected += not read
        got = []
        while document and len(got) < document["invoice_count"]:
            got += client.get(f"/api/documents/{document['id']}/result", params={"limit": 500, "offset": len(got)}).json()[
                "invoices"
            ]
        g = groups[label["group"]]
        g["documents"] += 1
        g["read"] += read
        g["invoices"] += len(label["invoices"])
        g["pages"] += (document or {}).get("page_count") or 0
        if document and document["processing_seconds"] is not None:
            g["seconds"].append(document["processing_seconds"])
        perfect = score(label, document, got, g["tally"], misses)
        g["perfect"] += perfect
        codes = {i["code"] for x in got for i in x["issues"]}
        for code in label["expected_codes"]:
            planted["expected"] += 1
            planted["found"] += code in codes
        if not label["expected_codes"] and perfect:
            for x in got:
                clean += 1
                false_flags += x["status"] == "needs_review"
                if x["status"] == "needs_review":
                    misses.append({"file": file, "field": "false flag", "got": [i["message"] for i in x["issues"]]})
    report = {
        "name": name, "documents": len(files), "workers": workers, "gemini": settings.gemini_model if settings.gemini_api_key else False,
        "groq": settings.groq_model if settings.groq_api_key else False,
        "machine": f"{platform.system()} {platform.machine()}, {mp.cpu_count()} threads",
        "dataset_sha256": hashlib.sha256(b"".join(hashlib.sha256(d).digest() for _, d, _ in files)).hexdigest()[:16],
        "upload_seconds": round(uploaded, 2), "seconds_until_everything_done": round(everything, 1),
        "unexpected_failures": unexpected, "unreadable_files": should_fail, "unreadable_files_refused": refused,
        "planted_mistakes": planted, "correct_invoices": clean, "correct_invoices_flagged": false_flags,
        "groups": {k: summary(v) for k, v in groups.items()},
        "all": summary(total(groups.values())), "misses": misses,
    }  # fmt: skip
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(report, indent=1))
    return report


def total(groups) -> dict:
    out: dict = {
        "documents": 0,
        "read": 0,
        "perfect": 0,
        "invoices": 0,
        "pages": 0,
        "seconds": [],
        "tally": defaultdict(lambda: defaultdict(int)),
    }
    for g in groups:
        for k in ("documents", "read", "perfect", "invoices", "pages", "seconds"):
            out[k] = out[k] + g[k]
        for field, counts in g["tally"].items():
            for k, n in counts.items():
                out["tally"][field][k] += n
    return out


def summary(g: dict) -> dict:
    fields = {}
    for field in [*FIELDS, "line_items"]:
        c = g["tally"].get(field)
        if c:
            n = c["correct"] + c["missing"] + (c["wrong"] if field != "line_items" else 0)
            fields[field] = {
                "accuracy": round(c["correct"] / n, 4),
                "correct": c["correct"],
                "missing": c["missing"],
                "wrong": c["wrong"],
                "of": n,
            }
    header = [v for k, v in fields.items() if k != "line_items"]
    n = sum(v["of"] for v in header) or 1
    seconds = sorted(g["seconds"])
    return {
        **{k: g[k] for k in ("documents", "read", "perfect", "invoices", "pages")},
        "field_accuracy": round(sum(v["correct"] for v in header) / n, 4),
        "missing_rate": round(sum(v["missing"] for v in header) / n, 4), "wrong_rate": round(sum(v["wrong"] for v in header) / n, 4),
        "wrong_values_flagged": g["tally"]["_wrong"]["flagged"], "wrong_values_not_flagged": g["tally"]["_wrong"]["silent"],
        "missing_values_not_flagged": g["tally"]["_missing"]["silent"],
        "fields": fields,
        "seconds_median": round(statistics.median(seconds), 2) if seconds else None,
        "seconds_max": round(seconds[-1], 2) if seconds else None,
    }  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "dataset",
        choices=[
            "synthetic",
            "holdout",
            "fresh",
            "unseen",
            "public-dev",
            "public-test",
            "receipts-dev",
            "receipts-test",
            "receipts-final",
            "large",
        ],
    )
    parser.add_argument("--workers", type=int, default=settings.workers)
    parser.add_argument("--name")
    args = parser.parse_args()
    files = {"synthetic": load_synthetic, "large": load_large,
        "holdout": lambda: load_synthetic("holdout"), "fresh": lambda: load_synthetic("fresh"), "unseen": lambda: load_synthetic("unseen"), "public-dev": lambda: load_public("validation"),
             "public-test": lambda: load_public("test"), "receipts-dev": lambda: load_receipts("dev"), "receipts-test": lambda: load_receipts("test"), "receipts-final": lambda: load_receipts("final")}[args.dataset]()  # fmt: skip
    report = run(args.name or args.dataset, files, args.workers)
    print(f"{'group':34} docs  read  perfect  fields  missing  wrong(not flagged)  median s")
    for name, g in [*report["groups"].items(), ("ALL", report["all"])]:
        print(f"{name:34} {g['documents']:4} {g['read']:5} {g['perfect']:8} {g['field_accuracy']:7.1%} {g['missing_rate']:8.1%} "
              f"{g['wrong_rate']:6.1%} ({g['wrong_values_not_flagged']}) {g['seconds_median'] or 0:14}")  # fmt: skip
    print({k: v["accuracy"] for k, v in report["all"]["fields"].items()})
    for key in ("seconds_until_everything_done", "unexpected_failures", "unreadable_files", "unreadable_files_refused", "planted_mistakes",
                "correct_invoices", "correct_invoices_flagged"):  # fmt: skip
        print(f"{key}: {report[key]}")


if __name__ == "__main__":
    main()
