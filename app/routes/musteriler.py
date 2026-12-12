"""Ekran 3 -- Müşteriler (Pazarlama, Denetçi). customers, transactions, categories,
customer_scores (skor zaman serisi)."""
from engine.db import Error as DatabaseError
from fastapi import APIRouter, Depends, Request

from app import service
from app.errors import ServiceError
from app.routes import form_data
from app.web import active_client_id, error_info, redirect, render

router = APIRouter(tags=["3 · Müşteriler"])


@router.get("/musteriler", summary="Müşterileri ara / filtrele (sayfalı)")
def list_page(request: Request, q: str = "", segment: str = "", page: int = 1):
    cid = active_client_id(request)
    data = service.list_customers(cid, q, segment, page) if cid else {"rows": [], "total": 0,
                                                                       "page": 1, "pages": 1}
    return render(request, "musteriler.html", data=data, q=q, segment=segment,
                  segments=service.segment_summary(cid) if cid else [])


@router.get("/musteriler/yeni", summary="Müşteri ekleme formu")
def new_page(request: Request):
    cid = active_client_id(request)
    return render(request, "musteri_form.html", customer={}, datasets=service.list_datasets(cid))


@router.post("/musteriler", summary="Müşteri ekle")
def create(request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    try:
        new_id = service.create_customer(cid, form)
    except (DatabaseError, ServiceError) as exc:
        # BR-01 ihlalinde form kaybolmaz: girilen değerlerle 422 döner.
        return render(request, "musteri_form.html", status_code=422, customer=form,
                      datasets=service.list_datasets(cid), form_error=error_info(exc))
    return redirect(f"/musteriler/{new_id}", ok="Müşteri eklendi.")


@router.get("/musteriler/{customer_id}", summary="Müşteri detayı: işlemler, yakınlık, skor geçmişi")
def detail(customer_id: int, request: Request):
    cid = active_client_id(request)
    try:
        customer = service.get_customer(cid, customer_id)
    except ServiceError as exc:
        return redirect("/musteriler", error=exc)
    return render(request, "musteri_detay.html", c=customer,
                  transactions=service.customer_transactions(cid, customer_id),
                  affinity=service.customer_affinity(cid, customer_id),
                  history=service.customer_score_history(cid, customer_id))


@router.post("/musteriler/{customer_id}", summary="Müşteri güncelle")
def update(customer_id: int, request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    try:
        service.update_customer(cid, customer_id, form)
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/musteriler/{customer_id}", error=exc)
    return redirect(f"/musteriler/{customer_id}", ok="Müşteri güncellendi.")


@router.post("/musteriler/{customer_id}/sil", summary="Müşteri sil (işlemler ve skorlar CASCADE)")
def delete(customer_id: int, request: Request):
    cid = active_client_id(request)
    try:
        service.delete_customer(cid, customer_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect(f"/musteriler/{customer_id}", error=exc)
    return redirect("/musteriler", ok="Müşteri, işlemleri ve skorlarıyla birlikte silindi.")


@router.post("/islemler/{transaction_id}", summary="İşlem durumunu / iadesini güncelle")
def update_tx(transaction_id: int, request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    back = f"/musteriler/{form.get('customer_id')}"
    try:
        service.update_transaction(cid, transaction_id, form)
    except (DatabaseError, ServiceError) as exc:
        return redirect(back, error=exc)
    return redirect(back, ok="İşlem güncellendi.")


@router.post("/islemler/{transaction_id}/sil", summary="İşlem sil")
def delete_tx(transaction_id: int, request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    back = f"/musteriler/{form.get('customer_id')}"
    try:
        service.delete_transaction(cid, transaction_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect(back, error=exc)
    return redirect(back, ok="İşlem silindi.")


@router.get("/kategoriler", summary="Kategori ağacı")
def categories(request: Request):
    cid = active_client_id(request)
    return render(request, "kategoriler.html", rows=service.list_categories(cid))


@router.post("/kategoriler", summary="Kategori ekle")
def create_category(request: Request, form: dict = Depends(form_data)):
    try:
        service.save_category(active_client_id(request), form)
    except (DatabaseError, ServiceError) as exc:
        return redirect("/kategoriler", error=exc)
    return redirect("/kategoriler", ok="Kategori eklendi.")


@router.post("/kategoriler/{category_id}", summary="Kategori güncelle")
def update_category(category_id: int, request: Request, form: dict = Depends(form_data)):
    try:
        service.save_category(active_client_id(request), form, category_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect("/kategoriler", error=exc)
    return redirect("/kategoriler", ok="Kategori güncellendi.")


@router.post("/kategoriler/{category_id}/sil", summary="Kategori sil (RESTRICT korumalı)")
def delete_category(category_id: int, request: Request):
    try:
        service.delete_category(active_client_id(request), category_id)
    except (DatabaseError, ServiceError) as exc:
        return redirect("/kategoriler", error=exc)
    return redirect("/kategoriler", ok="Kategori silindi.")
