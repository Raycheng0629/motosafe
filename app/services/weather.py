"""天氣服務：中央氣象署（CWA）自動氣象站觀測 + Fallback + Demo 覆寫。

優先序：
1. override（Demo 晴/雨切換，直接指定 is_raining）→ source="override"
2. CWA_API_KEY 存在 → 查最近測站觀測 → source="cwa"
3. 皆無 → 中性晴天 Fallback（degraded=True），確保流程不中斷
"""
from __future__ import annotations

from math import asin, cos, radians, sin, sqrt
from typing import Optional

import httpx

from ..config import settings

# 自動氣象站－氣象觀測資料（即時）
CWA_DATASET = "O-A0003-001"


def _dist(lat1, lon1, lat2, lon2) -> float:
    lon1, lat1, lon2, lat2 = map(radians, [lon1, lat1, lon2, lat2])
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def _fallback(reason: str) -> dict:
    return {
        "is_raining": False,
        "condition": "未知（預設晴）",
        "precipitation_mm": None,
        "temperature_c": None,
        "station": None,
        "source": "fallback",
        "degraded": True,
        "error": reason,
    }


def _from_override(override: dict) -> dict:
    raining = bool(override.get("is_raining", False))
    return {
        "is_raining": raining,
        "condition": "雨天（Demo 指定）" if raining else "晴天（Demo 指定）",
        "precipitation_mm": override.get("precipitation_mm"),
        "temperature_c": override.get("temperature_c"),
        "station": None,
        "source": "override",
        "degraded": False,
        "error": None,
    }


def _parse_cwa_nearest(data: dict, lat: float, lon: float) -> Optional[dict]:
    """從 CWA 回應找最近測站並萃取降雨/溫度（欄位名稱防禦式解析）。"""
    records = data.get("records", {})
    stations = records.get("Station") or records.get("location") or []
    best = None
    best_d = 1e9
    for st in stations:
        geo = st.get("GeoInfo", {})
        coords = geo.get("Coordinates", [])
        slat = slon = None
        for c in coords:
            if "StationLatitude" in c:
                slat, slon = float(c["StationLatitude"]), float(c["StationLongitude"])
                break
        if slat is None:
            continue
        d = _dist(lat, lon, slat, slon)
        if d < best_d:
            best_d, best = d, st
    if best is None:
        return None

    we = best.get("WeatherElement", {})
    now = we.get("Now", {})
    precip = now.get("Precipitation")
    try:
        precip = float(precip)
    except (TypeError, ValueError):
        precip = None
    temp = we.get("AirTemperature")
    try:
        temp = float(temp)
    except (TypeError, ValueError):
        temp = None
    weather_txt = we.get("Weather", "")
    raining = (precip is not None and precip > 0) or ("雨" in str(weather_txt))
    return {
        "is_raining": bool(raining),
        "condition": weather_txt or ("雨天" if raining else "晴天"),
        "precipitation_mm": precip,
        "temperature_c": temp,
        "station": best.get("StationName"),
        "source": "cwa",
        "degraded": False,
        "error": None,
    }


def get_weather(lat: float, lon: float, override: Optional[dict] = None) -> dict:
    if override is not None and "is_raining" in override:
        return _from_override(override)
    if not settings.CWA_API_KEY:
        return _fallback("未設定 CWA_API_KEY，使用晴天 Fallback")
    try:
        url = f"{settings.CWA_BASE_URL}/api/v1/rest/datastore/{CWA_DATASET}"
        resp = httpx.get(
            url,
            params={"Authorization": settings.CWA_API_KEY, "format": "JSON"},
            timeout=settings.EXTERNAL_TIMEOUT_S,
        )
        resp.raise_for_status()
        parsed = _parse_cwa_nearest(resp.json(), lat, lon)
        return parsed or _fallback("CWA 回應無法解析出最近測站")
    except Exception as exc:  # noqa: BLE001
        return _fallback(f"{type(exc).__name__}: {exc}")
