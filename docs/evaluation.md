# Evaluation report

Measured on 25 December 2026 through the real API, database and 6 worker processes on an Intel Mac with 16 threads.
**Gemini was off** (no key), so these are the results of OCR and rules alone. Raw results, including every single miss:
[`eval/results`](../eval/results).

## In short

| | |
|---|---|
| Field accuracy, unseen synthetic documents | **97.9%** |
| Field accuracy, unseen public invoice images | **97.8%** |
| Wrong or missing values not flagged for review, unseen synthetic | **0** of 38 |
| Readable documents processed (success rate) | **116 of 116**, failure rate 0% |
| Damaged or empty files refused with a reason | 5 of 5 |
| Planted mistakes found | 20 of 20 |
| 1,000-page digital PDF | 5.27 s, 100.0% of fields correct |
| 1,000-page scanned PDF | 129.1 s, 99.1% of fields correct |

**The weak spot is poor scans:** 80.2% of fields. What is lost there is mostly left empty and flagged, not wrong.

## By document type (fresh set)

"Perfect" means every field and every line of the document is right.

| Type | Documents | Perfect | Fields correct | Missing | Wrong | Median time |
|---|---|---|---|---|---|---|
| PDF, digital | 38 | 38 | 100.0% | 0.0% | 0.0% | 0.7 s |
| Scan or photo, good quality | 25 | 25 | 100.0% | 0.0% | 0.0% | 2.33 s |
| Scan or photo, poor quality | 24 | 9 | 80.2% | 17.2% | 2.6% | 12.44 s |
| Excel and CSV | 9 | 9 | 100.0% | 0.0% | 0.0% | 0.04 s |
| Planted mistakes | 20 | 20 | 100.0% | 0.0% | 0.0% | 16.41 s |
| **All** | 116 | 101 | 97.9% | 1.9% | 0.3% | 2.76 s |

The time is measured from the start of processing while 121 files compete for 6 workers, so it includes waiting
for other files. That is why the simple PDFs with planted mistakes seem slow here. All 121 files together took 21.7 s.

## By field

| Field | Fresh | Public | 1,000 scanned pages |
|---|---|---|---|
| Invoice number | 97.8% | 100.0% | 100.0% |
| Date | 98.7% | 100.0% | 99.7% |
| Supplier | 98.2% | 96.2% | 100.0% |
| Customer | 97.8% | 100.0% | 95.4% |
| Currency | 98.2% | not labelled | 100.0% |
| Subtotal | 97.3% | 100.0% | 98.9% |
| Tax | 98.2% | 92.3% | 99.0% |
| Total | 96.9% | 96.2% | 99.6% |
| Line items | 96.0% | 99.0% | 99.2% |

## All datasets

| Dataset | Files read | Fields correct | Missing | Wrong | Wrong and not flagged | Total time |
|---|---|---|---|---|---|---|
| **fresh**: unseen | 116 | 97.9% | 1.9% | 0.3% | 0 | 21.7 s |
| **public-test**: unseen | 26 | 97.8% | 0.0% | 2.2% | 1 | 7.4 s |
| holdout: unseen at first, then used for two fixes | 116 | 97.8% | 1.9% | 0.3% | 1 | 26.8 s |
| synthetic: used for tuning | 116 | 98.2% | 1.0% | 0.8% | 1 | 25.3 s |
| large: 2 files, 2,000 pages, used for one fix | 2 | 99.5% | 0.2% | 0.3% | 0 | 154.4 s |

- **Synthetic sets** (`fresh`, `holdout`, `synthetic`): 121 files with 222 invoices each, different random content. Four page
  layouts as digital PDF, good scan and poor scan (rotation, blur, noise, low resolution), plus Excel, CSV, multi-page
  files, planted mistakes and unreadable files. Made by [`eval/generate.py`](../eval/generate.py).
- **Public set:** the 26 test images of
  [invoices-donut-data-v1](https://huggingface.co/datasets/katanaml-org/invoices-donut-data-v1) (MIT).
- The first run on `synthetic`, before any tuning, gave 93.4%. Part of that gap was a mistake in the generator (missing € signs).

## Errors worth knowing
- **Good and poor scans:** single letters in names (`Harcourt Hotels Lid`), and faint amounts that are left empty.
- **Public set:** of 4 wrong values, the one not flagged is a label error (the label gives a tax ID as the supplier). Another is probably one
  too: the label's total is 1579929.37 where 157929.37 was read.
- **Too many flags:** 2 of 187 fully correct invoices were flagged anyway in the fresh set, both for a misread line amount or unit price.
- **Duplicates:** the flag goes to whichever copy is processed second. In the `synthetic` run that was once the original,
  so it counts as 19 of 20 there although the pair was found.

## How far these numbers can be trusted
- The synthetic documents and the rules have the same author. Real invoices are more varied, so expect lower accuracy.
- The public images all share one layout. One of them was looked at during development.
- Not measured: Gemini's effect, handwriting, other languages, real customer documents.
- Results vary slightly between runs, because the order in which workers finish varies.

## Run it again

```bash
.venv/bin/python -m eval.generate --seed 20261226 --folder fresh     # holdout: 20261225, synthetic: no options
.venv/bin/python -m eval.run fresh
.venv/bin/python -m eval.generate --large                            # about 4 minutes, 400 MB
.venv/bin/python -m eval.run large                                   # about 3 minutes
```

Run one at a time, as they share a database. For the public set, save the dataset's test split as
`eval/data/public/test.parquet`, then run `public-test`. With a Gemini key in `.env`, the same commands measure the full system.
