"""Veritabanı bağlantısı (MySQL 8.4 / InnoDB, PyMySQL sürücüsü).

Bağlantı dizesi koda gömülmez, ortamdan okunur:
    OMNISCORE_DSN=mysql://root:omni@127.0.0.1:3306/omniscore

Connection sınıfı PyMySQL bağlantısını sarar ve kodun geri kalanına üç şey verir:
  * conn.execute(sql, params)   -> imleç (fetchone / fetchall / iterasyon)
  * with conn.transaction():    -> açık transaction sınırı; iç içe kullanılırsa
                                   SAVEPOINT olur (CSV içe aktarımında satır başına)
  * autocommit                  -> transaction dışındaki her ifade kendi başına commit

Oturum ayarları (her bağlantıda):
  * READ COMMITTED: kilit beklemesinden sonra çalışan ifade, beklerken commit
    edilmiş satırları görür. BR-08 kota kontrolü bunu varsayar: kilit alındıktan
    SONRA okunan dönem kullanımı güncel olmalıdır. (InnoDB'nin varsayılanı
    REPEATABLE READ'dir; orada da kilitli okuma sonrası ilk tutarlı okuma güncel
    görüntüyü alır, ama kural açıkça yazılı olsun.)
  * sql_mode STRICT_ALL_TABLES: geçersiz veri sessizce kırpılmaz, hata verir.
"""
import os
from contextlib import contextmanager
from urllib.parse import unquote, urlparse

import pymysql
from pymysql.cursors import Cursor, DictCursor

# README'deki docker komutuyla açılan konteynerin varsayılanı.
DEFAULT_DSN = "mysql://root:omni@127.0.0.1:3306/omniscore"

# MySQL hata numaraları -- uygulama mesaj metnine değil numaraya bakar.
ER_DUP_ENTRY = 1062            # UNIQUE / PRIMARY KEY
ER_ROW_IS_REFERENCED = 1451    # FK: üst satır silinemez (RESTRICT)
ER_NO_REFERENCED_ROW = 1452    # FK: olmayan üst satıra referans
ER_CHECK_VIOLATED = 3819       # CHECK
ER_SIGNAL = 1644               # trigger içinden SIGNAL SQLSTATE '45000'
ER_BAD_NULL = 1048             # NOT NULL
ER_LOCK_DEADLOCK = 1213
ER_LOCK_WAIT_TIMEOUT = 1205

Error = pymysql.MySQLError


def dsn() -> str:
    return os.environ.get("OMNISCORE_DSN", DEFAULT_DSN)


def connect_args(url: str | None = None) -> dict:
    u = urlparse(url or dsn())
    if u.scheme not in ("mysql", "mysql+pymysql"):
        raise ValueError(f"OMNISCORE_DSN bir mysql:// adresi olmalı, gelen: {u.scheme}://")
    return dict(host=u.hostname or "127.0.0.1", port=u.port or 3306,
                user=unquote(u.username or "root"), password=unquote(u.password or ""),
                database=(u.path or "/omniscore").lstrip("/") or "omniscore",
                charset="utf8mb4", autocommit=True,
                init_command="SET SESSION transaction_isolation = 'READ-COMMITTED', "
                             "SESSION sql_mode = CONCAT(@@sql_mode, ',STRICT_ALL_TABLES')")


def errno(exc: BaseException) -> int | None:
    """MySQL hata numarası (1062, 1451, ...) ya da None."""
    if isinstance(exc, pymysql.MySQLError) and exc.args and isinstance(exc.args[0], int):
        return exc.args[0]
    return None


def message(exc: BaseException) -> str:
    if isinstance(exc, pymysql.MySQLError) and len(exc.args) > 1:
        return str(exc.args[1])
    return str(exc)


class Connection:
    """PyMySQL bağlantısı + açık transaction sınırı."""

    def __init__(self, raw: pymysql.connections.Connection):
        self.raw = raw
        self._depth = 0

    # -- sorgu ---------------------------------------------------------------
    def execute(self, sql: str, params=None, *, dict_rows: bool = False):
        cur = self.raw.cursor(DictCursor if dict_rows else Cursor)
        cur.execute(sql, params)
        return cur

    def cursor(self, *, dict_rows: bool = False):
        return self.raw.cursor(DictCursor if dict_rows else Cursor)

    def insert(self, sql: str, params=None) -> int:
        """INSERT çalıştırır, AUTO_INCREMENT ile verilen id'yi döner
        (MySQL'de RETURNING yoktur; LAST_INSERT_ID bağlantıya özeldir)."""
        cur = self.execute(sql, params)
        return cur.lastrowid

    # -- transaction -----------------------------------------------------------
    @contextmanager
    def transaction(self):
        """En dıştaki blok START TRANSACTION ... COMMIT/ROLLBACK; iç bloklar
        SAVEPOINT ... RELEASE/ROLLBACK TO. Hata bloğun dışına yeniden fırlatılır."""
        depth = self._depth
        if depth == 0:
            self.raw.begin()
        else:
            self.raw.cursor().execute(f"SAVEPOINT sp_{depth}")
        self._depth += 1
        try:
            yield self
        except BaseException:
            self._depth = depth
            if depth == 0:
                self.raw.rollback()
            else:
                self.raw.cursor().execute(f"ROLLBACK TO SAVEPOINT sp_{depth}")
            raise
        else:
            self._depth = depth
            if depth == 0:
                self.raw.commit()
            else:
                self.raw.cursor().execute(f"RELEASE SAVEPOINT sp_{depth}")

    # -- yaşam döngüsü -----------------------------------------------------------
    def ping(self) -> None:
        self.raw.ping(reconnect=True)

    def close(self) -> None:
        self.raw.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def connect(url: str | None = None) -> Connection:
    return Connection(pymysql.connect(**connect_args(url)))
