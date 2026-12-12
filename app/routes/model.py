"""Ekran 5 -- Model Ayarları (Veri Analisti). scoring_models + segments.
Toplamı 1.000 etmeyen ağırlık seti veritabanınca reddedilir (BR-12)."""
from engine.db import Error as DatabaseError
from fastapi import APIRouter, Depends, Request

from app import service
from app.errors import ServiceError
from app.routes import form_data, required
from app.web import active_client_id, error_info, redirect, render

router = APIRouter(tags=["5 · Model ayarları"])


def _page(request: Request, model_id: int | None, status_code=200, form_error=None,
          form_values=None):
    cid = active_client_id(request)
    models = service.list_models(cid) if cid else []
    current = None
    if models:
        ids = [m["model_id"] for m in models]
        current = service.get_model(cid, model_id if model_id in ids else ids[0])
        if form_values:
            current = current | form_values
    return render(request, "model.html", status_code=status_code, models=models, m=current,
                  segments=service.list_segments(current["model_id"]) if current else [],
                  form_error=form_error)


@router.get("/model", summary="Model ayarları ekranı")
def page(request: Request, model_id: int | None = None):
    return _page(request, model_id)


@router.post("/model", summary="Model ağırlıklarını kaydet (chk_models_weights_sum, BR-12)")
def save(request: Request, form: dict = Depends(form_data)):
    mid = required(form, "model_id", int)
    try:
        service.update_model(active_client_id(request), mid, form)
    except (DatabaseError, ServiceError) as exc:
        # Değerler kaybolmasın: girilen ağırlıklarla 422.
        return _page(request, mid, 422, error_info(exc), form)
    return redirect(f"/model?model_id={mid}", ok="Model kaydedildi.")


@router.post("/model/yeni", summary="Yeni model (varsayılanın kopyası)")
def create(request: Request, form: dict = Depends(form_data)):
    try:
        mid = service.create_model(active_client_id(request), form.get("model_name", ""),
                                   int(form.get("copy_from") or 0) or None)
    except (DatabaseError, ServiceError) as exc:
        return redirect("/model", error=exc)
    return redirect(f"/model?model_id={mid}", ok="Model oluşturuldu.")


@router.post("/model/{model_id}/varsayilan", summary="Varsayılan model yap (BR-13)")
def make_default(model_id: int, request: Request):
    try:
        service.set_default_model(active_client_id(request), model_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/model?model_id={model_id}", error=exc)
    return redirect(f"/model?model_id={model_id}", ok="Varsayılan model değiştirildi.")


@router.post("/model/{model_id}/sil", summary="Model sil (RESTRICT korumalı)")
def delete(model_id: int, request: Request):
    try:
        service.delete_model(active_client_id(request), model_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/model?model_id={model_id}", error=exc)
    return redirect("/model", ok="Model silindi.")


@router.post("/model/segment/{segment_id}", summary="Segment tanımını güncelle")
def save_segment(segment_id: int, request: Request, form: dict = Depends(form_data)):
    back = f"/model?model_id={form.get('model_id')}"
    try:
        service.update_segment(active_client_id(request), segment_id, form)
    except (DatabaseError, ServiceError) as exc:
        return redirect(back, error=exc)
    return redirect(back, ok="Segment güncellendi.")


@router.post("/model/{model_id}/segment", summary="Segment ekle")
def create_segment(model_id: int, request: Request, form: dict = Depends(form_data)):
    try:
        service.create_segment(active_client_id(request), model_id, form)
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/model?model_id={model_id}", error=exc)
    return redirect(f"/model?model_id={model_id}", ok="Segment eklendi.")


@router.post("/model/segment/{segment_id}/sil", summary="Segment sil (RESTRICT korumalı)")
def delete_segment(segment_id: int, request: Request, form: dict = Depends(form_data)):
    back = f"/model?model_id={form.get('model_id')}"
    try:
        service.delete_segment(active_client_id(request), segment_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect(back, error=exc)
    return redirect(back, ok="Segment silindi.")
