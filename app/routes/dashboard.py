"""Ekran 6 -- Executive Dashboard (Yönetim). Salt okuma; her panel canlı SQL."""
from fastapi import APIRouter, Request

from app import service
from app.web import active_client_id, render

router = APIRouter(tags=["6 · Dashboard"])


@router.get("/dashboard", summary="Yönetim paneli")
def page(request: Request):
    cid = active_client_id(request)
    return render(request, "dashboard.html", d=service.dashboard(cid) if cid else None)
