"""Ekran 1 -- Aboneler (Platform Operatörü). clients + v_client_quota_usage."""
from engine.db import Error as DatabaseError
from fastapi import APIRouter, Depends, Request

from app import service
from app.errors import ServiceError
from app.routes import form_data
from app.web import error_info, redirect, render

router = APIRouter(tags=["1 · Aboneler"])


@router.get("/aboneler", summary="Aboneleri ve dönem kota kullanımlarını listele")
def list_page(request: Request, duzenle: int | None = None):
    return render(request, "aboneler.html", rows=service.list_clients(),
                  editing=service.get_client(duzenle) if duzenle else None, form={})


@router.post("/aboneler", summary="Abone oluştur")
def create(request: Request, form: dict = Depends(form_data)):
    try:
        cid = service.create_client(form)
    except (DatabaseError, ServiceError) as exc:
        # 422 + girilen değerlerle formu yeniden göster: kullanıcı yazdığını kaybetmez.
        return render(request, "aboneler.html", status_code=422, rows=service.list_clients(),
                      editing=None, form=form, form_error=error_info(exc))
    return redirect("/aboneler", ok=f"Abone oluşturuldu (#{cid}).")


@router.post("/aboneler/{client_id}", summary="Abone güncelle")
def update(client_id: int, request: Request, form: dict = Depends(form_data)):
    try:
        service.update_client(client_id, form)
    except (DatabaseError, ServiceError) as exc:
        return render(request, "aboneler.html", status_code=422, rows=service.list_clients(),
                      editing=service.get_client(client_id) | form, form={},
                      form_error=error_info(exc))
    return redirect("/aboneler", ok="Abone güncellendi.")


@router.post("/aboneler/{client_id}/sil", summary="Abone sil (tüm verisi sıralı tek transaction; yasal belgesi varsa reddedilir)")
def delete(client_id: int):
    try:
        service.delete_client(client_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect("/aboneler", error=exc)
    return redirect("/aboneler", ok="Abone ve tüm verisi silindi.")
