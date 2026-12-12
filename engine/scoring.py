"""Skorlar -- saf fonksiyonlar (veritabanına dokunmaz).

Formül referansı: Master Rehber §10.3 ve §10.4. Modelden gelen eşikler
(churn_floor_days, churn_fallback_days, churn_risk_cap) parametre olarak verilir;
koda gömülü kalan sabitler aşağıda adlandırılmış ve gerekçelidir.
"""
import math
from dataclasses import dataclass

from engine.features import CustomerFeatures

# Propensity: ağırlıklı ham skoru S eğrisine sokan sigmoid'in dikliği ve orta noktası.
SIGMOID_K = 10.0
SIGMOID_MID = 0.5
# Hız sinyali: ayda bir (30 günde bir) alan müşteri tam puan alır.
VELOCITY_REFERENCE_DAYS = 30.0
# RFM'de sıklık doygunluğu: 10. işlemden sonra marjinal katkı sıfır.
FREQUENCY_SATURATION = 10
# Churn yalnız dönüş davranışı kanıtlanmış müşteriye uygulanır (BR-11).
MIN_FREQUENCY_FOR_CHURN = 2
# Sadakat bonusu: 5+ işlemli müşterinin elde tutma bileşenine +10.
LOYALTY_BONUS_FREQUENCY = 5
LOYALTY_BONUS = 10.0
# Tek işlemli müşterinin elde tutma bileşeni: ritmi ölçülmemiş, ne iyi ne kötü.
SINGLE_PURCHASE_RETENTION = 30.0
# Trend: önceki dönem 0 iken bu dönem harcama varsa "yeni müşteri" puanı.
NEW_CUSTOMER_TREND = 75.0


@dataclass(frozen=True)
class ModelParams:
    churn_floor_days: int
    churn_fallback_days: int
    churn_risk_cap: float


@dataclass(frozen=True)
class Scores:
    churn_risk: float
    propensity: float
    rfm: float
    c_ltv: float
    c_trend: float
    c_engagement: float
    c_retention: float
    c_profitability: float


def churn_risk(f: CustomerFeatures, m: ModelParams) -> float:
    """recency / kişisel eşik, tavanlı.

    - Tek işlemli müşteri: 0 (hesaplanmaz). Ritmi hiç ölçülmemiş müşteriyi kayıp
      saymak kanıtsızdır; bu kural olmasa dışlama listesi tüm eski tek seferlik
      alıcılarla dolar (BR-11).
    - Kişisel p90 varsa: en az churn_floor_days. Aynı hafta birkaç sipariş veren
      müşterinin p90'ı çok küçük çıkar ve formül churn'ü saatler içinde patlatır.
    - p90 yoksa ama 2+ işlem: churn_fallback_days varsayımı.
    - Sonuç churn_risk_cap ile budanır: eşiğin 3 katı da 1000 katı da aynı aksiyonu
      gerektirir; sınırsız değerler ortalamaları ve histogramları bozar.
    """
    if f.frequency < MIN_FREQUENCY_FOR_CHURN:
        return 0.0
    if f.churn_cliff_p90 is not None:
        cliff = max(f.churn_cliff_p90, float(m.churn_floor_days))
    else:
        cliff = float(m.churn_fallback_days)
    return min(f.recency_days / cliff, m.churn_risk_cap)


def recency_signal(f: CustomerFeatures, churn: float, m: ModelParams) -> float:
    """0-1 arası yenilik sinyali.

    2+ işlemli müşteride rehberdeki tanım: 1 - churn_risk.
    Tek işlemli müşteride churn_risk bilinçli olarak 0 tutulur (BR-11); o sıfırı
    "tamamen yeni" diye okumak, 500 gün önce bir kez gelmiş birini dünkü müşteriyle
    eşit puanlardı. Bu yüzden yenilik sinyali fallback ufkuna göre söner
    (change log CL-14). churn_risk kolonu yine 0 yazılır.
    """
    if f.frequency >= MIN_FREQUENCY_FOR_CHURN:
        return max(0.0, 1.0 - churn)
    return max(0.0, 1.0 - f.recency_days / m.churn_fallback_days)


def propensity(f: CustomerFeatures, v_recency: float) -> float:
    v_ltv = f.ltv_percentile
    v_velocity = (min(VELOCITY_REFERENCE_DAYS / f.avg_gap_days, 1.0)
                  if f.avg_gap_days else 0.0)
    v_affinity = f.max_affinity
    raw = 0.30 * v_ltv + 0.35 * v_recency + 0.20 * v_velocity + 0.15 * v_affinity
    # Ağırlıklı toplam orta bantta yığılır; sigmoid ortadaki farkları keskinleştirir.
    return 1.0 / (1.0 + math.exp(-SIGMOID_K * (raw - SIGMOID_MID)))


def rfm(f: CustomerFeatures, v_recency: float) -> float:
    f_score = min(f.frequency / FREQUENCY_SATURATION, 1.0)
    return 0.35 * v_recency + 0.35 * f_score + 0.30 * f.ltv_percentile


def c_trend(f: CustomerFeatures) -> float:
    """Son 90 gün / önceki 90 gün net harcama. İadeler düşülmüş tutarla: brüt
    bırakılırsa büyük iade alan müşteri 'yükselen trend' görünür."""
    if f.spend_prior <= 0:
        return NEW_CUSTOMER_TREND if f.spend_recent > 0 else 0.0
    ratio = f.spend_recent / f.spend_prior
    for threshold, points in ((2.0, 100.0), (1.20, 80.0), (0.80, 60.0), (0.50, 35.0)):
        if ratio >= threshold:
            return points
    return 15.0 if ratio > 0 else 0.0


def c_engagement(f: CustomerFeatures) -> float:
    for threshold, points in ((5, 100.0), (3, 80.0), (2, 55.0), (1, 20.0)):
        if f.frequency >= threshold:
            return points
    return 0.0


def c_retention(f: CustomerFeatures, churn: float) -> float:
    if f.frequency < MIN_FREQUENCY_FOR_CHURN:
        return SINGLE_PURCHASE_RETENTION
    points = 5.0
    for threshold, p in ((0.30, 100.0), (0.50, 85.0), (0.70, 65.0), (1.00, 40.0), (1.50, 20.0)):
        if churn < threshold:
            points = p
            break
    if f.frequency >= LOYALTY_BONUS_FREQUENCY:
        points = min(points + LOYALTY_BONUS, 100.0)
    return points


def score(f: CustomerFeatures, m: ModelParams) -> Scores:
    churn = churn_risk(f, m)
    v_recency = recency_signal(f, churn, m)
    return Scores(
        churn_risk=churn,
        propensity=propensity(f, v_recency),
        rfm=rfm(f, v_recency),
        c_ltv=f.ltv_percentile * 100.0,
        c_trend=c_trend(f),
        c_engagement=c_engagement(f),
        c_retention=c_retention(f, churn),
        c_profitability=f.margin_percentile * 100.0,
    )
