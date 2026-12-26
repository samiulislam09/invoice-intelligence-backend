# Database

PostgreSQL 17 with pgvector. The schema is [`app/schema.sql`](../app/schema.sql), applied at start-up (idempotent).

```mermaid
erDiagram
  users ||--o{ documents : "owns"
  users ||--o{ sessions : ""
  documents ||--o{ pages : "has"
  documents ||--o{ invoices : "contains"
  documents ||--o{ events : "processing history"
  documents ||--o{ jobs : "work queue"
  invoices ||--o{ line_items : ""
  invoices ||--o{ validation_issues : ""
  invoices ||--o{ corrections : "manual changes"
  documents ||--o{ crosschecks : "left / right"

  users { uuid id PK
    text email UK
    text password_hash "scrypt" }
  sessions { text token_hash PK
    uuid user_id FK
    timestamptz expires_at }
  documents { uuid id PK
    uuid owner_id FK
    text filename
    text sha256 "unique per owner"
    text kind
    text status
    text llm_status
    int page_count
    int pages_done
    int run
    text error }
  pages { bigint id PK
    uuid document_id FK
    int page_no
    text method "digital, ocr, sheet, failed"
    text text
    bytea layout "words with positions"
    bytea[] other_layouts "more readings of a poor scan"
    real ocr_confidence
    tsvector tsv }
  invoices { uuid id PK
    uuid document_id FK
    int seq
    int page_from
    int page_to
    text invoice_number
    date invoice_date
    text supplier_name
    text customer_name
    text currency
    numeric subtotal
    numeric discount
    numeric shipping
    numeric tax
    numeric total
    text number_key "normalised"
    text supplier_key "normalised"
    jsonb evidence "confidence, source, page, box per field"
    text status
    tsvector tsv
    vector embedding "384 dimensions" }
  line_items { bigint id PK
    uuid invoice_id FK
    int position
    text description
    numeric quantity
    numeric unit_price
    numeric amount }
  validation_issues { bigint id PK
    uuid invoice_id FK
    text code
    text severity
    text field
    text message }
  corrections { bigint id PK
    uuid invoice_id FK
    text field
    jsonb old_value
    jsonb new_value }
  events { bigint id PK
    uuid document_id FK
    text stage
    text message }
  jobs { bigint id PK
    uuid document_id FK
    int run
    text type "ingest, pages, extract, enrich, index"
    jsonb payload
    int priority
    text status
    int attempts
    timestamptz lease_until }
  crosschecks { uuid id PK
    uuid left_id FK
    uuid right_id FK
    jsonb summary
    jsonb result }
```

`llm_calls` (not drawn) counts requests to Gemini and Groq so that all workers share one rate limit for each. `login_attempts` (not drawn)
holds the wrong passwords of the last 15 minutes.

## Choices
- **Money is `numeric`**, never floating point, and is sent as a string in JSON.
- **`sha256` is unique per owner**, so a user's file is never processed twice, even when uploaded twice at once.
- **`run`** increases on reprocessing. Results from a job of an earlier run are discarded.
- **Search works on invoices, not pages.** One page of a spreadsheet can hold 500 invoices. Pages that
  belong to no invoice are still found through `pages.tsv`.
- **Indexes:** GIN for full text, HNSW for vectors, and `(number_key, supplier_key)` for duplicates.
