"""
BR-08 kontrol deneyi: aynı iki oturum, önce kilitsiz, sonra FOR UPDATE ile.

Yalnız çözümü göstermek "bu koruma gerekli miydi?" sorusunu açık bırakır. Bu betik
iki eşzamanlı skorlama başlatmasını, araya giren adımların sırası sabitlenmiş
şekilde (threading.Event) iki ayrı veritabanı bağlantısında çalıştırır:

  KİLİTSİZ   A okur, B okur, A ekler ve run'ı bitirir, B ekler   -> kota aşılır
  FOR UPDATE A kilitler, B kilitte BEKLER, A ekler ve commit eder,
             B güncel toplamı okur ve BR-08 ile reddedilir       -> kota korunur

Kullanılan SQL motorun kendisininkidir (engine.run.QUOTA_USED_SQL); deney
sonunda eklediği run satırlarını siler, veritabanı başladığı hâle döner.

Kullanım:  .venv/bin/python scripts/race_demo.py [--client 3] [--rows 18]
"""
import argparse
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import ENGINE_VERSION, db  # noqa: E402
from engine.run import QUOTA_USED_SQL, resolve_dataset, resolve_model  # noqa: E402

# Kilitli varyantta B'nin gerçekten beklediğini gözlemlemek için verilen süre (sn).
OBSERVE_WAIT = 1.5

log_lock = threading.Lock()
t0 = time.monotonic()
timeline: list[tuple[float, str, str]] = []


def log(who: str, msg: str) -> None:
    with log_lock:
        timeline.append((time.monotonic() - t0, who, msg))


def session(name, client_id, dataset_id, model_id, rows, lock, steps, created):
    """steps: bu oturumun beklediği/tetiklediği Event'ler."""
    conn = db.connect()
    try:
        steps["start"].wait()
        conn.raw.begin()                     # START TRANSACTION (InnoDB)
        clause = " FOR UPDATE" if lock else ""
        log(name, "START TRANSACTION; SELECT monthly_row_quota FROM clients" + clause
            + (" -- kilit isteniyor" if lock else ""))
        quota = conn.execute("SELECT monthly_row_quota FROM clients WHERE client_id = %s"
                             + clause, (client_id,)).fetchone()[0]
        if lock:
            log(name, "kilit alındı")
        used = conn.execute(QUOTA_USED_SQL, (client_id,)).fetchone()[0]
        log(name, f"kullanım okundu -> {used}")
        steps["read_done"].set()
        steps["may_insert"].wait()
        if used + rows > quota:
            conn.raw.rollback()
            log(name, f"REDDEDİLDİ  BR-08: {used} + {rows} > {quota}")
            return
        log(name, f"{used} + {rows} <= {quota}  ✓  -> INSERT score_runs")
        run_id = conn.insert(
            """INSERT INTO score_runs (client_id, dataset_id, model_id, status,
                                       rows_scored, engine_version)
               VALUES (%s, %s, %s, 'running', %s, %s)""",
            (client_id, dataset_id, model_id, rows, ENGINE_VERSION))
        created.append(run_id)
        # Log commit'ten önce: commit anında bekleyen oturum uyanır ve kendi
        # satırını yazar; sıra zaman çizelgesinde doğru görünsün.
        log(name, f"COMMIT (run {run_id}) -- kilit bırakılır")
        conn.raw.commit()
        # Run'ın bitişi: kısa skorlama işi tamamlandı, satır 'success' oldu
        # (autocommit: tek ifade kendi başına commit olur).
        conn.execute("""UPDATE score_runs SET status = 'success', finished_at = CURRENT_TIMESTAMP
                         WHERE run_id = %s""", (run_id,))
        log(name, f"run {run_id} bitti (success)")
        steps["finished"].set()
    finally:
        conn.close()


def run_variant(lock, client_id, rows):
    global t0
    timeline.clear()
    t0 = time.monotonic()
    created: list[int] = []
    with db.connect() as conn:
        dataset_id, model_id = resolve_dataset(conn, client_id), resolve_model(conn, client_id)
        before = conn.execute(QUOTA_USED_SQL, (client_id,)).fetchone()[0]
        quota = conn.execute("SELECT monthly_row_quota FROM clients WHERE client_id = %s",
                             (client_id,)).fetchone()[0]

    ev = {k: threading.Event() for k in
          ("a_start", "a_read", "a_insert", "a_done", "b_start", "b_read", "b_insert", "b_done")}
    a_steps = dict(start=ev["a_start"], read_done=ev["a_read"],
                   may_insert=ev["a_insert"], finished=ev["a_done"])
    b_steps = dict(start=ev["b_start"], read_done=ev["b_read"],
                   may_insert=ev["b_insert"], finished=ev["b_done"])
    args = (client_id, dataset_id, model_id, rows, lock)
    ta = threading.Thread(target=session, args=("A", *args, a_steps, created))
    tb = threading.Thread(target=session, args=("B", *args, b_steps, created))
    ta.start(); tb.start()

    ev["a_start"].set(); ev["a_read"].wait()          # A okudu (ve kilitliyse kilitledi)
    ev["b_start"].set()
    if lock:
        # B, A'nın tuttuğu satır kilidinde beklemeli -- okuma yapamamalı.
        time.sleep(OBSERVE_WAIT)
        log("B", f"... {OBSERVE_WAIT:.1f} sn geçti, hâlâ kilitte bekliyor"
            if not ev["b_read"].is_set() else "BEKLEMEDİ (beklenmeyen)")
        ev["a_insert"].set(); ev["a_done"].wait()     # A ekler, commit eder -> kilit bırakılır
        ev["b_read"].wait(); ev["b_insert"].set()
    else:
        ev["b_read"].wait()                           # ikisi de eski kullanımı okudu
        ev["a_insert"].set(); ev["a_done"].wait()     # A ekledi ve bitirdi
        ev["b_insert"].set()
    ta.join(); tb.join()

    with db.connect() as conn:
        after = conn.execute(QUOTA_USED_SQL, (client_id,)).fetchone()[0]
        if created:  # deneyin izini sil
            conn.execute("DELETE FROM score_runs WHERE run_id IN %s", (tuple(created),))

    title = "FOR UPDATE İLE" if lock else "KİLİTSİZ (kontrol deneyi)"
    print(f"\n=== {title} -- abone {client_id}, kota {quota}, başlangıç {before}, "
          f"her oturum {rows} satır ===")
    for t, who, msg in timeline:
        print(f"  t+{t:5.2f}s  {who}  {msg}")
    verdict = "KOTA AŞILDI" if after > quota else "kota korundu"
    print(f"  SONUÇ: {after} / {quota}  -> {verdict}")
    return after <= quota


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", type=int, default=3)
    ap.add_argument("--rows", type=int, default=18)
    a = ap.parse_args()
    unlocked_ok = run_variant(False, a.client, a.rows)
    locked_ok = run_variant(True, a.client, a.rows)
    print("\nKilitsiz hâl bozuldu, kilitli hâl korudu -> koruma gerekli ve yeterli."
          if (not unlocked_ok and locked_ok) else "\nBeklenmeyen sonuç -- kontrol edin.")
    return 0 if (not unlocked_ok and locked_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
