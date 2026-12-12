-- =============================================================================
-- OmniScore -- 05_constraint_tests.sql  --  Deliberate violations (MySQL 8.4)
--
-- Every business rule the database enforces is attacked here once, on purpose.
-- A test PASSES when the statement is rejected with the expected MySQL error
-- number AND the expected constraint (or trigger rule id) is named in the
-- error -- not merely "an error": a CHECK that fires for the wrong reason is a
-- bug that happens to look like a pass.
--
-- The error numbers are the ones the application translates (app/errors.py):
--   1062 duplicate key (UNIQUE / PK)     1451 parent row still referenced
--   1452 child row points at nothing     3819 CHECK constraint violated
--   1644 SIGNAL raised by a trigger
--
-- Run AFTER 01, 04, 02 (an engine run is not required). All test statements run inside one
-- transaction that ends in ROLLBACK, so the file leaves no data behind and can
-- be run again at any time (MySQL Workbench: open and execute).
-- =============================================================================

SET NAMES utf8mb4;
USE omniscore;

-- Test results live in a session-private temporary table.
DROP TEMPORARY TABLE IF EXISTS test_results;
CREATE TEMPORARY TABLE test_results (
    test_id   VARCHAR(8),
    rule_id   VARCHAR(12),
    passed    BOOLEAN,
    detail    VARCHAR(400)
);

-- expect_violation: run one statement, which MUST fail with the given MySQL
-- error number, and whose error message MUST name the given constraint or rule.
-- The error is caught by an EXIT HANDLER inside the inner block, so a rejected
-- statement does not stop the script; MySQL rolls back only that statement.
DROP PROCEDURE IF EXISTS expect_violation;
DELIMITER $$
CREATE PROCEDURE expect_violation (IN p_test VARCHAR(8), IN p_rule VARCHAR(12),
                                   IN p_sql TEXT, IN p_errno INT, IN p_name VARCHAR(64))
BEGIN
    DECLARE v_errno   INT DEFAULT 0;
    DECLARE v_message VARCHAR(400) DEFAULT '';

    attempt: BEGIN
        DECLARE EXIT HANDLER FOR SQLEXCEPTION
            GET DIAGNOSTICS CONDITION 1 v_errno = MYSQL_ERRNO, v_message = MESSAGE_TEXT;
        SET @expect_sql = p_sql;
        PREPARE stmt FROM @expect_sql;
        EXECUTE stmt;
    END attempt;
    DEALLOCATE PREPARE stmt;

    IF v_errno = 0 THEN
        INSERT INTO test_results VALUES (p_test, p_rule, FALSE,
            'NOT REJECTED -- the statement succeeded');
    ELSE
        INSERT INTO test_results VALUES (p_test, p_rule,
            v_errno = p_errno AND INSTR(v_message, p_name) > 0,
            LEFT(CONCAT(v_errno, ' -- ', v_message), 400));
    END IF;
END$$
DELIMITER ;

START TRANSACTION;

-- T01 · BR-01 · a customer reference is unique within one subscriber ...
CALL expect_violation('T01', 'BR-01',
    "INSERT INTO customers (client_id, source_dataset_id, external_ref)
     VALUES (1, 1, 'ATL-1001')",
    1062, 'uq_customers_external');

-- ... but NOT across subscribers: the same reference under client 2 is legal.
INSERT INTO customers (client_id, source_dataset_id, external_ref) VALUES (2, 3, 'ATL-1001');

-- T02 · BR-02 · an e-mail, if present, must look like one
CALL expect_violation('T02', 'BR-02',
    "INSERT INTO customers (client_id, source_dataset_id, external_ref, email)
     VALUES (1, 1, 'ATL-9002', 'not-an-email')",
    3819, 'chk_customers_email');

-- T03 · BR-03 · one canonical field is fed by exactly one CSV column
CALL expect_violation('T03', 'BR-03',
    "INSERT INTO column_mappings (dataset_id, source_column, target_entity, target_field)
     VALUES (1, 'ikinci_tutar', 'transaction', 'gross_amount')",
    1062, 'uq_mappings_target');

-- T04 · BR-04 · a dataset cannot be validated while a mandatory field is unmapped
CALL expect_violation('T04', 'BR-04',
    "UPDATE datasets SET status = 'validated' WHERE dataset_id = 5",
    1644, 'BR-04');

-- T05 · BR-05 · discount + refund may not exceed gross
CALL expect_violation('T05', 'BR-05',
    "INSERT INTO transactions (client_id, customer_id, category_id, source_dataset_id,
                               external_ref, transaction_date, gross_amount,
                               discount_amount, refund_amount, status)
     VALUES (1, 1, 3, 1, 'ATL-T05', CURRENT_TIMESTAMP, 100.00, 60.00, 50.00,
             'partially_refunded')",
    3819, 'chk_transactions_net');

-- T06 · BR-07 · a scoring run may only be opened on a validated dataset
CALL expect_violation('T06', 'BR-07',
    "INSERT INTO score_runs (client_id, dataset_id, model_id, engine_version)
     VALUES (3, 5, 3, 'test')",
    1644, 'BR-07');

-- T07 · BR-09 · at most one run in flight per subscriber.
-- Setup: client 1 has a run in progress (inside this transaction only).
INSERT INTO score_runs (client_id, dataset_id, model_id, status, engine_version)
VALUES (1, 1, 1, 'running', 'test');
CALL expect_violation('T07', 'BR-09',
    "INSERT INTO score_runs (client_id, dataset_id, model_id, status, engine_version)
     VALUES (1, 1, 1, 'running', 'test')",
    1062, 'ux_runs_one_active');

-- T08 · BR-10 · a customer is scored at most once per run (composite PK)
-- Self-contained: the same (run, customer) pair twice in one statement, so the
-- test does not depend on the scoring engine having run (Workbench order
-- 01 -> 04 -> 02 -> 05 works). Run, customer and segment of subscriber 3.
CALL expect_violation('T08', 'BR-10',
    "INSERT INTO customer_scores (run_id, customer_id, segment_id, recency_days, frequency,
         monetary_net, rfm_score, propensity_score, churn_risk, c_ltv, c_trend,
         c_engagement, c_retention, c_profitability, uvs)
     SELECT r.run_id, c.customer_id, s.segment_id, 10, 3, 500, 0.5, 0.5, 0.5,
            50, 50, 50, 50, 50, 50
       FROM (SELECT MIN(run_id) AS run_id FROM score_runs WHERE client_id = 3) r
       JOIN (SELECT MIN(customer_id) AS customer_id FROM customers WHERE client_id = 3) c
       JOIN (SELECT MIN(s.segment_id) AS segment_id FROM segments s
               JOIN scoring_models m ON m.model_id = s.model_id
              WHERE m.client_id = 3) s
       JOIN (SELECT 1 AS n UNION ALL SELECT 2) twice",
    1062, 'PRIMARY');

-- T09 · BR-12 · the five weights must sum to exactly 1.000 (here: 0.950)
CALL expect_violation('T09', 'BR-12',
    "UPDATE scoring_models SET w_ltv = 0.250 WHERE model_id = 1",
    3819, 'chk_models_weights_sum');

-- T10 · BR-13 · one default model per subscriber
CALL expect_violation('T10', 'BR-13',
    "INSERT INTO scoring_models (client_id, model_name, is_default)
     VALUES (1, 'İkinci varsayılan', TRUE)",
    1062, 'ux_models_one_default');

-- T11 · RESTRICT (1451) · an upload that customers came from cannot be deleted
CALL expect_violation('T11', 'RESTRICT',
    "DELETE FROM datasets WHERE dataset_id = 1",
    1451, 'fk_customers_dataset');

-- T12 · FK (1452) · a transaction cannot point at a customer that does not exist
CALL expect_violation('T12', 'FK',
    "INSERT INTO transactions (client_id, customer_id, category_id, source_dataset_id,
                               external_ref, transaction_date, gross_amount, status)
     VALUES (1, 999999, 3, 1, 'ATL-T12', CURRENT_TIMESTAMP, 10.00, 'completed')",
    1452, 'fk_transactions_customer');

-- T13 · tree · a category cannot be its own parent (trigger)
CALL expect_violation('T13', 'CAT-01',
    "UPDATE categories SET parent_category_id = category_id WHERE category_id = 3",
    1644, 'CAT-01');

-- T14 · format · country codes are two UPPER-case letters (case-sensitive REGEXP)
CALL expect_violation('T14', 'FORMAT',
    "INSERT INTO customers (client_id, source_dataset_id, external_ref, country_code)
     VALUES (1, 1, 'ATL-9014', 'tr')",
    3819, 'chk_customers_country');

-- T15 · BR-16 · an export document can never be edited ...
CALL expect_violation('T15', 'BR-16',
    "UPDATE export_documents SET rows_exported = 0 WHERE client_id = 3",
    1644, 'BR-16');

-- T16 · BR-16 · ... nor deleted (a missing number would hide a record)
CALL expect_violation('T16', 'BR-16',
    "DELETE FROM export_documents WHERE client_id = 3",
    1644, 'BR-16');

-- T17 · BR-16 · the scoring run an export was taken from cannot be deleted (1451):
-- the legal record must always be able to say which scores left the system.
CALL expect_violation('T17', 'BR-16',
    "DELETE FROM score_runs WHERE run_id = 1",
    1451, 'fk_exports_run');

-- T18 · BR-16 · the number is assigned by the database, not the caller: a
-- forged doc_seq is overwritten by the trigger, so the next number is still
-- MAX + 1 and no gap appears.
INSERT INTO export_documents (client_id, run_id, rows_exported, rows_withheld, doc_seq)
VALUES (3, 1, 0, 0, 999);
INSERT INTO test_results
SELECT 'T18', 'BR-16',
       MAX(doc_seq) = COUNT(*) AND MIN(doc_seq) = 1,
       CONCAT('client 3: ', COUNT(*), ' documents, numbers 1..', MAX(doc_seq),
              ' (forged 999 ignored)')
FROM export_documents
WHERE client_id = 3 AND doc_year = YEAR(CURRENT_DATE);

-- T19 · tenant · a document cannot cite another subscriber's scoring run
-- (composite FK (run_id, client_id) -> score_runs (run_id, client_id))
CALL expect_violation('T19', 'TENANT',
    "INSERT INTO export_documents (client_id, run_id, rows_exported, rows_withheld)
     SELECT 1, MIN(run_id), 0, 0 FROM score_runs WHERE client_id = 3",
    1452, 'fk_exports_run');

-- T20 · BR-16 / M:N · a document's segment must come from the run's own model
CALL expect_violation('T20', 'BR-16',
    "INSERT INTO export_document_segments (document_id, segment_id)
     SELECT (SELECT MIN(document_id) FROM export_documents WHERE client_id = 3),
            (SELECT MIN(s.segment_id) FROM segments s
               JOIN scoring_models m ON m.model_id = s.model_id WHERE m.client_id = 1)",
    1644, 'model of the export run');

-- T21 · BR-16 / M:N · the segment lines are as immutable as the document
CALL expect_violation('T21', 'BR-16',
    "DELETE FROM export_document_segments
      WHERE document_id = (SELECT MIN(document_id) FROM export_documents WHERE client_id = 3)",
    1644, 'BR-16');

-- T22 · M:N · a segment named in a legal record cannot be deleted (1451).
-- Set-up: a fresh segment that no score points at, exported once -- so the only
-- reference left is the junction row and the error must name fk_expseg_segment.
INSERT INTO segments (model_id, segment_code, segment_name, priority)
SELECT m.model_id, 'test_t22', 'T22', 99 FROM scoring_models m
 WHERE m.client_id = 3 AND m.is_default;
INSERT INTO export_documents (client_id, run_id, rows_exported, rows_withheld)
SELECT 3, MAX(r.run_id), 0, 0 FROM score_runs r
  JOIN scoring_models m ON m.model_id = r.model_id
 WHERE r.client_id = 3 AND m.is_default;
SET @t22_segment = (SELECT segment_id FROM segments WHERE segment_code = 'test_t22');
INSERT INTO export_document_segments (document_id, segment_id)
SELECT MAX(d.document_id), @t22_segment FROM export_documents d WHERE d.client_id = 3;
CALL expect_violation('T22', 'BR-16',
    "DELETE FROM segments WHERE segment_id = @t22_segment",   -- by PK: Workbench safe mode
    1451, 'fk_expseg_segment');

-- T23 · tenant · a transaction of subscriber 1 cannot point at a customer of
-- subscriber 2, even though both rows exist (composite FK with client_id)
CALL expect_violation('T23', 'TENANT',
    "INSERT INTO transactions (client_id, customer_id, category_id, source_dataset_id,
                               external_ref, transaction_date, gross_amount, status)
     SELECT 1,
            (SELECT MIN(customer_id) FROM customers  WHERE client_id = 2),
            (SELECT MIN(category_id) FROM categories WHERE client_id = 1),
            (SELECT MIN(dataset_id)  FROM datasets   WHERE client_id = 1),
            'T23-X', NOW(), 10, 'completed'",
    1452, 'fk_transactions_customer');

-- ---- Added after the AI final system audit (final report §5.4) ----------

-- T24 · CAT-01 · the category tree cannot gain a cycle (A -> B -> A) on UPDATE
SET @t24_child  = (SELECT MIN(category_id) FROM categories WHERE parent_category_id IS NOT NULL);
SET @t24_parent = (SELECT parent_category_id FROM categories WHERE category_id = @t24_child);
CALL expect_violation('T24', 'CAT-01',
    "UPDATE categories SET parent_category_id = @t24_child WHERE category_id = @t24_parent",
    1644, 'ancestor');

-- T25 · BR-05 · status and refunded amount must agree ('refunded' with no refund)
CALL expect_violation('T25', 'BR-05',
    "INSERT INTO transactions (client_id, customer_id, category_id, source_dataset_id,
                               external_ref, transaction_date, gross_amount, status)
     VALUES (1, 1, 3, 1, 'ATL-T25', CURRENT_TIMESTAMP, 100.00, 'refunded')",
    3819, 'chk_transactions_refund_status');

-- T26 · TENANT · a score row cannot put subscriber 2's customer into subscriber 3's run
CALL expect_violation('T26', 'TENANT',
    "INSERT INTO customer_scores (run_id, customer_id, segment_id, recency_days, frequency,
         monetary_net, rfm_score, propensity_score, churn_risk, c_ltv, c_trend,
         c_engagement, c_retention, c_profitability, uvs)
     SELECT (SELECT MIN(run_id) FROM score_runs WHERE client_id = 3),
            (SELECT MIN(customer_id) FROM customers WHERE client_id = 2),
            (SELECT MIN(s.segment_id) FROM segments s
               JOIN scoring_models m ON m.model_id = s.model_id WHERE m.client_id = 3),
            10, 3, 500, 0.5, 0.5, 0.5, 50, 50, 50, 50, 50, 50",
    1644, 'TENANT');

-- T27 · BR-04 · the final status 'scored' cannot be inserted directly to skip validation
CALL expect_violation('T27', 'BR-04',
    "INSERT INTO datasets (client_id, dataset_name, source_filename, file_row_count, status)
     VALUES (3, 'T27 bypass', 't27.csv', 10, 'scored')",
    1644, 'BR-04');

-- T28 · BR-16 · a key referenced by a legal record cannot be changed: ON UPDATE
-- RESTRICT (a cascaded update would bypass the immutability triggers)
SET @t28_segment = (SELECT MIN(segment_id) FROM export_document_segments);
CALL expect_violation('T28', 'BR-16',
    "UPDATE segments SET segment_id = segment_id + 100000 WHERE segment_id = @t28_segment",
    1451, 'fk_expseg_segment');

-- T29 · BR-16 · only a successful run can be exported
INSERT INTO score_runs (client_id, dataset_id, model_id, status, finished_at, engine_version)
VALUES (3, 4, 3, 'failed', CURRENT_TIMESTAMP, 'test');
SET @t29_run = LAST_INSERT_ID();
CALL expect_violation('T29', 'BR-16',
    "INSERT INTO export_documents (client_id, run_id, rows_exported, rows_withheld)
     VALUES (3, @t29_run, 0, 0)",
    1644, 'successful scoring run');

-- -----------------------------------------------------------------------------
-- Report (read before ROLLBACK: the temporary table is transactional too)
-- -----------------------------------------------------------------------------
SELECT test_id, rule_id, IF(passed, 'PASS', 'FAIL') AS result, detail
FROM test_results ORDER BY test_id;

SELECT SUM(passed) AS passed, SUM(NOT passed) AS failed FROM test_results;

ROLLBACK;

DROP PROCEDURE expect_violation;
DROP TEMPORARY TABLE test_results;
