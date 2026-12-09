"""天氣動態風險調整（透明啟發式）。

重要誠實標註：
這**不是**讓模型以雨天重新推論（模型為靜態歷史訓練），而是依各路口「歷史雨天／
濕滑路面事故比例」對風險分數做可解釋的情境加權。於報告與 UI 須標示為「情境調整」。

調整公式（雨天時）：
    multiplier = 1 + RAIN_BASE_UPLIFT + RAIN_SENSITIVITY_WEIGHT * max(雨天比, 濕滑比)
    score_adjusted = min(100, score * multiplier)
晴天時 multiplier = 1（不調整）。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pandas as pd

from ..config import settings


@lru_cache(maxsize=1)
def _rain_sensitivity() -> dict[int, float]:
    """載入每個路口的雨天敏感度 = max(雨天事故比, 濕滑路面事故比)。"""
    path = Path(settings.RAIN_SENSITIVITY_CSV)
    if not path.exists():
        return {}
    df = pd.read_csv(path)
    out: dict[int, float] = {}
    for row in df.itertuples(index=False):
        rr = float(getattr(row, "hist_rain_ratio", 0.0) or 0.0)
        wr = float(getattr(row, "hist_wet_road_ratio", 0.0) or 0.0)
        out[int(row.osmid)] = max(rr, wr)
    return out


def _multiplier(osmid: int, is_raining: bool) -> float:
    if not is_raining:
        return 1.0
    sens = _rain_sensitivity().get(int(osmid), 0.0)
    return 1.0 + settings.RAIN_BASE_UPLIFT + settings.RAIN_SENSITIVITY_WEIGHT * sens


def adjust_intersections(intersections: list[dict], is_raining: bool) -> list[dict]:
    """對每個路口加上 risk_score_adjusted 與 weather_multiplier 欄位。"""
    out = []
    for r in intersections:
        rec = dict(r)
        m = _multiplier(rec["osmid"], is_raining)
        adj = min(100.0, rec["risk_score_0_100"] * m)
        rec["weather_multiplier"] = round(m, 3)
        rec["risk_score_adjusted"] = round(adj, 2)
        out.append(rec)
    return out


def adjusted_route_mean(intersections: list[dict]) -> float:
    vals = [r.get("risk_score_adjusted", r["risk_score_0_100"]) for r in intersections]
    return round(sum(vals) / len(vals), 2) if vals else 0.0
