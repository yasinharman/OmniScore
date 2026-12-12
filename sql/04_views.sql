-- =============================================================================
-- OmniScore -- 04_views.sql  --  Derived attributes (MySQL 8.4)
--
-- Conger, Hands-On Database, 2nd ed., p.55: a value that can be recomputed
-- from existing data is never stored as a static column. Every figure the
-- scoring engine, the advertising decision and the dashboard need is derived
-- here instead.
--
-- Run AFTER 01_schema_ddl.sql (MySQL Workbench: open and execute; or
--   mysql -u root -p omniscore < sql/04_views.sql).
--
-- The valid-transaction filter (BR-06) is defined once, in v_transaction_totals,
-- and every other view inherits it. Repeating it in seven places would
-- guarantee that one day one of them is forgotten and two different lifetime
-- values exist in the same system.
-- MySQL has no COMMENT ON VIEW; each view is documented by the comment above it.
-- =============================================================================

SET NAMES utf8mb4;
USE omniscore;

-- -----------------------------------------------------------------------------
-- 1) v_transaction_totals -- the net value of one transaction
-- Replaces a stored net_amount / margin_amount column pair.
-- -----------------------------------------------------------------------------
CREATE VIEW v_transaction_totals AS
SELECT t.transaction_id,
       t.client_id,
       t.customer_id,
       t.category_id,
       t.transaction_date,
       t.status,
       t.channel_label,
       t.gross_amount,
       t.discount_amount,
       t.refund_amount,
       t.cost_amount,
       t.gross_amount - t.discount_amount - t.refund_amount      AS net_amount,
       t.gross_amount - t.discount_amount - t.refund_amount
                      - t.cost_amount                            AS margin_amount,
       -- BR-06: cancelled and pending money is not revenue.
       (t.status NOT IN ('cancelled', 'pending'))                AS is_revenue
FROM transactions t;

-- -----------------------------------------------------------------------------
-- 2) v_customer_ltv -- net lifetime value and its rank inside the subscriber
-- PERCENT_RANK is PARTITIONed BY client_id: a customer is only ever compared
-- with the other customers of the same subscriber. Ranking across tenants
-- would make a small subscriber's best customer look worthless.
-- -----------------------------------------------------------------------------
CREATE VIEW v_customer_ltv AS
WITH per_customer AS (
    SELECT client_id,
           customer_id,
           COUNT(*)              AS transaction_count,
           SUM(net_amount)       AS net_ltv,
           MIN(transaction_date) AS first_transaction_at,
           MAX(transaction_date) AS last_transaction_at
    FROM v_transaction_totals
    WHERE is_revenue
    GROUP BY client_id, customer_id
)
SELECT client_id,
       customer_id,
       transaction_count,
       net_ltv,
       first_transaction_at,
       last_transaction_at,
       PERCENT_RANK() OVER (PARTITION BY client_id ORDER BY net_ltv) AS ltv_percentile
FROM per_customer;


-- -----------------------------------------------------------------------------
-- 3) v_customer_rfm -- the three raw RFM components
-- -----------------------------------------------------------------------------
CREATE VIEW v_customer_rfm AS
SELECT client_id,
       customer_id,
       DATEDIFF(CURRENT_DATE, MAX(transaction_date)) AS recency_days,
       COUNT(*)                                     AS frequency,
       SUM(net_amount)                              AS monetary_net
FROM v_transaction_totals
WHERE is_revenue
GROUP BY client_id, customer_id;


-- -----------------------------------------------------------------------------
-- 4) v_purchase_gaps -- personal purchase rhythm and churn threshold
-- churn_cliff_p90 answers "how long does this customer normally take to come
-- back?". Gaps shorter than one day are excluded: several orders placed on the
-- same day are one shopping session, and counting them would drag the 90th
-- percentile towards zero and declare the customer lost within days.
-- HAVING COUNT(*) > 1 keeps the percentile meaningful: one observed gap is
-- not a rhythm.
--
-- MySQL has no PERCENTILE_CONT. The 90th percentile is computed exactly as
-- PERCENTILE_CONT(0.90) defines it, with window functions: sort the gaps
-- (ROW_NUMBER), find the fractional position p = 0.9 * (n - 1), and
-- interpolate linearly between the gaps at ranks floor(p)+1 and ceil(p)+1.
-- -----------------------------------------------------------------------------
CREATE VIEW v_purchase_gaps AS
WITH gaps AS (
    SELECT client_id,
           customer_id,
           TIMESTAMPDIFF(SECOND,
                         LAG(transaction_date) OVER (PARTITION BY client_id, customer_id
                                                     ORDER BY transaction_date),
                         transaction_date) / 86400.0 AS gap_days
    FROM v_transaction_totals
    WHERE is_revenue
),
ranked AS (
    SELECT client_id,
           customer_id,
           gap_days,
           ROW_NUMBER() OVER (PARTITION BY client_id, customer_id ORDER BY gap_days) AS rn,
           0.9 * (COUNT(*) OVER (PARTITION BY client_id, customer_id) - 1)         AS p
    FROM gaps
    WHERE gap_days >= 1.0
)
SELECT client_id,
       customer_id,
       AVG(gap_days)                                            AS avg_gap_days,
       MAX(CASE WHEN rn = FLOOR(p) + 1 THEN gap_days END)
       + (MAX(p) - FLOOR(MAX(p)))
         * (MAX(CASE WHEN rn = CEIL(p)  + 1 THEN gap_days END)
            - MAX(CASE WHEN rn = FLOOR(p) + 1 THEN gap_days END)) AS churn_cliff_p90,
       COUNT(*)                                                 AS gap_count
FROM ranked
GROUP BY client_id, customer_id
HAVING COUNT(*) > 1;


-- -----------------------------------------------------------------------------
-- 5) v_category_affinity -- how a customer's spend splits across categories
-- THE INTEREST SIGNAL. This is the half of the advertising decision the system
-- can infer from behaviour alone: the category with the largest
-- affinity_weight is what the customer actually spends on, and therefore what
-- should be advertised to them. Which individual product to promote inside
-- that category stays with the subscriber, who knows its catalogue.
-- -----------------------------------------------------------------------------
CREATE VIEW v_category_affinity AS
WITH category_spend AS (
    SELECT client_id,
           customer_id,
           category_id,
           COUNT(*)              AS transaction_count,
           SUM(net_amount)       AS spend,
           MAX(transaction_date) AS last_purchase_at
    FROM v_transaction_totals
    WHERE is_revenue
    GROUP BY client_id, customer_id, category_id
)
SELECT cs.client_id,
       cs.customer_id,
       cs.category_id,
       cs.transaction_count,
       cs.spend,
       cs.last_purchase_at,
       -- client_id leads every PARTITION BY (it changes no result: a customer has
       -- one client) so that a WHERE client_id = ? can be pushed into the window.
       CASE WHEN SUM(cs.spend) OVER (PARTITION BY cs.client_id, cs.customer_id) > 0
            THEN cs.spend / SUM(cs.spend) OVER (PARTITION BY cs.client_id, cs.customer_id)
            ELSE 0
       END AS affinity_weight
FROM category_spend cs;

-- -----------------------------------------------------------------------------
-- 6) v_customer_margin -- profitability of what a customer buys
-- Feeds the C_profitability component of the UVS.
-- -----------------------------------------------------------------------------
CREATE VIEW v_customer_margin AS
WITH per_customer AS (
    SELECT client_id,
           customer_id,
           AVG(CASE WHEN gross_amount > 0
                    THEN margin_amount / gross_amount
                    ELSE 0 END) AS avg_margin_rate
    FROM v_transaction_totals
    WHERE is_revenue
    GROUP BY client_id, customer_id
)
SELECT client_id,
       customer_id,
       avg_margin_rate,
       PERCENT_RANK() OVER (PARTITION BY client_id
                            ORDER BY avg_margin_rate) AS margin_percentile
FROM per_customer;


-- -----------------------------------------------------------------------------
-- 7) v_client_quota_usage -- rows consumed in the current billing period
-- This view is the reason clients has no rows_used column. A counter would
-- have to be incremented by every successful run and decremented by every
-- correction; the first missed update would make billing wrong and nobody
-- would notice. Derived, it cannot drift.
-- -----------------------------------------------------------------------------
CREATE VIEW v_client_quota_usage AS
WITH period AS (
    SELECT c.client_id,
           c.company_name,
           c.monthly_row_quota,
           -- The most recent occurrence of the subscriber's billing day. A billing
           -- day of 29-31 is clamped to the month's last day (LAST_DAY): without
           -- the clamp, day 31 in February rolled into March and produced a
           -- period start in the FUTURE -- zero usage, a free month (AI audit).
           CASE WHEN CURRENT_DATE >= m.this_anchor THEN m.this_anchor
                ELSE DATE_ADD(m.prev_month,
                              INTERVAL LEAST(m.bday, DAY(LAST_DAY(m.prev_month))) - 1 DAY)
           END AS period_start
    FROM clients c
    JOIN LATERAL (
        SELECT DAY(c.billing_period_start)                                AS bday,
               DATE_SUB(DATE_SUB(CURRENT_DATE, INTERVAL DAY(CURRENT_DATE) - 1 DAY),
                        INTERVAL 1 MONTH)                                 AS prev_month,
               DATE_ADD(DATE_SUB(CURRENT_DATE, INTERVAL DAY(CURRENT_DATE) - 1 DAY),
                        INTERVAL LEAST(DAY(c.billing_period_start),
                                       DAY(LAST_DAY(CURRENT_DATE))) - 1 DAY) AS this_anchor
    ) m
)
SELECT p.client_id,
       p.company_name,
       p.monthly_row_quota,
       p.period_start,
       COALESCE(SUM(sr.rows_scored), 0)                       AS rows_used,
       p.monthly_row_quota - COALESCE(SUM(sr.rows_scored), 0) AS rows_remaining,
       ROUND(100.0 * COALESCE(SUM(sr.rows_scored), 0)
             / p.monthly_row_quota, 1)                        AS usage_pct
FROM period p
LEFT JOIN score_runs sr
       ON sr.client_id  = p.client_id
      AND sr.status     = 'success'
      AND sr.started_at >= p.period_start
GROUP BY p.client_id, p.company_name, p.monthly_row_quota, p.period_start;


-- -----------------------------------------------------------------------------
-- 8) v_customer_masked -- KVKK / GDPR display masking (BR-15)
-- Lists, dashboards and segment tables show a person's identity masked; the
-- full value is shown only on the single-customer page, where an analyst has
-- deliberately opened one record. Masking is defined ONCE, here, so no screen
-- can forget it:
--     first / last name  ->  first letter + '***'         Ayşe    -> A***
--     e-mail             ->  first letter + '***@' domain ayse.k@x -> a***@x
-- The system holds no national ID (TCKN) and no payment card number, by design
-- (data minimisation, change log CL-05); were such a column ever added, its
-- mask would be added to this view, and only this view would be granted to
-- reporting users.
-- -----------------------------------------------------------------------------
CREATE VIEW v_customer_masked AS
SELECT customer_id,
       client_id,
       external_ref,
       CASE WHEN first_name IS NULL THEN NULL
            ELSE CONCAT(LEFT(first_name, 1), '***') END            AS first_name_masked,
       CASE WHEN last_name IS NULL THEN NULL
            ELSE CONCAT(LEFT(last_name, 1), '***') END             AS last_name_masked,
       CASE WHEN email IS NULL THEN NULL
            ELSE CONCAT(LEFT(email, 1), '***@', SUBSTRING_INDEX(email, '@', -1))
       END                                                         AS email_masked,
       country_code,
       consent_marketing,
       is_active
FROM customers;


-- -----------------------------------------------------------------------------
-- 9) v_customer_target -- THE SYSTEM OUTPUT: one advertising decision per row
-- Everything else in this file exists to make this view possible. For each
-- customer in the subscriber's most recent successful scoring run it answers
-- the three questions the subscriber actually has:
--
--   HOW VALUABLE is this person?        -> uvs, segment_name
--   HOW OFTEN should we advertise?      -> ad_frequency_per_month, budget_tier
--   WHAT should we advertise?           -> focus_category_slug / label
--
-- advertisable folds in the two hard gates: no marketing consent (BR-14) and
-- no budget allocated to this segment. A row with advertisable = false must
-- never reach an exported target list.
--
-- Deliberately a view, not a table. Unlike a score -- which records what was
-- true on a given day and cannot be recomputed -- a targeting decision is
-- always "given what we know right now": consent can be withdrawn and segment
-- thresholds can be retuned between two readings.
-- -----------------------------------------------------------------------------
CREATE VIEW v_customer_target AS
WITH ranked_runs AS (
    SELECT client_id, run_id, started_at,
           ROW_NUMBER() OVER (PARTITION BY client_id
                              ORDER BY started_at DESC, run_id DESC) AS rn
    FROM score_runs
    WHERE status = 'success'
),
latest_run AS (
    SELECT client_id, run_id, started_at FROM ranked_runs WHERE rn = 1
),
dominant_category AS (
    SELECT client_id,
           customer_id,
           category_id,
           affinity_weight,
           ROW_NUMBER() OVER (PARTITION BY client_id, customer_id
                              ORDER BY affinity_weight DESC, category_id) AS rn
    FROM v_category_affinity
)
SELECT cs.run_id,
       lr.started_at                       AS scored_at,
       c.client_id,
       c.customer_id,
       c.external_ref,
       -- KVKK: the output view carries NO readable identity (BR-15). Lists show
       -- the masked form; the full record is only on the single-customer page,
       -- read from customers directly ...
       CONCAT_WS(' ', m.first_name_masked, m.last_name_masked) AS name_masked,
       m.email_masked,
       -- ... and the export file carries only the hashed e-mail that ad platforms
       -- match on (normalised, SHA-256), never a readable address.
       CASE WHEN c.email IS NULL THEN NULL
            ELSE SHA2(LOWER(TRIM(c.email)), 256) END    AS email_sha256,
       c.consent_marketing,
       -- how valuable
       cs.uvs,
       cs.rfm_score,
       cs.propensity_score,
       cs.churn_risk,
       s.segment_code,
       s.segment_name,
       -- how often, and with how much money
       s.ad_frequency_per_month,
       s.budget_tier,
       -- what to advertise
       dc.category_id                      AS focus_category_id,
       cat.slug                            AS focus_category_slug,
       cat.label                           AS focus_category_label,
       ROUND(dc.affinity_weight, 3)        AS focus_affinity,
       -- the two hard gates
       (c.consent_marketing AND s.budget_tier <> 'none') AS advertisable
FROM customer_scores cs
JOIN latest_run lr  ON lr.run_id      = cs.run_id
JOIN customers  c   ON c.customer_id  = cs.customer_id
JOIN v_customer_masked m ON m.customer_id = cs.customer_id
JOIN segments   s   ON s.segment_id   = cs.segment_id
LEFT JOIN dominant_category dc ON dc.customer_id = cs.customer_id AND dc.rn = 1
LEFT JOIN categories cat       ON cat.category_id = dc.category_id;
