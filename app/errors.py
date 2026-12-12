"""Veritabanı hatası -> kullanıcıya gösterilecek Türkçe mesaj.

Önce MySQL HATA NUMARASINA (1062, 1451, 1452, 3819, 1644 ...) bakılır, sonra
mesajdan KISIT ADI ayıklanır ve Türkçe karşılığı seçilir. Mesajın kendisi
kullanıcıya hiç gösterilmez: metni sunucu sürümüne ve diline göre değişir; kısıt
adı ise bizim DDL'de verdiğimiz addır ve değişmez.

    1062  Duplicate entry '..' for key 'customers.uq_customers_external'
    1451  Cannot delete or update a parent row: ... CONSTRAINT `fk_customers_dataset` ...
    1452  Cannot add or update a child row: ... CONSTRAINT `fk_...` ...
    3819  Check constraint 'chk_models_weights_sum' is violated.
    1644  (trigger SIGNAL)  BR-04: dataset 5 cannot be validated, ...
"""
import re

from engine import db as engine_db
from engine.run import QuotaExceeded, ScoringError


class ServiceError(Exception):
    """İş kuralı ihlali -- mesajı zaten kullanıcıya gösterilecek dilde."""


CONSTRAINT_MESSAGES = {
    # clients
    "uq_clients_company": "Bu şirket adıyla kayıtlı bir abone zaten var.",
    "uq_clients_email": "Bu iletişim e-postası başka bir aboneye ait.",
    "chk_clients_email_format": "İletişim e-postası geçerli bir adres olmalıdır.",
    "chk_clients_plan": "Plan yalnız free, pro ya da enterprise olabilir.",
    "chk_clients_quota": "Aylık kota sıfırdan büyük olmalıdır.",
    # datasets
    "uq_datasets_name": "Bu abonede aynı adlı bir veri seti zaten var.",
    "chk_datasets_rejected": "Reddedilen satır sayısı dosyadaki satır sayısını aşamaz.",
    "fk_customers_dataset": "Bu veri setinden yüklenmiş müşteriler var; silinemez. "
                            "Denetim izi korunur (ON DELETE RESTRICT).",
    "fk_transactions_dataset": "Bu veri setinden yüklenmiş işlemler var; silinemez.",
    "fk_runs_dataset": "Bu veri setini kullanan bir skorlama çalıştırması var; silinemez.",
    # column_mappings (BR-03)
    "uq_mappings_source": "Bu CSV kolonu zaten bir alana eşlenmiş. "
                          "Bir kolon yalnız bir alana eşlenebilir (BR-03).",
    "uq_mappings_target": "Bu alan zaten başka bir CSV kolonundan besleniyor. "
                          "Bir alan yalnız bir kolondan beslenebilir (BR-03).",
    # categories
    "uq_categories_slug": "Bu abonede aynı kısa adlı (slug) bir kategori zaten var.",
    "fk_categories_parent": "Alt kategorileri olan bir kategori silinemez.",
    "fk_transactions_category": "Bu kategoride işlemler var; silinemez.",
    # customers (BR-01, BR-02)
    "uq_customers_external": "Bu müşteri kimliği bu abonede zaten kayıtlı (BR-01).",
    "chk_customers_email": "E-posta adresi geçerli değil. Boş bırakılabilir, "
                           "doldurulursa '@' içermelidir (BR-02).",
    "chk_customers_country": "Ülke kodu iki büyük harf olmalıdır (ör. TR).",
    # transactions (BR-05)
    "uq_transactions_external": "Bu işlem numarası bu abonede zaten kayıtlı.",
    "chk_transactions_gross": "İşlem tutarı sıfırdan büyük olmalıdır.",
    "chk_transactions_cost": "Maliyet, işlem tutarını aşamaz (BR-05).",
    "chk_transactions_net": "İndirim ve iade toplamı, işlem tutarını aşamaz (BR-05).",
    "chk_transactions_refund": "İade tutarı negatif olamaz.",
    "chk_transactions_discount": "İndirim tutarı negatif olamaz.",
    "chk_transactions_status": "Geçersiz işlem durumu.",
    # scoring_models (BR-12, BR-13)
    "chk_models_weights_sum": "Model ağırlıklarının toplamı tam olarak 1.000 olmalıdır (BR-12).",
    "uq_models_name": "Bu abonede aynı adlı bir model zaten var.",
    "ux_models_one_default": "Bir abonenin yalnız bir varsayılan modeli olabilir (BR-13).",
    "fk_runs_model": "Bu modeli kullanmış skorlama çalıştırmaları var; silinemez.",
    # segments (BR-13)
    "uq_segments_code": "Bu modelde aynı kodlu bir segment zaten var.",
    "uq_segments_priority": "Bu öncelik değeri bu modelde başka bir segmentte kullanılıyor (BR-13).",
    "chk_segments_range": "Üst UVS sınırı alt sınırdan büyük olmalıdır (BR-13).",
    "fk_scores_segment": "Bu segmente atanmış geçmiş skorlar var; silinemez.",
    # export_documents (BR-16)
    "fk_exports_client": "Bu abonenin yasal dışa aktarma belgeleri var; abone silinemez. "
                         "KVKK hesap verebilirlik kaydı saklanır (BR-16).",
    "fk_exports_run": "Bu skorlama çalıştırmasından dışa aktarma yapılmış; silinemez (BR-16).",
    "uq_exports_number": "Belge numarası çakıştı; lütfen tekrar deneyin (BR-16).",
    "chk_transactions_refund_status": "İade tutarı ile işlem durumu uyuşmuyor: iade varsa durum "
                                      "'refunded' ya da 'partially_refunded' olmalı, yoksa olmamalı (BR-05).",
    "fk_expseg_segment": "Bu segment yasal bir dışa aktarma belgesinde geçiyor; silinemez (BR-16).",
    "fk_expseg_document": "Belge satırı var olmayan bir dışa aktarma belgesine bağlanamaz.",
    # score_runs (BR-09)
    "ux_runs_one_active": "Bu abonenin şu anda devam eden bir skorlaması var. "
                          "Bitmesini bekleyin (BR-09).",
}

# Kısıt adı bulunamazsa MySQL hata numarasına göre genel mesaj.
ERRNO_MESSAGES = {
    1062: "Bu kayıt zaten var (benzersizlik kuralı).",
    1451: "Bu kayda bağlı başka kayıtlar var; silinemez.",
    1452: "Başvurulan kayıt bulunamadı ya da başka bir aboneye ait.",
    3819: "Girilen değer bir doğrulama kuralını ihlal ediyor.",
    1048: "Zorunlu bir alan boş bırakıldı.",
    1366: "Bir alanın biçimi geçersiz (ör. sayı beklenen yerde metin).",
    1292: "Tarih ya da sayı biçimi geçersiz.",
    1264: "Sayısal değer izin verilen aralığın dışında.",
    1406: "Metin, alanın izin verdiği uzunluğu aşıyor.",
    1213: "Eşzamanlı bir işlemle çakışıldı; lütfen tekrar deneyin.",
    1205: "Kayıt başka bir işlem tarafından kilitli; lütfen tekrar deneyin.",
}

_CONSTRAINT_PATTERNS = (
    re.compile(r"for key '(?:[^'.]+\.)?([^']+)'"),     # 1062
    re.compile(r"CONSTRAINT `([^`]+)`"),                # 1451 / 1452
    re.compile(r"Check constraint '([^']+)'"),          # 3819
)

_BR04 = re.compile(r"BR-04: dataset (\d+) cannot be validated, unmapped mandatory field\(s\): (.+)")
_BR07 = re.compile(r"BR-07: dataset (\d+) is in status '(\w+)'")


def _trigger_message(text: str) -> str:
    if m := _BR04.search(text):
        return (f"Veri seti doğrulanamaz: zorunlu alan(lar) eşlenmedi -> {m.group(2)} "
                f"(BR-04).")
    if m := _BR07.search(text):
        return (f"Skorlama yalnız doğrulanmış bir veri seti üzerinde başlatılabilir; "
                f"bu veri setinin durumu '{m.group(2)}' (BR-07).")
    if "BR-07" in text:
        return "Veri seti bu aboneye ait değil (BR-07)."
    if "BR-16" in text and "successful scoring run" in text:
        return "Yalnız başarıyla tamamlanmış bir skorlama dışa aktarılabilir (BR-16)."
    if text.startswith("TENANT"):
        return "Skor satırı, çalıştırmanın kendi abonesine ve modeline ait olmalı."
    if "BR-16" in text and "model of the export run" in text:
        return "Belgedeki segment, dışa aktarılan çalıştırmanın modeline ait olmalı (BR-16)."
    if "BR-16" in text:
        return "Dışa aktarma belgeleri yasal kayıttır; değiştirilemez ve silinemez (BR-16)."
    if text.startswith("CAT-01"):
        return "Bir kategori kendisinin üst kategorisi ya da atası olamaz (döngü)."
    return text


def _constraint_name(exc: Exception) -> str | None:
    text = engine_db.message(exc)
    for pattern in _CONSTRAINT_PATTERNS:
        if m := pattern.search(text):
            return m.group(1)
    return None


def translate(exc: Exception) -> str:
    if isinstance(exc, QuotaExceeded):
        def n(v):
            return f"{v:,}".replace(",", ".")
        return (f"Plan kotası aşılır: bu dönem {n(exc.used)} satır kullanıldı, "
                f"bu skorlama {n(exc.requested)} satır ister, kota {n(exc.quota)} (BR-08).")
    if isinstance(exc, (ServiceError, ScoringError)):
        return str(exc)
    if isinstance(exc, engine_db.Error):
        code = engine_db.errno(exc)
        name = _constraint_name(exc)
        # CONSTRAINT_MESSAGES'taki fk_* cümleleri SİLME (1451) içindir; aynı FK'nin
        # ekleme tarafı (1452: ebeveyn yok ya da bileşik FK'de başka abone) ayrı.
        if code == engine_db.ER_NO_REFERENCED_ROW:
            return ERRNO_MESSAGES[code]
        if name in CONSTRAINT_MESSAGES:
            return CONSTRAINT_MESSAGES[name]
        if code == engine_db.ER_SIGNAL:
            return _trigger_message(engine_db.message(exc))
        return ERRNO_MESSAGES.get(code, "Beklenmeyen bir veritabanı hatası oluştu.")
    return "Beklenmeyen bir hata oluştu."


def constraint_of(exc: Exception) -> str | None:
    """UAT raporu ve hata kartı için: hangi kısıt / SQLSTATE tetiklendi."""
    if isinstance(exc, QuotaExceeded):
        return "BR-08 (clients FOR UPDATE)"
    if isinstance(exc, engine_db.Error):
        code = engine_db.errno(exc)
        return " ".join(str(x) for x in (code, _constraint_name(exc)) if x)
    return None
