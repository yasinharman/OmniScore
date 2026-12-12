"""Route'ların ortak yardımcıları: şablonlar, aktif abone, flash mesajı."""
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app import service
from app.errors import constraint_of, translate

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

CLIENT_COOKIE = "omni_client"
FLASH_COOKIE = "omni_flash"


# --- Türkçe biçimlendirme ---------------------------------------------------
def tr_num(v, digits: int = 2) -> str:
    if v is None:
        return "—"
    s = f"{float(v):,.{digits}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def tr_int(v) -> str:
    return "—" if v is None else f"{int(v):,}".replace(",", ".")


def tr_date(v, with_time: bool = False) -> str:
    if v is None:
        return "—"
    if isinstance(v, datetime):
        return v.strftime("%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y")
    if isinstance(v, date):
        return v.strftime("%d.%m.%Y")
    return str(v)


def _json_default(o):
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    raise TypeError(type(o))


def tojson_safe(o) -> Markup:
    """<script> içine gömülecek JSON. Autoescape JSON'u bozar; bunun yerine HTML'de
    anlamı olan karakterler unicode kaçışına çevrilir, böylece veri içindeki bir
    '</script>' metni betiği kapatamaz."""
    text = json.dumps(o, default=_json_default)
    for ch, esc in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), ("'", "\\u0027")):
        text = text.replace(ch, esc)
    return Markup(text)


templates.env.filters.update(num=tr_num, int=tr_int, date=tr_date, tojson_safe=tojson_safe)

SEGMENT_COLORS = {"negative": "#94a3b8", "retention": "#f59e0b", "vip": "#7c3aed",
                  "aggressive": "#10b981", "standard": "#3b82f6"}
STATUS_STYLES = {"uploaded": "bg-slate-100 text-slate-700", "mapped": "bg-sky-100 text-sky-800",
                 "validated": "bg-emerald-100 text-emerald-800",
                 "rejected": "bg-rose-100 text-rose-800", "scored": "bg-violet-100 text-violet-800",
                 "running": "bg-amber-100 text-amber-800", "success": "bg-emerald-100 text-emerald-800",
                 "failed": "bg-rose-100 text-rose-800"}
templates.env.globals.update(SEGMENT_COLORS=SEGMENT_COLORS, STATUS_STYLES=STATUS_STYLES)


# --- aktif abone ------------------------------------------------------------
def active_client_id(request: Request) -> int | None:
    options = service.client_options()
    ids = [c["client_id"] for c in options]
    try:
        cid = int(request.cookies.get(CLIENT_COOKIE, ""))
    except ValueError:
        cid = None
    if cid in ids:
        return cid
    return ids[0] if ids else None


# --- flash ------------------------------------------------------------------
def redirect(url: str, *, ok: str | None = None, error: Exception | str | None = None):
    resp = RedirectResponse(url, status_code=303)  # POST -> redirect -> GET
    if ok or error:
        payload = {"kind": "ok", "text": ok} if ok else {
            "kind": "error",
            "text": error if isinstance(error, str) else translate(error),
            "code": None if isinstance(error, str) else constraint_of(error)}
        resp.set_cookie(FLASH_COOKIE, quote(json.dumps(payload)), max_age=30, httponly=True,
                        samesite="lax")
    return resp


def render(request: Request, template: str, status_code: int = 200, **ctx):
    flash = None
    raw = request.cookies.get(FLASH_COOKIE)
    if raw:
        try:
            flash = json.loads(unquote(raw))
        except ValueError:
            flash = None
    cid = ctx.pop("client_id", None) or active_client_id(request)
    base = {"request": request, "flash": flash, "clients": service.client_options(),
            "active_client_id": cid, "path": request.url.path}
    resp = templates.TemplateResponse(request, template, base | ctx, status_code=status_code)
    if raw:
        resp.delete_cookie(FLASH_COOKIE)
    return resp


def error_info(exc: Exception) -> dict:
    return {"kind": "error", "text": translate(exc), "code": constraint_of(exc)}
