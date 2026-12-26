CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email         text NOT NULL UNIQUE,           -- lower case
  password_hash text NOT NULL,                  -- scrypt with its own salt
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash text PRIMARY KEY,                  -- the token itself is never stored
  user_id    uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions (user_id);

CREATE TABLE IF NOT EXISTS login_attempts (     -- wrong passwords of the last 15 minutes
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email      text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS login_attempts_email_idx ON login_attempts (email);

CREATE TABLE IF NOT EXISTS documents (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id      uuid REFERENCES users ON DELETE CASCADE,  -- only empty for documents from before there were accounts
  filename      text NOT NULL,
  sha256        text NOT NULL,
  kind          text NOT NULL CHECK (kind IN ('pdf','image','xlsx','xls','csv')),
  size_bytes    bigint NOT NULL,
  status        text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','processing','completed','needs_review','failed')),
  llm_status    text NOT NULL DEFAULT 'none'    -- none | pending | done | skipped | failed
                CHECK (llm_status IN ('none','pending','done','skipped','failed')),
  page_count    int,
  pages_done    int NOT NULL DEFAULT 0,
  run           int NOT NULL DEFAULT 1,         -- bumped on reprocess; jobs of older runs are ignored
  error         text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  started_at    timestamptz,
  finished_at   timestamptz
);
-- Databases from before there were accounts:
ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner_id uuid REFERENCES users ON DELETE CASCADE;
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_sha256_key;
DROP INDEX IF EXISTS documents_status_idx, documents_created_idx;
-- A user's file is never processed twice.
CREATE UNIQUE INDEX IF NOT EXISTS documents_owner_file_idx ON documents (owner_id, sha256);
CREATE INDEX IF NOT EXISTS documents_owner_created_idx ON documents (owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pages (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id    uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
  page_no        int NOT NULL,
  label          text,                          -- sheet name for spreadsheets
  method         text NOT NULL CHECK (method IN ('digital','ocr','sheet','failed')),
  text           text NOT NULL DEFAULT '',
  layout         bytea,                         -- compressed words with positions
  ocr_confidence real,
  error          text,
  tsv            tsvector GENERATED ALWAYS AS (to_tsvector('simple', left(text, 200000))) STORED,
  UNIQUE (document_id, page_no)
);
-- More readings of a poor scan, in the same format as layout.
ALTER TABLE pages ADD COLUMN IF NOT EXISTS other_layouts bytea[];
CREATE INDEX IF NOT EXISTS pages_tsv_idx ON pages USING gin (tsv);

CREATE TABLE IF NOT EXISTS invoices (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id    uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
  seq            int NOT NULL,
  page_from      int NOT NULL,
  page_to        int NOT NULL,
  invoice_number text,
  invoice_date   date,
  supplier_name  text,
  customer_name  text,
  currency       text,
  subtotal       numeric(18,2),
  discount       numeric(18,2),
  shipping       numeric(18,2),
  tax            numeric(18,2),
  total          numeric(18,2),
  number_key     text,                          -- normalised, for duplicates and matching
  supplier_key   text,
  evidence       jsonb NOT NULL DEFAULT '{}',   -- field -> {confidence, source, page, raw, bbox}
  status         text NOT NULL DEFAULT 'needs_review'
                 CHECK (status IN ('valid','needs_review','approved')),
  search_text    text NOT NULL DEFAULT '',      -- fields, line items and page text
  tsv            tsvector GENERATED ALWAYS AS (to_tsvector('simple', left(search_text, 200000))) STORED,
  embedding      vector(384),                   -- null until the index job has run
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (document_id, seq)
);
CREATE INDEX IF NOT EXISTS invoices_tsv_idx ON invoices USING gin (tsv);
CREATE INDEX IF NOT EXISTS invoices_embedding_idx ON invoices USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS invoices_unindexed_idx ON invoices (document_id) WHERE embedding IS NULL;
CREATE INDEX IF NOT EXISTS invoices_dup_idx ON invoices (number_key, supplier_key);
CREATE INDEX IF NOT EXISTS invoices_date_idx ON invoices (invoice_date);
CREATE INDEX IF NOT EXISTS invoices_total_idx ON invoices (total);
CREATE INDEX IF NOT EXISTS invoices_status_idx ON invoices (status);

CREATE TABLE IF NOT EXISTS line_items (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  invoice_id  uuid NOT NULL REFERENCES invoices ON DELETE CASCADE,
  position    int NOT NULL,
  description text,
  quantity    numeric(18,4),
  unit_price  numeric(18,4),
  amount      numeric(18,2)
);
CREATE INDEX IF NOT EXISTS line_items_invoice_idx ON line_items (invoice_id, position);

CREATE TABLE IF NOT EXISTS validation_issues (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  invoice_id  uuid NOT NULL REFERENCES invoices ON DELETE CASCADE,
  code        text NOT NULL,
  severity    text NOT NULL CHECK (severity IN ('error','warning','info')),
  field       text,
  message     text NOT NULL
);
CREATE INDEX IF NOT EXISTS validation_issues_invoice_idx ON validation_issues (invoice_id);

CREATE TABLE IF NOT EXISTS corrections (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  invoice_id  uuid NOT NULL REFERENCES invoices ON DELETE CASCADE,
  field       text NOT NULL,
  old_value   jsonb,
  new_value   jsonb,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS events (             -- processing history
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
  stage       text NOT NULL,
  message     text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_document_idx ON events (document_id, id);

CREATE TABLE IF NOT EXISTS jobs (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
  run         int NOT NULL,
  type        text NOT NULL CHECK (type IN ('ingest','pages','extract','enrich','index')),
  payload     jsonb NOT NULL DEFAULT '{}',
  priority    int NOT NULL DEFAULT 5,           -- lower runs first
  status      text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','failed')),
  attempts    int NOT NULL DEFAULT 0,
  run_after   timestamptz NOT NULL DEFAULT now(),
  lease_until timestamptz,
  error       text,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_ready_idx ON jobs (priority, id) WHERE status IN ('queued','running');
CREATE INDEX IF NOT EXISTS jobs_document_idx ON jobs (document_id);

CREATE TABLE IF NOT EXISTS llm_calls (          -- shared rate limit across worker processes
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE llm_calls ADD COLUMN IF NOT EXISTS provider text NOT NULL DEFAULT 'gemini';
CREATE INDEX IF NOT EXISTS llm_calls_created_idx ON llm_calls (created_at);

CREATE TABLE IF NOT EXISTS crosschecks (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  left_id    uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
  right_id   uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
  summary    jsonb NOT NULL,
  result     jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
