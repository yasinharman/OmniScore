"""TIER 2 ARAYÜZÜ -- uygulamanın tüm iş fonksiyonları.

Veritabanına bağlanmaya yetkili tek modül budur. Route'lar SQL yazmaz; buradaki
adlandırılmış fonksiyonları çağırır. Bu, iki kritik kuralı tam olarak bir yere
koyar:
  * kota kilidi (BR-08)          -> start_scoring_run()  (engine.run.open_run)
  * rıza filtresi (BR-14)         -> export_audience()

Kiracı izolasyonu: her sorgu aktif abonenin client_id'siyle filtrelenir. Bir
abonenin ekranından başka bir abonenin satırına -- id elle yazılsa bile --
ulaşılamaz; bulunamayan kayıt "yok" sayılır.
"""
import os
from dataclasses import dataclass
from decimal import Decimal

from app import db, ingest
from app.errors import ServiceError
from engine import db as engine_db
from engine import run as engine_run

PAGE_SIZE = 25
# Demo: skorlamayı N saniye 'running' tutar (BR-09'u ve iki sekme yarışını canlı
# göstermek için). Varsayılan 0 -- normal çalışmada etkisi yoktur.
RUN_HOLD_SECONDS = float(os.environ.get("OMNISCORE_RUN_HOLD", "0"))
UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "uploads")


def _blank(v):
    v = (v or "").strip() if isinstance(v, str) else v
    return v if v not in ("", None) else None


def _dec(v, field):
    v = _blank(v)
    if v is None:
        return None
    try:
        return Decimal(str(v).replace(",", "."))
    except Exception:
        raise ServiceError(f"'{field}' alanı sayı olmalıdır.")


def _int(v, field):
    v = _blank(v)
    if v is None:
        return None
    try:
        return int(str(v).replace(".", "").replace(" ", ""))
    except ValueError:
        raise ServiceError(f"'{field}' alanı tam sayı olmalıdır.")


# =============================================================================
# Aboneler (clients)
# =============================================================================
def client_options() -> list[dict]:
    return db.query("SELECT client_id, company_name FROM clients ORDER BY client_id")


def list_clients() -> list[dict]:
    return db.query("""
        SELECT c.*, q.period_start, q.rows_used, q.rows_remaining, q.usage_pct,
               (SELECT COUNT(*) FROM customers cu WHERE cu.client_id = c.client_id) AS customers,
               (SELECT COUNT(*) FROM datasets d WHERE d.client_id = c.client_id)    AS datasets
          FROM clients c
          JOIN v_client_quota_usage q ON q.client_id = c.client_id
         ORDER BY c.client_id""")


def get_client(client_id: int) -> dict | None:
    return db.query_one("""
        SELECT c.*, q.period_start, q.rows_used, q.rows_remaining, q.usage_pct
          FROM clients c JOIN v_client_quota_usage q USING (client_id)
         WHERE c.client_id = %s""", (client_id,))


PLAN_QUOTAS = {"free": 5_000, "pro": 250_000, "enterprise": 2_000_000}


def _client_params(form: dict) -> dict:
    plan = _blank(form.get("plan_name")) or "free"
    return dict(
        company_name=_blank(form.get("company_name")),
        contact_email=_blank(form.get("contact_email")),
        industry=_blank(form.get("industry")),
        plan_name=plan,
        monthly_row_quota=_int(form.get("monthly_row_quota"), "Aylık kota")
        or PLAN_QUOTAS.get(plan),
        billing_period_start=_blank(form.get("billing_period_start")),
        is_active=form.get("is_active") in ("on", "true", "1", True),
    )


def create_client(form: dict) -> int:
    p = _client_params(form)
    with db.connection() as conn:
        return conn.insert("""
            INSERT INTO clients (company_name, contact_email, industry, plan_name,
                                 monthly_row_quota, billing_period_start, is_active)
            VALUES (%(company_name)s, %(contact_email)s, %(industry)s, %(plan_name)s,
                    %(monthly_row_quota)s, COALESCE(%(billing_period_start)s, CURRENT_DATE),
                    TRUE)""", p)


def update_client(client_id: int, form: dict) -> None:
    p = _client_params(form) | {"client_id": client_id}
    db.execute("""
        UPDATE clients SET company_name = %(company_name)s, contact_email = %(contact_email)s,
               industry = %(industry)s, plan_name = %(plan_name)s,
               monthly_row_quota = %(monthly_row_quota)s,
               billing_period_start = COALESCE(%(billing_period_start)s, billing_period_start),
               is_active = %(is_active)s
         WHERE client_id = %(client_id)s""", p)


def delete_client(client_id: int) -> None:
    """Kiracının ayrılışı: tüm verisi tek transaction'da, açık sırayla silinir.

    Yalnız `DELETE FROM clients` yetmez: CASCADE zinciri, kasıtlı RESTRICT
    anahtarlarına takılır (ör. transactions -> categories, customer_scores ->
    segments, customers -> datasets). O RESTRICT'ler tek tek silmeyi korumak
    içindir; kiracının tamamı giderken çocuklar ebeveynlerden önce silinir.
    Yasal dışa aktarma belgesi olan abone silinemez (BR-16): belgeler değiştirilemez
    ve silinemez, onlara bağlı abone ve skorlama çalıştırmaları da (fk_exports_client,
    fk_exports_run RESTRICT). Kontrol burada açıkça yapılır ki kullanıcı doğru
    gerekçeyi görsün; atlanırsa veritabanı yine 1451 ile reddeder."""
    with db.connection() as conn, conn.transaction():
        conn.execute("SELECT client_id FROM clients WHERE client_id = %s FOR UPDATE",
                     (client_id,))
        docs = conn.execute("SELECT COUNT(*) FROM export_documents WHERE client_id = %s",
                            (client_id,)).fetchone()[0]
        if docs:
            raise ServiceError(f"Bu abonenin {docs} yasal dışa aktarma belgesi var; abone "
                               f"silinemez. KVKK hesap verebilirlik kaydı saklanır (BR-16).")
        for sql in (
            "DELETE cs FROM customer_scores cs JOIN score_runs r ON r.run_id = cs.run_id "
            "WHERE r.client_id = %s",
            "DELETE FROM score_runs   WHERE client_id = %s",
            "DELETE FROM transactions WHERE client_id = %s",
            "DELETE FROM customers    WHERE client_id = %s",
            "DELETE FROM datasets     WHERE client_id = %s",       # mappings: CASCADE
            "DELETE FROM scoring_models WHERE client_id = %s",     # segments: CASCADE
            # kategori ağacı: önce yapraklar (fk_categories_parent RESTRICT)
            "DELETE FROM categories WHERE client_id = %s AND parent_category_id IS NOT NULL",
            "DELETE FROM categories WHERE client_id = %s",
            "DELETE FROM clients    WHERE client_id = %s",
        ):
            conn.execute(sql, (client_id,))


# =============================================================================
# Veri yükleme & kolon eşleme (datasets, column_mappings)
# =============================================================================
def list_datasets(client_id: int) -> list[dict]:
    return db.query("""
        SELECT d.*,
               (SELECT COUNT(*) FROM column_mappings m WHERE m.dataset_id = d.dataset_id) AS mappings,
               (SELECT COUNT(*) FROM transactions t WHERE t.source_dataset_id = d.dataset_id) AS loaded,
               (SELECT COUNT(*) FROM score_runs r WHERE r.dataset_id = d.dataset_id) AS runs
          FROM datasets d
         WHERE d.client_id = %s
         ORDER BY d.uploaded_at DESC, d.dataset_id DESC""", (client_id,))


def get_dataset(client_id: int, dataset_id: int) -> dict:
    d = db.query_one("SELECT * FROM datasets WHERE dataset_id = %s AND client_id = %s",
                     (dataset_id, client_id))
    if d is None:
        raise ServiceError("Veri seti bulunamadı.")
    d["loaded"] = db.scalar("SELECT COUNT(*) FROM transactions WHERE source_dataset_id = %s",
                            (dataset_id,))
    return d


def _upload_path(dataset_id: int) -> str:
    return os.path.join(UPLOAD_DIR, f"{dataset_id}.csv")


def create_dataset(client_id: int, name: str, filename: str, raw: bytes) -> int:
    try:
        headers, rows = ingest.parse_csv(raw)
    except ValueError as exc:
        raise ServiceError(f"Dosya okunamadı: {exc}")
    name = _blank(name) or os.path.splitext(filename)[0][:80]
    with db.connection() as conn:
        dataset_id = conn.insert("""
            INSERT INTO datasets (client_id, dataset_name, source_filename, file_row_count)
            VALUES (%s, %s, %s, %s)""",
            (client_id, name[:80], filename[:160], len(rows)))
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    with open(_upload_path(dataset_id), "wb") as fh:
        fh.write(raw)
    # Başlık adından tahmin edilebilen eşlemeleri öneri olarak kaydet. Çakışan
    # öneri (BR-03) sessizce atlanır; kullanıcı ekranda düzeltir.
    for h in headers:
        target = ingest.suggest(h)
        if target:
            try:
                save_mapping(client_id, dataset_id, h, f"{target[0]}.{target[1]}", "none")
            except (ServiceError, engine_db.Error):
                pass
    return dataset_id


def dataset_headers(dataset_id: int) -> list[str]:
    path = _upload_path(dataset_id)
    if not os.path.exists(path):
        return []
    with open(path, "rb") as fh:
        headers, _ = ingest.parse_csv(fh.read())
    return headers


def dataset_preview(dataset_id: int, limit: int = 5) -> list[dict]:
    path = _upload_path(dataset_id)
    if not os.path.exists(path):
        return []
    with open(path, "rb") as fh:
        _, rows = ingest.parse_csv(fh.read())
    return rows[:limit]


def list_mappings(client_id: int, dataset_id: int) -> list[dict]:
    get_dataset(client_id, dataset_id)
    return db.query("SELECT * FROM column_mappings WHERE dataset_id = %s ORDER BY mapping_id",
                    (dataset_id,))


def mandatory_status(client_id: int, dataset_id: int) -> list[dict]:
    mapped = {(m["target_entity"], m["target_field"])
              for m in list_mappings(client_id, dataset_id)}
    return [{"entity": e, "field": f, "label": ingest.CANONICAL_FIELDS[(e, f)],
             "mapped": (e, f) in mapped} for e, f in ingest.MANDATORY]


def save_mapping(client_id: int, dataset_id: int, source_column: str, target: str,
                 transform: str) -> dict | None:
    """Bir CSV kolonunun eşlemesini kaydeder (INSERT ya da UPDATE).
    target boşsa eşleme silinir. BR-03'ü iki UNIQUE kısıt korur."""
    d = get_dataset(client_id, dataset_id)
    if d["status"] in ("validated", "scored", "rejected"):
        raise ServiceError(f"Durumu '{d['status']}' olan veri setinin eşlemesi değiştirilemez.")
    if not _blank(target):
        db.execute("DELETE FROM column_mappings WHERE dataset_id = %s AND source_column = %s",
                   (dataset_id, source_column))
        return None
    entity, field = target.split(".", 1)
    if (entity, field) not in ingest.CANONICAL_FIELDS:
        raise ServiceError("Geçersiz hedef alan.")
    required = (entity, field) in ingest.MANDATORY
    values = (entity, field, transform or "none", required)
    # Açık UPSERT: önce bu kolonun eşlemesi kilitlenerek aranır, varsa UPDATE, yoksa
    # INSERT. MySQL'in ON DUPLICATE KEY UPDATE'i burada kullanılamaz: tablodaki
    # HER benzersiz anahtarda tetiklenir. Hedef alan başka bir kolona zaten
    # eşliyse (uq_mappings_target, BR-03) reddedilmesi gereken istek, o diğer
    # satırı sessizce güncellerdi.
    with db.connection() as conn, conn.transaction():
        existing = conn.execute(
            "SELECT mapping_id FROM column_mappings WHERE dataset_id = %s AND source_column = %s "
            "FOR UPDATE", (dataset_id, source_column)).fetchone()
        if existing:
            mapping_id = existing[0]
            conn.execute("""UPDATE column_mappings SET target_entity = %s, target_field = %s,
                                   transform_rule = %s, is_required = %s
                             WHERE mapping_id = %s""", (*values, mapping_id))
        else:
            mapping_id = conn.insert("""
                INSERT INTO column_mappings (dataset_id, source_column, target_entity,
                                             target_field, transform_rule, is_required)
                VALUES (%s, %s, %s, %s, %s, %s)""", (dataset_id, source_column, *values))
        conn.execute("UPDATE datasets SET status = 'mapped' WHERE dataset_id = %s "
                     "AND status = 'uploaded'", (dataset_id,))
        row = db.query_one("SELECT * FROM column_mappings WHERE mapping_id = %s",
                           (mapping_id,), conn)
    return row


def validate_dataset(client_id: int, dataset_id: int) -> None:
    """status -> validated. Asıl kapı BR-04 trigger'ıdır: ekran zorunlu alanlar
    eksikken düğmeyi kapatır, ama bu fonksiyon kontrolü bilerek tekrar etmez --
    istek doğrudan API'ye gelse de (curl, /docs) veritabanı reddeder."""
    get_dataset(client_id, dataset_id)
    with db.connection() as conn, conn.transaction():
        conn.execute("UPDATE datasets SET status = 'mapped' WHERE dataset_id = %s "
                     "AND status = 'uploaded'", (dataset_id,))
        conn.execute("UPDATE datasets SET status = 'validated', validation_note = NULL "
                     "WHERE dataset_id = %s AND status = 'mapped'", (dataset_id,))


def reject_dataset(client_id: int, dataset_id: int, note: str) -> None:
    get_dataset(client_id, dataset_id)
    db.execute("""UPDATE datasets SET status = 'rejected', validation_note = %s
                   WHERE dataset_id = %s AND status IN ('uploaded', 'mapped')""",
               (_blank(note) or "Kullanıcı tarafından reddedildi.", dataset_id))


def delete_dataset(client_id: int, dataset_id: int) -> None:
    get_dataset(client_id, dataset_id)
    db.execute("DELETE FROM datasets WHERE dataset_id = %s AND client_id = %s",
               (dataset_id, client_id))
    try:
        os.remove(_upload_path(dataset_id))
    except FileNotFoundError:
        pass


@dataclass
class ImportResult:
    loaded: int
    rejected: int
    new_customers: int
    reasons: list[str]


def _category_id(conn, client_id: int, value: str | None, cache: dict) -> int:
    label = (value or "").strip() or "Genel"
    slug = ingest.slugify(label)
    if slug in cache:
        return cache[slug]
    row = conn.execute("SELECT category_id FROM categories WHERE client_id = %s AND slug = %s",
                       (client_id, slug)).fetchone()
    if row is None:
        row = (conn.insert("""INSERT INTO categories (client_id, slug, label)
                              VALUES (%s, %s, %s)""", (client_id, slug, label[:80])),)
    cache[slug] = row[0]
    return row[0]


def import_dataset(client_id: int, dataset_id: int) -> ImportResult:
    """Doğrulanmış bir veri setinin satırlarını customers + transactions'a yazar.
    Her satır kendi savepoint'inde: kısıtı ihlal eden satır (BR-01, BR-05, ...)
    yalnız kendisi reddedilir, dosyanın geri kalanı yüklenir."""
    d = get_dataset(client_id, dataset_id)
    if d["status"] != "validated":
        raise ServiceError("Yalnız 'validated' durumundaki veri seti içe aktarılabilir.")
    if d["loaded"]:
        raise ServiceError("Bu veri seti zaten içe aktarılmış.")
    path = _upload_path(dataset_id)
    if not os.path.exists(path):
        raise ServiceError("Yüklenen dosya sunucuda bulunamadı; veri setini yeniden yükleyin.")
    with open(path, "rb") as fh:
        _, rows = ingest.parse_csv(fh.read())
    maps = {(m["target_entity"], m["target_field"]): (m["source_column"], m["transform_rule"])
            for m in list_mappings(client_id, dataset_id)}

    def val(row, entity, field):
        if (entity, field) not in maps:
            return None
        col, rule = maps[(entity, field)]
        return ingest.apply_transform(row.get(col, ""), rule)

    def rule(entity, field):
        return maps.get((entity, field), (None, "none"))[1]

    loaded = rejected = new_customers = 0
    reasons: list[str] = []
    cat_cache: dict = {}
    with db.connection() as conn, conn.transaction():
        for n, row in enumerate(rows, start=2):  # 1. satır başlık
            try:
                with conn.transaction():  # savepoint
                    ref = _blank(val(row, "customer", "external_ref"))
                    if not ref:
                        raise ValueError("müşteri kimliği boş")
                    consent_raw = val(row, "customer", "consent_marketing")
                    # BR-01: aynı kişi ikinci kez gelirse yeni satır açılmaz, mevcut
                    # kayda bağlanır. (INSERT IGNORE kullanılmaz: o, CHECK
                    # ihlallerini de uyarıya çevirip satırı sessizce yutardı.)
                    found = conn.execute(
                        "SELECT customer_id FROM customers WHERE client_id = %s "
                        "AND external_ref = %s", (client_id, ref[:80])).fetchone()
                    if found:
                        customer_id = found[0]
                    else:
                        customer_id = conn.insert("""
                            INSERT INTO customers (client_id, source_dataset_id, external_ref,
                                                   email, first_name, last_name, country_code,
                                                   signup_date, consent_marketing)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                            (client_id, dataset_id, ref[:80],
                             _blank(val(row, "customer", "email")),
                             _blank(val(row, "customer", "first_name")),
                             _blank(val(row, "customer", "last_name")),
                             (_blank(val(row, "customer", "country_code")) or "").upper()[:2]
                             or None,
                             ingest.to_date(val(row, "customer", "signup_date") or "",
                                            rule("customer", "signup_date")),
                             ingest.to_bool(consent_raw) if consent_raw else False))
                        new_customers += 1
                    gross = ingest.to_decimal(val(row, "transaction", "gross_amount") or "",
                                              rule("transaction", "gross_amount"))
                    if gross is None:
                        raise ValueError("tutar boş")
                    amounts = {f: ingest.to_decimal(val(row, "transaction", f) or "",
                                                    rule("transaction", f)) or Decimal("0")
                               for f in ("cost_amount", "discount_amount", "refund_amount")}
                    status = ingest.to_status(val(row, "transaction", "status") or "")
                    # Tamamen iade edilmiş siparişte iade tutarı dosyada yoksa, iade
                    # tahsil edilenin tamamıdır. Aksi hâlde satır tam ciro sayılırdı;
                    # chk_transactions_refund_status (BR-05) bunu artık reddeder.
                    if status == "refunded" and not amounts["refund_amount"]:
                        amounts["refund_amount"] = gross - amounts["discount_amount"]
                    conn.execute("""
                        INSERT INTO transactions (client_id, customer_id, category_id,
                                                  source_dataset_id, external_ref, transaction_date,
                                                  gross_amount, cost_amount, discount_amount,
                                                  refund_amount, status, currency, channel_label)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (client_id, customer_id,
                         _category_id(conn, client_id, val(row, "transaction", "category_id"),
                                      cat_cache),
                         dataset_id,
                         (_blank(val(row, "transaction", "external_ref"))
                          or f"D{dataset_id}-R{n}")[:80],
                         ingest.to_datetime(val(row, "transaction", "transaction_date") or "",
                                            rule("transaction", "transaction_date")),
                         gross, amounts["cost_amount"], amounts["discount_amount"],
                         amounts["refund_amount"],
                         status,
                         (_blank(val(row, "transaction", "currency")) or "TRY").upper()[:3],
                         _blank(val(row, "transaction", "channel_label"))))
                loaded += 1
            except (ValueError, engine_db.Error) as exc:
                rejected += 1
                if len(reasons) < 8:
                    from app.errors import translate
                    msg = translate(exc) if isinstance(exc, engine_db.Error) else str(exc)
                    reasons.append(f"Satır {n}: {msg}")
        note = (f"{loaded} satır yüklendi, {rejected} satır reddedildi."
                + (" İlk hatalar: " + " | ".join(reasons) if reasons else ""))
        conn.execute("""UPDATE datasets SET rejected_row_count = %s, validation_note = %s
                         WHERE dataset_id = %s""", (rejected, note[:2000], dataset_id))
    return ImportResult(loaded, rejected, new_customers, reasons)


# =============================================================================
# Müşteriler, işlemler, kategoriler
# =============================================================================
LATEST_RUN_SQL = """
    (SELECT run_id FROM score_runs r
      WHERE r.client_id = %(cid)s AND r.status = 'success'
        AND EXISTS (SELECT 1 FROM customer_scores x WHERE x.run_id = r.run_id)
      ORDER BY r.started_at DESC, r.run_id DESC LIMIT 1)"""


def list_customers(client_id: int, q: str = "", segment: str = "", page: int = 1) -> dict:
    params = {"cid": client_id, "q": f"%{(q or '').strip()}%", "seg": segment or None,
              "limit": PAGE_SIZE, "offset": (max(page, 1) - 1) * PAGE_SIZE}
    # Kolasyon büyük/küçük harfe duyarlı (utf8mb4_0900_as_cs); arama bilinçli
    # olarak LOWER() ile duyarsız yapılır.
    where = """c.client_id = %(cid)s
           AND (LOWER(c.external_ref) LIKE LOWER(%(q)s)
                OR LOWER(COALESCE(c.email, '')) LIKE LOWER(%(q)s)
                OR LOWER(CONCAT_WS(' ', c.first_name, c.last_name)) LIKE LOWER(%(q)s))
           AND (%(seg)s IS NULL OR s.segment_code = %(seg)s)"""
    base = f"""
        FROM customers c
        LEFT JOIN customer_scores cs ON cs.customer_id = c.customer_id
                                    AND cs.run_id = {LATEST_RUN_SQL}
        LEFT JOIN segments s ON s.segment_id = cs.segment_id
        LEFT JOIN v_customer_rfm r ON r.customer_id = c.customer_id
        JOIN v_customer_masked mk ON mk.customer_id = c.customer_id
        WHERE {where}"""
    total = db.scalar("SELECT COUNT(*) " + base, params)
    # Liste ekranı kimliği maskeli gösterir (BR-15, v_customer_masked); tam değer
    # yalnız tek müşteri sayfasında.
    rows = db.query(f"""
        SELECT c.customer_id, c.external_ref, c.country_code, c.consent_marketing,
               c.is_active, mk.first_name_masked, mk.last_name_masked, mk.email_masked,
               cs.uvs, cs.churn_risk, s.segment_code, s.segment_name,
               r.frequency, r.monetary_net, r.recency_days
        {base}
        ORDER BY cs.uvs IS NULL, cs.uvs DESC, c.customer_id
        LIMIT %(limit)s OFFSET %(offset)s""", params)
    return {"rows": rows, "total": total, "page": max(page, 1),
            "pages": max(1, -(-total // PAGE_SIZE))}


def get_customer(client_id: int, customer_id: int) -> dict:
    c = db.query_one("""
        SELECT c.*, d.dataset_name, l.net_ltv, l.ltv_percentile, l.first_transaction_at,
               l.last_transaction_at, r.recency_days, r.frequency, r.monetary_net,
               g.avg_gap_days, g.churn_cliff_p90
          FROM customers c
          JOIN datasets d ON d.dataset_id = c.source_dataset_id
          LEFT JOIN v_customer_ltv  l ON l.customer_id = c.customer_id
          LEFT JOIN v_customer_rfm  r ON r.customer_id = c.customer_id
          LEFT JOIN v_purchase_gaps g ON g.customer_id = c.customer_id
         WHERE c.customer_id = %s AND c.client_id = %s""", (customer_id, client_id))
    if c is None:
        raise ServiceError("Müşteri bulunamadı.")
    return c


def customer_transactions(client_id: int, customer_id: int) -> list[dict]:
    return db.query("""
        SELECT v.*, t.external_ref, t.currency, cat.label AS category_label
          FROM v_transaction_totals v
          JOIN transactions t ON t.transaction_id = v.transaction_id
          JOIN categories cat ON cat.category_id = v.category_id
         WHERE v.customer_id = %s AND v.client_id = %s
         ORDER BY v.transaction_date DESC""", (customer_id, client_id))


def customer_affinity(client_id: int, customer_id: int) -> list[dict]:
    return db.query("""
        SELECT a.*, cat.label FROM v_category_affinity a
          JOIN categories cat ON cat.category_id = a.category_id
         WHERE a.customer_id = %s AND a.client_id = %s
         ORDER BY a.affinity_weight DESC""", (customer_id, client_id))


def customer_score_history(client_id: int, customer_id: int) -> list[dict]:
    # Composite anahtarın (run_id, customer_id) verdiği zaman serisi.
    return db.query("""
        SELECT sr.run_id, sr.started_at, cs.*, s.segment_name, s.segment_code
          FROM customer_scores cs
          JOIN score_runs sr ON sr.run_id = cs.run_id
          JOIN segments s ON s.segment_id = cs.segment_id
         WHERE cs.customer_id = %s AND sr.client_id = %s
         ORDER BY sr.started_at, sr.run_id""", (customer_id, client_id))


def _customer_params(form: dict) -> dict:
    return dict(
        external_ref=_blank(form.get("external_ref")),
        email=_blank(form.get("email")),
        first_name=_blank(form.get("first_name")),
        last_name=_blank(form.get("last_name")),
        country_code=(_blank(form.get("country_code")) or "").upper() or None,
        consent_marketing=form.get("consent_marketing") in ("on", "true", "1", True),
        is_active=form.get("is_active", "on") in ("on", "true", "1", True),
    )


def create_customer(client_id: int, form: dict) -> int:
    p = _customer_params(form)
    p["client_id"] = client_id
    p["dataset_id"] = _int(form.get("source_dataset_id"), "Kaynak veri seti")
    if not db.query_one("SELECT 1 FROM datasets WHERE dataset_id = %s AND client_id = %s",
                        (p["dataset_id"], client_id)):
        raise ServiceError("Kaynak veri seti seçilmelidir.")
    with db.connection() as conn:
        return conn.insert("""
            INSERT INTO customers (client_id, source_dataset_id, external_ref, email,
                                   first_name, last_name, country_code, consent_marketing,
                                   signup_date)
            VALUES (%(client_id)s, %(dataset_id)s, %(external_ref)s, %(email)s, %(first_name)s,
                    %(last_name)s, %(country_code)s, %(consent_marketing)s, CURRENT_DATE)""", p)


def update_customer(client_id: int, customer_id: int, form: dict) -> None:
    get_customer(client_id, customer_id)
    p = _customer_params(form) | {"cid": client_id, "id": customer_id}
    db.execute("""
        UPDATE customers SET external_ref = %(external_ref)s, email = %(email)s,
               first_name = %(first_name)s, last_name = %(last_name)s,
               country_code = %(country_code)s, consent_marketing = %(consent_marketing)s,
               is_active = %(is_active)s
         WHERE customer_id = %(id)s AND client_id = %(cid)s""", p)


def delete_customer(client_id: int, customer_id: int) -> None:
    # KVKK silme talebi: işlemler ve skorlar CASCADE ile gider; kaynağı olan veri
    # seti kaydı (kişisel veri içermeyen denetim izi) kalır.
    get_customer(client_id, customer_id)
    db.execute("DELETE FROM customers WHERE customer_id = %s AND client_id = %s",
               (customer_id, client_id))


def update_transaction(client_id: int, transaction_id: int, form: dict) -> None:
    db.execute("""
        UPDATE transactions SET status = %s, refund_amount = %s
         WHERE transaction_id = %s AND client_id = %s""",
               (form.get("status"), _dec(form.get("refund_amount"), "İade") or 0,
                transaction_id, client_id))


def delete_transaction(client_id: int, transaction_id: int) -> None:
    db.execute("DELETE FROM transactions WHERE transaction_id = %s AND client_id = %s",
               (transaction_id, client_id))


def list_categories(client_id: int) -> list[dict]:
    return db.query("""
        SELECT c.*, p.label AS parent_label,
               (SELECT COUNT(*) FROM transactions t WHERE t.category_id = c.category_id) AS orders,
               (SELECT COUNT(*) FROM categories k WHERE k.parent_category_id = c.category_id)
                   AS children
          FROM categories c
          LEFT JOIN categories p ON p.category_id = c.parent_category_id
         WHERE c.client_id = %s
         ORDER BY COALESCE(p.label, c.label), c.parent_category_id IS NOT NULL, c.label""",
                    (client_id,))


def save_category(client_id: int, form: dict, category_id: int | None = None) -> None:
    label = _blank(form.get("label"))
    if not label:
        raise ServiceError("Kategori adı boş olamaz.")
    parent = _int(form.get("parent_category_id"), "Üst kategori")
    if parent and not db.query_one("SELECT 1 FROM categories WHERE category_id = %s "
                                   "AND client_id = %s", (parent, client_id)):
        raise ServiceError("Üst kategori bulunamadı.")
    slug = _blank(form.get("slug")) or ingest.slugify(label)
    if category_id is None:
        db.execute("""INSERT INTO categories (client_id, slug, label, parent_category_id)
                      VALUES (%s, %s, %s, %s)""", (client_id, slug, label, parent))
    else:
        db.execute("""UPDATE categories SET label = %s, slug = %s, parent_category_id = %s
                       WHERE category_id = %s AND client_id = %s""",
                   (label, slug, parent, category_id, client_id))


def delete_category(client_id: int, category_id: int) -> None:
    db.execute("DELETE FROM categories WHERE category_id = %s AND client_id = %s",
               (category_id, client_id))


# =============================================================================
# Skorlama & segmentler
# =============================================================================
def scorable_datasets(client_id: int) -> list[dict]:
    return db.query("""SELECT dataset_id, dataset_name, status, file_row_count FROM datasets
                        WHERE client_id = %s AND status IN ('validated', 'scored')
                        ORDER BY uploaded_at DESC""", (client_id,))


def list_runs(client_id: int, limit: int = 15) -> list[dict]:
    return db.query("""
        SELECT r.*, d.dataset_name, m.model_name,
               (SELECT COUNT(*) FROM customer_scores x WHERE x.run_id = r.run_id) AS score_rows
          FROM score_runs r
          JOIN datasets d ON d.dataset_id = r.dataset_id
          JOIN scoring_models m ON m.model_id = r.model_id
         WHERE r.client_id = %s
         ORDER BY r.started_at DESC, r.run_id DESC LIMIT %s""", (client_id, limit))


def start_scoring_run(client_id: int, dataset_id: int | None, model_id: int | None):
    """Skorlamayı başlatır. Kota kilidi (BR-08) engine.run.open_run içindedir:
    clients satırı FOR UPDATE ile kilitlenir, dönem kullanımı kilit altında okunur."""
    with db.connection() as conn:
        return engine_run.execute(conn, client_id, dataset_id, model_id,
                                  hold_seconds=RUN_HOLD_SECONDS)


def latest_run(client_id: int) -> dict | None:
    return db.query_one(f"SELECT * FROM score_runs WHERE run_id = {LATEST_RUN_SQL}",
                        {"cid": client_id})


def segment_summary(client_id: int) -> list[dict]:
    """Son run'ın segment dağılımı -- modelin TÜM segmentleri, boş olanlar dahil."""
    run = latest_run(client_id)
    if run is None:
        return []
    return db.query("""
        SELECT s.segment_id, s.segment_code, s.segment_name, s.priority, s.description,
               s.ad_frequency_per_month, s.budget_tier,
               COUNT(cs.customer_id)                                   AS customers,
               COUNT(CASE WHEN c.consent_marketing THEN cs.customer_id END) AS with_consent,
               ROUND(AVG(cs.uvs), 1)                                   AS avg_uvs
          FROM segments s
          LEFT JOIN customer_scores cs ON cs.segment_id = s.segment_id AND cs.run_id = %s
          LEFT JOIN customers c ON c.customer_id = cs.customer_id
         WHERE s.model_id = %s
         GROUP BY s.segment_id ORDER BY s.priority""", (run["run_id"], run["model_id"]))


def segment_members(client_id: int, segment_code: str) -> list[dict]:
    return db.query("""
        SELECT * FROM v_customer_target
         WHERE client_id = %s AND segment_code = %s
         ORDER BY uvs DESC""", (client_id, segment_code))


def export_counts(client_id: int, segment_codes: list[str]) -> dict:
    empty = {"selected": 0, "without_consent": 0, "exportable": 0}
    if not segment_codes:
        return empty
    row = db.query_one("""
        SELECT COUNT(*)                                       AS selected,
               COUNT(CASE WHEN NOT consent_marketing THEN 1 END) AS without_consent,
               COUNT(CASE WHEN advertisable THEN 1 END)         AS exportable
          FROM v_customer_target
         WHERE client_id = %s AND segment_code IN %s""", (client_id, tuple(segment_codes)))
    return row or empty


def export_audience(client_id: int, segment_codes: list[str]) -> tuple[str, list[dict]]:
    """Reklam platformuna yüklenecek hedef kitle + yasal belge kaydı.

    RIZA FİLTRESİ BURADA (BR-14): WHERE advertisable -- rızası olmayan ya da
    bütçesi 'none' olan müşteri bu listeye hiçbir yoldan giremez. Fonksiyonun
    filtresiz bir varyantı yoktur. Dosyada okunabilir e-posta yoktur, yalnız
    reklam platformlarının eşleştirdiği SHA-256 özeti (BR-15).

    BOŞLUKSUZ BELGE NUMARASI (BR-16): abone satırı FOR UPDATE ile kilitlenir,
    belge aynı transaction'da eklenir; numarayı trigger MAX+1 olarak verir. Aynı
    abonenin iki eşzamanlı dışa aktarımı sıraya girer; geri alınan bir aktarım
    numarasını da beraberinde götürür -- boşluk oluşmaz."""
    if not segment_codes:
        raise ServiceError("Dışa aktarmak için en az bir segment seçin.")
    run = latest_run(client_id)
    if run is None:
        raise ServiceError("Önce bir skorlama çalıştırın.")
    codes = tuple(segment_codes)
    with db.connection() as conn, conn.transaction():
        conn.execute("SELECT client_id FROM clients WHERE client_id = %s FOR UPDATE",
                     (client_id,))
        rows = db.query("""
            SELECT external_ref, email_sha256, segment_name, ad_frequency_per_month,
                   budget_tier, focus_category_label, focus_affinity, uvs
              FROM v_customer_target
             WHERE client_id = %s AND segment_code IN %s
               AND advertisable
             ORDER BY uvs DESC""", (client_id, codes), conn)
        selected = db.scalar("""SELECT COUNT(*) FROM v_customer_target
                                 WHERE client_id = %s AND segment_code IN %s""",
                             (client_id, codes), conn)
        doc_id = conn.insert("""
            INSERT INTO export_documents (client_id, run_id, rows_exported, rows_withheld)
            VALUES (%s, %s, %s, %s)""",
            (client_id, run["run_id"], len(rows), selected - len(rows)))
        # M:N satırları: belgenin içerdiği segmentler (export_document_segments).
        conn.execute("""
            INSERT INTO export_document_segments (document_id, segment_id)
            SELECT %s, s.segment_id FROM segments s
             WHERE s.model_id = %s AND s.segment_code IN %s""",
            (doc_id, run["model_id"], codes))
        document_no = db.scalar("SELECT document_no FROM export_documents WHERE document_id = %s",
                                (doc_id,), conn)
    return document_no, rows


def list_exports(client_id: int, limit: int = 10) -> list[dict]:
    return db.query("""
        SELECT d.document_no, d.run_id, d.rows_exported, d.rows_withheld, d.created_at,
               GROUP_CONCAT(s.segment_name ORDER BY s.priority SEPARATOR ', ') AS segments
          FROM export_documents d
          LEFT JOIN export_document_segments ds ON ds.document_id = d.document_id
          LEFT JOIN segments s ON s.segment_id = ds.segment_id
         WHERE d.client_id = %s
         GROUP BY d.document_id, d.document_no, d.run_id, d.rows_exported, d.rows_withheld,
                  d.created_at, d.doc_year, d.doc_seq
         ORDER BY d.doc_year DESC, d.doc_seq DESC LIMIT %s""", (client_id, limit))


# =============================================================================
# Model ayarları (scoring_models, segments)
# =============================================================================
MODEL_FIELDS = ["w_ltv", "w_trend", "w_engagement", "w_retention", "w_profitability",
                "churn_risk_cap", "ltv_threshold"]
MODEL_INT_FIELDS = ["churn_floor_days", "churn_fallback_days"]


def list_models(client_id: int) -> list[dict]:
    return db.query("""
        SELECT m.*, (SELECT COUNT(*) FROM score_runs r WHERE r.model_id = m.model_id) AS runs,
               (SELECT COUNT(*) FROM segments s WHERE s.model_id = m.model_id) AS segment_count
          FROM scoring_models m WHERE m.client_id = %s
         ORDER BY m.is_default DESC, m.model_id""", (client_id,))


def get_model(client_id: int, model_id: int) -> dict:
    m = db.query_one("SELECT * FROM scoring_models WHERE model_id = %s AND client_id = %s",
                     (model_id, client_id))
    if m is None:
        raise ServiceError("Model bulunamadı.")
    return m


def list_segments(model_id: int) -> list[dict]:
    return db.query("""
        SELECT s.*, (SELECT COUNT(*) FROM customer_scores cs WHERE cs.segment_id = s.segment_id)
                    AS scored
          FROM segments s WHERE s.model_id = %s ORDER BY s.priority""", (model_id,))


def update_model(client_id: int, model_id: int, form: dict) -> None:
    """Ağırlık toplamı 1.000 değilse veritabanı reddeder (chk_models_weights_sum,
    BR-12). Ekrandaki canlı toplam yalnız nezaket; kontrol burada tekrar edilmez."""
    get_model(client_id, model_id)
    p = {f: _dec(form.get(f), f) for f in MODEL_FIELDS}
    p |= {f: _int(form.get(f), f) for f in MODEL_INT_FIELDS}
    p |= {"name": _blank(form.get("model_name")), "id": model_id, "cid": client_id}
    db.execute("""
        UPDATE scoring_models
           SET model_name = COALESCE(%(name)s, model_name),
               w_ltv = %(w_ltv)s, w_trend = %(w_trend)s, w_engagement = %(w_engagement)s,
               w_retention = %(w_retention)s, w_profitability = %(w_profitability)s,
               churn_floor_days = %(churn_floor_days)s,
               churn_fallback_days = %(churn_fallback_days)s,
               churn_risk_cap = %(churn_risk_cap)s, ltv_threshold = %(ltv_threshold)s
         WHERE model_id = %(id)s AND client_id = %(cid)s""", p)


def create_model(client_id: int, name: str, copy_from: int | None) -> int:
    """Yeni model: kaynak modelin parametreleri ve segmentleriyle kopyalanır.
    Varsayılan yapılmaz -- abonenin tek varsayılanı değişmez (BR-13)."""
    name = _blank(name)
    if not name:
        raise ServiceError("Model adı boş olamaz.")
    source = copy_from or db.scalar("SELECT model_id FROM scoring_models WHERE client_id = %s "
                                    "AND is_default", (client_id,))
    with db.connection() as conn, conn.transaction():
        if source:
            get_model(client_id, source)
            new_id = conn.insert("""
                INSERT INTO scoring_models (client_id, model_name, w_ltv, w_trend, w_engagement,
                       w_retention, w_profitability, churn_floor_days, churn_fallback_days,
                       churn_risk_cap, ltv_threshold, is_default)
                SELECT client_id, %s, w_ltv, w_trend, w_engagement, w_retention, w_profitability,
                       churn_floor_days, churn_fallback_days, churn_risk_cap, ltv_threshold, FALSE
                  FROM scoring_models WHERE model_id = %s""", (name, source))
            conn.execute("""
                INSERT INTO segments (model_id, segment_code, segment_name, description, priority,
                       min_uvs, max_uvs, max_churn_risk, min_rfm, min_propensity,
                       ad_frequency_per_month, budget_tier)
                SELECT %s, segment_code, segment_name, description, priority, min_uvs, max_uvs,
                       max_churn_risk, min_rfm, min_propensity, ad_frequency_per_month, budget_tier
                  FROM segments WHERE model_id = %s""", (new_id, source))
        else:
            new_id = conn.insert("""INSERT INTO scoring_models (client_id, model_name, is_default)
                                    VALUES (%s, %s, TRUE)""", (client_id, name))
    return new_id


def set_default_model(client_id: int, model_id: int) -> None:
    # Tek transaction: eski varsayılan kapatılmadan yenisi açılırsa
    # ux_models_one_default (BR-13) reddeder -- sıra önemli.
    get_model(client_id, model_id)
    with db.connection() as conn, conn.transaction():
        conn.execute("UPDATE scoring_models SET is_default = FALSE WHERE client_id = %s "
                     "AND is_default", (client_id,))
        conn.execute("UPDATE scoring_models SET is_default = TRUE WHERE model_id = %s",
                     (model_id,))


def delete_model(client_id: int, model_id: int) -> None:
    m = get_model(client_id, model_id)
    if m["is_default"]:
        raise ServiceError("Varsayılan model silinemez; önce başka bir modeli varsayılan yapın.")
    db.execute("DELETE FROM scoring_models WHERE model_id = %s AND client_id = %s",
               (model_id, client_id))


def _segment_params(form: dict) -> dict:
    return dict(
        segment_code=_blank(form.get("segment_code")),
        segment_name=_blank(form.get("segment_name")),
        description=_blank(form.get("description")),
        priority=_int(form.get("priority"), "Öncelik"),
        min_uvs=_dec(form.get("min_uvs"), "Min UVS") or Decimal("0"),
        max_uvs=_dec(form.get("max_uvs"), "Maks UVS") or Decimal("100"),
        max_churn_risk=_dec(form.get("max_churn_risk"), "Maks churn"),
        min_rfm=_dec(form.get("min_rfm"), "Min RFM"),
        min_propensity=_dec(form.get("min_propensity"), "Min eğilim"),
        ad_frequency_per_month=_int(form.get("ad_frequency_per_month"), "Reklam sıklığı") or 0,
        budget_tier=_blank(form.get("budget_tier")) or "none",
    )


def _segment_model(client_id: int, segment_id: int) -> int:
    mid = db.scalar("""SELECT s.model_id FROM segments s JOIN scoring_models m USING (model_id)
                        WHERE s.segment_id = %s AND m.client_id = %s""", (segment_id, client_id))
    if mid is None:
        raise ServiceError("Segment bulunamadı.")
    return mid


def update_segment(client_id: int, segment_id: int, form: dict) -> None:
    _segment_model(client_id, segment_id)
    p = _segment_params(form) | {"id": segment_id}
    db.execute("""
        UPDATE segments SET segment_name = %(segment_name)s, description = %(description)s,
               priority = %(priority)s, min_uvs = %(min_uvs)s, max_uvs = %(max_uvs)s,
               max_churn_risk = %(max_churn_risk)s, min_rfm = %(min_rfm)s,
               min_propensity = %(min_propensity)s,
               ad_frequency_per_month = %(ad_frequency_per_month)s, budget_tier = %(budget_tier)s
         WHERE segment_id = %(id)s""", p)


def create_segment(client_id: int, model_id: int, form: dict) -> None:
    get_model(client_id, model_id)
    p = _segment_params(form) | {"model_id": model_id}
    if not p["segment_code"] or not p["segment_name"] or p["priority"] is None:
        raise ServiceError("Segment kodu, adı ve önceliği zorunludur.")
    db.execute("""
        INSERT INTO segments (model_id, segment_code, segment_name, description, priority,
                              min_uvs, max_uvs, max_churn_risk, min_rfm, min_propensity,
                              ad_frequency_per_month, budget_tier)
        VALUES (%(model_id)s, %(segment_code)s, %(segment_name)s, %(description)s, %(priority)s,
                %(min_uvs)s, %(max_uvs)s, %(max_churn_risk)s, %(min_rfm)s, %(min_propensity)s,
                %(ad_frequency_per_month)s, %(budget_tier)s)""", p)


def delete_segment(client_id: int, segment_id: int) -> None:
    _segment_model(client_id, segment_id)
    db.execute("DELETE FROM segments WHERE segment_id = %s", (segment_id,))


# =============================================================================
# Executive dashboard -- her panel canlı SQL, hepsi VIEW'lardan
# =============================================================================
def dashboard(client_id: int) -> dict:
    run = latest_run(client_id)
    out: dict = {"run": run, "quota": get_client(client_id)}
    out["kpi"] = db.query_one("""
        SELECT (SELECT COUNT(*) FROM customers WHERE client_id = %(cid)s)            AS customers,
               (SELECT COALESCE(SUM(net_amount), 0) FROM v_transaction_totals
                 WHERE client_id = %(cid)s AND is_revenue)                           AS net_revenue,
               (SELECT COUNT(*) FROM v_customer_target
                 WHERE client_id = %(cid)s AND advertisable)                         AS advertisable,
               (SELECT COUNT(*) FROM score_runs
                 WHERE client_id = %(cid)s AND status = 'success')                   AS runs
        """, {"cid": client_id})
    # Kanal bazlı net gelir: hiçbir tek kanal panelinin üretemeyeceği sayı.
    out["channels"] = db.query("""
        SELECT COALESCE(channel_label, '(bilinmiyor)') AS channel,
               SUM(net_amount) AS net, COUNT(*) AS orders
          FROM v_transaction_totals
         WHERE client_id = %s AND is_revenue
         GROUP BY 1 ORDER BY net DESC""", (client_id,))
    if run is None:
        return out | {"segments": [], "histogram": [], "heatmap": None, "targets": [],
                      "uvs_trend": []}
    out["segments"] = segment_summary(client_id)
    out["histogram"] = db.query("""
        SELECT CAST(LEAST(FLOOR(uvs / 10), 9) AS SIGNED) AS bucket, COUNT(*) AS n
          FROM customer_scores WHERE run_id = %s GROUP BY 1 ORDER BY 1""", (run["run_id"],))
    # Kategori yakınlığı × segment: segmentin net harcamasının kategorilere dağılımı
    # (her satırın toplamı 1). Kişi başı yakınlığın ortalaması değil: tek kategoride
    # alışveriş yapan herkesin payı 1 olduğu için o ortalama her hücreyi doldururdu.
    cells = db.query("""
        SELECT s.segment_name, s.priority, cat.label AS category,
               ROUND(SUM(a.spend) / NULLIF(SUM(SUM(a.spend)) OVER (PARTITION BY s.segment_id), 0),
                     2) AS affinity
          FROM customer_scores cs
          JOIN segments s ON s.segment_id = cs.segment_id
          JOIN v_category_affinity a ON a.customer_id = cs.customer_id
          JOIN categories cat ON cat.category_id = a.category_id
         WHERE cs.run_id = %s
         GROUP BY s.segment_id, s.segment_name, s.priority, cat.label
         ORDER BY s.priority, cat.label""", (run["run_id"],))
    segs = sorted({(c["priority"], c["segment_name"]) for c in cells})
    cats = sorted({c["category"] for c in cells})
    grid = {(c["segment_name"], c["category"]): c["affinity"] for c in cells}
    out["heatmap"] = {"segments": [s[1] for s in segs], "categories": cats, "grid": grid}
    out["targets"] = db.query("""
        SELECT * FROM v_customer_target WHERE client_id = %s AND advertisable
         ORDER BY uvs DESC LIMIT 10""", (client_id,))
    out["uvs_trend"] = db.query("""
        SELECT sr.run_id, DATE_FORMAT(sr.started_at, '%%d.%%m %%H:%%i') AS label,
               ROUND(AVG(cs.uvs), 2) AS avg_uvs
          FROM score_runs sr JOIN customer_scores cs ON cs.run_id = sr.run_id
         WHERE sr.client_id = %s AND sr.status = 'success'
         GROUP BY sr.run_id ORDER BY sr.started_at, sr.run_id""", (client_id,))
    return out
