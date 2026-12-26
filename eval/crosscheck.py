"""Measure cross-verification: python -m eval.crosscheck

One PDF with 200 invoices is compared with the same invoices as a PDF in another layout, a scanned PDF, and an Excel
register. Each copy is shuffled and has 10 changed totals, 5 invoices left out and 5 added.
Uses the same database as eval.run, so don't run both at once. Writes eval/results/crosscheck.json.
"""

import argparse
import json
import random
import time
from multiprocessing import Pool

from app.config import settings

from .generate import _pdf_of_jpegs, _scan_part, make, pdf, register_rows, xlsx
from .run import RESULTS, run

COUNT, CHANGED, LEFT_OUT, ADDED = 200, 10, 5, 5
LAYOUTS = ("classic", "sidebar", "continental")


def build(seed: int) -> tuple[list[tuple[str, bytes, dict]], dict]:
    rng = random.Random(seed)
    base = [make(rng, f"C-{n:04}") for n in range(COUNT)]
    files = [("sent.pdf", pdf(*[(LAYOUTS[n % 3], d) for n, d in enumerate(base)]), {})]
    expected = {}
    for name in ("received.pdf", "received-scan.pdf", "register.xlsx"):
        picked = rng.sample(range(COUNT), CHANGED + LEFT_OUT)
        changed, gone = set(picked[:CHANGED]), set(picked[CHANGED:])
        added = [make(rng, f"N-{n:04}") for n in range(ADDED)]
        copy = [d | {"total": d["total"] + 10} if n in changed else d for n, d in enumerate(base) if n not in gone] + added
        rng.shuffle(copy)
        pages = [(LAYOUTS[(n + 1) % 3], d) for n, d in enumerate(copy)]
        data = (
            xlsx({"Register": register_rows(copy)}) if name.endswith("xlsx")
            else scanned(pages) if "scan" in name
            else pdf(*pages)
        )  # fmt: skip
        files.append((name, data, {}))
        expected[name] = {
            f"C-{n:04}": "mismatch" if n in changed else "left_only" if n in gone else "match" for n in range(COUNT)
        }
        expected[name] |= {d["invoice_number"]: "right_only" for d in added}
    return files, expected


def scanned(pages: list[tuple[str, dict]]) -> bytes:
    with Pool(8) as processes:
        parts = processes.map(_scan_part, [(n, pages[n : n + 25]) for n in range(0, len(pages), 25)], chunksize=1)
    return _pdf_of_jpegs([page for part in parts for page in part])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261227)
    parser.add_argument("--workers", type=int, default=settings.workers)
    args = parser.parse_args()
    files, expected = build(args.seed)

    def measure(name, files, client, workers) -> dict:
        ids = {f: client.post("/api/documents", files=[("files", (f, d))]).json()[0]["document_id"] for f, d, _ in files}
        while client.get("/api/stats").json()["jobs_waiting"]:
            time.sleep(0.5)
        report = {
            "invoices": COUNT,
            "seed": args.seed,
            "gemini": bool(settings.gemini_api_key),
            "groq": bool(settings.groq_api_key),
            "comparisons": {},
        }
        for file, truth in expected.items():
            started = time.perf_counter()
            check = client.post(
                "/api/crosschecks", json={"left_document_id": ids["sent.pdf"], "right_document_id": ids[file]}
            ).json()
            seconds = time.perf_counter() - started
            got, extra = {}, []
            for r in check["results"]:
                number = (r["left"] or r["right"])["invoice_number"]
                if number in truth and number not in got:
                    got[number] = r
                else:
                    extra.append(number)
            wrong = [
                {"invoice": n, "expected": t, "got": got[n]["status"] if n in got else None, "differences": got[n]["differences"] if n in got else []}
                for n, t in truth.items() if n not in got or got[n]["status"] != t
            ]  # fmt: skip
            planted = [n for n, t in truth.items() if t != "match"]
            missed = {w["invoice"] for w in wrong}
            report["comparisons"][file] = {
                "planted": len(planted), "planted_found": sum(n not in missed for n in planted),
                "identical": len(truth) - len(planted), "false_alarms": sum(w["expected"] == "match" for w in wrong),
                "not_in_truth": extra, "seconds": round(seconds, 2), "wrong": wrong,
            }  # fmt: skip
        RESULTS.mkdir(exist_ok=True)
        (RESULTS / "crosscheck.json").write_text(json.dumps(report, indent=1))
        return report

    for file, c in run("crosscheck", files, args.workers, measure)["comparisons"].items():
        print(
            f"{file:20} planted {c['planted_found']}/{c['planted']}  false alarms {c['false_alarms']}/{c['identical']}  {c['seconds']} s"
        )
        for w in c["wrong"]:
            print(
                "   ",
                w["invoice"],
                w["expected"],
                "->",
                w["got"],
                [(d["field"], d["left"], d["right"]) for d in w["differences"]],
            )


if __name__ == "__main__":
    main()
