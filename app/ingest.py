"""CSV ayrıştırma ve kolon dönüşüm kuralları -- saf fonksiyonlar.

Veritabanına dokunmaz. Dosya yükleme ekranı başlıkları buradan okur; içe aktarma
adımı her satırı column_mappings'teki dönüşüm kuralıyla buradan geçirir.
"""
import csv
import io
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

# Abonenin dosyasında olabilecek alanlar: (varlık, alan) -> ekranda görünen ad.
CANONICAL_FIELDS = {
    ("customer", "external_ref"): "Müşteri kimliği *",
    ("customer", "email"): "E-posta",
    ("customer", "first_name"): "Ad",
    ("customer", "last_name"): "Soyad",
    ("customer", "country_code"): "Ülke kodu",
    ("customer", "signup_date"): "Kayıt tarihi",
    ("customer", "consent_marketing"): "Pazarlama izni",
    ("transaction", "external_ref"): "İşlem / sipariş no",
    ("transaction", "transaction_date"): "İşlem tarihi *",
    ("transaction", "gross_amount"): "Brüt tutar *",
    ("transaction", "cost_amount"): "Maliyet",
    ("transaction", "discount_amount"): "İndirim",
    ("transaction", "refund_amount"): "İade",
    ("transaction", "status"): "İşlem durumu",
    ("transaction", "currency"): "Para birimi",
    ("transaction", "channel_label"): "Satış kanalı",
    ("transaction", "category_id"): "Kategori",
}
# BR-04: bunlar eşlenmeden veri seti 'validated' olamaz. Kuralın asıl sahibi
# trg_dataset_validate trigger'ıdır; buradaki liste yalnız ekranın nezaketi.
MANDATORY = [("customer", "external_ref"), ("transaction", "transaction_date"),
             ("transaction", "gross_amount")]

TRANSFORMS = {
    "none": "Dönüşüm yok",
    "trim": "Boşlukları kırp",
    "lowercase": "Küçük harfe çevir",
    "date_dmy": "Tarih GG.AA.YYYY",
    "date_ymd": "Tarih YYYY-AA-GG",
    "decimal_comma": "Ondalık virgül (1.234,56)",
}

# Başlık adından alan önerisi: eşleme ekranında ilk tahmini doldurur.
_SUGGEST = {
    ("customer", "external_ref"): ["musteri_no", "musteri", "customer_id", "customer_ref",
                                   "customer", "uye_no", "member_id", "client_ref"],
    ("customer", "email"): ["eposta", "e_posta", "email", "mail"],
    ("customer", "first_name"): ["ad", "isim", "first_name", "firstname", "name"],
    ("customer", "last_name"): ["soyad", "soyisim", "last_name", "lastname", "surname"],
    ("customer", "country_code"): ["ulke", "country", "country_code"],
    ("customer", "consent_marketing"): ["izin", "kvkk_izin", "consent", "pazarlama_izni"],
    ("transaction", "external_ref"): ["siparis_no", "order_id", "order_no", "islem_no", "fatura_no"],
    ("transaction", "transaction_date"): ["siparis_tarihi", "tarih", "order_date", "date",
                                          "islem_tarihi"],
    ("transaction", "gross_amount"): ["tutar", "toplam", "total", "amount", "gross", "brut"],
    ("transaction", "cost_amount"): ["maliyet", "cost"],
    ("transaction", "discount_amount"): ["indirim", "discount"],
    ("transaction", "refund_amount"): ["iade", "refund"],
    ("transaction", "status"): ["durum", "status"],
    ("transaction", "currency"): ["para_birimi", "currency"],
    ("transaction", "channel_label"): ["kanal", "channel", "magaza_tipi"],
    ("transaction", "category_id"): ["kategori", "category"],
}

STATUS_ALIASES = {
    "completed": "completed", "tamamlandi": "completed", "teslim": "completed",
    "pending": "pending", "beklemede": "pending",
    "cancelled": "cancelled", "canceled": "cancelled", "iptal": "cancelled",
    "refunded": "refunded", "iade": "refunded",
    "partially_refunded": "partially_refunded", "kismi_iade": "partially_refunded",
}
TRUTHY = {"1", "true", "evet", "e", "yes", "y", "var", "x"}

MAX_UPLOAD_BYTES = 5 * 1024 * 1024


def normalise(text: str) -> str:
    t = unicodedata.normalize("NFKD", text.strip().lower().replace("ı", "i"))
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


def slugify(text: str) -> str:
    return normalise(text).replace("_", "-")[:40] or "genel"


def suggest(header: str) -> tuple[str, str] | None:
    key = normalise(header)
    for target, names in _SUGGEST.items():
        if key in names:
            return target
    return None


def parse_csv(raw: bytes) -> tuple[list[str], list[dict]]:
    """(başlıklar, satırlar). Ayırıcı ; ya da , olabilir; UTF-8 BOM temizlenir."""
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("Dosya 5 MB sınırını aşıyor.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1254")  # Excel'in Türkçe Windows kodlaması
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = [h.strip() for h in (reader.fieldnames or []) if h and h.strip()]
    if not headers:
        raise ValueError("Dosyada başlık satırı bulunamadı.")
    rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()}
            for r in reader if any((v or "").strip() for v in r.values())]
    return headers, rows


# --- dönüşümler -------------------------------------------------------------
def apply_transform(value: str, rule: str) -> str:
    if rule == "trim":
        return value.strip()
    if rule == "lowercase":
        return value.strip().lower()
    return value


def to_decimal(value: str, rule: str) -> Decimal | None:
    v = value.strip().replace(" ", "").replace("₺", "").replace("TL", "")
    if not v:
        return None
    if rule == "decimal_comma" or ("," in v and v.rfind(",") > v.rfind(".")):
        v = v.replace(".", "").replace(",", ".")
    try:
        return Decimal(v).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(f"'{value}' bir tutar değil")


_DMY = ["%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y"]
_YMD = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"]


def to_datetime(value: str, rule: str) -> datetime:
    v = value.strip()
    formats = _DMY if rule == "date_dmy" else _YMD if rule == "date_ymd" else _YMD + _DMY
    for fmt in formats:
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            continue
    raise ValueError(f"'{value}' tarih olarak okunamadı")


def to_date(value: str, rule: str) -> date | None:
    return to_datetime(value, rule).date() if value.strip() else None


def to_bool(value: str) -> bool:
    return normalise(value) in TRUTHY


def to_status(value: str) -> str:
    v = normalise(value) or "completed"
    if v not in STATUS_ALIASES:
        raise ValueError(f"'{value}' tanınmayan işlem durumu")
    return STATUS_ALIASES[v]
