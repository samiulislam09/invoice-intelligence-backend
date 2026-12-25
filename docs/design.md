# Design

## Goal
Process invoices and receipts (PDF up to ~1,000 pages, scans, images, XLSX/XLS/CSV) into validated,
searchable, structured data, for free and fast. Cross-verify any two documents (PDF-PDF, PDF-Excel).
Never invent a value.

## Approaches considered
| Approach | Verdict |
|---|---|
| **Rules first, Gemini free tier for what is left** | **Chosen.** Clear documents never wait on an LLM, and the free quota lasts. |
| Gemini for every document | Simplest, but throughput is capped by the quota and one large PDF could use it up. |
| Local LLM only | Private and unlimited, but slow on an Intel laptop. |

## Decisions
- **Python for API and workers.** OCR, PDF and spreadsheet libraries are Python; one language, no bridge.
- **Postgres for everything:** data, full-text search, vectors (pgvector) and the job queue
  (`FOR UPDATE SKIP LOCKED`). Replaces Redis and a vector database, and a job is queued in the same
  transaction as the data it belongs to.
- **Work is split into page batches** which run in parallel processes and are retried independently.
- **openpyxl, xlrd and csv without pandas.** pandas guesses types, which turns invoice number `00123` into `123`.
- **Next.js with shadcn/ui.** Its server adds the API key, so the browser never has it.
- **Accounts own their documents.** Duplicates, search and cross-checks stay within one account. Sessions are kept in Postgres
  and not in signed tokens, so that logging out really ends them.
- **Embeddings run locally** (`bge-small-en-v1.5`): free, no quota, and documents stay on the machine.
- **Tesseract in-process** (`tesserocr`), only for pages without usable text.
- **Every value carries evidence:** page, raw text, position, source and confidence. LLM values are
  accepted only when their quote is found in the document.
- **Ambiguity is reported, not resolved silently:** `03/04/2026` is flagged instead of guessed.

## Non-goals
Roles and sharing between accounts, handwriting, non-English OCR, and general document types beyond invoices/receipts.
