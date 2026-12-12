-- =============================================================================
-- OmniScore: Multi-Tenant Customer Valuation & Segmentation Service
-- 01_schema_ddl.sql  --  Physical schema (MySQL 8.4 LTS, InnoDB, utf8mb4)
--
-- Course   : Database Systems I (Fall 2026) -- Lab 3 Final
-- Objects  : 12 tables · 12 triggers · 1 procedure (views: 04_views.sql)
-- Method   : Steve Conger, Hands-On Database, 2nd ed. (Pearson, 2013)
--
-- HOW TO RUN: MySQL Workbench -> File -> Open SQL Script -> Execute (lightning),
-- or:  mysql -u root -p < sql/01_schema_ddl.sql
-- Then 04_views.sql, then 02_data_seed.sql.
--
-- The script creates the database itself, so it always runs on a FRESH schema:
-- DROP DATABASE is the only DROP in the project and it exists for exactly that
-- reason. No object uses IF NOT EXISTS -- a hidden error is not a passed test.
--
-- DESIGN RULE (Conger p.55): a value that can be recomputed from existing data
-- is never stored as a static column. Order totals, lifetime value, margin and
-- quota consumption are all derived in 04_views.sql.
-- The single exception is customer_scores, which is a run-stamped historical
-- snapshot (a temporal fact), not a derived attribute -- see its comment below.
--
-- TWO LEVELS OF "CUSTOMER", never to be confused:
--   client   = the subscribing company that uses OmniScore and uploads data
--   customer = a person inside the client's uploaded dataset, who gets scored
--
-- TENANT CONSISTENCY: most tables carry client_id, and a row may only point at
-- rows of the SAME subscriber. A plain FK (customer_id) would accept a
-- transaction of subscriber 1 pointing at a customer of subscriber 2. Every
-- such reference is therefore a COMPOSITE foreign key that includes client_id,
-- e.g. transactions (customer_id, client_id) -> customers (customer_id, client_id).
-- Its target is a "tenant key" UNIQUE (x_id, client_id) on the parent -- a
-- superkey, trivially unique since x_id is the PK, that exists to be referenced.
-- This also controls the one redundancy the tenant column introduces: the FD
-- customer_id -> client_id is enforced, so the copies can never disagree
-- (final report §4.2, BCNF discussion).
--
-- ON UPDATE RESTRICT EVERYWHERE: every key is a surrogate that never changes,
-- so ON UPDATE CASCADE would buy nothing and cost one real hole -- MySQL does
-- not fire triggers for rows changed by a cascading FK action, so a cascaded
-- key update would silently rewrite the "immutable" export documents (BR-16).
--
-- COLLATION: utf8mb4_0900_as_cs (accent- and case-sensitive). Identifiers such
-- as external_ref and slug are the subscriber's own keys: 'ATL-1001' and
-- 'atl-1001', or 'sut' and 'süt', are different values and must not collide on
-- a UNIQUE constraint. Case-insensitive search is done explicitly with LOWER().
-- =============================================================================

-- The client connection must speak utf8mb4, or Turkish characters (ş, ğ, İ)
-- are double-encoded on the way in. Workbench already does; the mysql CLI
-- defaults to latin1 unless told otherwise.
SET NAMES utf8mb4;

DROP DATABASE IF EXISTS omniscore;
CREATE DATABASE omniscore
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_0900_as_cs;
USE omniscore;

-- =============================================================================
-- MODULE A -- SUBSCRIBER
-- =============================================================================

-- -----------------------------------------------------------------------------
-- A1. clients -- the subscribing company (tenant root)
-- Architectural purpose: every other row in the database belongs, directly or
-- transitively, to exactly one client. This table is also the lock target that
-- serialises monthly quota checks (BR-08): SELECT ... FOR UPDATE on this row.
-- PK: SURROGATE. The natural candidate is company_name, but a company can be
-- renamed; a primary key that changes would have to be propagated to every
-- child row.
-- -----------------------------------------------------------------------------
CREATE TABLE clients (
    client_id             BIGINT        NOT NULL AUTO_INCREMENT,
    company_name          VARCHAR(120)  NOT NULL,
    contact_email         VARCHAR(255)  NOT NULL,
    industry              VARCHAR(60)   NOT NULL,
    plan_name             VARCHAR(20)   NOT NULL DEFAULT 'free',
    monthly_row_quota     INT           NOT NULL
        COMMENT 'BR-08. Customer rows that may be SCORED per billing period -- not customers stored. free 5,000 / pro 250,000 / enterprise 2,000,000.',
    billing_period_start  DATE          NOT NULL,
    signup_date           DATE          NOT NULL DEFAULT (CURRENT_DATE),
    is_active             BOOLEAN       NOT NULL DEFAULT TRUE,
    -- NOTE: there is deliberately no rows_used column. Quota consumption is
    -- derived in v_client_quota_usage from score_runs (Conger p.55).
    CONSTRAINT pk_clients               PRIMARY KEY (client_id),
    CONSTRAINT uq_clients_company       UNIQUE (company_name),
    CONSTRAINT uq_clients_email         UNIQUE (contact_email),
    CONSTRAINT chk_clients_email_format CHECK (contact_email LIKE '%@%'),
    CONSTRAINT chk_clients_plan         CHECK (plan_name IN ('free','pro','enterprise')),
    CONSTRAINT chk_clients_quota        CHECK (monthly_row_quota > 0)
) ENGINE = InnoDB
  COMMENT = 'Subscribing company (tenant). Lock target for the BR-08 quota check.';


-- =============================================================================
-- MODULE B -- DATA INTAKE
-- =============================================================================

-- -----------------------------------------------------------------------------
-- B1. datasets -- one CSV upload batch
-- Architectural purpose: the unit of ingestion and the audit anchor. Every
-- customer and transaction row records which upload produced it, and every
-- score run records which dataset it scored.
-- PK: SURROGATE. (client_id, dataset_name) is a natural candidate but is wide
-- and would have to be carried into four child tables.
-- -----------------------------------------------------------------------------
CREATE TABLE datasets (
    dataset_id          BIGINT        NOT NULL AUTO_INCREMENT,
    client_id           BIGINT        NOT NULL,
    dataset_name        VARCHAR(80)   NOT NULL,
    source_filename     VARCHAR(160)  NOT NULL,
    uploaded_at         DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    file_row_count      INT           NOT NULL
        COMMENT 'Data rows present in the uploaded file. A measurement of an external artefact, not derivable from the loaded rows -- rejected rows never reach the database.',
    rejected_row_count  INT           NOT NULL DEFAULT 0,
    status              VARCHAR(16)   NOT NULL DEFAULT 'uploaded',
    validation_note     TEXT,
    CONSTRAINT pk_datasets           PRIMARY KEY (dataset_id),
    CONSTRAINT fk_datasets_client    FOREIGN KEY (client_id)
        REFERENCES clients (client_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    CONSTRAINT uq_datasets_name      UNIQUE (client_id, dataset_name),
    -- Tenant key: superkey that composite FKs reference (see TENANT CONSISTENCY).
    CONSTRAINT uq_datasets_tenant    UNIQUE (dataset_id, client_id),
    CONSTRAINT chk_datasets_status   CHECK (status IN
        ('uploaded','mapped','validated','rejected','scored')),
    CONSTRAINT chk_datasets_rows     CHECK (file_row_count >= 0),
    CONSTRAINT chk_datasets_rejected CHECK (rejected_row_count >= 0
                                        AND rejected_row_count <= file_row_count)
) ENGINE = InnoDB
  COMMENT = 'One CSV upload batch: unit of ingestion and audit anchor.';


-- -----------------------------------------------------------------------------
-- B2. column_mappings -- the client's CSV header mapped to our canonical field
-- Architectural purpose: every client names its columns differently
-- ("musteri_mail", "email_address", "E-Posta"). This table records how one
-- upload's columns were interpreted, which makes ingestion reproducible and
-- auditable instead of a one-off import script.
-- PK: SURROGATE, with two UNIQUE constraints carrying the real business rule.
-- -----------------------------------------------------------------------------
CREATE TABLE column_mappings (
    mapping_id      BIGINT       NOT NULL AUTO_INCREMENT,
    dataset_id      BIGINT       NOT NULL,
    source_column   VARCHAR(80)  NOT NULL,
    target_entity   VARCHAR(20)  NOT NULL,
    target_field    VARCHAR(40)  NOT NULL,
    transform_rule  VARCHAR(30)  NOT NULL DEFAULT 'none',
    is_required     BOOLEAN      NOT NULL DEFAULT FALSE,
    CONSTRAINT pk_column_mappings      PRIMARY KEY (mapping_id),
    CONSTRAINT fk_mappings_dataset     FOREIGN KEY (dataset_id)
        REFERENCES datasets (dataset_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    -- BR-03, first half: one source column cannot feed two canonical fields.
    CONSTRAINT uq_mappings_source      UNIQUE (dataset_id, source_column),
    -- BR-03, second half: one canonical field cannot be fed by two columns.
    CONSTRAINT uq_mappings_target      UNIQUE (dataset_id, target_entity, target_field),
    CONSTRAINT chk_mappings_entity     CHECK (target_entity IN ('customer','transaction')),
    CONSTRAINT chk_mappings_transform  CHECK (transform_rule IN
        ('none','lowercase','trim','date_dmy','date_ymd','decimal_comma'))
) ENGINE = InnoDB
  COMMENT = 'How one upload''s CSV columns map onto canonical fields (BR-03, BR-04).';


-- =============================================================================
-- MODULE C -- UPLOADED DATA
-- =============================================================================

-- -----------------------------------------------------------------------------
-- C1. categories -- the client's own category tree
-- Architectural purpose: category affinity is an input to the propensity score,
-- so categories must be queryable, not a free-text label. parent_category_id
-- makes this a RECURSIVE (unary) 1:N relationship.
-- PK: SURROGATE. slug is unique only within a client, so the natural candidate
-- is the composite (client_id, slug) -- too wide for a child FK.
-- "A category cannot be its own parent" is enforced by trigger, not CHECK:
-- MySQL forbids a CHECK on an AUTO_INCREMENT column (error 3818) and on a
-- column with a cascading foreign key (error 3823). See TRIGGERS below.
-- -----------------------------------------------------------------------------
CREATE TABLE categories (
    category_id         INT          NOT NULL AUTO_INCREMENT,
    client_id           BIGINT       NOT NULL,
    slug                VARCHAR(40)  NOT NULL,
    label               VARCHAR(80)  NOT NULL,
    parent_category_id  INT,
    CONSTRAINT pk_categories          PRIMARY KEY (category_id),
    CONSTRAINT fk_categories_client   FOREIGN KEY (client_id)
        REFERENCES clients (client_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    -- RESTRICT: a category that still has children cannot be deleted; the tree
    -- must be re-parented explicitly rather than silently collapsing.
    -- Composite: the parent must belong to the same subscriber.
    CONSTRAINT fk_categories_parent   FOREIGN KEY (parent_category_id, client_id)
        REFERENCES categories (category_id, client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT uq_categories_slug     UNIQUE (client_id, slug),
    -- Tenant key: superkey that composite FKs reference (see TENANT CONSISTENCY).
    CONSTRAINT uq_categories_tenant   UNIQUE (category_id, client_id)
) ENGINE = InnoDB
  COMMENT = 'Subscriber-defined category tree (recursive 1:N).';


-- -----------------------------------------------------------------------------
-- C2. customers -- the people being scored
-- Architectural purpose: the canonical person record inside one client's data.
-- Re-uploading the same person next month must update this row, not duplicate
-- it -- which is what uq_customers_external enforces (BR-01).
-- PK: SURROGATE. The natural candidate (client_id, external_ref) is the
-- client's own identifier and is outside our control.
-- -----------------------------------------------------------------------------
CREATE TABLE customers (
    customer_id        BIGINT        NOT NULL AUTO_INCREMENT,
    client_id          BIGINT        NOT NULL,
    source_dataset_id  BIGINT        NOT NULL,
    external_ref       VARCHAR(80)   NOT NULL,
    email              VARCHAR(255),
    first_name         VARCHAR(60),
    last_name          VARCHAR(60),
    country_code       CHAR(2),
    signup_date        DATE,
    consent_marketing  BOOLEAN       NOT NULL DEFAULT FALSE
        COMMENT 'KVKK/GDPR marketing consent. Defaults to FALSE: consent is given, never assumed. Customers without consent are excluded from exported lists (BR-14).',
    is_active          BOOLEAN       NOT NULL DEFAULT TRUE,
    -- No lifetime_value, order_count or last_order_date columns: all derived.
    CONSTRAINT pk_customers            PRIMARY KEY (customer_id),
    CONSTRAINT fk_customers_client     FOREIGN KEY (client_id)
        REFERENCES clients (client_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    -- RESTRICT: the dataset that introduced this person is an audit trail and
    -- cannot be deleted while the person still exists.
    -- Composite: the dataset must be this subscriber's own upload.
    CONSTRAINT fk_customers_dataset    FOREIGN KEY (source_dataset_id, client_id)
        REFERENCES datasets (dataset_id, client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT uq_customers_external   UNIQUE (client_id, external_ref),      -- BR-01
    -- Tenant key: superkey that composite FKs reference (see TENANT CONSISTENCY).
    CONSTRAINT uq_customers_tenant     UNIQUE (customer_id, client_id),
    -- BR-02: e-mail is optional, but a supplied value must look like one.
    -- A sentinel such as 'Inactive email' must never pass as a contact address.
    CONSTRAINT chk_customers_email     CHECK (email IS NULL OR email LIKE '%@%'),
    CONSTRAINT chk_customers_country   CHECK (country_code IS NULL
                                          OR REGEXP_LIKE(country_code, '^[A-Z]{2}$', 'c'))
) ENGINE = InnoDB
  COMMENT = 'People inside a subscriber''s data -- the thing being scored. Holds PII.';


-- -----------------------------------------------------------------------------
-- C3. transactions -- the behavioural ledger
-- Architectural purpose: the single source of truth from which every score is
-- derived. gross/discount/refund/cost are all values the client supplies;
-- the net amount is NOT stored -- see v_transaction_totals.
--
-- category_id is the interest signal: what a customer spends on, category by
-- category, is the half of the advertising decision the system can infer.
--
-- channel_label is the multi-channel dimension: a subscriber selling through a
-- marketplace, its own web store and physical shops has one dashboard per
-- channel and none of them can answer "what is this person worth in total".
--
-- WHY channel IS A FREE-TEXT COLUMN AND category IS A TABLE. The schema uses
-- three treatments for vocabularies, by who owns them and what they are for:
--   * system-defined and fixed  -> VARCHAR + CHECK IN (...)  e.g. status, plan_name
--   * subscriber-defined, needs hierarchy and joins -> lookup table  e.g. categories
--   * subscriber-defined, reporting dimension only  -> free-text VARCHAR  e.g. channel_label
-- Native ENUM is not used: adding a value needs ALTER TABLE and removing one is
-- destructive; a CHECK is an ordinary, named, testable constraint.
-- PK: SURROGATE, because external_ref is the client's identifier.
-- -----------------------------------------------------------------------------
CREATE TABLE transactions (
    transaction_id     BIGINT         NOT NULL AUTO_INCREMENT,
    client_id          BIGINT         NOT NULL,
    customer_id        BIGINT         NOT NULL,
    category_id        INT            NOT NULL,
    source_dataset_id  BIGINT         NOT NULL,
    external_ref       VARCHAR(80)    NOT NULL,
    transaction_date   DATETIME       NOT NULL,
    gross_amount       DECIMAL(12,2)  NOT NULL,
    cost_amount        DECIMAL(12,2)  NOT NULL DEFAULT 0,
    discount_amount    DECIMAL(12,2)  NOT NULL DEFAULT 0,
    refund_amount      DECIMAL(12,2)  NOT NULL DEFAULT 0,
    status             VARCHAR(20)    NOT NULL,
    currency           CHAR(3)        NOT NULL DEFAULT 'TRY',
    channel_label      VARCHAR(40),
    -- No net_amount and no margin column: both derived in v_transaction_totals.
    CONSTRAINT pk_transactions          PRIMARY KEY (transaction_id),
    CONSTRAINT fk_transactions_client   FOREIGN KEY (client_id)
        REFERENCES clients (client_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    -- CASCADE: OmniScore is a data processor, not the client's system of
    -- record. If a person is erased, their behavioural rows go with them.
    -- All three are COMPOSITE with client_id: the customer, the category and the
    -- dataset must belong to the same subscriber as the transaction.
    CONSTRAINT fk_transactions_customer FOREIGN KEY (customer_id, client_id)
        REFERENCES customers (customer_id, client_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    -- RESTRICT: a category still referenced by history cannot be deleted.
    CONSTRAINT fk_transactions_category FOREIGN KEY (category_id, client_id)
        REFERENCES categories (category_id, client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_transactions_dataset  FOREIGN KEY (source_dataset_id, client_id)
        REFERENCES datasets (dataset_id, client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT uq_transactions_external UNIQUE (client_id, external_ref),
    CONSTRAINT chk_transactions_gross    CHECK (gross_amount > 0),
    CONSTRAINT chk_transactions_cost     CHECK (cost_amount >= 0
                                            AND cost_amount <= gross_amount),  -- BR-05
    CONSTRAINT chk_transactions_discount CHECK (discount_amount >= 0),
    CONSTRAINT chk_transactions_refund   CHECK (refund_amount >= 0),
    -- BR-05: money returned plus money never charged cannot exceed the sale.
    CONSTRAINT chk_transactions_net      CHECK (discount_amount + refund_amount
                                                <= gross_amount),
    -- BR-05: the status and the refunded amount must tell the same story --
    -- money is refunded exactly when the status says so.
    CONSTRAINT chk_transactions_refund_status CHECK (
        (refund_amount > 0) = (status IN ('refunded','partially_refunded'))),
    CONSTRAINT chk_transactions_status   CHECK (status IN
        ('completed','pending','cancelled','refunded','partially_refunded')),
    CONSTRAINT chk_transactions_currency CHECK (REGEXP_LIKE(currency, '^[A-Z]{3}$', 'c'))
) ENGINE = InnoDB
  COMMENT = 'Behavioural ledger. Net amount and margin are derived, never stored.';


-- =============================================================================
-- MODULE D -- SCORING
-- =============================================================================

-- -----------------------------------------------------------------------------
-- D1. scoring_models -- per-client weights and thresholds
-- Architectural purpose: thresholds are a business decision, not an
-- engineering one. Keeping them in a table means changing a VIP boundary is an
-- UPDATE, not a code deployment. model_id is also stamped onto every score run,
-- so a historical score can always be traced to the parameters that produced it.
-- PK: SURROGATE.
--
-- BR-13 "exactly one default model per client". A plain UNIQUE(client_id,
-- is_default) would also forbid two NON-default models. MySQL has no partial
-- index, so the rule is expressed with a generated column that holds client_id
-- for the default model and NULL for every other one; UNIQUE ignores NULLs.
-- -----------------------------------------------------------------------------
CREATE TABLE scoring_models (
    model_id             BIGINT         NOT NULL AUTO_INCREMENT,
    client_id            BIGINT         NOT NULL,
    model_name           VARCHAR(60)    NOT NULL,
    w_ltv                DECIMAL(4,3)   NOT NULL DEFAULT 0.300,
    w_trend              DECIMAL(4,3)   NOT NULL DEFAULT 0.250,
    w_engagement         DECIMAL(4,3)   NOT NULL DEFAULT 0.200,
    w_retention          DECIMAL(4,3)   NOT NULL DEFAULT 0.150,
    w_profitability      DECIMAL(4,3)   NOT NULL DEFAULT 0.100,
    churn_floor_days     INT            NOT NULL DEFAULT 14
        COMMENT 'Lower bound for a personal churn threshold: several orders in one week would otherwise declare a customer lost within days. BR-11.',
    churn_fallback_days  INT            NOT NULL DEFAULT 180,
    churn_risk_cap       DECIMAL(4,2)   NOT NULL DEFAULT 3.00,
    ltv_threshold        DECIMAL(12,2)  NOT NULL DEFAULT 150.00,
    is_default           BOOLEAN        NOT NULL DEFAULT FALSE,
    created_at           DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    default_key          BIGINT GENERATED ALWAYS AS (IF(is_default, client_id, NULL)) VIRTUAL
        COMMENT 'BR-13 helper: client_id when this is the default model, else NULL.',
    CONSTRAINT pk_scoring_models      PRIMARY KEY (model_id),
    CONSTRAINT fk_models_client       FOREIGN KEY (client_id)
        REFERENCES clients (client_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    CONSTRAINT uq_models_name         UNIQUE (client_id, model_name),
    -- Tenant key: superkey that composite FKs reference (see TENANT CONSISTENCY).
    CONSTRAINT uq_models_tenant       UNIQUE (model_id, client_id),
    CONSTRAINT ux_models_one_default  UNIQUE (default_key),                     -- BR-13
    CONSTRAINT chk_models_w_ltv       CHECK (w_ltv           BETWEEN 0 AND 1),
    CONSTRAINT chk_models_w_trend     CHECK (w_trend         BETWEEN 0 AND 1),
    CONSTRAINT chk_models_w_engage    CHECK (w_engagement    BETWEEN 0 AND 1),
    CONSTRAINT chk_models_w_retain    CHECK (w_retention     BETWEEN 0 AND 1),
    CONSTRAINT chk_models_w_profit    CHECK (w_profitability BETWEEN 0 AND 1),
    -- BR-12: a weighted average whose weights do not sum to 1 is not an average.
    -- This is a multi-column CHECK: it cannot be expressed on any single column.
    CONSTRAINT chk_models_weights_sum CHECK (
        w_ltv + w_trend + w_engagement + w_retention + w_profitability = 1.000),
    CONSTRAINT chk_models_churn_floor CHECK (churn_floor_days    > 0),
    CONSTRAINT chk_models_churn_back  CHECK (churn_fallback_days > 0),
    CONSTRAINT chk_models_churn_cap   CHECK (churn_risk_cap      > 0),
    CONSTRAINT chk_models_ltv_thresh  CHECK (ltv_threshold      >= 0)
) ENGINE = InnoDB
  COMMENT = 'Per-subscriber weights and thresholds: a business decision kept as data.';


-- -----------------------------------------------------------------------------
-- D2. segments -- the action buckets of one scoring model
-- Architectural purpose: a customer must land in exactly one segment. priority
-- resolves overlap deterministically: the lowest priority that matches wins,
-- which is why high churn risk outranks a high RFM score.
-- PK: SURROGATE.
-- -----------------------------------------------------------------------------
CREATE TABLE segments (
    segment_id      BIGINT        NOT NULL AUTO_INCREMENT,
    model_id        BIGINT        NOT NULL,
    segment_code    VARCHAR(20)   NOT NULL,
    segment_name    VARCHAR(60)   NOT NULL,
    description     TEXT,
    priority        SMALLINT      NOT NULL,
    min_uvs         DECIMAL(5,2)  NOT NULL DEFAULT 0,
    max_uvs         DECIMAL(5,2)  NOT NULL DEFAULT 100,
    max_churn_risk  DECIMAL(4,2),
    min_rfm         DECIMAL(4,3),
    min_propensity  DECIMAL(4,3),
    -- The advertising decision this segment implies. The whole point of the
    -- system is to replace guesswork with these two numbers.
    ad_frequency_per_month  SMALLINT    NOT NULL DEFAULT 0,
    budget_tier             VARCHAR(10) NOT NULL DEFAULT 'none',
    CONSTRAINT pk_segments           PRIMARY KEY (segment_id),
    CONSTRAINT fk_segments_model     FOREIGN KEY (model_id)
        REFERENCES scoring_models (model_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    CONSTRAINT uq_segments_code      UNIQUE (model_id, segment_code),
    -- BR-13: evaluation order must be unambiguous within a model.
    CONSTRAINT uq_segments_priority  UNIQUE (model_id, priority),
    CONSTRAINT chk_segments_priority CHECK (priority > 0),
    CONSTRAINT chk_segments_min_uvs  CHECK (min_uvs BETWEEN 0 AND 100),
    CONSTRAINT chk_segments_max_uvs  CHECK (max_uvs BETWEEN 0 AND 100),
    CONSTRAINT chk_segments_range    CHECK (max_uvs > min_uvs),
    CONSTRAINT chk_segments_churn    CHECK (max_churn_risk IS NULL
                                        OR max_churn_risk >= 0),
    CONSTRAINT chk_segments_rfm      CHECK (min_rfm IS NULL
                                        OR min_rfm BETWEEN 0 AND 1),
    CONSTRAINT chk_segments_prop     CHECK (min_propensity IS NULL
                                        OR min_propensity BETWEEN 0 AND 1),
    CONSTRAINT chk_segments_freq     CHECK (ad_frequency_per_month BETWEEN 0 AND 31),
    CONSTRAINT chk_segments_budget   CHECK (budget_tier IN
        ('none','low','medium','high'))
) ENGINE = InnoDB
  COMMENT = 'Action buckets of one model, evaluated in priority order.';


-- -----------------------------------------------------------------------------
-- D3. score_runs -- one execution of the scoring engine
-- Architectural purpose: gives scores a time dimension and records quota
-- consumption. Without it, "the customer's score" would be a derived value and
-- storing it would violate Conger's rule; with it, each row is a dated
-- measurement that can never be recomputed.
-- PK: SURROGATE.
--
-- BR-09 "at most one run in flight per client": the same generated-column
-- technique as ux_models_one_default -- active_key is client_id while the run
-- is 'running' and NULL once it has finished.
-- -----------------------------------------------------------------------------
CREATE TABLE score_runs (
    run_id          BIGINT       NOT NULL AUTO_INCREMENT,
    client_id       BIGINT       NOT NULL,
    dataset_id      BIGINT       NOT NULL,
    model_id        BIGINT       NOT NULL,
    started_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at     DATETIME,
    status          VARCHAR(12)  NOT NULL DEFAULT 'running',
    rows_scored     INT          NOT NULL DEFAULT 0,
    engine_version  VARCHAR(20)  NOT NULL,
    error_message   TEXT,
    active_key      BIGINT GENERATED ALWAYS AS (IF(status = 'running', client_id, NULL)) VIRTUAL
        COMMENT 'BR-09 helper: client_id while the run is in flight, else NULL.',
    CONSTRAINT pk_score_runs         PRIMARY KEY (run_id),
    CONSTRAINT fk_runs_client        FOREIGN KEY (client_id)
        REFERENCES clients (client_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    -- RESTRICT on both: a run must always be able to say which data and which
    -- parameters produced it. That audit trail outlives convenience.
    -- Composite: the dataset and the model must be this subscriber's own.
    CONSTRAINT fk_runs_dataset       FOREIGN KEY (dataset_id, client_id)
        REFERENCES datasets (dataset_id, client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_runs_model         FOREIGN KEY (model_id, client_id)
        REFERENCES scoring_models (model_id, client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT ux_runs_one_active    UNIQUE (active_key),                       -- BR-09
    -- Tenant key: superkey that composite FKs reference (see TENANT CONSISTENCY).
    CONSTRAINT uq_runs_tenant        UNIQUE (run_id, client_id),
    CONSTRAINT chk_runs_status       CHECK (status IN ('running','success','failed')),
    CONSTRAINT chk_runs_rows         CHECK (rows_scored >= 0),
    CONSTRAINT chk_runs_times        CHECK (finished_at IS NULL
                                         OR finished_at >= started_at),
    -- A run is unfinished if and only if it is still running. This rules out
    -- both "finished but still running" and "running with an end time".
    CONSTRAINT chk_runs_consistency  CHECK ((status = 'running')
                                            = (finished_at IS NULL))
) ENGINE = InnoDB
  COMMENT = 'One engine execution: time dimension of scores and the quota ledger.';


-- -----------------------------------------------------------------------------
-- D4. customer_scores -- the run-stamped score snapshot   [M:N JUNCTION]
-- Resolves the many-to-many relationship between score_runs and customers, and
-- carries the scores as its own attributes (an associative entity).
--
-- WHY THIS IS NOT A VIOLATION OF CONGER'S CALCULATED-FIELD RULE:
-- the test is "can this value be recovered from current data?". An order total
-- can (recompute from the lines). A score from 1 November cannot: transactions
-- were added, refunds posted and thresholds changed since. A value that cannot
-- be recomputed is not derived, it is a measurement. The run_id in the primary
-- key is exactly what turns this table from a derived column into a time series.
--
-- PK: COMPOSITE (run_id, customer_id) -- naturally unique, and that uniqueness
-- is itself the business rule BR-10: one score per customer per run.
-- -----------------------------------------------------------------------------
CREATE TABLE customer_scores (
    run_id            BIGINT        NOT NULL,
    customer_id       BIGINT        NOT NULL,
    segment_id        BIGINT        NOT NULL,
    recency_days      INT           NOT NULL,
    frequency         INT           NOT NULL,
    monetary_net      DECIMAL(12,2) NOT NULL,
    rfm_score         DECIMAL(4,3)  NOT NULL,
    propensity_score  DECIMAL(4,3)  NOT NULL,
    churn_risk        DECIMAL(5,3)  NOT NULL,
    c_ltv             DECIMAL(5,2)  NOT NULL,
    c_trend           DECIMAL(5,2)  NOT NULL,
    c_engagement      DECIMAL(5,2)  NOT NULL,
    c_retention       DECIMAL(5,2)  NOT NULL,
    c_profitability   DECIMAL(5,2)  NOT NULL,
    uvs               DECIMAL(5,2)  NOT NULL,
    CONSTRAINT pk_customer_scores   PRIMARY KEY (run_id, customer_id),   -- BR-10
    CONSTRAINT fk_scores_run        FOREIGN KEY (run_id)
        REFERENCES score_runs (run_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    CONSTRAINT fk_scores_customer   FOREIGN KEY (customer_id)
        REFERENCES customers (customer_id) ON DELETE CASCADE ON UPDATE RESTRICT,
    -- RESTRICT: a segment definition that historical scores point at cannot be
    -- deleted, or those scores would become unreadable.
    CONSTRAINT fk_scores_segment    FOREIGN KEY (segment_id)
        REFERENCES segments (segment_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT chk_scores_recency   CHECK (recency_days >= 0),
    CONSTRAINT chk_scores_frequency CHECK (frequency    >= 0),
    CONSTRAINT chk_scores_rfm       CHECK (rfm_score        BETWEEN 0 AND 1),
    CONSTRAINT chk_scores_prop      CHECK (propensity_score BETWEEN 0 AND 1),
    CONSTRAINT chk_scores_churn     CHECK (churn_risk       BETWEEN 0 AND 3),  -- BR-11
    CONSTRAINT chk_scores_c_ltv     CHECK (c_ltv            BETWEEN 0 AND 100),
    CONSTRAINT chk_scores_c_trend   CHECK (c_trend          BETWEEN 0 AND 100),
    CONSTRAINT chk_scores_c_engage  CHECK (c_engagement     BETWEEN 0 AND 100),
    CONSTRAINT chk_scores_c_retain  CHECK (c_retention      BETWEEN 0 AND 100),
    CONSTRAINT chk_scores_c_profit  CHECK (c_profitability  BETWEEN 0 AND 100),
    CONSTRAINT chk_scores_uvs       CHECK (uvs              BETWEEN 0 AND 100)
) ENGINE = InnoDB
  COMMENT = 'M:N junction score_runs x customers; a run-stamped measurement (BR-10).';


-- =============================================================================
-- MODULE E -- COMPLIANCE (KVKK / GDPR accountability)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- E1. export_documents -- the legal record of every audience export
-- Architectural purpose: an exported audience file is personal data leaving
-- the system. KVKK art. 12 / GDPR art. 5(2) (accountability) require the data
-- controller to be able to show, later, what left, when, on which scoring run
-- and under which segment selection. Each export therefore gets an official,
-- GAPLESS, sequential document number per subscriber per year:
--     EXP-2026-000001, EXP-2026-000002, ...
-- A missing number would be indistinguishable from a deleted record, which is
-- exactly what an auditor looks for.
--
-- WHY NOT AUTO_INCREMENT for the number: InnoDB hands out an AUTO_INCREMENT
-- value before the transaction commits; a rolled-back insert burns it and
-- leaves a gap. The number is instead assigned by trigger inside the inserting
-- transaction, as MAX + 1 for (client, year), while the application holds the
-- subscriber's clients row FOR UPDATE -- the same lock target as the quota
-- check (BR-08), so two exports of one subscriber are serialised. A rollback
-- takes the number with it. uq_exports_number is the last line of defence.
-- Documents are immutable: UPDATE and DELETE are refused by trigger.
--
-- Data minimisation: the exported rows themselves are NOT copied here -- only
-- their count. Storing a second copy of the audience would double the personal
-- data held, for no purpose.
-- PK: SURROGATE. The natural key (client_id, doc_year, doc_seq) is kept as a
-- UNIQUE constraint; document_no is its human-readable rendering. doc_year and
-- document_no are VIRTUAL generated columns: derived, so not stored (Conger).
-- -----------------------------------------------------------------------------
CREATE TABLE export_documents (
    document_id     BIGINT        NOT NULL AUTO_INCREMENT,
    client_id       BIGINT        NOT NULL,
    run_id          BIGINT        NOT NULL,
    created_at      DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    doc_seq         INT           NOT NULL DEFAULT 0
        COMMENT 'Gapless sequence within (client_id, doc_year), assigned by trigger. BR-16.',
    -- Both derived values are VIRTUAL: computed on read, never stored (Conger p.55).
    doc_year        SMALLINT      GENERATED ALWAYS AS (YEAR(created_at)) VIRTUAL
        COMMENT 'Derived from created_at; never stored.',
    document_no     VARCHAR(20)   GENERATED ALWAYS AS
                        (CONCAT('EXP-', YEAR(created_at), '-', LPAD(doc_seq, 6, '0'))) VIRTUAL
        COMMENT 'Human-readable rendering of (doc_year, doc_seq); never stored.',
    rows_exported   INT           NOT NULL,
    rows_withheld   INT           NOT NULL
        COMMENT 'Selected customers kept out of the file: no consent (BR-14) or no budget.',
    CONSTRAINT pk_export_documents   PRIMARY KEY (document_id),
    -- RESTRICT on both: a legal record outlives the subscriber's convenience.
    CONSTRAINT fk_exports_client     FOREIGN KEY (client_id)
        REFERENCES clients (client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    -- Composite: a document can only cite its own subscriber's run.
    CONSTRAINT fk_exports_run        FOREIGN KEY (run_id, client_id)
        REFERENCES score_runs (run_id, client_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT uq_exports_number     UNIQUE (client_id, doc_year, doc_seq),  -- BR-16
    CONSTRAINT chk_exports_seq       CHECK (doc_seq > 0),
    CONSTRAINT chk_exports_rows      CHECK (rows_exported >= 0 AND rows_withheld >= 0)
) ENGINE = InnoDB
  COMMENT = 'Legal record of each audience export: gapless document number, immutable (BR-16).';


-- -----------------------------------------------------------------------------
-- E2. export_document_segments -- which segments one export contained
-- Architectural purpose: an export selects one or more segments, and a segment
-- appears in many exports -- a MANY-TO-MANY relationship. It is resolved by
-- this junction table rather than a "vip,aggressive" text column on
-- export_documents, which would break 1NF (a list in a cell), make "which
-- documents ever contained the VIP segment?" a string search, and let a code
-- that no longer exists sit in a legal record unnoticed.
-- PK: COMPOSITE (document_id, segment_id) -- the pair is the fact; a surrogate
-- key would allow the same segment twice on one document.
-- RESTRICT on both sides: a segment named in a legal record cannot disappear.
-- Trigger export_document_segments_same_model: the segment must belong to the
-- scoring model of the document's run (cross-table, so not a CHECK).
-- -----------------------------------------------------------------------------
CREATE TABLE export_document_segments (
    document_id     BIGINT        NOT NULL,
    segment_id      BIGINT        NOT NULL,
    CONSTRAINT pk_export_document_segments PRIMARY KEY (document_id, segment_id),
    CONSTRAINT fk_expseg_document    FOREIGN KEY (document_id)
        REFERENCES export_documents (document_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_expseg_segment     FOREIGN KEY (segment_id)
        REFERENCES segments (segment_id) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE = InnoDB
  COMMENT = 'M:N junction: the segments contained in one export document (BR-16).';


-- =============================================================================
-- PERFORMANCE INDEXES -- matching the engine's actual access patterns
-- (InnoDB also creates an index for every foreign key that lacks one.)
-- =============================================================================

-- Every LTV, recency and purchase-gap view scans a customer's transactions in
-- date order.
-- client_id sits in the middle so that this one index also serves the composite
-- FK (customer_id, client_id); a customer has a single client_id, so rows stay in
-- date order within a customer. (Found by the AI audit: InnoDB had been keeping
-- a second, redundant index for the FK.)
CREATE INDEX idx_transactions_customer_date ON transactions (customer_id, client_id, transaction_date);

-- The quota check (BR-08) sums rows_scored for one client in one period.
CREATE INDEX idx_runs_client_started ON score_runs (client_id, started_at);

-- The dashboard groups the latest run by segment.
CREATE INDEX idx_scores_run_segment ON customer_scores (run_id, segment_id);

-- The dashboard breaks revenue down by channel, per subscriber.
CREATE INDEX idx_transactions_channel ON transactions (client_id, channel_label);


-- =============================================================================
-- TRIGGERS -- rules a CHECK constraint cannot hold
--
-- A CHECK can only see the columns of the row being written. BR-04 and BR-07
-- have to consult a different table, so a trigger is the only declarative
-- option left. Everything expressible as a constraint is a constraint.
--
-- Errors are raised with SIGNAL SQLSTATE '45000' (MySQL error 1644); the
-- message always starts with the rule id, which the application translates.
-- DELIMITER is a client command (Workbench and the mysql CLI both honour it).
-- =============================================================================

DELIMITER $$

-- -----------------------------------------------------------------------------
-- BR-04: a dataset cannot be marked 'validated' until the three mandatory
-- canonical fields have been mapped. Scoring an unmapped dataset would silently
-- produce customers with no identifier and transactions with no amount.
-- One procedure, two triggers: MySQL binds a trigger to a single event, and a
-- rule that can be bypassed by INSERTing the final state directly is not a rule.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE assert_dataset_mappings (IN p_dataset_id BIGINT)
BEGIN
    DECLARE v_missing VARCHAR(200);
    DECLARE v_message VARCHAR(128);

    SELECT GROUP_CONCAT(req.field ORDER BY req.field SEPARATOR ', ')
      INTO v_missing
      FROM (SELECT 'customer' AS entity, 'external_ref' AS field
            UNION ALL SELECT 'transaction', 'transaction_date'
            UNION ALL SELECT 'transaction', 'gross_amount') AS req
     WHERE NOT EXISTS (
           SELECT 1 FROM column_mappings cm
            WHERE cm.dataset_id    = p_dataset_id
              AND cm.target_entity = req.entity
              AND cm.target_field  = req.field);

    IF v_missing IS NOT NULL THEN
        SET v_message = LEFT(CONCAT('BR-04: dataset ', p_dataset_id,
                                    ' cannot be validated, unmapped mandatory field(s): ',
                                    v_missing), 128);
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_message;
    END IF;
END$$

CREATE TRIGGER datasets_validate_on_insert
BEFORE INSERT ON datasets
FOR EACH ROW
BEGIN
    -- 'scored' is checked too: inserting the final state directly must not
    -- skip the rule (a run on a 'scored' dataset is allowed by BR-07).
    IF NEW.status IN ('validated', 'scored') THEN
        CALL assert_dataset_mappings(NEW.dataset_id);
    END IF;
END$$

CREATE TRIGGER datasets_validate_on_update
BEFORE UPDATE ON datasets
FOR EACH ROW
BEGIN
    IF NEW.status IN ('validated', 'scored') AND NOT (OLD.status <=> NEW.status) THEN
        CALL assert_dataset_mappings(NEW.dataset_id);
    END IF;
END$$


-- -----------------------------------------------------------------------------
-- BR-07: a scoring run may only be opened on a dataset that passed validation.
-- Without this, a half-imported upload could consume the client's monthly quota
-- and produce scores nobody can trust.
-- -----------------------------------------------------------------------------
CREATE TRIGGER score_runs_require_validated
BEFORE INSERT ON score_runs
FOR EACH ROW
BEGIN
    DECLARE v_status  VARCHAR(16);
    DECLARE v_owner   BIGINT;
    DECLARE v_message VARCHAR(128);

    SELECT status, client_id INTO v_status, v_owner
      FROM datasets
     WHERE dataset_id = NEW.dataset_id;

    -- A dataset that does not exist is left to fk_runs_dataset (error 1452).
    IF v_status IS NOT NULL AND v_status NOT IN ('validated', 'scored') THEN
        SET v_message = CONCAT('BR-07: dataset ', NEW.dataset_id, ' is in status ''',
                               v_status, ''', scoring requires ''validated''');
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_message;
    END IF;

    -- Tenant isolation: a run must not reference another client's dataset.
    IF v_owner IS NOT NULL AND v_owner <> NEW.client_id THEN
        SET v_message = CONCAT('BR-07: dataset ', NEW.dataset_id, ' belongs to client ',
                               v_owner, ', not client ', NEW.client_id);
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_message;
    END IF;
END$$


-- -----------------------------------------------------------------------------
-- A category cannot be its own parent (structural rule of the category tree).
-- On INSERT the check applies only when the id is supplied explicitly: an
-- AUTO_INCREMENT row cannot point at an id that does not exist yet.
-- -----------------------------------------------------------------------------
CREATE TRIGGER categories_no_self_parent_insert
BEFORE INSERT ON categories
FOR EACH ROW
BEGIN
    IF NEW.parent_category_id IS NOT NULL AND NEW.parent_category_id = NEW.category_id THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'CAT-01: a category cannot be its own parent';
    END IF;
END$$

-- On UPDATE the tree can also gain a longer cycle (A -> B -> A), which would
-- make every WITH RECURSIVE walk of the tree fail. Walk up from the new parent:
-- reaching this category means the change would close a loop. (An INSERT
-- cannot close a cycle: a new row has no descendants yet.)
CREATE TRIGGER categories_no_self_parent_update
BEFORE UPDATE ON categories
FOR EACH ROW
BEGIN
    DECLARE v_node  INT DEFAULT NEW.parent_category_id;
    DECLARE v_steps INT DEFAULT 0;
    WHILE v_node IS NOT NULL AND v_steps < 1000 DO
        IF v_node = NEW.category_id THEN
            SIGNAL SQLSTATE '45000'
                SET MESSAGE_TEXT = 'CAT-01: a category cannot be its own parent or ancestor';
        END IF;
        SELECT parent_category_id INTO v_node FROM categories WHERE category_id = v_node;
        SET v_steps = v_steps + 1;
    END WHILE;
END$$


-- -----------------------------------------------------------------------------
-- BR-16: gapless document numbering for export_documents.
-- The number is computed here, inside the inserting transaction, never taken
-- from AUTO_INCREMENT. Callers serialise concurrent exports of one subscriber
-- by locking its clients row FOR UPDATE first (app/service.py, export_audience).
-- Whatever the caller sends for doc_seq is overwritten.
-- -----------------------------------------------------------------------------
CREATE TRIGGER export_documents_number
BEFORE INSERT ON export_documents
FOR EACH ROW
BEGIN
    -- The date is the server's, never the caller's: a document cannot be
    -- backdated, and the year (hence the numbering series) cannot be chosen.
    SET NEW.created_at = CURRENT_TIMESTAMP;
    IF NOT EXISTS (SELECT 1 FROM score_runs r
                    WHERE r.run_id = NEW.run_id AND r.status = 'success') THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'BR-16: only a successful scoring run can be exported';
    END IF;
    SET NEW.doc_seq = (SELECT COALESCE(MAX(e.doc_seq), 0) + 1
                         FROM export_documents e
                        WHERE e.client_id = NEW.client_id
                          AND e.doc_year  = YEAR(NEW.created_at));
END$$

-- Documents are immutable: a corrected export is a NEW document, never an edit.
CREATE TRIGGER export_documents_no_update
BEFORE UPDATE ON export_documents
FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'BR-16: export documents are immutable and cannot be changed';
END$$

CREATE TRIGGER export_documents_no_delete
BEFORE DELETE ON export_documents
FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'BR-16: export documents are immutable and cannot be deleted';
END$$

-- The segment lines of a document: only segments of the run's own model, and
-- as immutable as the document itself.
CREATE TRIGGER export_document_segments_same_model
BEFORE INSERT ON export_document_segments
FOR EACH ROW
BEGIN
    IF NOT EXISTS (SELECT 1
                     FROM export_documents d
                     JOIN score_runs r ON r.run_id   = d.run_id
                     JOIN segments   s ON s.model_id = r.model_id
                    WHERE d.document_id = NEW.document_id
                      AND s.segment_id  = NEW.segment_id) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'BR-16: an exported segment must belong to the model of the export run';
    END IF;
END$$

-- -----------------------------------------------------------------------------
-- TENANT / BR-10: a score row must not mix subscribers or models. Its customer
-- must belong to the run's subscriber, and its segment to the run's model.
-- customer_scores carries no client_id / model_id of its own: adding them for a
-- composite FK would make them depend on run_id alone -- a partial dependency
-- on half of the key, i.e. a 2NF violation (final report §4.2, proof 2). So
-- this one cross-table rule is a trigger.
-- -----------------------------------------------------------------------------
CREATE TRIGGER customer_scores_same_tenant
BEFORE INSERT ON customer_scores
FOR EACH ROW
BEGIN
    IF NOT EXISTS (SELECT 1
                     FROM score_runs r
                     JOIN customers  c ON c.customer_id = NEW.customer_id
                                      AND c.client_id   = r.client_id
                     JOIN segments   s ON s.segment_id  = NEW.segment_id
                                      AND s.model_id    = r.model_id
                    WHERE r.run_id = NEW.run_id) THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'TENANT: a score must use the run''s own subscriber and model';
    END IF;
END$$

CREATE TRIGGER export_document_segments_no_update
BEFORE UPDATE ON export_document_segments
FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'BR-16: export documents are immutable and cannot be changed';
END$$

CREATE TRIGGER export_document_segments_no_delete
BEFORE DELETE ON export_document_segments
FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'BR-16: export documents are immutable and cannot be deleted';
END$$

DELIMITER ;
