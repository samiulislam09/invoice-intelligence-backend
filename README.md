# Document Intelligence System

Upload invoices and receipts as PDF (1,000 pages and more), JPG, PNG, TIFF, XLSX, XLS or CSV. The system reads them,
extracts structured data, checks the numbers, flags what a person should look at, and makes everything searchable.
It also cross-verifies two documents: PDF against PDF, or PDF against Excel.

It runs on one machine with free software. Gemini (free tier) is optional and only used for values the rules can't read
with confidence.

![A wrong total is explained, and the value is marked on the page](docs/images/review.png)

**Contents:** [Results](#results) · [What it does](#what-it-does) · [How it works](#how-it-works) · [Set up](#set-up) ·
[API](#api) · [Tests](#tests) · [Project layout](#project-layout) · [Known limits](#known-limits) · [Next steps](#next-steps)

This repository is the backend. The web interface is in
[invoice-intelligence-frontend](https://github.com/samiulislam09/invoice-intelligence-frontend).

## Results

Measured on an Intel Mac with 6 workers. How, on which data, and where it is weak: [evaluation report](docs/evaluation.md).

| | |
|---|---|
| Fields read correctly, unseen synthetic documents | **97.9%** with rules only |
| Same with Gemini, on a newer unseen set | 98.5% without, **99.5%** with |
| Fields read correctly, unseen public invoice images | **97.8%** |
| Real shop receipts (company, date, total), unseen | 67.0% without Gemini, **93.3%** with |
| Readable documents processed | 116 of 116. All 5 damaged files were refused with a reason |
| 1,000-page PDF | 7 s digital, 167 s scanned |
| Cross-check of 200 invoices | 20 of 20 planted differences found, for PDF, scanned PDF and Excel |
| Automated tests | 242 here, 37 in the browser: [results](docs/test-results.md) |

**The weak spots are real shop receipts and poor scans** (82.3% of fields with rules only). Creased, faded receipts from hundreds
of shops are much harder than tidy invoices, so expect to correct some of them by hand.

## What it does

- **Reads** digital PDFs directly, and uses OCR for scans and photos. Handles many pages, many sheets, skewed or noisy images,
  and files that hold several invoices.
- **Extracts** invoice number, date, supplier, customer, currency, subtotal, discount, shipping, tax, total and line items.
  Each value keeps its source, page and confidence.
- **Never invents a value.** What isn't found stays empty. A date such as `03/04/2026` is asked, not guessed.
- **Checks** missing fields, sums, line items, impossible dates and duplicates, and sends doubtful invoices to review.
- **Lets a person decide:** correct, approve or reprocess, with a history of every change.
- **Searches** by exact words, by meaning ("hand protection" finds safety gloves), and with filters.
- **Cross-checks** two documents and lists what differs or is missing.
- **Accounts:** every user sees only their own documents.

| Documents | Cross-check, PDF against Excel |
|---|---|
| ![List of documents with their status](docs/images/documents.png) | ![Differences between a PDF and a spreadsheet](docs/images/compare.png) |

## How it works

```mermaid
flowchart LR
  browser([Browser]) --> web["Next.js"] --> api["FastAPI"]
  api --> pg[("PostgreSQL<br/>data, search, job queue")]
  api --> files[("Files")]
  pg <--> workers["Workers<br/>OCR, rules, checks, embeddings"]
  files --> workers
  workers -. "only unclear invoices" .-> gemini["Gemini"]
```

An upload returns at once. Workers read the pages in parallel batches, extract values with rules, validate them, and ask
Gemini only about gaps. An answer from Gemini is accepted only with a quote from the document. If that quote can be seen only in
the picture, a person has to confirm the value.

A poor scan of one or two pages is read four times with different settings, and the readings vote on each value. Gemini also gets
the picture of such a page. A supplier name you corrected once is suggested the next time it is misread the same way.

| Part | Used here | Why |
|---|---|---|
| API and workers | Python 3.13, FastAPI | The OCR, PDF and spreadsheet libraries are Python |
| Reading | PyMuPDF, Tesseract, OpenCV, openpyxl, xlrd | Free and local |
| Database, search, queue | PostgreSQL 17 with pgvector | One system in place of Redis and a vector database |
| AI | Gemini Flash-Lite, local `bge-small-en-v1.5` embeddings | Free, and only for what the rules can't do |
| Interface | Next.js, TypeScript, shadcn/ui | Its server keeps the API key away from the browser |

More: [architecture, scaling and security](docs/architecture.md) · [database schema](docs/database.md) ·
[design decisions](docs/design.md) · [AI prompts and disclosure](docs/ai-disclosure.md) · [walkthrough script](docs/walkthrough.md) · [hosting](docs/deploy.md)

### Vector search

Searching "hand protection" finds an invoice for "Safety gloves size L", although they share no word. The vector database for
this is **pgvector**, an extension of PostgreSQL.

1. **After extraction,** a worker joins each invoice's item descriptions and supplier into a short text. A small local model
   (`bge-small-en-v1.5`) turns it into 384 numbers that stand for its meaning, stored in `invoices.embedding`.
2. **On a search,** the question is turned into numbers the same way. PostgreSQL returns the closest invoices by cosine
   distance, using an HNSW index. Up to 100 are considered, and those below a similarity of 0.55 are dropped.
3. **"Best match"** (`hybrid`) merges this list with the exact-word results, so invoice numbers still come first.

**Why not a separate vector database?** The vectors sit next to the invoice data, so meaning, filters and the owner check are
one query, and nothing has to be kept in sync. With many millions of invoices, a dedicated one such as Qdrant would be
worth measuring. Code: [`app/search.py`](app/search.py) and `index` in [`app/pipeline.py`](app/pipeline.py).

## Set up

You need [uv](https://docs.astral.sh/uv/), Node 20+, and PostgreSQL 17 with
[pgvector](https://github.com/pgvector/pgvector#installation) installed (it does not have to be running).

```bash
git clone https://github.com/samiulislam09/invoice-intelligence-backend.git
cd invoice-intelligence-backend
./scripts/setup.sh      # packages, OCR and embedding models, .env with random secrets, own database on port 5433
./scripts/dev.sh        # API on http://127.0.0.1:8000 and the workers

# in a second terminal, next to the backend folder
git clone https://github.com/samiulislam09/invoice-intelligence-frontend.git
cd invoice-intelligence-frontend
npm install
cp .env.example .env.local      # set API_KEY to the value in the backend's .env
npm run build && npm start      # http://127.0.0.1:3210
```

The setup creates a separate Postgres cluster in `.data/pg`. An existing Postgres is not touched. If port 5433 is
taken, run `DB_PORT=5434 ./scripts/setup.sh`. If Postgres 17 isn't found, set `PG_BIN` to its `bin` folder. To use your own
database instead, set `DATABASE_URL` in `.env` and run both scripts with `SKIP_LOCAL_DB=1`.

The setup was tested on an Intel Mac. It is also written for Apple Silicon and Linux, but was not run there.

**pgvector on an Intel Mac:** Homebrew has no build for Postgres 17, so build it once:
`git clone --branch v0.8.1 https://github.com/pgvector/pgvector && cd pgvector && make && make install`, with
`PG_CONFIG` pointing at Postgres 17.

**Gemini:** create a free key at [Google AI Studio](https://aistudio.google.com/apikey), put it in `.env` as
`GEMINI_API_KEY`, and restart. Google may use free-tier content to improve its products, so don't send confidential
documents. Set `LLM_REQUESTS_PER_MINUTE` and `LLM_REQUESTS_PER_DAY` to the limits AI Studio shows for your account.

**Groq (backup):** create a free key in the [Groq console](https://console.groq.com/keys) and put it in `.env` as
`GROQ_API_KEY`. Groq takes over when Gemini fails or its daily quota is used up, and works alone if there is no Gemini key.
It gets one invoice per request and one request a minute, because its free tier allows few tokens a minute. Raise
`GROQ_REQUESTS_PER_MINUTE` if your [limits](https://console.groq.com/settings/limits) allow more. Its accuracy was not measured:
all results here are with Gemini or without AI.

**Accounts:** every user sees only their own documents. In a database from before there were accounts, the first person
to sign up gets the existing documents.

### Settings

`setup.sh` writes `.env` with random secrets. These are the ones you may want to change. All of them are in
[`app/config.py`](app/config.py).

| Setting | Default | |
|---|---|---|
| `GEMINI_API_KEY` | empty | Turns Gemini on |
| `GROQ_API_KEY` | empty | Turns Groq on as the backup |
| `WORKERS` | 6 | Worker processes. More is faster, up to the number of cores |
| `ALLOW_SIGNUP` | true | `false` stops new accounts |
| `MAX_UPLOAD_MB`, `MAX_PAGES` | 500, 5000 | Limits per file |
| `REVIEW_CONFIDENCE` | 0.7 | Values below this are flagged for review |

### Try it

```bash
.venv/bin/python -m eval.generate      # 121 sample files in eval/data/synthetic
```

Sign up at http://127.0.0.1:3210 and drop in a few, such as `wrong-total-0.pdf`, `no-number-0.pdf`,
`register-two-sheets.xlsx` and `corrupt.pdf`.

## API

Interactive documentation is at `http://127.0.0.1:8000/docs`. Every `/api` request needs two headers:
`X-API-Key` with the key from `.env`, and `Authorization: Bearer <token>`. The token comes from signing up or logging in:

```bash
KEY=$(sed -n 's/^API_KEY=//p' .env)
curl -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"email": "me@example.com", "password": "a few words together"}' http://127.0.0.1:8000/api/auth/signup
```

| Request | Purpose |
|---|---|
| `POST /api/auth/signup`, `/login`, `/logout` | Accounts. `GET /api/auth/me` shows who is logged in |
| `POST /api/documents` | Upload one or more files (form field `files`). Returns at once, work continues in the background |
| `GET /api/documents` | List, with `status` (can be repeated), `q`, `limit`, `offset` |
| `GET /api/documents/{id}` | Status, progress and processing history |
| `GET /api/documents/{id}/result` | Extracted invoices as JSON, up to 500 at a time |
| `GET /api/documents/{id}/export` | All invoices of the document in one JSON file |
| `GET /api/documents/{id}/pages` | Extracted text. `/pages/{n}/image` shows a page |
| `POST /api/documents/{id}/reprocess` | Process again, for example after a failure |
| `DELETE /api/documents/{id}` | Delete the file and its results |
| `GET /api/documents/{id}/file` | Download the original |
| `GET /api/invoices` | Invoices of all documents, for example `?status=needs_review` |
| `PATCH /api/invoices/{id}` | Correct values. The invoice is validated again and old values are kept |
| `POST /api/invoices/{id}/approve` | Accept an invoice as it is |
| `GET /api/search` | `mode` = `hybrid`, `keyword` or `semantic`, plus filters for supplier, customer, date, total, currency, status, type |
| `POST /api/crosschecks` | Compare two documents: `{"left_document_id", "right_document_id"}`. `GET` lists earlier checks |
| `GET /api/stats`, `GET /health` | Number of documents by status; whether the API is up |

Example result (shortened):

```json
{
  "invoice_number": "INV-2041", "invoice_date": "2026-03-14", "supplier_name": "Northwind Supplies Ltd",
  "customer_name": "Acme Retail Inc", "currency": "GBP", "subtotal": "200.00", "tax": "20.00", "total": "220.00",
  "line_items": [{"description": "Pipe clamp", "quantity": "40.0000", "unit_price": "0.7500", "amount": "30.00"}],
  "status": "valid", "issues": [],
  "evidence": {"total": {"confidence": 0.97, "source": "rule", "page": 1, "raw": "Total £220.00", "bbox": [0.8, 0.48, 0.88, 0.49]}}
}
```

A value that isn't in the document is `null` and listed in `issues`. It is never guessed.

## Tests

```bash
.venv/bin/python -m pytest -n 6        # reading, OCR, spreadsheets, extraction, validation, API, search, failures: about 35 s

.venv/bin/python -m eval.generate --seed 20261226 --folder fresh
.venv/bin/python -m eval.run fresh     # accuracy and speed on labelled documents
```

The database must be running (`./scripts/db.sh start`). The tests create their own temporary databases. The browser tests,
`npm run test:e2e` in the frontend, run the whole system through [`tests/e2e_server.py`](tests/e2e_server.py).

## Project layout

```
app/
  api/          routes, accounts, request checks
  reading/      files to text: PDF, OCR, spreadsheets
  extract/      text to values: rules, spreadsheets, Gemini and its prompt
  validate.py   checks and duplicates      crosscheck.py  comparing two documents
  pipeline.py   steps of a job             jobs.py, worker.py  queue and workers
  search.py     words, meaning, filters    schema.sql  database
eval/           sample generator, measurements and their raw results
tests/          automated tests
docs/           architecture, database, evaluation, AI disclosure
scripts/        setup, start, database
```

## Known limits
- Creased or faded shop receipts need Gemini: 67.0% of fields without it, 93.3% with it. Most of them still go to review.
- English OCR and English labels only. Handwriting is not supported.
- The rules know common invoice layouts. Unusual ones depend on Gemini or on a person.
- Accounts have no email check, no reset by email and no roles. To set a new password: `.venv/bin/python -m app.accounts EMAIL`.
  To stop new sign-ups, put `ALLOW_SIGNUP=false` in `.env`. See [security](docs/architecture.md#security).

## Next steps
Ideas to get closer to 100%. None of them is built or measured yet.
1. **Tune on the company's own documents:** a few hundred real invoices with the right answers show which mistakes matter.
2. **Compare two AI models:** accept a value when both read the same, ask a person when they differ. This should also reduce reviews.
3. **Match suppliers against the company's supplier list,** so that a misread name such as "Wesigate" is corrected.
4. **Ask for a better photo at upload** when a picture is too blurry to read.
