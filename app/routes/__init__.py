"""Altı ekran + JSON uçları. Route fonksiyonları bilerek `def` (async değil):
FastAPI onları iş parçacığı havuzunda çalıştırır, böylece bekleyen bir satır
kilidi (BR-08) ya da uzun bir skorlama diğer istekleri durdurmaz -- iki sekmeden
eşzamanlı skorlama demosu buna dayanır."""
from fastapi import Request


async def form_data(request: Request) -> dict:
    """Form gövdesini sözlük olarak verir (async bağımlılık, route'lar sync)."""
    return dict(await request.form())


def required(form: dict, key: str, cast=str):
    """Zorunlu form alanı. Eksik ya da biçimsiz alan 500 değil 400 olur: arayüz bu
    alanları hep gönderir, eksikliği ancak elle hazırlanmış bir istekte görülür."""
    from fastapi import HTTPException
    try:
        return cast(form[key])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"Eksik ya da geçersiz alan: {key}")
