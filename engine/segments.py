"""Öncelik sıralı segment ataması.

Segmentler priority sırasıyla denenir; eşleşen ilk segment kazanır. Sıra kritik:
yüksek churn riski her şeyin önüne geçer. Kaybetmek üzere olduğun değerli
müşteriyi 'VIP' etiketleyip normal sadakat akışına sokarsan onu kaybedersin --
ona kurtarma gerekir, kutlama değil (Master Rehber §10.5).

Eşikler segments tablosundan okunur (min_uvs/max_uvs, min_rfm, min_propensity,
max_churn_risk). İki segment kodu ek bir davranış kuralı taşır:
  negative  -> kaybedilmiş ve net harcaması modelin ltv_threshold'u altında
  retention -> kaybedilmiş ve net harcaması ltv_threshold'un üstünde
"Kaybedilmiş" = 2+ işlem (BR-11) ve churn_risk > LOST_CHURN_THRESHOLD.
"""
from dataclasses import dataclass

# churn_risk bu değeri aşınca müşteri, kendi ritminin %80'inden fazla gecikmiş
# sayılır. Kaybedilmişlik tanımı -- iki segmentin ortak kapısı.
LOST_CHURN_THRESHOLD = 0.80
MIN_FREQUENCY_FOR_LOST = 2


@dataclass(frozen=True)
class Segment:
    segment_id: int
    code: str
    priority: int
    min_uvs: float
    max_uvs: float
    max_churn_risk: float | None
    min_rfm: float | None
    min_propensity: float | None


def _within_thresholds(seg: Segment, uvs: float, rfm: float, prop: float, churn: float) -> bool:
    if not (seg.min_uvs <= uvs <= seg.max_uvs):
        return False
    if seg.min_rfm is not None and not rfm > seg.min_rfm:
        return False
    if seg.min_propensity is not None and not prop > seg.min_propensity:
        return False
    if seg.max_churn_risk is not None and not churn < seg.max_churn_risk:
        return False
    return True


def assign(segments: list[Segment], *, uvs: float, rfm: float, propensity: float,
           churn: float, frequency: int, monetary_net: float, ltv_threshold: float) -> int:
    """Eşleşen ilk segmentin id'si. Hiçbiri eşleşmezse en düşük öncelikli segment
    (geri kalan herkes) -- her müşteri tam olarak bir segmente düşer."""
    ordered = sorted(segments, key=lambda s: s.priority)
    lost = frequency >= MIN_FREQUENCY_FOR_LOST and churn > LOST_CHURN_THRESHOLD
    for seg in ordered:
        if seg.code == "negative" and not (lost and monetary_net <= ltv_threshold):
            continue
        if seg.code == "retention" and not (lost and monetary_net > ltv_threshold):
            continue
        if _within_thresholds(seg, uvs, rfm, propensity, churn):
            return seg.segment_id
    return ordered[-1].segment_id
