CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE SCHEMA app;          -- DisputeDesk's own tables
CREATE SCHEMA agent_state;  -- LangGraph checkpoints
CREATE SCHEMA paykart;      -- the mock legacy system; DisputeDesk's role cannot read it

-- ---------------------------------------------------------------- scope helpers
CREATE FUNCTION app.is_service() RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT coalesce(current_setting('app.role', true), '') = 'service' $$;

CREATE FUNCTION app.scope_customer() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT CASE WHEN current_setting('app.role', true) = 'customer'
          THEN nullif(current_setting('app.customer_id', true), '') END $$;

-- ---------------------------------------------------------------- people
CREATE TABLE app.customers (
    id           text PRIMARY KEY,
    name         text NOT NULL,
    phone_masked text NOT NULL
);

CREATE TABLE app.users (
    id            text PRIMARY KEY,
    email         text NOT NULL UNIQUE CHECK (email = lower(email)),
    display_name  text NOT NULL,
    password_hash text NOT NULL,
    role          text NOT NULL CHECK (role IN ('customer', 'reviewer', 'admin')),
    customer_id   text UNIQUE REFERENCES app.customers,
    CHECK ((role = 'customer') = (customer_id IS NOT NULL))
);

CREATE TABLE app.sessions (
    token_hash text PRIMARY KEY,
    user_id    text NOT NULL REFERENCES app.users ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);

-- ---------------------------------------------------------------- payments (synced from PayKart)
CREATE TABLE app.transactions (
    id              text PRIMARY KEY,
    customer_id     text NOT NULL REFERENCES app.customers,
    order_id        text NOT NULL,
    root_order_id   text NOT NULL,   -- the original order when an app retry made a second one
    merchant        text NOT NULL,
    amount_paise    bigint NOT NULL CHECK (amount_paise > 0),
    status          text NOT NULL CHECK (status IN ('captured', 'pending', 'failed')),
    refunded_paise  bigint NOT NULL DEFAULT 0 CHECK (refunded_paise BETWEEN 0 AND amount_paise),
    refund_ref      text,
    chargeback_open boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL,
    synced_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, customer_id)
);
CREATE INDEX transactions_match ON app.transactions (customer_id, merchant, amount_paise, created_at);

CREATE TABLE app.duplicate_groups (
    id                    text PRIMARY KEY,
    customer_id           text NOT NULL REFERENCES app.customers,
    order_id              text NOT NULL,
    kept_transaction_id   text NOT NULL,
    refund_transaction_id text NOT NULL,
    created_at            timestamptz NOT NULL DEFAULT now(),
    CHECK (kept_transaction_id <> refund_transaction_id),
    -- One group per order: "A duplicates B" and "B duplicates A" are the same group.
    UNIQUE (customer_id, order_id),
    UNIQUE (id, customer_id),
    FOREIGN KEY (kept_transaction_id, customer_id) REFERENCES app.transactions (id, customer_id),
    FOREIGN KEY (refund_transaction_id, customer_id) REFERENCES app.transactions (id, customer_id)
);

-- ---------------------------------------------------------------- cases
CREATE TABLE app.disputes (
    id             text PRIMARY KEY,
    customer_id    text NOT NULL REFERENCES app.customers,
    group_id       text,
    transaction_ids text[] NOT NULL DEFAULT '{}',
    state          text NOT NULL DEFAULT 'open' CHECK (state IN
        ('open', 'awaiting_customer', 'in_review', 'refund_pending', 'refunded', 'rejected', 'closed')),
    version        integer NOT NULL DEFAULT 1,
    risk           text NOT NULL DEFAULT 'normal' CHECK (risk IN ('normal', 'elevated')),
    assigned_to    text REFERENCES app.users,
    language       text NOT NULL DEFAULT 'en' CHECK (language IN ('en', 'hinglish')),
    decision       text CHECK (decision IN ('refund', 'reject', 'escalate')),
    reason_code    text,
    clause_id      text,
    clause_version text,
    clarifications integer NOT NULL DEFAULT 0,
    duplicate_of   text REFERENCES app.disputes,
    active_run_id  text,
    active_run_at  timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, customer_id),
    FOREIGN KEY (group_id, customer_id) REFERENCES app.duplicate_groups (id, customer_id)
);
CREATE INDEX disputes_customer ON app.disputes (customer_id, created_at DESC);
-- One live case per duplicate group, so the same claim cannot be worked twice.
CREATE UNIQUE INDEX disputes_one_per_group ON app.disputes (group_id) WHERE state <> 'closed';

CREATE TABLE app.messages (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dispute_id        text NOT NULL,
    customer_id       text NOT NULL,
    author            text NOT NULL CHECK (author IN ('customer', 'agent', 'reviewer', 'system')),
    body              text NOT NULL,
    meta              jsonb NOT NULL DEFAULT '{}',
    client_message_id text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dispute_id, client_message_id),
    FOREIGN KEY (dispute_id, customer_id) REFERENCES app.disputes (id, customer_id)
);
CREATE INDEX messages_dispute ON app.messages (dispute_id, id);

CREATE TABLE app.dispute_files (
    id             text PRIMARY KEY,
    dispute_id     text NOT NULL,
    customer_id    text NOT NULL,
    filename       text NOT NULL,
    media_type     text NOT NULL,
    size_bytes     integer NOT NULL CHECK (size_bytes BETWEEN 1 AND 2097152),
    sha256         text NOT NULL,
    content        bytea NOT NULL,
    status         text NOT NULL CHECK (status IN ('readable', 'unreadable')),
    extracted_text text NOT NULL DEFAULT '',
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dispute_id, sha256),
    FOREIGN KEY (dispute_id, customer_id) REFERENCES app.disputes (id, customer_id)
);

-- ---------------------------------------------------------------- refunds
CREATE TABLE app.refunds (
    id              text PRIMARY KEY,
    group_id        text NOT NULL UNIQUE,        -- one refund per duplicate pair, ever
    transaction_id  text NOT NULL UNIQUE,        -- one refund per payment, ever
    idempotency_key text NOT NULL UNIQUE,
    customer_id     text NOT NULL,
    dispute_id      text NOT NULL,
    amount_paise    bigint NOT NULL CHECK (amount_paise > 0),
    state           text NOT NULL DEFAULT 'requested'
                    CHECK (state IN ('requested', 'succeeded', 'failed', 'unknown')),
    approval        text NOT NULL CHECK (approval IN ('auto', 'human')),
    approved_by     text REFERENCES app.users,
    provider_ref    text,
    attempts        integer NOT NULL DEFAULT 1,
    last_error      text,
    requested_at    timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CHECK ((approval = 'human') = (approved_by IS NOT NULL)),
    CHECK (state <> 'succeeded' OR provider_ref IS NOT NULL),
    FOREIGN KEY (group_id, customer_id) REFERENCES app.duplicate_groups (id, customer_id),
    FOREIGN KEY (transaction_id, customer_id) REFERENCES app.transactions (id, customer_id),
    FOREIGN KEY (dispute_id, customer_id) REFERENCES app.disputes (id, customer_id)
);
CREATE INDEX refunds_customer ON app.refunds (customer_id, requested_at);
CREATE INDEX refunds_unsettled ON app.refunds (updated_at) WHERE state IN ('requested', 'unknown');

-- A refund row must match its group and payment exactly, whatever the caller says.
CREATE FUNCTION app.check_refund_insert() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE pay app.transactions; grp app.duplicate_groups;
BEGIN
    SELECT * INTO grp FROM app.duplicate_groups WHERE id = NEW.group_id;
    SELECT * INTO pay FROM app.transactions WHERE id = NEW.transaction_id;
    IF grp.refund_transaction_id IS DISTINCT FROM NEW.transaction_id THEN
        RAISE EXCEPTION 'refund must target the duplicate payment of its group' USING ERRCODE = 'check_violation';
    END IF;
    IF pay.amount_paise IS DISTINCT FROM NEW.amount_paise THEN
        RAISE EXCEPTION 'refund amount must equal the payment amount' USING ERRCODE = 'check_violation';
    END IF;
    IF pay.status <> 'captured' OR pay.refunded_paise <> 0 OR pay.chargeback_open THEN
        RAISE EXCEPTION 'payment is not refundable' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.state <> 'requested' THEN
        RAISE EXCEPTION 'refunds start as requested' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER refund_insert BEFORE INSERT ON app.refunds
    FOR EACH ROW EXECUTE FUNCTION app.check_refund_insert();

CREATE FUNCTION app.check_refund_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.group_id, NEW.transaction_id, NEW.idempotency_key, NEW.customer_id, NEW.amount_paise)
       IS DISTINCT FROM
       (OLD.id, OLD.group_id, OLD.transaction_id, OLD.idempotency_key, OLD.customer_id, OLD.amount_paise) THEN
        RAISE EXCEPTION 'refund identity is immutable' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.state <> OLD.state AND (OLD.state, NEW.state) NOT IN (
        ('requested', 'succeeded'), ('requested', 'failed'), ('requested', 'unknown'),
        ('unknown', 'succeeded'), ('unknown', 'failed'),
        ('failed', 'requested')) THEN
        RAISE EXCEPTION 'refund cannot go from % to %', OLD.state, NEW.state USING ERRCODE = 'check_violation';
    END IF;
    -- A definite failure may be tried again, on the same row, only when a person says so.
    IF OLD.state = 'failed' AND NEW.state = 'requested' AND NEW.approval <> 'human' THEN
        RAISE EXCEPTION 'only a reviewer can retry a failed refund' USING ERRCODE = 'check_violation';
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END $$;
CREATE TRIGGER refund_update BEFORE UPDATE ON app.refunds
    FOR EACH ROW EXECUTE FUNCTION app.check_refund_update();

CREATE FUNCTION app.check_dispute_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.customer_id <> OLD.customer_id THEN
        RAISE EXCEPTION 'a case cannot change owner' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.state <> OLD.state AND (OLD.state, NEW.state) NOT IN (
        ('open', 'awaiting_customer'), ('open', 'in_review'), ('open', 'refund_pending'),
        ('open', 'rejected'), ('open', 'closed'),
        ('awaiting_customer', 'open'), ('awaiting_customer', 'in_review'),
        ('awaiting_customer', 'refund_pending'), ('awaiting_customer', 'rejected'),
        ('awaiting_customer', 'closed'),
        ('in_review', 'awaiting_customer'), ('in_review', 'refund_pending'), ('in_review', 'rejected'),
        ('refund_pending', 'refunded'), ('refund_pending', 'in_review'),
        ('rejected', 'in_review')) THEN
        RAISE EXCEPTION 'case cannot go from % to %', OLD.state, NEW.state USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.state = 'refunded' AND NOT EXISTS (
        SELECT 1 FROM app.refunds WHERE group_id = NEW.group_id AND state = 'succeeded') THEN
        RAISE EXCEPTION 'a case is refunded only after its refund succeeded' USING ERRCODE = 'check_violation';
    END IF;
    NEW.version := OLD.version + 1;
    NEW.updated_at := now();
    RETURN NEW;
END $$;
CREATE TRIGGER dispute_update BEFORE UPDATE ON app.disputes
    FOR EACH ROW EXECUTE FUNCTION app.check_dispute_update();

-- ---------------------------------------------------------------- agent runs and reviews
CREATE TABLE app.agent_runs (
    id             text PRIMARY KEY,
    dispute_id     text NOT NULL REFERENCES app.disputes,
    customer_id    text NOT NULL,
    agent_version  text NOT NULL,
    prompt_version text NOT NULL,
    provider       text NOT NULL,
    model          text NOT NULL,
    status         text NOT NULL DEFAULT 'running'
                   CHECK (status IN ('running', 'waiting_human', 'completed', 'failed')),
    input_tokens   integer NOT NULL DEFAULT 0,
    cached_tokens  integer NOT NULL DEFAULT 0,
    output_tokens  integer NOT NULL DEFAULT 0,
    cost_usd       numeric(12, 6) NOT NULL DEFAULT 0,
    latency_ms     integer,
    trace_id       text,
    detail         jsonb NOT NULL DEFAULT '{}',  -- steps, evidence, retrieved clauses, proposal, rules
    error          text,
    started_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz
);
CREATE INDEX agent_runs_dispute ON app.agent_runs (dispute_id, started_at DESC);
CREATE INDEX agent_runs_customer_day ON app.agent_runs (customer_id, started_at);

CREATE TABLE app.reviews (
    id           text PRIMARY KEY,
    dispute_id   text NOT NULL REFERENCES app.disputes,
    run_id       text NOT NULL REFERENCES app.agent_runs,
    reasons      text[] NOT NULL,
    status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'decided', 'applied')),
    decision     text CHECK (decision IN ('approve', 'reject', 'ask_proof')),
    note         text,
    reviewer_id  text REFERENCES app.users,
    created_at   timestamptz NOT NULL DEFAULT now(),
    decided_at   timestamptz,
    CHECK ((status = 'pending') = (decision IS NULL)),
    CHECK (decision IS NULL OR (reviewer_id IS NOT NULL AND length(note) >= 5))
);
CREATE UNIQUE INDEX reviews_one_open ON app.reviews (dispute_id) WHERE status <> 'applied';

-- ---------------------------------------------------------------- audit: append only
CREATE TABLE app.audit_log (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at             timestamptz NOT NULL DEFAULT now(),
    actor          text NOT NULL,
    action         text NOT NULL,
    entity_id      text NOT NULL,
    before         jsonb,
    after          jsonb,
    correlation_id text
);
CREATE INDEX audit_entity ON app.audit_log (entity_id, id);
CREATE FUNCTION app.refuse_change() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN RAISE EXCEPTION 'audit_log is append only' USING ERRCODE = 'insufficient_privilege'; END $$;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON app.audit_log
    FOR EACH ROW EXECUTE FUNCTION app.refuse_change();

CREATE TABLE app.flags (
    key        text PRIMARY KEY,
    enabled    boolean NOT NULL,
    updated_by text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO app.flags (key, enabled) VALUES ('kill_switch', false);

-- ---------------------------------------------------------------- policy index
CREATE TABLE app.policy_chunks (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source          text NOT NULL,             -- 'paykart' decides cases; others are background
    source_url      text,
    clause_id       text NOT NULL,
    version         text NOT NULL,
    heading         text NOT NULL,
    body            text NOT NULL,
    valid_from      date NOT NULL,
    valid_to        date,
    embedding       public.vector(1024) NOT NULL,
    embedding_model text NOT NULL,
    search          tsvector GENERATED ALWAYS AS
                    (setweight(to_tsvector('english', heading), 'A') || to_tsvector('english', body)) STORED,
    UNIQUE (source, clause_id, version),
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);
CREATE INDEX policy_search ON app.policy_chunks USING gin (search);
-- No vector index: a few dozen rows are scanned exactly and faster than any approximate index.

-- ---------------------------------------------------------------- evals
CREATE TABLE app.eval_reports (
    id            text PRIMARY KEY,
    suite         text NOT NULL,
    agent_version text NOT NULL,
    provider      text NOT NULL,
    model         text NOT NULL,
    repeats       integer NOT NULL,
    git_sha       text,
    detail        jsonb NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE app.eval_runs (
    report_id   text NOT NULL REFERENCES app.eval_reports ON DELETE CASCADE,
    metric      text NOT NULL,
    score       double precision NOT NULL,
    sample_size integer NOT NULL CHECK (sample_size > 0),
    PRIMARY KEY (report_id, metric)
);

-- ---------------------------------------------------------------- mock PayKart
CREATE TABLE paykart.payments (
    id                text PRIMARY KEY,
    customer_id       text NOT NULL,
    order_id          text NOT NULL,
    retry_of_order_id text,
    merchant          text NOT NULL,
    amount_paise      bigint NOT NULL CHECK (amount_paise > 0),
    status            text NOT NULL,
    chargeback_open   boolean NOT NULL DEFAULT false,
    hidden_fields     text[] NOT NULL DEFAULT '{}',   -- fields the legacy system "loses"
    created_at        timestamptz NOT NULL
);
CREATE INDEX payments_customer ON paykart.payments (customer_id, created_at);
CREATE TABLE paykart.refunds (
    id              text PRIMARY KEY,
    payment_id      text NOT NULL REFERENCES paykart.payments,
    amount_paise    bigint NOT NULL CHECK (amount_paise > 0),
    idempotency_key text NOT NULL UNIQUE,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- row level security and grants
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['transactions', 'duplicate_groups', 'disputes', 'messages', 'dispute_files',
                             'refunds', 'agent_runs'] LOOP
        EXECUTE format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', t);
        -- A customer scope can read its own rows and write nothing; writes need the service scope.
        EXECUTE format('CREATE POLICY own_rows ON app.%I FOR SELECT USING (customer_id = app.scope_customer())', t);
        EXECUTE format('CREATE POLICY service ON app.%I USING (app.is_service())', t);
    END LOOP;
    ALTER TABLE app.customers ENABLE ROW LEVEL SECURITY;
    CREATE POLICY own_rows ON app.customers FOR SELECT USING (id = app.scope_customer());
    CREATE POLICY service ON app.customers USING (app.is_service());
    FOREACH t IN ARRAY ARRAY['users', 'sessions', 'reviews', 'audit_log', 'flags',
                             'eval_reports', 'eval_runs'] LOOP
        EXECUTE format('ALTER TABLE app.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY service_only ON app.%I USING (app.is_service())', t);
    END LOOP;
END $$;

GRANT USAGE ON SCHEMA app, agent_state TO disputedesk_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA app TO disputedesk_app;
GRANT DELETE ON app.sessions, app.policy_chunks TO disputedesk_app;
REVOKE UPDATE ON app.audit_log, app.duplicate_groups FROM disputedesk_app;
GRANT USAGE ON SCHEMA paykart TO paykart_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA paykart TO paykart_app;
