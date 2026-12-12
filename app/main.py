"""OmniScore -- FastAPI uygulaması.

    uvicorn app.main:app --reload       arayüz:  http://localhost:8000
                                        API sözleşmesi: http://localhost:8000/docs

Tier 1 (tarayıcı) ile Tier 2 (bu süreç) arasındaki sınır gerçek bir HTTP
arayüzüdür: tarayıcı kimlik bilgisi tutmaz, veriye yalnız buradaki adlandırılmış
endpoint'ler üzerinden ulaşır. Route'lar SQL yazmaz; app/service.py'yi çağırır.
"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import db
from app.routes import aboneler, api, dashboard, model, musteriler, skorlama, veri_yukleme


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(
    title="OmniScore API",
    description="Multi-tenant customer valuation & segmentation service. "
                "HTML ekranları ve JSON uçları aynı Tier-2 arayüzünü (app/service.py) çağırır.",
    version="1.0.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

for router in (dashboard.router, aboneler.router, veri_yukleme.router, musteriler.router,
               skorlama.router, model.router, api.router):
    app.include_router(router)


@app.get("/", include_in_schema=False)
def index():
    return RedirectResponse("/dashboard", status_code=303)


@app.get("/aktif-abone/{client_id}", include_in_schema=False)
def set_active_client(client_id: int, request: Request):
    back = request.headers.get("referer") or "/dashboard"
    resp = RedirectResponse(back, status_code=303)
    resp.set_cookie("omni_client", str(client_id), max_age=60 * 60 * 24 * 30, samesite="lax")
    return resp
