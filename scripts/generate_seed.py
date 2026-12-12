"""
OmniScore -- persona tabanlı seed üreteci  ->  sql/02_data_seed.sql

Teslim edilen şey SQL dosyasıdır; bu betik onu üreten yardımcıdır.
random.seed(42) ile deterministik: her çalıştırmada birebir aynı dosya çıkar,
böylece rapordaki sayılar ve ekran görüntüleri tutar.

Neden persona: 60 müşteriye işlemleri rastgele dağıtırsak hepsi benzer
davranır ve motor neredeyse hepsini 'standard' etiketler. Önce her müşteriye bir
davranış personası atanır, işlemler o personaya göre üretilir (Master Rehber §12.2).

Neden göreli tarih: işlem tarihleri sabit gün değil, CURRENT_DATE - INTERVAL n DAY olarak
yazılır. VIEW'lar recency'yi CURRENT_DATE'e göre hesapladığı için sabit tarihli bir
seed her geçen gün başka bir segment dağılımı üretirdi; göreli tarihle seed bugün de
savunma günü de aynı sonucu verir.

Kullanım:  python3 scripts/generate_seed.py
"""
import random
from pathlib import Path

random.seed(42)

OUT = Path(__file__).resolve().parent.parent / "sql" / "02_data_seed.sql"

# Seed'in kapsadığı zaman aralığı (gün). Rehber: "son 18 aya yayılmış".
HISTORY_DAYS = 540

# -----------------------------------------------------------------------------
# Aboneler
# -----------------------------------------------------------------------------
CLIENTS = [
    # id, şirket, e-posta, sektör, plan, kota, dönem başı, kayıt
    dict(id=1, name="Atlas Outdoor Ltd.", email="veri@atlas-outdoor.example",
         industry="Outdoor retail", plan="pro", quota=250_000,
         period="2026-02-15", signup="2026-02-15", prefix="ATL",
         channels=["web", "pazaryeri", "magaza"], basket=(450, 3800),
         ltv_threshold=3000),
    dict(id=2, name="Lavanta Kozmetik A.Ş.", email="analitik@lavanta.example",
         industry="Cosmetics", plan="enterprise", quota=2_000_000,
         period="2026-04-08", signup="2026-04-08", prefix="LVN",
         channels=["web", "mobil_uygulama", "pazaryeri"], basket=(180, 1400),
         ltv_threshold=1500),
    dict(id=3, name="Sayfa Kitabevi", email="hello@sayfa-kitap.example",
         industry="Books", plan="free", quota=5_000,
         period="2026-01-01", signup="2026-01-01", prefix="SYF",
         channels=["web", "magaza"], basket=(90, 520),
         ltv_threshold=500),
]

# Persona dağılımı abone başına (toplam 60). Rehber §12.2.
PERSONA_PLAN = {
    1: dict(loyal=3, rising=4, lost_valuable=3, lost_low=3, one_time=5, irregular=4),
    2: dict(loyal=3, rising=3, lost_valuable=2, lost_low=3, one_time=6, irregular=3),
    3: dict(loyal=2, rising=3, lost_valuable=2, lost_low=3, one_time=5, irregular=3),
}

# -----------------------------------------------------------------------------
# Kategoriler: 4 üst + 8 alt = 12. Ağaç yapısı görünsün diye üst kategoriler
# işlem almaz, işlemler hep yaprak kategoriye yazılır.
# -----------------------------------------------------------------------------
CATEGORIES = [
    # id, client, slug, label, parent
    (1, 1, "giyim", "Giyim", None),
    (2, 1, "ekipman", "Ekipman", None),
    (3, 1, "mont", "Mont & Yağmurluk", 1),
    (4, 1, "ayakkabi", "Trekking Ayakkabısı", 1),
    (5, 1, "cadir", "Çadır & Uyku", 2),
    (6, 1, "canta", "Sırt Çantası", 2),
    (7, 2, "bakim", "Bakım", None),
    (8, 2, "cilt-bakimi", "Cilt Bakımı", 7),
    (9, 2, "parfum", "Parfüm", 7),
    (10, 3, "kitap", "Kitap", None),
    (11, 3, "roman", "Roman", 10),
    (12, 3, "cocuk", "Çocuk Kitapları", 10),
]
LEAVES = {c: [cat[0] for cat in CATEGORIES
              if cat[1] == c and cat[4] is not None] for c in (1, 2, 3)}

# -----------------------------------------------------------------------------
# Veri setleri: 5 adet, farklı durumlarda.
#   1, 3, 4 -> validated (ana yüklemeler; motor sonra 'scored' yapar)
#   2       -> rejected  (bozuk eski CRM dosyası)
#   5       -> mapped    (gross_amount eşlenmemiş: BR-04 trigger test malzemesi)
# -----------------------------------------------------------------------------
DATASETS = [
    dict(id=1, client=1, name="ekim-2026-tam-liste",
         file="atlas_siparisler_2026-10.csv", days_ago=60, final="validated"),
    dict(id=2, client=1, name="eski-crm-aktarimi",
         file="legacy_crm_dump.csv", days_ago=75, final="rejected",
         note="Tarih kolonu iki farklı biçimde (GG.AA.YYYY ve AA/GG/YYYY); "
              "satırların tamamı reddedildi.", file_rows=412, rejected=412),
    dict(id=3, client=2, name="lavanta-2026-q3",
         file="lavanta_orders_q3.csv", days_ago=45, final="validated"),
    dict(id=4, client=3, name="sayfa-2026",
         file="sayfa_satislar_2026.csv", days_ago=30, final="validated"),
    dict(id=5, client=3, name="kasim-ek-yukleme",
         file="sayfa_kasim_ek.csv", days_ago=8, final="mapped",
         note="Tutar kolonu henüz eşlenmedi.", file_rows=146, rejected=0),
]

# Kolon eşlemeleri: (dataset, kaynak kolon, hedef varlık, hedef alan, dönüşüm, zorunlu)
MAPPINGS = [
    (1, "musteri_no", "customer", "external_ref", "trim", True),
    (1, "eposta", "customer", "email", "lowercase", False),
    (1, "ad", "customer", "first_name", "trim", False),
    (1, "soyad", "customer", "last_name", "trim", False),
    (1, "siparis_no", "transaction", "external_ref", "trim", False),
    (1, "siparis_tarihi", "transaction", "transaction_date", "date_dmy", True),
    (1, "tutar", "transaction", "gross_amount", "decimal_comma", True),
    (1, "kanal", "transaction", "channel_label", "lowercase", False),
    (2, "CustomerID", "customer", "external_ref", "none", True),
    (2, "OrderDate", "transaction", "transaction_date", "date_dmy", True),
    (3, "customer_ref", "customer", "external_ref", "none", True),
    (3, "email", "customer", "email", "lowercase", False),
    (3, "order_id", "transaction", "external_ref", "none", False),
    (3, "order_date", "transaction", "transaction_date", "date_ymd", True),
    (3, "total", "transaction", "gross_amount", "none", True),
    (3, "channel", "transaction", "channel_label", "lowercase", False),
    (4, "uye_no", "customer", "external_ref", "trim", True),
    (4, "tarih", "transaction", "transaction_date", "date_dmy", True),
    (4, "toplam", "transaction", "gross_amount", "decimal_comma", True),
    (4, "kategori", "transaction", "category_id", "lowercase", False),
    # dataset 5: gross_amount bilerek eksik -> 'validated' yapılamaz (BR-04)
    (5, "uye_no", "customer", "external_ref", "trim", True),
    (5, "tarih", "transaction", "transaction_date", "date_dmy", True),
]

FIRST = ["Ayşe", "Mehmet", "Zeynep", "Mustafa", "Elif", "Ahmet", "Defne", "Emre",
         "Selin", "Burak", "Ece", "Can", "Merve", "Kerem", "Duru", "Oğuz", "İrem",
         "Barış", "Nehir", "Tolga", "Aslı", "Onur", "Melis", "Serkan", "Pelin",
         "Hakan", "Derya", "Kaan", "Gizem", "Murat", "Ceren", "Umut", "Buse",
         "Volkan", "Sena", "Arda", "Yasemin", "Erdem", "Nazlı", "Cem"]
LAST = ["Yılmaz", "Kaya", "Demir", "Şahin", "Çelik", "Yıldız", "Aydın", "Öztürk",
        "Arslan", "Doğan", "Kılıç", "Aslan", "Koç", "Kurt", "Özdemir", "Polat",
        "Erdoğan", "Güneş", "Aksoy", "Tekin", "Karaca", "Uçar", "Bulut", "Tan"]
ASCII = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def q(v):
    """Python değerini SQL literaline çevirir."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def ts(days_ago, hhmm):
    """CURRENT_DATE'e göreli zaman damgası ifadesi (MySQL)."""
    return f"TIMESTAMP(CURRENT_DATE - INTERVAL {days_ago} DAY, '{hhmm}:00')"


def rand_time():
    return f"{random.randint(9, 22):02d}:{random.randint(0, 59):02d}"


def money(lo, hi):
    return round(random.uniform(lo, hi), 2)


# -----------------------------------------------------------------------------
# Persona -> işlem günleri (kaç gün önce). Liste eskiden yeniye sıralı döner.
# -----------------------------------------------------------------------------
def days_for(persona):
    if persona == "loyal":
        # 8-11 işlem, düzenli 30-50 gün ara, son işlem < 25 gün
        d = random.randint(2, 24)
        days = [d]
        for _ in range(random.randint(7, 10)):
            d += random.randint(30, 50)
            days.append(d)
    elif persona == "rising":
        # önceki 90 günde 1-2 küçük, son 90 günde 2-4 büyük işlem
        recent = sorted(random.sample(range(3, 85), random.randint(2, 4)))
        older = sorted(random.sample(range(95, 175), random.randint(1, 2)))
        days = recent + older
    elif persona == "lost_valuable":
        # 5-9 işlem, son işlem 250-400 gün önce
        d = random.randint(250, 400)
        days = [d]
        for _ in range(random.randint(4, 8)):
            d += random.randint(25, 45)
            days.append(d)
    elif persona == "lost_low":
        # 2-3 işlem, son işlem 300+ gün önce
        d = random.randint(300, 420)
        days = [d]
        for _ in range(random.randint(1, 2)):
            d += random.randint(20, 55)
            days.append(d)
    elif persona == "one_time":
        days = [random.randint(5, HISTORY_DAYS - 20)]
    else:  # irregular
        d = random.randint(20, 200)
        days = [d]
        for _ in range(random.randint(1, 4)):
            d += random.choice([random.randint(5, 20), random.randint(60, 160)])
            days.append(d)
    days = [x for x in days if x < HISTORY_DAYS]
    return sorted(days, reverse=True)  # eskiden yeniye


BASKET_FACTOR = {"loyal": (0.9, 1.4), "rising": (0.6, 1.0), "lost_valuable": (1.0, 1.6),
                 "lost_low": (0.05, 0.15), "one_time": (0.3, 1.0), "irregular": (0.4, 0.9)}


def basket(client, persona, rising_recent=None):
    lo, hi = client["basket"]
    f_lo, f_hi = BASKET_FACTOR[persona]
    if persona == "rising":
        # son 90 günde sepet büyür -> C_trend yükselir
        f_lo, f_hi = (1.0, 1.5) if rising_recent else (0.35, 0.55)
    span = hi - lo
    return money(lo + span * f_lo * 0.5, lo + span * f_hi * 0.6)


# -----------------------------------------------------------------------------
# Üretim
# -----------------------------------------------------------------------------
customers, transactions = [], []
cust_id, tx_id = 0, 0
main_dataset = {1: 1, 2: 3, 3: 4}

for client in CLIENTS:
    cid = client["id"]
    personas = [p for p, n in PERSONA_PLAN[cid].items() for _ in range(n)]
    random.shuffle(personas)
    for i, persona in enumerate(personas, start=1):
        cust_id += 1
        first, last = random.choice(FIRST), random.choice(LAST)
        email = (f"{first}.{last}{random.randint(1, 99)}@posta.example"
                 .lower().translate(ASCII))
        if random.random() < 0.10:
            email = None  # BR-02: e-posta isteğe bağlı
        days = days_for(persona)
        favourite = random.choice(LEAVES[cid])
        customers.append(dict(
            id=cust_id, client=cid, dataset=main_dataset[cid],
            ref=f"{client['prefix']}-{1000 + i}", email=email, first=first, last=last,
            country=random.choices(["TR", "DE", "NL"], weights=[90, 6, 4])[0],
            signup=days[0] + random.randint(1, 30), consent=True, persona=persona))
        for d in days:
            tx_id += 1
            gross = basket(client, persona, rising_recent=(d < 90))
            cat = favourite if random.random() < 0.75 else random.choice(LEAVES[cid])
            disc = round(gross * random.choice([0, 0, 0, 0.05, 0.10, 0.15]), 2)
            status, refund = "completed", 0.0
            if random.random() < 0.06:
                status = "partially_refunded"
                refund = round((gross - disc) * random.uniform(0.1, 0.4), 2)
            transactions.append(dict(
                id=tx_id, client=cid, customer=cust_id, category=cat,
                dataset=main_dataset[cid], ref=f"{client['prefix']}-S{50000 + tx_id}",
                date=ts(d, rand_time()), gross=gross,
                cost=round(gross * random.uniform(0.42, 0.70), 2),
                disc=disc, refund=refund, status=status,
                channel=random.choice(client["channels"])))

# --- Kasıtlı sınır durumları (CED test malzemesi, Rehber §12.2) -------------

# 1) Aynı gün 3 işlem: gap >= 1 gün filtresinin çalıştığını gösterir.
same_day = next(c for c in customers if c["client"] == 1 and c["persona"] == "loyal")
last_tx = max((t for t in transactions if t["customer"] == same_day["id"]),
              key=lambda t: t["id"])
for hhmm in ("10:12", "16:40"):
    tx_id += 1
    transactions.append(dict(last_tx, id=tx_id, ref=f"ATL-S{50000 + tx_id}",
                             date=last_tx["date"].rsplit(",", 1)[0] + f", '{hhmm}:00')",
                             gross=money(300, 900)))
    transactions[-1]["cost"] = round(transactions[-1]["gross"] * 0.55, 2)
    transactions[-1]["disc"] = 0.0
    transactions[-1]["refund"] = 0.0
    transactions[-1]["status"] = "completed"

# 2) İşleminin tamamı iade edilmiş müşteri: net 0, negatif değil.
full_refund = next(c for c in customers if c["client"] == 2 and c["persona"] == "one_time")
for t in transactions:
    if t["customer"] == full_refund["id"]:
        t["status"], t["refund"] = "refunded", round(t["gross"] - t["disc"], 2)

# 3) Rızası olmayan 12 müşteri (BR-14 dışa aktarım filtresi). Değerli
#    segmentlere düşecek personalardan seçilir ki filtre gerçekten bir şey kessin.
pool = [c for c in customers if c["persona"] in ("loyal", "rising", "lost_valuable", "irregular")]
for c in random.sample(pool, 12):
    c["consent"] = False

# 4) 12 cancelled + 8 pending ek işlem (BR-06: gelir sayılmaz).
for status, n in (("cancelled", 12), ("pending", 8)):
    for c in random.sample(customers, n):
        client = CLIENTS[c["client"] - 1]
        tx_id += 1
        d = random.randint(1, 9) if status == "pending" else random.randint(3, 300)
        gross = money(*client["basket"])
        transactions.append(dict(
            id=tx_id, client=c["client"], customer=c["id"],
            category=random.choice(LEAVES[c["client"]]), dataset=main_dataset[c["client"]],
            ref=f"{client['prefix']}-S{50000 + tx_id}", date=ts(d, rand_time()),
            gross=gross, cost=round(gross * 0.55, 2), disc=0.0, refund=0.0,
            status=status, channel=random.choice(client["channels"])))

# Ana veri setlerinin dosya satır sayısı = yüklenen işlem + reddedilen satır.
for ds in DATASETS:
    if ds["final"] == "validated":
        loaded = sum(1 for t in transactions if t["dataset"] == ds["id"])
        ds["rejected"] = random.randint(0, 4)
        ds["file_rows"] = loaded + ds["rejected"]
        ds["note"] = (f"{ds['rejected']} satır reddedildi (tarih ayrıştırılamadı)."
                      if ds["rejected"] else None)

# Kota senaryosu: free plandaki abone (3) bu dönemde daha önce skorlama yapmış.
# Kalan = 48 satır. Motorun ilk çalışması 18 müşteriyi skorlar -> 30 satır kalır
# -> iki eşzamanlı 18 satırlık skorlama: biri geçer, biri BR-08 ile reddedilir.
FREE_CUSTOMERS = sum(1 for c in customers if c["client"] == 3)
DEMO_HEADROOM = 30
HISTORY_USED = 5_000 - FREE_CUSTOMERS - DEMO_HEADROOM
HISTORY_RUNS = [HISTORY_USED // 3, HISTORY_USED // 3,
                HISTORY_USED - 2 * (HISTORY_USED // 3)]

# -----------------------------------------------------------------------------
# SQL yazımı
# -----------------------------------------------------------------------------
L = []
w = L.append
w(f"""-- =============================================================================
-- OmniScore -- 02_data_seed.sql  --  Persona-based demo data (MySQL 8.4)
--
-- GENERATED by scripts/generate_seed.py (random.seed(42)) -- do not edit by hand;
-- change the generator and regenerate. Run AFTER 01_schema_ddl.sql and
-- 04_views.sql (MySQL Workbench: open and execute; or
--   mysql -u root -p omniscore < sql/02_data_seed.sql).
--
-- Volumes: {len(CLIENTS)} clients · {len(DATASETS)} datasets · {len(MAPPINGS)} column mappings ·
-- {len(CATEGORIES)} categories (4 parents + 8 leaves) · {len(customers)} customers ·
-- {len(transactions)} transactions · 3 scoring models · 15 segments · 3 historical runs ·
-- 2 export documents.
-- customer_scores is empty on purpose: scores are produced by the engine
-- (python -m engine.run), never typed into a seed file.
--
-- WHY PERSONAS: random data makes every customer look alike and the engine
-- labels almost all of them 'standard'. Each customer is first given a
-- behaviour persona (loyal, rising, lost-valuable, lost-low, one-time,
-- irregular) and its transactions are generated from that persona, so all five
-- segments are populated for every subscriber.
--
-- WHY RELATIVE DATES: dates are written as CURRENT_DATE - INTERVAL n DAY. The
-- views compute recency against CURRENT_DATE, so fixed dates would drift into a
-- different segment mix every day; relative dates give the same result on any
-- day the database is rebuilt.
--
-- Deliberate edge cases (test material for UAT):
--   * one customer with 3 orders on the same day      -> gap >= 1 day filter
--   * one customer whose only order was fully refunded -> net LTV 0, not negative
--   * 12 customers without marketing consent           -> BR-14 export filter
--   * 12 cancelled + 8 pending transactions            -> BR-06 revenue filter
--   * dataset 5 'mapped' with gross_amount unmapped    -> BR-04 trigger
--   * dataset 2 'rejected'                             -> status lifecycle
--   * client 3 (free plan) at {HISTORY_USED:,} / 5,000 rows this period -> BR-08 demo
-- =============================================================================

SET NAMES utf8mb4;  -- Turkish characters must not be double-encoded
USE omniscore;
START TRANSACTION;
""")

w("-- clients ---------------------------------------------------------------------")
w("INSERT INTO clients (client_id, company_name, contact_email, industry, plan_name,\n"
  "                     monthly_row_quota, billing_period_start, signup_date, is_active) VALUES")
w(",\n".join(f"  ({c['id']}, {q(c['name'])}, {q(c['email'])}, {q(c['industry'])}, "
             f"{q(c['plan'])}, {c['quota']}, DATE {q(c['period'])}, DATE {q(c['signup'])}, TRUE)"
             for c in CLIENTS) + ";\n")

w("-- datasets: inserted as 'uploaded'; status is advanced only after the mappings")
w("-- exist, so the BR-04 trigger checks them exactly as it would for a real upload.")
w("INSERT INTO datasets (dataset_id, client_id, dataset_name, source_filename, uploaded_at,\n"
  "                      file_row_count, rejected_row_count, status, validation_note) VALUES")
w(",\n".join(f"  ({d['id']}, {d['client']}, {q(d['name'])}, {q(d['file'])}, "
             f"{ts(d['days_ago'], '11:30')}, {d['file_rows']}, {d['rejected']}, 'uploaded', "
             f"{q(d.get('note'))})" for d in DATASETS) + ";\n")

w("-- column_mappings ---------------------------------------------------------------")
w("INSERT INTO column_mappings (dataset_id, source_column, target_entity, target_field,\n"
  "                             transform_rule, is_required) VALUES")
w(",\n".join(f"  ({m[0]}, {q(m[1])}, {q(m[2])}, {q(m[3])}, {q(m[4])}, {q(m[5])})"
             for m in MAPPINGS) + ";\n")

w("-- status lifecycle: uploaded -> mapped -> validated | rejected. Each UPDATE to")
w("-- 'validated' passes through trg_dataset_validate (BR-04).")
w("UPDATE datasets SET status = 'mapped' WHERE dataset_id IN (1, 3, 4, 5);")
w("UPDATE datasets SET status = 'validated' WHERE dataset_id IN (1, 3, 4);")
w("UPDATE datasets SET status = 'rejected' WHERE dataset_id = 2;\n")

w("-- categories: parents first, then leaves (self-referencing FK) ----------------")
w("INSERT INTO categories (category_id, client_id, slug, label, parent_category_id) VALUES")
w(",\n".join(f"  ({c[0]}, {c[1]}, {q(c[2])}, {q(c[3])}, {q(c[4])})" for c in CATEGORIES) + ";\n")

w("-- customers ---------------------------------------------------------------------")
w("-- persona is a generator concept only; it is NOT stored (the engine must find it).")
w("INSERT INTO customers (customer_id, client_id, source_dataset_id, external_ref, email,\n"
  "                       first_name, last_name, country_code, signup_date,\n"
  "                       consent_marketing, is_active) VALUES")
w("\n".join(f"  ({c['id']}, {c['client']}, {c['dataset']}, {q(c['ref'])}, {q(c['email'])}, "
            f"{q(c['first'])}, {q(c['last'])}, {q(c['country'])}, CURRENT_DATE - INTERVAL {c['signup']} DAY, "
            f"{q(c['consent'])}, TRUE){';' if i == len(customers) - 1 else ','}  -- {c['persona']}"
            for i, c in enumerate(customers)) + "\n")

w("-- transactions ------------------------------------------------------------------")
w("INSERT INTO transactions (transaction_id, client_id, customer_id, category_id,\n"
  "                          source_dataset_id, external_ref, transaction_date,\n"
  "                          gross_amount, cost_amount, discount_amount, refund_amount,\n"
  "                          status, currency, channel_label) VALUES")
w(",\n".join(f"  ({t['id']}, {t['client']}, {t['customer']}, {t['category']}, {t['dataset']}, "
             f"{q(t['ref'])}, {t['date']}, {t['gross']:.2f}, {t['cost']:.2f}, {t['disc']:.2f}, "
             f"{t['refund']:.2f}, {q(t['status'])}, 'TRY', {q(t['channel'])})"
             for t in sorted(transactions, key=lambda t: t["id"])) + ";\n")

w("-- scoring_models: one default per subscriber (ux_models_one_default) ----------")
w("-- Weights sum to exactly 1.000 (BR-12). ltv_threshold is in the subscriber's own")
w("-- currency and basket scale, which is why it is a model parameter, not a constant.")
w("INSERT INTO scoring_models (model_id, client_id, model_name, w_ltv, w_trend, w_engagement,\n"
  "                            w_retention, w_profitability, churn_floor_days,\n"
  "                            churn_fallback_days, churn_risk_cap, ltv_threshold, is_default) VALUES")
w(",\n".join(f"  ({c['id']}, {c['id']}, 'Varsayılan model', 0.300, 0.250, 0.200, 0.150, 0.100, "
             f"14, 180, 3.00, {c['ltv_threshold']:.2f}, TRUE)" for c in CLIENTS) + ";\n")

SEGMENTS = [
    # code, name, priority, max_churn, min_rfm, min_prop, freq, budget, açıklama
    ("negative", "Dışla", 1, None, None, None, 0, "none",
     "Kaybedilmiş ve düşük değerli. Reklam bütçesi harcanmaz; hedef listelerinden çıkarılır."),
    ("retention", "Kurtar", 2, None, None, None, 6, "high",
     "Kaybedilmek üzere ama değerli. Kişisel teklifli kurtarma kampanyası."),
    ("vip", "VIP", 3, None, 0.700, None, 4, "medium",
     "Düzenli, yakın zamanda ve çok alışveriş yapan çekirdek müşteri. Sadakat programı."),
    ("aggressive", "Büyüt", 4, 0.70, None, 0.650, 8, "high",
     "Satın alma eğilimi yüksek, churn riski düşük. Çapraz satış ve üst segment."),
    ("standard", "Standart", 5, None, None, None, 2, "low",
     "Geri kalan herkes. Düşük frekanslı genel iletişim."),
]
w("-- segments: 5 per model, evaluated in priority order (lowest number wins) -------")
w("INSERT INTO segments (model_id, segment_code, segment_name, description, priority,\n"
  "                      min_uvs, max_uvs, max_churn_risk, min_rfm, min_propensity,\n"
  "                      ad_frequency_per_month, budget_tier) VALUES")
w(",\n".join(f"  ({m}, {q(s[0])}, {q(s[1])}, {q(s[8])}, {s[2]}, 0, 100, {q(s[3])}, "
             f"{q(s[4])}, {q(s[5])}, {s[6]}, {q(s[7])})"
             for m in (1, 2, 3) for s in SEGMENTS) + ";\n")

w(f"""-- historical runs: client 3 has already scored {HISTORY_USED:,} rows this billing period.
-- Only their consumption matters to BR-08, so their customer_scores rows are not
-- part of the seed. The engine's first run then leaves exactly {DEMO_HEADROOM} rows of
-- headroom: enough for one {FREE_CUSTOMERS}-row run, not for two -- the quota race demo.
-- The period start is read into a variable first: MySQL does not allow an INSERT
-- to read its own target table (score_runs, through the view) in a subquery.""")
w("SET @period_start = (SELECT period_start FROM v_client_quota_usage WHERE client_id = 3);")
w("INSERT INTO score_runs (client_id, dataset_id, model_id, started_at, finished_at,\n"
  "                        status, rows_scored, engine_version) VALUES")
w(",\n".join(
    f"  (3, 4, 3, TIMESTAMP(@period_start) + INTERVAL {i * 2 + 1} MINUTE,\n"
    f"          TIMESTAMP(@period_start) + INTERVAL {i * 2 + 2} MINUTE, 'success', {n}, '1.0.0')"
    for i, n in enumerate(HISTORY_RUNS)) + ";\n")
w("UPDATE datasets SET status = 'scored' WHERE dataset_id = 4;\n")

w("""-- export_documents: two audiences client 3 already exported from its historical
-- runs. doc_year / doc_seq are NOT supplied: trigger export_documents_number
-- assigns them (EXP-YYYY-000001, -000002), exactly as for a live export (BR-16).""")
w("INSERT INTO export_documents (client_id, run_id, rows_exported, rows_withheld, created_at)\n"
  "VALUES (3, 1, 412, 37, TIMESTAMP(@period_start) + INTERVAL 1 HOUR),\n"
  "       (3, 2, 268, 21, TIMESTAMP(@period_start) + INTERVAL 2 HOUR);\n")
w("""-- The segments each document contained (M:N junction). Looked up by code within
-- the run's own model -- trigger export_document_segments_same_model checks it.""")
for seq, codes in ((1, "'vip', 'aggressive'"), (2, "'retention'")):
    w("INSERT INTO export_document_segments (document_id, segment_id)\n"
      "SELECT d.document_id, s.segment_id\n"
      "  FROM export_documents d\n"
      "  JOIN score_runs r ON r.run_id = d.run_id\n"
      "  JOIN segments   s ON s.model_id = r.model_id\n"
      f" WHERE d.client_id = 3 AND d.doc_seq = {seq} AND s.segment_code IN ({codes});\n")

w("-- Explicit ids were used above for readability. InnoDB moves each table's")
w("-- AUTO_INCREMENT counter past the largest explicit id by itself, so the")
w("-- application's own INSERTs cannot collide with seeded keys.")
w("COMMIT;")

OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
print(f"{OUT.name}: {len(customers)} müşteri, {len(transactions)} işlem, "
      f"{len(MAPPINGS)} eşleme; abone 3 kullanımı {HISTORY_USED}/5000")
