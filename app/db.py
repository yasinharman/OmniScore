"""Bağlantı havuzu ve parametreli sorgu yardımcıları.

Bu modülü yalnız app/service.py kullanır: route'lar veritabanına hiç dokunmaz.
Sorgular daima bağlı parametreyle (%s) çalışır, asla string birleştirmeyle --
SQL injection'a karşı tek savunma budur ve istisnası yoktur.

Bağlantılar autocommit açılır: tek ifadelik okumalar kendi başına commit olur,
çok ifadeli yazmalar service.py'de açıkça `with conn.transaction():` içinde
yapılır. Transaction sınırı böylece kodda görünür.
"""
import queue
import threading
from contextlib import contextmanager

from engine import db as engine_db

# Demo laptopunda eşzamanlı istek sayısı küçük; iki sekmeden yarış demosu için
# en az iki bağlantı gerekir.
POOL_MIN, POOL_MAX = 2, 10


class Pool:
    """Küçük, iş parçacığı güvenli bağlantı havuzu.

    Havuzdan verilen her bağlantı önce ping ile sınanır (reconnect=True):
    veritabanı yeniden kurulursa (scripts/reset_db.sh, savunma öncesi temiz
    kurulum) kopmuş bağlantı kullanıcıya 500 olarak dönmez, yenisi açılır.
    Transaction'ı yarıda kalmış bir bağlantı havuza geri konmaz.
    """

    def __init__(self, minsize: int, maxsize: int):
        self.minsize, self.maxsize = minsize, maxsize
        self._idle: queue.LifoQueue = queue.LifoQueue()
        self._slots = threading.BoundedSemaphore(maxsize)

    def open(self) -> None:
        for _ in range(self.minsize):
            self._idle.put(engine_db.connect())

    def close(self) -> None:
        while not self._idle.empty():
            try:
                self._idle.get_nowait().close()
            except Exception:
                pass

    @contextmanager
    def connection(self):
        if not self._slots.acquire(timeout=30):
            raise RuntimeError("Veritabanı bağlantı havuzu dolu.")
        conn = None
        try:
            try:
                conn = self._idle.get_nowait()
                conn.ping()
            except queue.Empty:
                conn = engine_db.connect()
            yield conn
        finally:
            if conn is not None:
                healthy = conn._depth == 0 and conn.raw.open
                if healthy:
                    self._idle.put(conn)
                else:
                    try:
                        conn.close()
                    except Exception:
                        pass
            self._slots.release()


pool = Pool(POOL_MIN, POOL_MAX)


def open_pool() -> None:
    pool.open()


def close_pool() -> None:
    pool.close()


@contextmanager
def connection():
    with pool.connection() as conn:
        yield conn


def query(sql: str, params=None, conn=None) -> list[dict]:
    if conn is not None:
        return list(conn.execute(sql, params, dict_rows=True).fetchall())
    with connection() as c:
        return list(c.execute(sql, params, dict_rows=True).fetchall())


def query_one(sql: str, params=None, conn=None) -> dict | None:
    rows = query(sql, params, conn)
    return rows[0] if rows else None


def scalar(sql: str, params=None, conn=None):
    row = query_one(sql, params, conn)
    return None if row is None else next(iter(row.values()))


def execute(sql: str, params=None, conn=None) -> int:
    """Yazma ifadesi; etkilenen satır sayısını döner."""
    if conn is not None:
        return conn.execute(sql, params).rowcount
    with connection() as c:
        return c.execute(sql, params).rowcount
