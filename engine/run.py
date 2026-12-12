"""Skorlama çalıştırması: score_run aç -> skorları yaz -> run'ı kapat.

İki transaction, bilinçli olarak:

  T1  (kısa, kilit altında)  clients satırını FOR UPDATE ile kilitle, dönem
      kullanımını hesapla, kota yetiyorsa score_runs'a 'running' satırını ekle,
      COMMIT. Kilit burada bırakılır.
  T2  customer_scores satırlarını yaz, run'ı 'success' yap, veri setini
      'scored' işaretle, COMMIT. Hata olursa run 'failed' işaretlenir.

Neden tek transaction değil: 'running' satırı commit edilmeden görünmez. Tek
transaction'da ux_runs_one_active (BR-09) başka hiçbir oturuma "bu abonenin
çalışan bir skorlaması var" diyemezdi. T1'den sonra satır görünür; ikinci bir
başlatma denemesi ya kotada (BR-08) ya da partial unique index'te (BR-09) durur.

Neden kilit clients satırında (BR-08 write skew): iki oturum farklı score_runs
satırları ekler, birbirleriyle hiç çakışmazlar -- hiçbir UNIQUE bunu yakalayamaz.
İhlal edilen şey satırlar arasında hesaplanan bir değişmezdir (dönem toplamı ≤
kota). Kilit bu yüzden eklenen satıra değil, kuralın sahibi olan clients
satırına konur. Kilit sırası daima clients -> score_runs (deadlock'tan kaçınma).

Kullanım:
    python -m engine.run                       # her aktif abone, son veri seti
    python -m engine.run --client 3            # tek abone
    python -m engine.run --client 3 --hold 20  # run'ı 20 sn 'running' tut (BR-09 demosu)
"""
import argparse
import sys
import time
from collections import Counter
from dataclasses import dataclass

from engine import ENGINE_VERSION, db, features, scoring, segments, valuation


class ScoringError(Exception):
    """Skorlama başlatılamadı (iş kuralı ya da eksik veri)."""


class QuotaExceeded(ScoringError):
    """BR-08: bu run dönem kotasını aşar."""

    def __init__(self, used: int, requested: int, quota: int):
        self.used, self.requested, self.quota = used, requested, quota
        super().__init__(f"BR-08: plan quota would be exceeded "
                         f"({used} + {requested} > {quota})")


@dataclass
class RunResult:
    run_id: int
    client_id: int
    dataset_id: int
    model_id: int
    rows_scored: int
    segment_counts: dict[str, int]


# -----------------------------------------------------------------------------
# Hedef çözümleme
# -----------------------------------------------------------------------------
def resolve_dataset(conn, client_id: int) -> int:
    row = conn.execute(
        """SELECT dataset_id FROM datasets
            WHERE client_id = %s AND status IN ('validated', 'scored')
            ORDER BY uploaded_at DESC, dataset_id DESC LIMIT 1""", (client_id,)).fetchone()
    if row is None:
        raise ScoringError(f"Abone {client_id} için doğrulanmış veri seti yok.")
    return row[0]


def resolve_model(conn, client_id: int) -> int:
    row = conn.execute(
        "SELECT model_id FROM scoring_models WHERE client_id = %s AND is_default",
        (client_id,)).fetchone()
    if row is None:
        raise ScoringError(f"Abone {client_id} için varsayılan skorlama modeli yok.")
    return row[0]


def load_model(conn, client_id: int, model_id: int):
    row = conn.execute(
        """SELECT w_ltv, w_trend, w_engagement, w_retention, w_profitability,
                  churn_floor_days, churn_fallback_days, churn_risk_cap, ltv_threshold
             FROM scoring_models WHERE model_id = %s AND client_id = %s""",
        (model_id, client_id)).fetchone()
    if row is None:
        raise ScoringError(f"Model {model_id} bu aboneye ait değil.")
    weights = valuation.Weights(*(float(x) for x in row[0:5]))
    params = scoring.ModelParams(int(row[5]), int(row[6]), float(row[7]))
    segs = [segments.Segment(r[0], r[1], r[2], float(r[3]), float(r[4]),
                             *(None if x is None else float(x) for x in r[5:8]))
            for r in conn.execute(
                """SELECT segment_id, segment_code, priority, min_uvs, max_uvs,
                          max_churn_risk, min_rfm, min_propensity
                     FROM segments WHERE model_id = %s ORDER BY priority""", (model_id,))]
    if not segs:
        raise ScoringError(f"Model {model_id} için tanımlı segment yok.")
    return weights, params, float(row[8]), segs


# -----------------------------------------------------------------------------
# T1 -- kota kilidi altında run açma (BR-08)
# -----------------------------------------------------------------------------
QUOTA_USED_SQL = """
SELECT COALESCE(SUM(sr.rows_scored), 0)
  FROM score_runs sr
  JOIN v_client_quota_usage q ON q.client_id = sr.client_id
 WHERE sr.client_id = %s
   AND sr.status IN ('success', 'running')   -- devam eden run'lar da rezerve sayılır
   AND sr.started_at >= q.period_start
"""


def open_run(conn, client_id: int, dataset_id: int, model_id: int, rows: int,
             *, lock: bool = True) -> int:
    """Kota yetiyorsa 'running' bir score_run ekler ve id'sini döner.

    lock=False yalnız kontrol deneyi içindir (scripts/race_demo.py): korumanın
    gerçekten gerekli olduğunu göstermek için kilitsiz hâl de çalıştırılır.
    """
    for attempt in (1, 2):
        try:
            with conn.transaction():
                # 1) Kuralın sahibi satırı kilitle. İkinci oturum burada BEKLER.
                lock_clause = " FOR UPDATE" if lock else ""
                row = conn.execute(
                    "SELECT monthly_row_quota FROM clients WHERE client_id = %s" + lock_clause,
                    (client_id,)).fetchone()
                if row is None:
                    raise ScoringError(f"Abone {client_id} bulunamadı.")
                quota = row[0]
                # 2) Kilit altında hesapla -- bu sayı artık güvenilir.
                used = conn.execute(QUOTA_USED_SQL, (client_id,)).fetchone()[0]
                if used + rows > quota:
                    raise QuotaExceeded(used, rows, quota)
                # 3) Run'ı aç. ux_runs_one_active burada devreye girer (BR-09).
                return conn.insert(
                    """INSERT INTO score_runs (client_id, dataset_id, model_id, status,
                                               rows_scored, engine_version)
                       VALUES (%s, %s, %s, 'running', %s, %s)""",
                    (client_id, dataset_id, model_id, rows, ENGINE_VERSION))
        except db.Error as exc:
            # InnoDB bir tarafı 1213 (deadlock) ile geri alır; bir kez yeniden denenir.
            if db.errno(exc) != db.ER_LOCK_DEADLOCK or attempt == 2:
                raise
    raise AssertionError("unreachable")


# -----------------------------------------------------------------------------
# T2 -- skorları yaz, run'ı kapat
# -----------------------------------------------------------------------------
def _r(x: float, nd: int) -> float:
    return round(x, nd)


def write_scores(conn, run_id: int, dataset_id: int, rows: list[tuple]) -> None:
    with conn.transaction():
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO customer_scores
                       (run_id, customer_id, segment_id, recency_days, frequency,
                        monetary_net, rfm_score, propensity_score, churn_risk,
                        c_ltv, c_trend, c_engagement, c_retention, c_profitability, uvs)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [(run_id, *r) for r in rows])
        conn.execute(
            """UPDATE score_runs
                  SET status = 'success', finished_at = CURRENT_TIMESTAMP, rows_scored = %s
                WHERE run_id = %s""", (len(rows), run_id))
        conn.execute(
            "UPDATE datasets SET status = 'scored' WHERE dataset_id = %s AND status = 'validated'",
            (dataset_id,))


def mark_failed(conn, run_id: int, message: str) -> None:
    # Başarısız run kotadan düşülmez: rows_scored 0'a çekilir (rezervasyon bırakılır).
    with conn.transaction():
        conn.execute(
            """UPDATE score_runs
                  SET status = 'failed', finished_at = CURRENT_TIMESTAMP,
                      rows_scored = 0, error_message = %s
                WHERE run_id = %s AND status = 'running'""", (message[:2000], run_id))


# -----------------------------------------------------------------------------
# Tam akış
# -----------------------------------------------------------------------------
def compute(conn, client_id: int, dataset_id: int, model_id: int):
    """Okuma + saf hesap. Henüz hiçbir şey yazılmaz."""
    weights, params, ltv_threshold, segs = load_model(conn, client_id, model_id)
    code_of = {s.segment_id: s.code for s in segs}
    rows, counts = [], Counter()
    for f in features.load(conn, client_id, dataset_id):
        s = scoring.score(f, params)
        u = valuation.uvs(s, weights)
        seg_id = segments.assign(segs, uvs=u, rfm=s.rfm, propensity=s.propensity,
                                 churn=s.churn_risk, frequency=f.frequency,
                                 monetary_net=f.monetary_net, ltv_threshold=ltv_threshold)
        counts[code_of[seg_id]] += 1
        rows.append((f.customer_id, seg_id, f.recency_days, f.frequency,
                     _r(f.monetary_net, 2), _r(s.rfm, 3), _r(s.propensity, 3),
                     _r(s.churn_risk, 3), _r(s.c_ltv, 2), _r(s.c_trend, 2),
                     _r(s.c_engagement, 2), _r(s.c_retention, 2),
                     _r(s.c_profitability, 2), _r(u, 2)))
    return rows, dict(counts)


def execute(conn, client_id: int, dataset_id: int | None = None,
            model_id: int | None = None, *, hold_seconds: float = 0) -> RunResult:
    """Bir abone için uçtan uca skorlama. conn autocommit=True olmalı."""
    dataset_id = dataset_id or resolve_dataset(conn, client_id)
    model_id = model_id or resolve_model(conn, client_id)
    rows, counts = compute(conn, client_id, dataset_id, model_id)

    # Skorlanacak satır olmasa da run açma girişimi yapılır: veri setinin durumu
    # (BR-07) ve sahipliği uygulamada değil, trigger'da denetlenir -- asıl kapı
    # veritabanıdır. Geçerli ama boş bir veri seti 'failed' run olarak iz bırakır.
    run_id = open_run(conn, client_id, dataset_id, model_id, len(rows))
    if not rows:
        message = (f"Veri seti {dataset_id} içinde gelir sayılan işlemi olan müşteri yok; "
                   f"skorlanacak satır bulunamadı.")
        mark_failed(conn, run_id, message)
        raise ScoringError(message)
    try:
        if hold_seconds:
            time.sleep(hold_seconds)  # demo: run 'running' durumda görünür kalır
        write_scores(conn, run_id, dataset_id, rows)
    except Exception as exc:
        mark_failed(conn, run_id, str(exc))
        raise
    return RunResult(run_id, client_id, dataset_id, model_id, len(rows), counts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m engine.run", description=__doc__.split("\n")[0])
    ap.add_argument("--client", type=int, help="tek abone (varsayılan: tüm aktif aboneler)")
    ap.add_argument("--dataset", type=int, help="veri seti (varsayılan: son doğrulanmış)")
    ap.add_argument("--model", type=int, help="model (varsayılan: abonenin varsayılanı)")
    ap.add_argument("--hold", type=float, default=0, help="run'ı N saniye 'running' tut")
    args = ap.parse_args(argv)

    failures = 0
    with db.connect() as conn:
        clients = ([args.client] if args.client else
                   [r[0] for r in conn.execute(
                       "SELECT client_id FROM clients WHERE is_active ORDER BY client_id")])
        for cid in clients:
            try:
                res = execute(conn, cid, args.dataset, args.model, hold_seconds=args.hold)
                seg = ", ".join(f"{k}={v}" for k, v in sorted(res.segment_counts.items()))
                print(f"client {cid}: run {res.run_id} OK -- {res.rows_scored} customers "
                      f"(dataset {res.dataset_id}, model {res.model_id}) [{seg}]")
            except ScoringError as exc:
                failures += 1
                print(f"client {cid}: REFUSED -- {exc}", file=sys.stderr)
            except db.Error as exc:
                failures += 1
                print(f"client {cid}: DATABASE ERROR {db.errno(exc)} -- {db.message(exc)}",
                      file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
