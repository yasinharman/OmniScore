"""OmniScore skorlama motoru.

features.py   VIEW katmanından ham metrikleri okur (tek SQL, hesap yok)
scoring.py    churn, propensity, RFM ve UVS'nin beş bileşeni -- saf fonksiyonlar
valuation.py  beş bileşeni modelin ağırlıklarıyla UVS'ye çevirir
segments.py   öncelik sıralı segment ataması
run.py        score_run açar (kota kilidi altında), skorları yazar, run'ı kapatır

Motor bir tarayıcıya ya da web uygulamasına bağlı değildir:
    python -m engine.run
hiçbir ekran açık olmadan skorlar (3-tier gerekçesi, Master Rehber §5.1).
"""

ENGINE_VERSION = "1.1.0"
