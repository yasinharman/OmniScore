"""
OmniScore -- UAT senaryolarını çalışan uygulamaya karşı koşar ve docs/uat_report.md üretir.

Her senaryo tarayıcının yapacağı HTTP isteğini birebir gönderir (form POST ->
303 yönlendirme -> GET) ve kullanıcının ekranda gördüğü mesajı sayfadan okur.
Rapordaki her satır ölçülmüş bir sonuçtur, beklenti değil.

Ön koşul (betik veritabanını DEĞİŞTİRİR; sonunda scripts/reset_db.sh çalıştırın):
    scripts/reset_db.sh
    uvicorn app.main:app --port 8000                                   # normal
    OMNISCORE_RUN_HOLD=4 uvicorn app.main:app --port 8001              # BR-09 demosu
    OMNISCORE_DSN=mysql://root:omni@127.0.0.1:3306/omniscore_empty \
        uvicorn app.main:app --port 8002                               # boş veritabanı
    .venv/bin/python scripts/uat_run.py
"""
import html
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN, HOLD, EMPTY = "http://127.0.0.1:8000", "http://127.0.0.1:8001", "http://127.0.0.1:8002"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


opener = urllib.request.build_opener(NoRedirect)


def _send(method, url, client, data=None, files=None, cookie_extra=""):
    headers = {"Cookie": f"omni_client={client}" + cookie_extra}
    body = None
    if files:
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (data or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                         .encode())
        for k, (fname, content) in files.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
                         f'filename="{fname}"\r\nContent-Type: text/csv\r\n\r\n'.encode()
                         + content + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif data is not None:
        body = urllib.parse.urlencode(data, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        resp = opener.open(req, timeout=60)
    except urllib.error.HTTPError as e:
        resp = e
    return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")


def request(method, path, client, data=None, files=None, base=MAIN):
    """Tarayıcı gibi: 303 ise flash çereziyle birlikte hedefe GET at."""
    status, headers, body = _send(method, base + path, client, data, files)
    final_status = status
    if status == 303:
        loc = headers.get("location") or headers.get("Location")
        flash = ""
        for k, v in headers.items():
            if k.lower() == "set-cookie" and v.startswith("omni_flash="):
                flash = "; " + v.split(";", 1)[0]
        final_status, _, body = _send("GET", base + loc, client, cookie_extra=flash)
    return status, final_status, body


def message(body):
    """Kullanıcının ekranda gördüğü flash / form hatası metni + veritabanı kodu."""
    m = re.search(r'role="alert">.*?<div>(.*?)</div>(?:\s*<div[^>]*>veritabanı: (.*?)</div>)?',
                  body, re.S)
    if m:
        text = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        return "error", html.unescape(text), html.unescape(m.group(2) or "")
    m = re.search(r'font-bold">✓</span><span>(.*?)</span>', body, re.S)
    if m:
        return "ok", html.unescape(m.group(1).strip()), ""
    return "none", "", ""


results = []


def record(n, title, rule, steps, expected, outcome, passed, observed):
    results.append(dict(n=n, title=title, rule=rule, steps=steps, expected=expected,
                        outcome=outcome, passed=passed, observed=observed))
    print(f"[{'PASS' if passed else 'FAIL'}] {n} {title}\n        {outcome}")


def scalar(sql):
    sys.path.insert(0, str(ROOT))
    from engine import db
    with db.connect() as c:
        return c.execute(sql).fetchone()[0]


# -----------------------------------------------------------------------------
def uat1():
    form = {"external_ref": "ATL-1001", "source_dataset_id": "1", "first_name": "Deneme",
            "last_name": "Kişi", "email": "deneme@posta.example", "country_code": "TR"}
    s, fs, body = request("POST", "/musteriler", 1, form)
    kind, text, code = message(body)
    kept = 'value="Deneme"' in body and 'value="ATL-1001"' in body
    record("UAT-1", "Var olan external_ref ile müşteri ekle", "BR-01",
           "Müşteriler → + Müşteri ekle → kimlik ATL-1001 (Atlas'ta zaten var) → Kaydet",
           "MySQL 1062, Türkçe mesaj, form kaybolmaz",
           f"HTTP {s}; mesaj: “{text}” ({code}); girilen değerler formda: {'evet' if kept else 'hayır'}",
           s == 422 and "uq_customers_external" in code and kept, (kind, text, code))


def uat2():
    s, fs, body = request("POST", "/veri-yukleme/1/sil", 1)
    kind, text, code = message(body)
    still = scalar("SELECT COUNT(*) FROM datasets WHERE dataset_id = 1")
    record("UAT-2", "Müşterisi olan veri setini sil", "RESTRICT",
           "Veri Yükleme → ekim-2026-tam-liste → Sil",
           "MySQL 1451, silme reddedilir, denetim izi korunur",
           f"HTTP {s}→{fs}; mesaj: “{text}” ({code}); veri seti hâlâ var: {bool(still)}",
           "fk_customers_dataset" in code and still == 1, (kind, text, code))


def uat3():
    form = {"model_id": "1", "model_name": "Varsayılan model", "w_ltv": "0.250", "w_trend": "0.250",
            "w_engagement": "0.200", "w_retention": "0.150", "w_profitability": "0.100",
            "churn_floor_days": "14", "churn_fallback_days": "180", "churn_risk_cap": "3.00",
            "ltv_threshold": "3000.00"}
    s, fs, body = request("POST", "/model", 1, form)
    kind, text, code = message(body)
    w = scalar("SELECT w_ltv FROM scoring_models WHERE model_id = 1")
    record("UAT-3", "Model ağırlıklarını 0.950 toplayacak şekilde kaydet", "BR-12",
           "Model Ayarları → LTV 0.300 → 0.250 (Σ 0.950) → istek düğme atlanarak doğrudan gönderilir",
           "MySQL 3819 chk_models_weights_sum, kayıt değişmez",
           f"HTTP {s}; mesaj: “{text}” ({code}); w_ltv veritabanında: {w}",
           s == 422 and "chk_models_weights_sum" in code and float(w) == 0.3, (kind, text, code))


def uat4():
    s, fs, body = request("POST", "/veri-yukleme/dogrula", 3, {"dataset_id": "5"})
    kind, text, code = message(body)
    st = scalar("SELECT status FROM datasets WHERE dataset_id = 5")
    record("UAT-4", "Zorunlu alan eşlenmeden veri setini doğrula", "BR-04",
           "Sayfa Kitabevi → kasim-ek-yukleme (gross_amount eşlenmemiş) → Doğrula isteği",
           "MySQL 1644 (trigger SIGNAL), eksik alan listelenir, durum değişmez",
           f"HTTP {s}→{fs}; mesaj: “{text}” ({code}); durum: {st}",
           "1644" in code and "gross_amount" in text and st == "mapped", (kind, text, code))


def uat5():
    before = scalar("SELECT rows_used FROM v_client_quota_usage WHERE client_id = 3")
    quota = scalar("SELECT monthly_row_quota FROM clients WHERE client_id = 3")
    out = [None, None]
    barrier = threading.Barrier(2)

    def tab(i):
        barrier.wait()
        out[i] = request("POST", "/skorlama", 3, {"dataset_id": "4", "model_id": "3"})

    ts = [threading.Thread(target=tab, args=(i,)) for i in (0, 1)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    msgs = [message(o[2]) for o in out]
    after = scalar("SELECT rows_used FROM v_client_quota_usage WHERE client_id = 3")
    oks = sum(1 for m in msgs if m[0] == "ok")
    refused = [m for m in msgs if m[0] == "error"]
    record("UAT-5", "Kota dolmak üzereyken iki sekmeden aynı anda skorlama", "BR-08",
           f"Sayfa Kitabevi ({before}/{quota}, 18 müşteri) → iki sekmede aynı anda “Skorlamayı çalıştır”",
           "Biri başarılı, biri reddedilir; toplam ≤ kota",
           f"başarılı: {oks}, reddedilen: {len(refused)} — “{refused[0][1] if refused else ''}”; "
           f"kullanım {before} → {after} / {quota}",
           oks == 1 and len(refused) == 1 and after <= quota, msgs)


def uat6():
    s, fs, body = request("POST", "/skorlama", 3, {"dataset_id": "5", "model_id": "3"})
    kind, text, code = message(body)
    record("UAT-6", "Doğrulanmamış veri setine skorlama aç", "BR-07",
           "Sayfa Kitabevi → veri seti kasim-ek-yukleme (mapped) seçilerek skorlama isteği",
           "MySQL 1644 (trigger SIGNAL), run açılmaz",
           f"HTTP {s}→{fs}; mesaj: “{text}” ({code})",
           "1644" in code and "BR-07" in text, (kind, text, code))


def uat7():
    out = {}

    def first():
        out["a"] = request("POST", "/skorlama", 1, {"dataset_id": "1", "model_id": "1"}, base=HOLD)

    t = threading.Thread(target=first)
    t.start()
    time.sleep(1.5)  # A'nın run'ı 'running' durumda
    running = scalar("SELECT COUNT(*) FROM score_runs WHERE client_id = 1 AND status = 'running'")
    out["b"] = request("POST", "/skorlama", 1, {"dataset_id": "1", "model_id": "1"}, base=HOLD)
    t.join()
    ma, mb = message(out["a"][2]), message(out["b"][2])
    record("UAT-7", "Skorlama çalışırken ikinci kez başlat", "BR-09",
           "Atlas (OMNISCORE_RUN_HOLD=4 ile run 4 sn 'running' kalır) → ilk sekme başlatır → "
           "1,5 sn sonra ikinci sekme başlatır",
           "MySQL 1062 ux_runs_one_active; ilk run tamamlanır",
           f"ilk sekme: {ma[0]} — “{ma[1][:70]}”; o anda running: {running}; "
           f"ikinci sekme: “{mb[1]}” ({mb[2]})",
           ma[0] == "ok" and "ux_runs_one_active" in mb[2] and running == 1, (ma, mb))


def uat8():
    s1, _, body1 = request("GET", "/dashboard", 1, base=EMPTY)
    empty_ok = s1 == 200 and "Henüz hiç abone yok" in body1
    # Boş veritabanına bir abone açılır: veri yok, skorlama yok.
    request("POST", "/aboneler", 1, {"company_name": "Boş Abone", "contact_email": "a@b.example",
                                     "industry": "Test", "plan_name": "free"}, base=EMPTY)
    s2, _, body2 = request("GET", "/dashboard", 1, base=EMPTY)
    pages = {p: request("GET", p, 1, base=EMPTY)[1]
             for p in ("/skorlama", "/musteriler", "/veri-yukleme", "/model")}
    no_run = s2 == 200 and "Henüz skorlama yok" in body2
    record("UAT-8", "Boş veritabanında dashboard'u aç", "—",
           "Yalnız 01 + 04 yüklenmiş veritabanı → /dashboard; sonra tek abone ekle → tüm ekranlar",
           "Çökmez; “henüz skorlama yok” mesajı",
           f"abonesiz: HTTP {s1}, “Henüz hiç abone yok”={'Henüz hiç abone yok' in body1}; "
           f"abone var, veri yok: HTTP {s2}, “Henüz skorlama yok”={'Henüz skorlama yok' in body2}; "
           f"diğer ekranlar: {', '.join(f'{p} {c}' for p, c in pages.items())}",
           empty_ok and no_run and all(c == 200 for c in pages.values()), None)


def uat9_csv_flow():
    sys.path.insert(0, str(ROOT))
    from app.routes.veri_yukleme import SAMPLE_CSV
    s, fs, body = request("POST", "/veri-yukleme", 1, {"dataset_name": "uat-ornek"},
                          files={"file": ("ornek_siparisler.csv", SAMPLE_CSV.encode())})
    did = scalar("SELECT MAX(dataset_id) FROM datasets WHERE dataset_name = 'uat-ornek'")
    auto = scalar(f"SELECT COUNT(*) FROM column_mappings WHERE dataset_id = {did}")
    # Tahmin edilmeyen kolonları HTMX uçlarıyla eşle (ekrandaki select'in yaptığı istek)
    for col, target, rule in (("tutar", "transaction.gross_amount", "decimal_comma"),
                              ("siparis_tarihi", "transaction.transaction_date", "date_dmy"),
                              ("izin", "customer.consent_marketing", "none")):
        request("POST", "/veri-yukleme/eslem", 1,
                {"dataset_id": did, "source_column": col, "target": target, "transform_rule": rule})
    # BR-03: aynı hedefe ikinci bir kolon
    _, _, dup = request("POST", "/veri-yukleme/eslem", 1,
                        {"dataset_id": did, "source_column": "siparis_no",
                         "target": "transaction.gross_amount", "transform_rule": "none"})
    br03 = "uq_mappings_target" in dup
    request("POST", "/veri-yukleme/eslem", 1, {"dataset_id": did, "source_column": "siparis_no",
                                               "target": "transaction.external_ref",
                                               "transform_rule": "trim"})
    _, _, b1 = request("POST", "/veri-yukleme/dogrula", 1, {"dataset_id": did})
    _, _, b2 = request("POST", f"/veri-yukleme/{did}/aktar", 1)
    imp = message(b2)
    _, _, b3 = request("POST", "/skorlama", 1, {"dataset_id": did, "model_id": "1"})
    run = message(b3)
    st = scalar(f"SELECT status FROM datasets WHERE dataset_id = {did}")
    record("UAT-9", "Uçtan uca: CSV yükle → eşle → doğrula → içe aktar → skorla", "BR-03/04/05",
           "Örnek CSV (6 satır, 1'i bozuk tarih + bozuk e-posta) → tahmin edilen eşlemeler + 3 elle "
           "eşleme → aynı hedefe ikinci kolon denemesi → Doğrula → İçe aktar → Skorla",
           "Otomatik eşleme önerisi; BR-03 reddi; 5 satır yüklenir, 1 reddedilir; run başarılı; "
           "durum scored",
           f"otomatik önerilen eşleme: {auto}; BR-03 reddi: {br03}; içe aktarma: “{imp[1]}”; "
           f"skorlama: “{run[1][:90]}”; son durum: {st}",
           br03 and "5 satır yüklendi" in imp[1] and "1 satır reddedildi" in imp[1]
           and run[0] == "ok" and st == "scored", None)


def _export(client, codes, base=MAIN):
    data = urllib.parse.urlencode([("segment", c) for c in codes]).encode()
    req = urllib.request.Request(base + "/skorlama/export", data=data, method="POST",
                                 headers={"Cookie": f"omni_client={client}",
                                          "Content-Type": "application/x-www-form-urlencoded"})
    resp = opener.open(req, timeout=60)
    return resp.headers.get("X-Document-No"), resp.read().decode("utf-8-sig")


def uat10():
    before = scalar("SELECT COUNT(*) FROM export_documents WHERE client_id = 1")
    out = [None, None]
    barrier = threading.Barrier(2)

    def tab(i):
        barrier.wait()
        out[i] = _export(1, ["vip", "aggressive"])

    ts = [threading.Thread(target=tab, args=(i,)) for i in (0, 1)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    numbers = sorted(o[0] for o in out)
    seqs = [int(n.rsplit("-", 1)[1]) for n in numbers]
    gapless = scalar("""SELECT MAX(doc_seq) = COUNT(*) FROM export_documents
                         WHERE client_id = 1 AND doc_year = YEAR(CURRENT_DATE)""")
    record("UAT-10", "İki sekmeden aynı anda hedef kitle dışa aktar", "BR-16",
           "Atlas → Skorlama → iki sekmede aynı anda “CSV indir ve belge numarası al”",
           "İki dosya, ardışık iki belge numarası; çakışma ya da boşluk yok",
           f"önceki belge sayısı {before}; alınan numaralar: {', '.join(numbers)}; "
           f"boşluk denetimi (MAX = COUNT): {'GAPLESS' if gapless else 'GAP'}",
           len(set(numbers)) == 2 and seqs[1] == seqs[0] + 1 and seqs[0] == before + 1
           and bool(gapless), numbers)


def uat11():
    _, _, listing = request("GET", "/musteriler", 1)
    raw_email = scalar("SELECT email FROM customers WHERE client_id = 1 AND email IS NOT NULL "
                       "ORDER BY customer_id LIMIT 1")
    masked = re.findall(r"[a-z]\*\*\*@[a-z.]+", listing)
    _, csv_text = _export(1, ["vip"])
    header = csv_text.splitlines()[0]
    record("UAT-11", "Listelerde kişisel veri maskeli, dışa aktarımda e-posta özetli", "BR-15",
           "Atlas → Müşteriler listesi; ardından VIP segmentini dışa aktar",
           "Listede tam e-posta yok (a***@alan); CSV'de '@' yok, yalnız email_sha256",
           f"listede maskeli e-posta: {len(masked)} (ör. {masked[0] if masked else '-'}); "
           f"tam adres listede: {raw_email in listing}; CSV başlığı: {header[:60]}…; "
           f"CSV'de '@': {'@' in csv_text}",
           bool(masked) and raw_email not in listing and "@" not in csv_text
           and "email_sha256" in header, None)


def uat12():
    s1, _, body1 = request("POST", "/aboneler/3/sil", 3)
    blocked = message(body1)
    still3 = scalar("SELECT COUNT(*) FROM clients WHERE client_id = 3")
    rows2 = scalar("SELECT COUNT(*) FROM transactions WHERE client_id = 2")
    s2, _, body2 = request("POST", "/aboneler/2/sil", 2)
    ok = message(body2)
    left = scalar("""SELECT (SELECT COUNT(*) FROM clients WHERE client_id = 2)
                          + (SELECT COUNT(*) FROM customers WHERE client_id = 2)
                          + (SELECT COUNT(*) FROM transactions WHERE client_id = 2)
                          + (SELECT COUNT(*) FROM categories WHERE client_id = 2)
                          + (SELECT COUNT(*) FROM score_runs WHERE client_id = 2)""")
    record("UAT-12", "Abone sil: yasal belgesi olan reddedilir, olmayan eksiksiz silinir",
           "BR-16 / RESTRICT",
           "Aboneler → Sayfa Kitabevi (2 dışa aktarma belgesi) → Sil; "
           "ardından Lavanta Kozmetik (belgesiz) → Sil",
           "Sayfa reddedilir ve hiçbir şey silinmez; Lavanta'nın tüm verisi tek transaction'da gider",
           f"Sayfa: “{blocked[1]}” — abone duruyor: {bool(still3)}; "
           f"Lavanta ({rows2} işlem): “{ok[1]}” — kalan satır: {left}",
           blocked[0] == "error" and "BR-16" in blocked[1] and still3 == 1
           and ok[0] == "ok" and left == 0, None)


# -----------------------------------------------------------------------------
def write_report():
    passed = sum(r["passed"] for r in results)
    lines = [
        "# OmniScore — User Acceptance Test Report",
        "",
        f"Executed {datetime.now():%d.%m.%Y %H:%M} against the running application "
        f"(FastAPI + MySQL 8.4 / InnoDB) by `scripts/uat_run.py`. **{passed} / {len(results)} passed.**",
        "",
        "Every scenario sends the exact HTTP request a browser sends (form POST → 303 redirect → GET)",
        "and reads back the message the user actually sees on the page. The *Observed* column is",
        "measured output, not an expectation. Database-level counterparts of the same rules are",
        "attacked directly in `sql/05_constraint_tests.sql` (29 / 29 pass).",
        "",
        "Environment: database rebuilt with `scripts/reset_db.sh` (schema → views → seed → first",
        "engine run); main app on :8000; a second instance with `OMNISCORE_RUN_HOLD=4` on :8001 so a",
        "run stays visibly `running` (UAT-7); a third instance on an empty database on :8002 (UAT-8).",
        "",
        "| # | Scenario | Rule | Expected | Result |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(f"| {r['n']} | {r['title']} | {r['rule']} | {r['expected']} | "
                     f"{'PASS' if r['passed'] else '**FAIL**'} |")
    lines += ["", "## Details", ""]
    for r in results:
        lines += [f"### {r['n']} — {r['title']} ({r['rule']})", "",
                  f"- **Steps:** {r['steps']}",
                  f"- **Expected:** {r['expected']}",
                  f"- **Observed:** {r['outcome']}",
                  f"- **Result:** {'PASS' if r['passed'] else 'FAIL'}", ""]
    lines += [
        "## Why the raw MySQL error never reaches the user",
        "",
        "`app/errors.py` first reads the **MySQL error number** (1062, 1451, 1452, 3819, 1644) and then",
        "the **constraint name** inside the message; the message text itself is never shown, because",
        "it changes with server version and locale while the constraint name is ours. The small grey",
        "line under each red message (`veritabanı: 1062 uq_customers_external`) is kept deliberately:",
        "it lets the defence point from the screen to the exact line of DDL.",
        "",
    ]
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "uat_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(results)} passed -> docs/uat_report.md")
    return passed == len(results)


if __name__ == "__main__":
    for fn in (uat1, uat2, uat3, uat4, uat5, uat6, uat7, uat8, uat9_csv_flow,
               uat10, uat11, uat12):
        try:
            fn()
        except Exception as exc:  # bir senaryonun çökmesi diğerlerini durdurmasın
            record(fn.__name__, fn.__name__, "—", "—", "—", f"EXCEPTION {exc!r}", False, None)
    sys.exit(0 if write_report() else 1)
