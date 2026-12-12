-- =============================================================================
-- OmniScore -- 03_business_queries.sql  --  Business & analytics queries (MySQL 8.4)
--
-- Run AFTER 01, 04, 02 and one engine run (python -m engine.run): queries 1, 2
-- and 9 read customer_scores, which only the engine writes.
--
-- Each query answers a question a real user of the system asks, and is labelled
-- with the SQL technique it demonstrates. Rubric coverage:
--
--   #  Business question                                 Technique
--   1  Who goes on Atlas Outdoor's ad audience?          4-table INNER JOIN + filters
--   2  Which segments are big enough for a campaign?     GROUP BY ... HAVING
--   3  Which sales channel earns the most, net?          JOIN + GROUP BY ... HAVING
--   4  Who is worth more than the average customer?      non-correlated subquery
--   5  Which orders are unusually large for that buyer?  correlated subquery
--   6  Which uploads can be deleted safely?              NOT EXISTS (anti-join)
--   7  How does spend roll up the category tree?         self-JOIN (recursive FK)
--   8  How much money did cancellations cost us?         filters: BETWEEN, IN, LIKE
--   9  Who moved segment between two runs?               CTE + ROW_NUMBER + self-JOIN
--
--   ADVANCED ANALYTICS (window functions and CTEs)
--  10  Which few customers make 80% of revenue?          CTE + running SUM() OVER (Pareto)
--  11  Is revenue growing month on month?                CTE + LAG() + moving AVG() OVER
--  12  What is the full path of every category?          WITH RECURSIVE (tree walk)
--  13  Classic RFM quintiles per subscriber              CTE + NTILE(5) OVER
--  14  How was this period's quota consumed, run by run? running SUM() OVER (BR-08 ledger)
--  15  Is the legal document numbering gapless?          CTE + LAG() (BR-16 audit)
--
-- Literal client ids (1 = Atlas Outdoor, 3 = Sayfa Kitabevi) keep the file runnable
-- as-is in MySQL Workbench; the application passes them as bound parameters,
-- never by string formatting.
-- =============================================================================

SET NAMES utf8mb4;
USE omniscore;


-- -----------------------------------------------------------------------------
-- Q1 -- The advertising audience for client 1 (4-table JOIN + filters)
-- The export the marketing user uploads to an ad platform: every customer of
-- the latest successful run who may be contacted (BR-14 consent) and whose
-- segment carries a budget. Four tables, because the answer genuinely lives in
-- four places: who (customers), how valuable (customer_scores), what to do
-- (segments), and which run is current (score_runs).
-- -----------------------------------------------------------------------------
SELECT c.external_ref,
       CONCAT_WS(' ', c.first_name, c.last_name) AS customer,
       s.segment_name,
       cs.uvs,
       s.ad_frequency_per_month,
       s.budget_tier
FROM customer_scores cs
JOIN score_runs sr ON sr.run_id      = cs.run_id
JOIN customers  c  ON c.customer_id  = cs.customer_id
JOIN segments   s  ON s.segment_id   = cs.segment_id
WHERE sr.client_id = 1
  AND sr.run_id = (SELECT MAX(run_id) FROM score_runs
                    WHERE client_id = 1 AND status = 'success')
  AND c.consent_marketing                 -- BR-14: no consent, no export
  AND s.budget_tier <> 'none'             -- 'Dışla' segment gets no money
ORDER BY cs.uvs DESC;


-- -----------------------------------------------------------------------------
-- Q2 -- Segments large enough to justify a campaign (GROUP BY ... HAVING)
-- A campaign has a fixed set-up cost; a segment of one or two people is not
-- worth a creative brief. WHERE filters rows before grouping (latest runs
-- only); HAVING filters the groups after (at least 3 members).
-- -----------------------------------------------------------------------------
SELECT cl.company_name,
       s.segment_name,
       COUNT(*)                         AS customers,
       ROUND(AVG(cs.uvs), 1)            AS avg_uvs,
       ROUND(AVG(cs.churn_risk), 2)     AS avg_churn_risk,
       SUM(cs.monetary_net)             AS segment_net_value
FROM customer_scores cs
JOIN score_runs sr ON sr.run_id     = cs.run_id
JOIN segments   s  ON s.segment_id  = cs.segment_id
JOIN clients    cl ON cl.client_id  = sr.client_id
WHERE sr.run_id IN (SELECT MAX(run_id) FROM score_runs
                     WHERE status = 'success' GROUP BY client_id)
GROUP BY cl.company_name, s.segment_name, s.priority
HAVING COUNT(*) >= 3
ORDER BY cl.company_name, s.priority;


-- -----------------------------------------------------------------------------
-- Q3 -- Net revenue by sales channel (JOIN + GROUP BY ... HAVING)
-- The number no single channel dashboard can produce, and the reason the
-- project is called multi-channel: one customer record, all channels summed.
-- Net, not gross, and revenue only -- both inherited from v_transaction_totals,
-- where BR-06 is defined once. HAVING hides channels below 5 orders, which are
-- too thin to compare.
-- -----------------------------------------------------------------------------
SELECT cl.company_name,
       COALESCE(v.channel_label, '(unknown)')  AS channel,
       COUNT(*)                                AS orders,
       COUNT(DISTINCT v.customer_id)           AS customers,
       SUM(v.net_amount)                       AS net_revenue,
       ROUND(AVG(v.net_amount), 2)             AS avg_net_order,
       ROUND(100.0 * SUM(v.margin_amount) / NULLIF(SUM(v.net_amount), 0), 1)
                                               AS margin_pct
FROM v_transaction_totals v
JOIN clients cl ON cl.client_id = v.client_id
WHERE v.is_revenue
GROUP BY cl.company_name, v.channel_label
HAVING COUNT(*) >= 5
ORDER BY cl.company_name, net_revenue DESC;


-- -----------------------------------------------------------------------------
-- Q4 -- Customers worth more than the client's average (non-correlated subquery)
-- The inner SELECT does not reference the outer row: the optimizer evaluates
-- it once, and every outer row is compared against the same number.
-- -----------------------------------------------------------------------------
SELECT c.external_ref,
       CONCAT_WS(' ', c.first_name, c.last_name) AS customer,
       l.transaction_count,
       l.net_ltv,
       ROUND(l.ltv_percentile, 2)          AS ltv_percentile
FROM v_customer_ltv l
JOIN customers c ON c.customer_id = l.customer_id
WHERE l.client_id = 1
  AND l.net_ltv > (SELECT AVG(net_ltv)
                     FROM v_customer_ltv
                    WHERE client_id = 1)
ORDER BY l.net_ltv DESC;


-- -----------------------------------------------------------------------------
-- Q5 -- Orders at least 30% above that customer's own average (correlated)
-- The inner SELECT references t.customer_id from the outer row, so it is
-- re-evaluated per row: "large" is relative to each buyer's own habit, not to
-- the store. A 900 TRY order is routine for one customer and a signal for
-- another -- the upsell trigger the marketing user is looking for.
-- -----------------------------------------------------------------------------
SELECT c.external_ref,
       t.external_ref                      AS order_ref,
       DATE(t.transaction_date)            AS order_date,
       t.gross_amount,
       ROUND((SELECT AVG(t2.gross_amount)
                FROM transactions t2
               WHERE t2.customer_id = t.customer_id
                 AND t2.status NOT IN ('cancelled', 'pending')), 2) AS own_avg
FROM transactions t
JOIN customers c ON c.customer_id = t.customer_id
WHERE t.client_id = 1
  AND t.status NOT IN ('cancelled', 'pending')
  AND t.gross_amount > 1.3 * (SELECT AVG(t2.gross_amount)
                                FROM transactions t2
                               WHERE t2.customer_id = t.customer_id
                                 AND t2.status NOT IN ('cancelled', 'pending'))
ORDER BY t.transaction_date DESC;


-- -----------------------------------------------------------------------------
-- Q6 -- Uploads that can be deleted safely (NOT EXISTS)
-- Three ON DELETE RESTRICT foreign keys point at datasets: customers,
-- transactions and score_runs all keep their source upload as an audit trail.
-- This answers in advance what the DELETE would otherwise answer with MySQL
-- error 1451. NOT EXISTS stops at the first matching child row, and -- unlike
-- NOT IN -- is not silently emptied by a NULL in the subquery.
-- -----------------------------------------------------------------------------
SELECT cl.company_name,
       d.dataset_id,
       d.dataset_name,
       d.status,
       d.file_row_count
FROM datasets d
JOIN clients cl ON cl.client_id = d.client_id
WHERE NOT EXISTS (SELECT 1 FROM customers    c  WHERE c.source_dataset_id  = d.dataset_id)
  AND NOT EXISTS (SELECT 1 FROM transactions t  WHERE t.source_dataset_id  = d.dataset_id)
  AND NOT EXISTS (SELECT 1 FROM score_runs   sr WHERE sr.dataset_id        = d.dataset_id)
ORDER BY d.dataset_id;


-- -----------------------------------------------------------------------------
-- Q7 -- Spend rolled up the category tree (self-JOIN)
-- categories references itself (parent_category_id -> category_id): the
-- recursive relationship on the ERD. Joining the table to itself under two
-- aliases turns each leaf into "parent > leaf" and lets spend be totalled at
-- both levels without storing a parent total anywhere (Conger p.55).
-- -----------------------------------------------------------------------------
SELECT cl.company_name,
       parent.label                                     AS parent_category,
       child.label                                      AS category,
       COUNT(v.transaction_id)                          AS orders,
       COALESCE(SUM(v.net_amount), 0)                   AS net_spend,
       SUM(COALESCE(SUM(v.net_amount), 0))
           OVER (PARTITION BY parent.category_id)       AS parent_total
FROM categories child
JOIN categories parent ON parent.category_id = child.parent_category_id
JOIN clients    cl     ON cl.client_id       = child.client_id
LEFT JOIN v_transaction_totals v
       ON v.category_id = child.category_id AND v.is_revenue
GROUP BY cl.company_name, parent.category_id, parent.label, child.category_id, child.label
ORDER BY cl.company_name, parent.label, net_spend DESC;


-- -----------------------------------------------------------------------------
-- Q8 -- Revenue lost to cancellations and pending orders, last 180 days (filters)
-- BR-06 from the other side: the money that is *not* revenue. Three filter
-- operators: BETWEEN on the date window, IN on the status list, LIKE on the
-- channel -- the online channels ('web', 'pazaryeri'), where an order can be
-- abandoned after it is placed; a shop-floor sale is paid at the till.
-- -----------------------------------------------------------------------------
SELECT cl.company_name,
       t.status,
       t.channel_label,
       COUNT(*)              AS orders,
       SUM(t.gross_amount)   AS gross_not_collected
FROM transactions t
JOIN clients cl ON cl.client_id = t.client_id
WHERE t.transaction_date BETWEEN CURRENT_DATE - INTERVAL 180 DAY AND CURRENT_TIMESTAMP
  AND t.status IN ('cancelled', 'pending')
  AND (t.channel_label LIKE 'web%' OR t.channel_label LIKE 'pazar%')
GROUP BY cl.company_name, t.status, t.channel_label
ORDER BY gross_not_collected DESC;


-- -----------------------------------------------------------------------------
-- Q9 -- Segment migration between a client's last two runs (CTE + self-JOIN)
-- customer_scores joined to itself: one alias is the latest run, the other the
-- run before it. Only possible because the composite key (run_id, customer_id)
-- keeps every run's scores instead of overwriting a "current score" -- the
-- time series the design argues for. Empty until a client has two runs.
-- -----------------------------------------------------------------------------
WITH ranked AS (
    SELECT run_id, client_id,
           ROW_NUMBER() OVER (PARTITION BY client_id ORDER BY started_at DESC, run_id DESC) AS rn
    FROM score_runs
    WHERE status = 'success'
      AND EXISTS (SELECT 1 FROM customer_scores x WHERE x.run_id = score_runs.run_id)
)
SELECT c.external_ref,
       s_prev.segment_name  AS previous_segment,
       s_now.segment_name   AS current_segment,
       now_.uvs - prev.uvs  AS uvs_change
FROM customer_scores now_
JOIN ranked r_now  ON r_now.run_id  = now_.run_id AND r_now.rn = 1
JOIN ranked r_prev ON r_prev.client_id = r_now.client_id AND r_prev.rn = 2
JOIN customer_scores prev ON prev.run_id = r_prev.run_id
                         AND prev.customer_id = now_.customer_id
JOIN segments  s_now  ON s_now.segment_id  = now_.segment_id
JOIN segments  s_prev ON s_prev.segment_id = prev.segment_id
JOIN customers c      ON c.customer_id     = now_.customer_id
WHERE now_.segment_id <> prev.segment_id
ORDER BY ABS(now_.uvs - prev.uvs) DESC;


-- =============================================================================
-- ADVANCED ANALYTICS -- window functions and common table expressions
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Q10 -- Pareto: the customers who make 80% of each subscriber's revenue
-- (CTE + running SUM() OVER)
-- The classic "80/20" question, answered per subscriber. The CTE ranks every
-- customer by net lifetime value and keeps a running total in the same pass;
-- the outer query keeps a customer while the revenue *before* them is still
-- below 80% -- i.e. every customer needed to reach the 80% line.
-- -----------------------------------------------------------------------------
WITH ranked AS (
    SELECT l.client_id,
           l.customer_id,
           l.net_ltv,
           ROW_NUMBER() OVER w                              AS rank_in_client,
           SUM(l.net_ltv) OVER (w ROWS UNBOUNDED PRECEDING) AS running_total,
           SUM(l.net_ltv) OVER (PARTITION BY l.client_id)   AS client_total,
           COUNT(*)       OVER (PARTITION BY l.client_id)   AS client_customers
    FROM v_customer_ltv l
    WINDOW w AS (PARTITION BY l.client_id ORDER BY l.net_ltv DESC, l.customer_id)
)
SELECT cl.company_name,
       r.rank_in_client,
       r.client_customers,
       c.external_ref,
       r.net_ltv,
       ROUND(100 * r.net_ltv       / r.client_total, 1) AS share_pct,
       ROUND(100 * r.running_total / r.client_total, 1) AS cumulative_pct
FROM ranked r
JOIN customers c  ON c.customer_id = r.customer_id
JOIN clients   cl ON cl.client_id  = r.client_id
WHERE r.running_total - r.net_ltv < 0.80 * r.client_total
ORDER BY cl.company_name, r.rank_in_client;


-- -----------------------------------------------------------------------------
-- Q11 -- Month-on-month net revenue, last 6 months (CTE + LAG + moving average)
-- LAG() reads the previous month's row without a self-join; the 3-month moving
-- average smooths out one-off spikes. The 6-month filter is applied in the
-- OUTER query on purpose: filtering inside would leave the first visible month
-- without a predecessor, and its LAG() would be NULL.
-- -----------------------------------------------------------------------------
WITH monthly AS (
    SELECT client_id,
           DATE_FORMAT(transaction_date, '%Y-%m') AS month,
           SUM(net_amount)                        AS net_revenue,
           COUNT(DISTINCT customer_id)            AS active_customers
    FROM v_transaction_totals
    WHERE is_revenue
    GROUP BY client_id, DATE_FORMAT(transaction_date, '%Y-%m')
),
trend AS (
    SELECT client_id,
           month,
           net_revenue,
           active_customers,
           LAG(net_revenue) OVER w                              AS previous_month,
           ROUND(AVG(net_revenue) OVER (w ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 2)
                                                                AS moving_avg_3m
    FROM monthly
    WINDOW w AS (PARTITION BY client_id ORDER BY month)
)
SELECT cl.company_name,
       t.month,
       t.net_revenue,
       t.active_customers,
       t.previous_month,
       ROUND(100 * (t.net_revenue - t.previous_month) / NULLIF(t.previous_month, 0), 1)
                                                                AS mom_growth_pct,
       t.moving_avg_3m
FROM trend t
JOIN clients cl ON cl.client_id = t.client_id
WHERE t.month >= DATE_FORMAT(CURRENT_DATE - INTERVAL 5 MONTH, '%Y-%m')
ORDER BY cl.company_name, t.month;


-- -----------------------------------------------------------------------------
-- Q12 -- Full path of every category, with spend (WITH RECURSIVE)
-- Q7 joins the tree to itself once, which only works for two levels. A
-- recursive CTE walks a tree of any depth: the anchor member selects the roots,
-- the recursive member adds one level per iteration until no child is left.
-- -----------------------------------------------------------------------------
WITH RECURSIVE tree AS (
    SELECT category_id,
           client_id,
           0                          AS depth,
           CAST(label AS CHAR(400))   AS path
    FROM categories
    WHERE parent_category_id IS NULL
    UNION ALL
    SELECT ch.category_id,
           ch.client_id,
           t.depth + 1,
           CONCAT(t.path, ' > ', ch.label)
    FROM categories ch
    JOIN tree t ON ch.parent_category_id = t.category_id
)
SELECT cl.company_name,
       t.path,
       t.depth,
       COUNT(v.transaction_id)        AS orders,
       COALESCE(SUM(v.net_amount), 0) AS net_spend
FROM tree t
JOIN clients cl ON cl.client_id = t.client_id
LEFT JOIN v_transaction_totals v ON v.category_id = t.category_id AND v.is_revenue
GROUP BY cl.company_name, t.category_id, t.path, t.depth
ORDER BY cl.company_name, t.path;


-- -----------------------------------------------------------------------------
-- Q13 -- Classic RFM quintiles (CTE + NTILE(5))
-- The textbook marketing segmentation, next to the engine's own: NTILE(5)
-- splits each subscriber's customers into five equal buckets per dimension
-- (5 = best). Recency is ordered DESC so that the most recent buyers get 5.
-- Shows how many customers sit in each R-F-M cell.
-- -----------------------------------------------------------------------------
WITH quintiles AS (
    SELECT client_id,
           customer_id,
           monetary_net,
           NTILE(5) OVER (PARTITION BY client_id ORDER BY recency_days DESC) AS r,
           NTILE(5) OVER (PARTITION BY client_id ORDER BY frequency)         AS f,
           NTILE(5) OVER (PARTITION BY client_id ORDER BY monetary_net)      AS m
    FROM v_customer_rfm
)
SELECT cl.company_name,
       CONCAT(q.r, q.f, q.m)       AS rfm_cell,
       COUNT(*)                    AS customers,
       ROUND(AVG(q.monetary_net), 2) AS avg_net_value
FROM quintiles q
JOIN clients cl ON cl.client_id = q.client_id
GROUP BY cl.company_name, q.r, q.f, q.m
ORDER BY cl.company_name, (q.r + q.f + q.m) DESC, rfm_cell DESC;


-- -----------------------------------------------------------------------------
-- Q14 -- Quota ledger for the current billing period (running SUM() OVER)
-- BR-08 audit trail, run by run. There is no rows_used column anywhere: the
-- running total is derived from score_runs every time it is read, so it can
-- never drift from the runs that actually happened (Conger p.55).
-- -----------------------------------------------------------------------------
SELECT cl.company_name,
       sr.run_id,
       sr.started_at,
       sr.rows_scored,
       SUM(sr.rows_scored) OVER w                          AS cumulative_rows,
       q.monthly_row_quota,
       q.monthly_row_quota - SUM(sr.rows_scored) OVER w    AS remaining_after_run
FROM score_runs sr
JOIN v_client_quota_usage q ON q.client_id  = sr.client_id
JOIN clients              cl ON cl.client_id = sr.client_id
WHERE sr.status = 'success'
  AND sr.started_at >= q.period_start
WINDOW w AS (PARTITION BY sr.client_id ORDER BY sr.started_at, sr.run_id)
ORDER BY cl.company_name, sr.started_at, sr.run_id;


-- -----------------------------------------------------------------------------
-- Q15 -- Gapless numbering audit for export documents (CTE + LAG)
-- BR-16. An auditor's question: "is any document number missing?". LAG()
-- puts each document next to the previous one of the same subscriber and year;
-- a row survives the filter only if the step is not exactly +1 (or the first
-- number is not 1). The expected answer is an EMPTY result. The summary query
-- after it shows what was checked.
-- -----------------------------------------------------------------------------
WITH numbered AS (
    SELECT client_id,
           doc_year,
           doc_seq,
           document_no,
           LAG(doc_seq) OVER (PARTITION BY client_id, doc_year ORDER BY doc_seq) AS previous_seq
    FROM export_documents
)
SELECT cl.company_name,
       n.document_no,
       n.previous_seq,
       n.doc_seq,
       n.doc_seq - COALESCE(n.previous_seq, 0) - 1 AS missing_numbers
FROM numbered n
JOIN clients cl ON cl.client_id = n.client_id
WHERE n.doc_seq <> COALESCE(n.previous_seq, 0) + 1
ORDER BY cl.company_name, n.doc_seq;

SELECT cl.company_name,
       e.doc_year,
       COUNT(*)                                       AS documents,
       MIN(e.document_no)                             AS first_number,
       MAX(e.document_no)                             AS last_number,
       IF(MAX(e.doc_seq) = COUNT(*), 'GAPLESS', 'GAP FOUND') AS audit
FROM export_documents e
JOIN clients cl ON cl.client_id = e.client_id
GROUP BY cl.company_name, e.doc_year
ORDER BY cl.company_name, e.doc_year;
