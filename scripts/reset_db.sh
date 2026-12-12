#!/usr/bin/env bash
# OmniScore -- temiz kurulum: veritabanını sıfırdan kurar ve ilk skorlamayı çalıştırır.
# Savunmada çalıştırılacak sıra. mysql istemcisi ilk hatada durur (--force yok):
# tek bir hata betiği durdurur.
#
# Aynı sıra MySQL Workbench'te: 01_schema_ddl.sql -> 04_views.sql -> 02_data_seed.sql
# dosyalarını açıp çalıştırın, sonra:  .venv/bin/python -m engine.run
set -euo pipefail
cd "$(dirname "$0")/.."

CONTAINER="${OMNISCORE_CONTAINER:-omniscore-mysql}"
PASSWORD="${OMNISCORE_DB_PASSWORD:-omni}"
DOCKER=(docker --context default)
MYSQL=("${DOCKER[@]}" exec -i -e MYSQL_PWD="$PASSWORD" "$CONTAINER"
       mysql -uroot --default-character-set=utf8mb4)

if ! "${DOCKER[@]}" ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
    echo "Konteyner çalışmıyor, başlatılıyor: $CONTAINER"
    "${DOCKER[@]}" start "$CONTAINER" >/dev/null 2>&1 || "${DOCKER[@]}" run -d --name "$CONTAINER" \
        -e MYSQL_ROOT_PASSWORD="$PASSWORD" -e TZ=Europe/Istanbul \
        -p 127.0.0.1:3306:3306 mysql:8.4 \
        --character-set-server=utf8mb4 --collation-server=utf8mb4_0900_as_cs >/dev/null
fi
until "${DOCKER[@]}" exec -e MYSQL_PWD="$PASSWORD" "$CONTAINER" \
        mysql -uroot -e "SELECT 1" >/dev/null 2>&1; do sleep 1; done

# 01 veritabanını kendisi düşürüp yeniden oluşturur (DROP DATABASE IF EXISTS).
for f in 01_schema_ddl 04_views 02_data_seed; do
    "${MYSQL[@]}" < "sql/$f.sql" >/dev/null
    echo "  ok  sql/$f.sql"
done
.venv/bin/python -m engine.run
