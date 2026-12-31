CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE suppliers (
    id   text PRIMARY KEY,
    name text NOT NULL UNIQUE
);

CREATE TABLE contract_documents (
    id             text PRIMARY KEY,
    contract_id    text NOT NULL,
    supplier_id    text NOT NULL REFERENCES suppliers,
    kind           text NOT NULL CHECK (kind IN ('base', 'amendment')),
    amendment_no   int  NOT NULL DEFAULT 0,
    effective_from date NOT NULL,
    effective_to   date,
    pdf_path       text NOT NULL,
    UNIQUE (contract_id, amendment_no)
);

CREATE TABLE clauses (
    id              text PRIMARY KEY,
    document_id     text NOT NULL REFERENCES contract_documents,
    contract_id     text NOT NULL,
    supplier_id     text NOT NULL REFERENCES suppliers,
    section         text NOT NULL,
    heading         text NOT NULL,
    body            text NOT NULL,
    embedding       vector(1536),
    embedding_model text,
    search          tsvector GENERATED ALWAYS AS (to_tsvector('english', heading || ' ' || body)) STORED
);
CREATE INDEX clauses_search ON clauses USING gin (search);
CREATE INDEX clauses_supplier ON clauses (supplier_id);

CREATE TABLE purchase_orders (
    id          text PRIMARY KEY,
    supplier_id text NOT NULL REFERENCES suppliers,
    contract_id text NOT NULL,
    order_date  date NOT NULL,
    lines       jsonb NOT NULL
);

CREATE TABLE deliveries (
    id                text PRIMARY KEY,
    purchase_order_id text NOT NULL REFERENCES purchase_orders,
    delivered_on      date NOT NULL,
    note              text NOT NULL DEFAULT '',
    lines             jsonb NOT NULL
);
CREATE INDEX deliveries_po ON deliveries (purchase_order_id);

-- Invoices already booked before the ones under review.
CREATE TABLE past_invoices (
    id                text PRIMARY KEY,
    supplier_id       text NOT NULL REFERENCES suppliers,
    invoice_number    text NOT NULL,
    invoice_date      date NOT NULL,
    purchase_order_id text NOT NULL,
    total             numeric(14, 2) NOT NULL,
    lines             jsonb NOT NULL
);
CREATE INDEX past_invoices_supplier ON past_invoices (supplier_id);

CREATE TABLE invoices (
    id           text PRIMARY KEY,
    origin       text NOT NULL CHECK (origin IN ('dataset', 'upload', 'broken')),
    split        text CHECK (split IN ('dev', 'heldout')),
    pdf_path     text NOT NULL,
    sha256       text NOT NULL,
    status       text NOT NULL DEFAULT 'received'
                 CHECK (status IN ('received', 'processing', 'needs_review',
                                   'approved', 'disputed', 'on_hold', 'failed')),
    -- Filled in by the ingest step.
    supplier_id  text REFERENCES suppliers,
    extracted    jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- What "Break this invoice" planted. Shown in the UI only; the pipeline never reads it.
CREATE TABLE planted_errors (
    invoice_id        text PRIMARY KEY REFERENCES invoices,
    source_invoice_id text NOT NULL REFERENCES invoices,
    error_type        text NOT NULL,
    line_no           int,
    overbilled        numeric(14, 2) NOT NULL
);

CREATE TABLE runs (
    id            uuid PRIMARY KEY,  -- also the LangGraph thread id
    invoice_id    text NOT NULL REFERENCES invoices,
    provider      text NOT NULL,
    status        text NOT NULL CHECK (status IN ('running', 'awaiting_review', 'completed', 'failed')),
    decision      text CHECK (decision IN ('approve', 'dispute', 'insufficient_evidence')),
    assessment    jsonb,
    rules         jsonb,
    investigation jsonb,
    dispute_draft text,
    error         text,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz
);
CREATE INDEX runs_invoice ON runs (invoice_id, started_at DESC);
CREATE UNIQUE INDEX one_active_run_per_invoice ON runs (invoice_id) WHERE status = 'running';

CREATE TABLE trace_steps (
    run_id         uuid NOT NULL REFERENCES runs,
    seq            int  NOT NULL,
    node           text NOT NULL,
    model          text,
    prompt_version text,
    input_tokens   int NOT NULL DEFAULT 0,
    output_tokens  int NOT NULL DEFAULT 0,
    cost_usd       numeric(12, 8) NOT NULL DEFAULT 0,
    latency_ms     int NOT NULL,
    status         text NOT NULL CHECK (status IN ('ok', 'cached', 'retried', 'error')),
    detail         jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_id, seq)
);

-- One row per run: the primary key is what makes a review happen at most once.
CREATE TABLE reviews (
    run_id          uuid PRIMARY KEY REFERENCES runs,
    idempotency_key text NOT NULL,
    action          text NOT NULL CHECK (action IN ('approve', 'edit', 'reject')),
    reviewer        text NOT NULL,
    comment         text NOT NULL DEFAULT '',
    dispute_text    text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    applied_at      timestamptz  -- set in the same transaction as the invoice status change
);

CREATE TABLE audit_log (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    invoice_id text NOT NULL,
    run_id     uuid,
    event      text NOT NULL,
    actor      text NOT NULL,
    payload    jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_invoice ON audit_log (invoice_id, id);

CREATE FUNCTION audit_log_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only';
END $$;
CREATE TRIGGER audit_log_no_rewrite BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_is_append_only();

CREATE TABLE llm_cache (
    key        text PRIMARY KEY,
    response   jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- The MCP server connects as this role. It cannot see invoices under review, ground truth
-- of broken invoices, reviews or the audit log.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'overbilling_ro') THEN
        CREATE ROLE overbilling_ro LOGIN PASSWORD 'overbilling_ro';
    END IF;
END $$;
ALTER ROLE overbilling_ro SET default_transaction_read_only = on;
GRANT SELECT ON suppliers, contract_documents, clauses, purchase_orders, deliveries, past_invoices
    TO overbilling_ro;
