# Document Intelligence System

Upload invoices and receipts as PDF (1,000 pages and more), JPG, PNG, TIFF, XLSX, XLS or CSV. The system reads them,
extracts structured data, checks the numbers, flags what a person should look at, and makes everything searchable.
It also cross-verifies two documents: PDF against PDF, or PDF against Excel.

It runs on one machine with free software. Gemini (free tier) is optional and only used for values the rules can't read
with confidence.

| | |
|---|---|
| [Architecture](docs/architecture.md) | Diagram, processing steps, scaling, security |
| [Database](docs/database.md) | Schema and search |
| [Design decisions](docs/design.md) | Alternatives considered |
| [Evaluation report](docs/evaluation.md) | Measured accuracy, speed and failure rate |
| [Test results](docs/test-results.md) | The automated tests, one by one |
| [AI prompts and disclosure](docs/ai-disclosure.md) | The prompt, its safeguards, and how AI was used to build this |
| [Walkthrough script](docs/walkthrough.md) | For the recording |
| [Frontend](https://github.com/samiulislam09/invoice-intelligence-frontend) | Web interface |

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

**Accounts:** every user sees only their own documents. In a database from before there were accounts, the first person
to sign up gets the existing documents.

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
| `PATCH /api/invoices/{id}` | Correct values. The invoice is validated again and old values are kept |
| `POST /api/invoices/{id}/approve` | Accept an invoice as it is |
| `GET /api/search` | `mode` = `hybrid`, `keyword` or `semantic`, plus filters for supplier, customer, date, total, currency, status, type |
| `POST /api/crosschecks` | Compare two documents: `{"left_document_id", "right_document_id"}` |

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
.venv/bin/python -m pytest -n 4          # OCR, spreadsheets, extraction, validation, API, failures, search
.venv/bin/python -m eval.generate --seed 20261226 --folder fresh
.venv/bin/python -m eval.run fresh     # accuracy and speed on labelled documents
```

Tests need the database to be running (`./scripts/db.sh start`). They create their own temporary databases.
The frontend repository has browser tests that run the whole system, started through `tests/e2e_server.py`.

## Known limits
- English OCR and English labels only. Handwriting is not supported.
- The rules know common invoice layouts. Unusual ones depend on Gemini or on a person.
- Accounts have no email check, no reset by email and no roles. To set a new password: `.venv/bin/python -m app.accounts EMAIL`.
  To stop new sign-ups, put `ALLOW_SIGNUP=false` in `.env`. See [security](docs/architecture.md#security).
