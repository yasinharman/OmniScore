"""Ekran 2 -- Veri Yükleme & Kolon Eşleme (Veri Analisti). datasets + column_mappings.

Projenin ayırt edici ekranı: CSV yükle -> başlıkları gör -> her birini kanonik
alana eşle -> uploaded -> mapped -> validated -> içe aktar. Zorunlu alanlar
eşlenmeden veritabanı doğrulamayı reddeder (BR-04).
"""
from engine.db import Error as DatabaseError
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import PlainTextResponse

from app import ingest, service
from app.errors import ServiceError
from app.routes import form_data, required
from app.web import active_client_id, error_info, redirect, render, templates

router = APIRouter(tags=["2 · Veri yükleme & kolon eşleme"])

SAMPLE_CSV = """musteri_no;eposta;ad;soyad;siparis_no;siparis_tarihi;tutar;kategori;kanal;durum;izin
ATL-7001;deniz.acar@posta.example;Deniz;Acar;W-90001;02.11.2026;1.249,90;Mont & Yağmurluk;web;tamamlandi;evet
ATL-7001;deniz.acar@posta.example;Deniz;Acar;W-90002;28.11.2026;2.180,00;Sırt Çantası;web;tamamlandi;evet
ATL-7002;;Ozan;Kılıç;M-90003;15.10.2026;3.450,00;Çadır & Uyku;magaza;tamamlandi;hayir
ATL-7002;;Ozan;Kılıç;M-90004;05.12.2026;899,00;Trekking Ayakkabısı;magaza;iade;hayir
ATL-7003;lale.tan@posta.example;Lale;Tan;P-90005;10.12.2026;1.799,00;Mont & Yağmurluk;pazaryeri;beklemede;evet
ATL-7004;bozuk-adres;Efe;Uz;W-90006;31.13.2026;650,00;Sırt Çantası;web;tamamlandi;evet
"""


@router.get("/veri-yukleme", summary="Abonenin veri setlerini listele")
def list_page(request: Request):
    cid = active_client_id(request)
    return render(request, "veri_yukleme.html",
                  rows=service.list_datasets(cid) if cid else [])


@router.get("/veri-yukleme/ornek.csv", summary="Örnek CSV indir (demo)")
def sample():
    return PlainTextResponse(SAMPLE_CSV, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=ornek_siparisler.csv"})


@router.post("/veri-yukleme", summary="CSV yükle: başlıklar okunur, satır sayısı saklanır")
def upload(request: Request, file: UploadFile = File(...), dataset_name: str = Form("")):
    cid = active_client_id(request)
    try:
        did = service.create_dataset(cid, dataset_name, file.filename or "upload.csv",
                                     file.file.read())
    except (DatabaseError, ServiceError) as exc:
        return redirect("/veri-yukleme", error=exc)
    return redirect(f"/veri-yukleme/{did}", ok="Dosya yüklendi. Başlıklardan tahmin edilen "
                                                "eşlemeler dolduruldu; kontrol edin.")


def _mapping_context(cid: int, dataset_id: int) -> dict:
    d = service.get_dataset(cid, dataset_id)
    maps = {m["source_column"]: m for m in service.list_mappings(cid, dataset_id)}
    headers = service.dataset_headers(dataset_id) or list(maps)
    return dict(dataset=d, headers=headers, maps=maps,
                mandatory=service.mandatory_status(cid, dataset_id),
                preview=service.dataset_preview(dataset_id),
                fields=ingest.CANONICAL_FIELDS, transforms=ingest.TRANSFORMS,
                locked=d["status"] in ("validated", "scored", "rejected"))


@router.get("/veri-yukleme/{dataset_id}", summary="Kolon eşleme ekranı")
def mapping_page(dataset_id: int, request: Request):
    cid = active_client_id(request)
    try:
        ctx = _mapping_context(cid, dataset_id)
    except ServiceError as exc:
        return redirect("/veri-yukleme", error=exc)
    return render(request, "eslem.html", **ctx)


@router.post("/veri-yukleme/eslem", summary="Tek kolon eşlemesini kaydet (HTMX partial)")
def save_mapping(request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    did, column = required(form, "dataset_id", int), required(form, "source_column")
    error = None
    try:
        service.save_mapping(cid, did, column, form.get("target", ""),
                             form.get("transform_rule", "none"))
    except (DatabaseError, ServiceError) as exc:
        error = error_info(exc)
    ctx = _mapping_context(cid, did)
    # Yalnız eşleme satırı + zorunlu alan paneli yeniden çizilir (hx-swap-oob).
    return templates.TemplateResponse(request, "partials/mapping_row.html", {
        "request": request, "h": column, "row_error": error, "oob_status": True, **ctx})


@router.post("/veri-yukleme/dogrula", summary="Veri setini doğrula (asıl kapı: BR-04 trigger'ı)")
def validate(request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    did = required(form, "dataset_id", int)
    try:
        service.validate_dataset(cid, did)
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/veri-yukleme/{did}", error=exc)
    return redirect(f"/veri-yukleme/{did}", ok="Veri seti doğrulandı. Şimdi içe aktarabilirsiniz.")


@router.post("/veri-yukleme/{dataset_id}/aktar", summary="Doğrulanmış veri setini içe aktar")
def import_rows(dataset_id: int, request: Request):
    cid = active_client_id(request)
    try:
        res = service.import_dataset(cid, dataset_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/veri-yukleme/{dataset_id}", error=exc)
    msg = (f"{res.loaded} satır yüklendi ({res.new_customers} yeni müşteri), "
           f"{res.rejected} satır reddedildi.")
    return redirect(f"/veri-yukleme/{dataset_id}", ok=msg)


@router.post("/veri-yukleme/{dataset_id}/reddet", summary="Veri setini reddet")
def reject(dataset_id: int, request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    try:
        service.reject_dataset(cid, dataset_id, form.get("note", ""))
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/veri-yukleme/{dataset_id}", error=exc)
    return redirect("/veri-yukleme", ok="Veri seti reddedildi.")


@router.post("/veri-yukleme/{dataset_id}/sil", summary="Veri setini sil (RESTRICT korumalı)")
def delete(dataset_id: int, request: Request):
    cid = active_client_id(request)
    try:
        service.delete_dataset(cid, dataset_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect("/veri-yukleme", error=exc)
    return redirect("/veri-yukleme", ok="Veri seti silindi.")
