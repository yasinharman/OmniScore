"""JSON uçları -- aynı Tier-2 arayüzü, tarayıcısız.

Savunmada mimari iddiayı göstermek için: Tier 1 ile Tier 2 arasındaki sınır bir
fonksiyon çağrısı değil, bir HTTP sözleşmesidir. /docs'tan ya da curl ile:

    curl -s localhost:8000/api/aboneler/3/kota
    curl -s -X POST localhost:8000/api/aboneler/3/skorlama
"""
from engine import db as engine_db
from engine.db import Error as DatabaseError
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app import service
from app.errors import ServiceError, constraint_of, translate
from engine.run import ScoringError

router = APIRouter(prefix="/api", tags=["API (JSON)"])


def _err(exc: Exception, status: int):
    return JSONResponse({"error": translate(exc), "constraint": constraint_of(exc)},
                        status_code=status)


@router.get("/aboneler", summary="Aboneler ve kota kullanımı")
def clients():
    return service.list_clients()


@router.get("/aboneler/{client_id}/kota", summary="Dönem kota kullanımı (v_client_quota_usage)")
def quota(client_id: int):
    c = service.get_client(client_id)
    if c is None:
        return JSONResponse({"error": "Abone bulunamadı."}, status_code=404)
    return {k: c[k] for k in ("client_id", "company_name", "monthly_row_quota", "period_start",
                              "rows_used", "rows_remaining", "usage_pct")}


@router.get("/aboneler/{client_id}/segmentler", summary="Son run'ın segment dağılımı")
def segments(client_id: int):
    return service.segment_summary(client_id)


@router.post("/aboneler/{client_id}/skorlama", summary="Skorlama başlat (BR-08 kota kilidi)")
def start(client_id: int, dataset_id: int | None = None, model_id: int | None = None):
    try:
        res = service.start_scoring_run(client_id, dataset_id, model_id)
    except (ScoringError, ServiceError) as exc:
        return _err(exc, 409)
    except DatabaseError as exc:
        # Kısıt ve trigger ihlalleri iş kuralı reddidir (409); gerisi sunucu hatası.
        conflict = engine_db.errno(exc) in (engine_db.ER_DUP_ENTRY, engine_db.ER_ROW_IS_REFERENCED,
                                            engine_db.ER_NO_REFERENCED_ROW,
                                            engine_db.ER_CHECK_VIOLATED, engine_db.ER_SIGNAL)
        return _err(exc, 409 if conflict else 500)
    return {"run_id": res.run_id, "rows_scored": res.rows_scored,
            "segments": res.segment_counts}


@router.post("/veri-setleri/{dataset_id}/dogrula",
             summary="Veri setini doğrula -- arayüz düğmesi olmadan, BR-04 trigger'ı yine reddeder")
def validate(dataset_id: int, client_id: int):
    try:
        service.validate_dataset(client_id, dataset_id)
    except (ServiceError, DatabaseError) as exc:
        return _err(exc, 409)
    return {"dataset_id": dataset_id, "status": "validated"}
