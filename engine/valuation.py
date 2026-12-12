"""UVS -- User Value Score (0-100).

Ağırlıklar koda gömülü değildir: scoring_models tablosunda durur, çünkü bunlar iş
kararıdır ve abone başına değişebilir. Toplamlarının tam 1.000 olmasını
veritabanı garanti eder (chk_models_weights_sum, BR-12); motor bunu tekrar
kontrol etmez -- kural tek yerde yaşar.
"""
from dataclasses import dataclass

from engine.scoring import Scores


@dataclass(frozen=True)
class Weights:
    ltv: float
    trend: float
    engagement: float
    retention: float
    profitability: float


def uvs(s: Scores, w: Weights) -> float:
    value = (w.ltv * s.c_ltv + w.trend * s.c_trend + w.engagement * s.c_engagement
             + w.retention * s.c_retention + w.profitability * s.c_profitability)
    return max(0.0, min(value, 100.0))
