"""Ekran 4 -- Skorlama & Segmentler (Veri Analisti). score_runs, customer_scores,
segments, datasets, scoring_models. Kota kilidi (BR-08) ve rıza filtresi (BR-14)
service katmanındadır; bu dosya yalnız HTTP'yi konuşur."""
import csv
import io

from engine.db import Error as DatabaseError
from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from app import service
from app.errors import ServiceError
from app.routes import form_data
from app.web import active_client_id, redirect, render, templates
from engine.run import ScoringError

router = APIRouter(tags=["4 · Skorlama & segmentler"])


@router.get("/skorlama", summary="Skorlama ekranı: kota, run geçmişi, segmentler")
def page(request: Request, segment: str = ""):
    cid = active_client_id(request)
    summary = service.segment_summary(cid) if cid else []
    seg = segment or next((s["segment_code"] for s in summary if s["customers"]), "")
    return render(request, "skorlama.html", quota=service.get_client(cid) if cid else None,
                  datasets=service.scorable_datasets(cid) if cid else [],
                  models=service.list_models(cid) if cid else [],
                  runs=service.list_runs(cid) if cid else [],
                  summary=summary, segment=seg,
                  members=service.segment_members(cid, seg) if seg else [],
                  exports=service.list_exports(cid) if cid else [],
                  run_hold=service.RUN_HOLD_SECONDS)


@router.post("/skorlama", summary="Skorlamayı başlat (BEGIN … FOR UPDATE … INSERT … COMMIT)")
def start(request: Request, form: dict = Depends(form_data)):
    cid = active_client_id(request)
    try:
        res = service.start_scoring_run(cid, int(form.get("dataset_id") or 0) or None,
                                        int(form.get("model_id") or 0) or None)
    except (ScoringError, ServiceError, DatabaseError) as exc:
        return redirect("/skorlama", error=exc)
    seg = ", ".join(f"{k} {v}" for k, v in sorted(res.segment_counts.items()))
    return redirect("/skorlama", ok=f"Run #{res.run_id} tamamlandı: {res.rows_scored} müşteri "
                                    f"skorlandı ({seg}).")


def _codes(request: Request) -> list[str]:
    return [c for c in request.query_params.getlist("segment") if c]


@router.get("/skorlama/sayac", summary="Dışa aktarım sayacı (HTMX partial)")
def counter(request: Request):
    cid = active_client_id(request)
    return templates.TemplateResponse(request, "partials/export_counter.html", {
        "request": request, "c": service.export_counts(cid, _codes(request))})


@router.post("/skorlama/export",
             summary="Hedef kitle CSV + yasal belge kaydı (BR-14 rıza, BR-15 maske, BR-16 numara)")
async def export(request: Request):
    # POST, GET değil: her dışa aktarım bir yasal belge kaydı oluşturur (yan etki).
    cid = active_client_id(request)
    form = await request.form()
    codes = [c for c in form.getlist("segment") if c]
    try:
        document_no, rows = await run_in_threadpool(service.export_audience, cid, codes)
    except (ServiceError, DatabaseError) as exc:
        return redirect("/skorlama", error=exc)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["external_ref", "email_sha256", "segment", "ad_frequency_per_month",
                "budget_tier", "focus_category", "focus_affinity", "uvs"])
    for r in rows:
        w.writerow([r["external_ref"], r["email_sha256"], r["segment_name"],
                    r["ad_frequency_per_month"], r["budget_tier"],
                    r["focus_category_label"], r["focus_affinity"], r["uvs"]])
    name = f"{document_no}_hedef_kitle.csv"
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={name}",
                             "X-Document-No": document_no})
