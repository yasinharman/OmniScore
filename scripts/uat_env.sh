#!/usr/bin/env bash
# UAT ortamı: ana veritabanını sıfırlar, boş bir ikinci veritabanı (omniscore_empty)
# kurar ve scripts/uat_run.py'nin beklediği üç uygulama örneğini başlatır:
#   :8000 normal · :8001 OMNISCORE_RUN_HOLD=4 (BR-09) · :8002 boş veritabanı (UAT-8)
# Bitince: scripts/uat_env.sh stop && scripts/reset_db.sh
set -euo pipefail
cd "$(dirname "$0")/.."
LOG=${TMPDIR:-/tmp}/omniscore-uat
mkdir -p "$LOG"
export MYSQL_PWD=${MYSQL_PWD:-omni}
M=(docker --context default exec -i -e MYSQL_PWD omniscore-mysql mysql -uroot --default-character-set=utf8mb4)

stop() {
    for port in 8000 8001 8002; do
        pid=$(ss -ltnp "sport = :$port" | grep -oP 'pid=\K\d+' | head -1 || true)
        [ -n "$pid" ] && kill "$pid" || true
    done
}
if [ "${1:-}" = "stop" ]; then
    stop
    "${M[@]}" -e "DROP DATABASE IF EXISTS omniscore_empty"
    exit 0
fi

scripts/reset_db.sh >/dev/null
sed 's/\bomniscore\b/omniscore_empty/g' sql/01_schema_ddl.sql | "${M[@]}"
sed 's/\bomniscore\b/omniscore_empty/g' sql/04_views.sql      | "${M[@]}"
stop; sleep 2
nohup .venv/bin/uvicorn app.main:app --port 8000 > "$LOG/8000.log" 2>&1 &
OMNISCORE_RUN_HOLD=4 nohup .venv/bin/uvicorn app.main:app --port 8001 > "$LOG/8001.log" 2>&1 &
OMNISCORE_DSN=mysql://root:omni@127.0.0.1:3306/omniscore_empty \
    nohup .venv/bin/uvicorn app.main:app --port 8002 > "$LOG/8002.log" 2>&1 &
sleep 4
echo "UAT ortamı hazır: :8000 :8001 :8002 (log: $LOG)"
