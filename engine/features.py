"""Ham metrikler -- yalnızca okuma.

Burada hiçbir iş aritmetiği yoktur: net tutar, gelir filtresi (BR-06), LTV,
percentile, sipariş boşlukları ve kategori payı 04_views.sql'de bir kez tanımlıdır.
Motor o VIEW'ları okur. Aynı hesabı Python'da tekrar yazmak, bir gün iki farklı
LTV'nin aynı sistemde yaşaması demek olurdu.
"""
from dataclasses import dataclass

# Trend penceresi (gün): son 90 gün ile ondan önceki 90 gün karşılaştırılır.
TREND_WINDOW_DAYS = 90


@dataclass(frozen=True)
class CustomerFeatures:
    customer_id: int
    recency_days: int
    frequency: int
    monetary_net: float
    ltv_percentile: float
    avg_gap_days: float | None      # v_purchase_gaps: en az 2 boşluk yoksa None
    churn_cliff_p90: float | None
    margin_percentile: float
    max_affinity: float             # dominant kategorinin harcama payı
    spend_recent: float             # son 90 gün net harcama
    spend_prior: float              # önceki 90 gün net harcama


# Bir run'ın kapsamı: veri setinden gelen müşteriler ya da o veri setinde işlemi
# olanlar. Gelir sayılan en az bir işlemi olmayan müşteri v_customer_rfm'de yer
# almaz ve skorlanmaz -- ölçülecek davranışı yoktur.
FEATURES_SQL = """
WITH scope AS (
    SELECT c.customer_id
      FROM customers c
     WHERE c.client_id = %(client_id)s
       AND c.is_active
       AND (c.source_dataset_id = %(dataset_id)s
            OR EXISTS (SELECT 1 FROM transactions t
                        WHERE t.customer_id = c.customer_id
                          AND t.source_dataset_id = %(dataset_id)s))
),
affinity AS (
    SELECT customer_id, MAX(affinity_weight) AS max_affinity
      FROM v_category_affinity
     WHERE client_id = %(client_id)s
     GROUP BY customer_id
),
trend AS (
    SELECT customer_id,
           COALESCE(SUM(CASE WHEN transaction_date >= CURRENT_DATE - INTERVAL %(window)s DAY
                             THEN net_amount END), 0)                         AS spend_recent,
           COALESCE(SUM(CASE WHEN transaction_date >= CURRENT_DATE - INTERVAL 2 * %(window)s DAY
                              AND transaction_date <  CURRENT_DATE - INTERVAL %(window)s DAY
                             THEN net_amount END), 0)                         AS spend_prior
      FROM v_transaction_totals
     WHERE client_id = %(client_id)s AND is_revenue
     GROUP BY customer_id
)
SELECT r.customer_id,
       r.recency_days,
       r.frequency,
       r.monetary_net,
       l.ltv_percentile,
       g.avg_gap_days,
       g.churn_cliff_p90,
       COALESCE(m.margin_percentile, 0) AS margin_percentile,
       COALESCE(a.max_affinity, 0)      AS max_affinity,
       COALESCE(tr.spend_recent, 0)     AS spend_recent,
       COALESCE(tr.spend_prior, 0)      AS spend_prior
  FROM scope s
  JOIN v_customer_rfm    r  ON r.customer_id = s.customer_id
  JOIN v_customer_ltv    l  ON l.customer_id = s.customer_id
  LEFT JOIN v_purchase_gaps   g  ON g.customer_id  = s.customer_id
  LEFT JOIN v_customer_margin m  ON m.customer_id  = s.customer_id
  LEFT JOIN affinity          a  ON a.customer_id  = s.customer_id
  LEFT JOIN trend             tr ON tr.customer_id = s.customer_id
 ORDER BY r.customer_id
"""


def _f(v):
    return None if v is None else float(v)


def load(conn, client_id: int, dataset_id: int) -> list[CustomerFeatures]:
    rows = conn.execute(FEATURES_SQL, {"client_id": client_id, "dataset_id": dataset_id,
                                       "window": TREND_WINDOW_DAYS}).fetchall()
    return [CustomerFeatures(
        customer_id=r[0], recency_days=int(r[1]), frequency=int(r[2]),
        monetary_net=float(r[3]), ltv_percentile=float(r[4]),
        avg_gap_days=_f(r[5]), churn_cliff_p90=_f(r[6]),
        margin_percentile=float(r[7]), max_affinity=float(r[8]),
        spend_recent=float(r[9]), spend_prior=float(r[10]),
    ) for r in rows]
