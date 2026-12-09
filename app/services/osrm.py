"""OSRM 路線服務：以起訖點取得行車路線幾何。

- 免金鑰，使用公開 OSRM demo（可用 OSRM_BASE_URL 改為自架）。
- 失敗 Fallback：起訖點直線內插，並以 degraded=True 標示，確保流程不中斷。
"""
from __future__ import annotations

from typing import Optional

import httpx

from ..config import settings


def _interpolate(start: list[float], end: list[float], n: int = 24) -> list[list[float]]:
    """起訖點之間線性內插（Fallback 用）。start/end 為 [lon, lat]。"""
    pts = []
    for i in range(n + 1):
        t = i / n
        pts.append([start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t])
    return pts


def _haversine_m(a: list[float], b: list[float]) -> float:
    from math import asin, cos, radians, sin, sqrt

    lon1, lat1, lon2, lat2 = map(radians, [a[0], a[1], b[0], b[1]])
    dlon, dlat = lon2 - lon1, lat2 - lat1
    h = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * 6_371_000 * asin(sqrt(h))


# ---- 轉彎指示：OSRM maneuver → 繁中語句（供跟隨導航逐步播報）----
_DIR = {
    "left": "左轉",
    "right": "右轉",
    "slight left": "稍向左",
    "slight right": "稍向右",
    "sharp left": "大幅左轉",
    "sharp right": "大幅右轉",
    "straight": "直行",
    "uturn": "迴轉",
}


def _maneuver_text(step: dict) -> str:
    m = step.get("maneuver", {}) or {}
    t = m.get("type", "")
    mod = m.get("modifier", "")
    name = (step.get("name") or "").strip()
    onto = f"進入 {name}" if name else ""
    if t == "depart":
        return f"出發，沿 {name} 前進" if name else "出發"
    if t == "arrive":
        return "抵達目的地"
    if t in ("roundabout", "rotary"):
        return f"進入圓環後{onto}" if onto else "進入圓環"
    if t == "merge":
        return f"匯入 {name}" if name else "匯入車流"
    if t in ("on ramp", "off ramp", "ramp"):
        return f"上/下匝道{('，' + onto) if onto else ''}"
    if t == "fork":
        d = _DIR.get(mod, "")
        side = "靠左" if "左" in d else ("靠右" if "右" in d else "保持")
        return f"遇岔路{side}行駛{('，' + onto) if onto else ''}"
    if t == "continue":
        d = _DIR.get(mod, "直行")
        return f"{d}{('，' + onto) if onto else ''}"
    if t == "new name":
        return f"繼續直行{('，' + onto) if onto else ''}"
    # turn / end of road / 其他
    d = _DIR.get(mod, "")
    if d:
        return f"{d}{onto}"
    return f"繼續前進{('，' + onto) if onto else ''}"


def _parse_steps(route: dict) -> list[dict]:
    """把 OSRM route 的 legs[].steps[] 整理成輕量導航指示序列。

    若路線含途經點（via，用於產生替代路線），OSRM 會在途經點插入假的
    arrive/depart；此處過濾，只保留最前面的 depart 與最後面的 arrive。
    """
    raw: list[dict] = []
    for leg in route.get("legs", []) or []:
        for step in leg.get("steps", []) or []:
            m = step.get("maneuver", {}) or {}
            loc = m.get("location")
            if not loc or len(loc) < 2:
                continue
            raw.append(
                {
                    "text": _maneuver_text(step),
                    "type": m.get("type", ""),
                    "modifier": m.get("modifier", "") or "",
                    "street": (step.get("name") or "").strip(),
                    "location": [float(loc[0]), float(loc[1])],
                    "distance_m": round(float(step.get("distance", 0.0)), 1),
                    "duration_s": round(float(step.get("duration", 0.0)), 1),
                }
            )
    out: list[dict] = []
    for i, s in enumerate(raw):
        if s["type"] == "depart" and i != 0:
            continue
        if s["type"] == "arrive" and i != len(raw) - 1:
            continue
        out.append(s)
    return out


def _osrm_call(coords: list[list[float]], alternatives: bool, timeout: float) -> dict:
    """呼叫 OSRM 一次。coords 為 [[lon,lat],...]（可含途經點）。"""
    coordstr = ";".join(f"{c[0]},{c[1]}" for c in coords)
    url = f"{settings.OSRM_BASE_URL}/route/v1/{settings.OSRM_PROFILE}/{coordstr}"
    params = {
        "overview": "full",
        "geometries": "geojson",
        "alternatives": "3" if alternatives else "false",
        "steps": "true",
    }
    try:
        resp = httpx.get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != "Ok" or not data.get("routes"):
            return {"routes": [], "error": f"OSRM code={data.get('code')}"}
        out = []
        for r in data["routes"]:
            out.append(
                {
                    "geometry": [list(c) for c in r["geometry"]["coordinates"]],
                    "duration_s": round(float(r["duration"]), 1),
                    "distance_m": round(float(r["distance"]), 1),
                    "steps": _parse_steps(r),
                }
            )
        return {"routes": out, "error": None}
    except Exception as exc:  # noqa: BLE001
        return {"routes": [], "error": f"{type(exc).__name__}: {exc}"}


def _is_new(route: dict, existing: list[dict]) -> bool:
    """以距離/時間簽章判斷是否為明顯不同的路線（去重）。"""
    for e in existing:
        if abs(route["distance_m"] - e["distance_m"]) < 150 and abs(route["duration_s"] - e["duration_s"]) < 30:
            return False
    return True


def _lateral_vias(start: list[float], end: list[float]) -> list[list[float]]:
    """在起訖連線中點，往垂直方向偏移產生途經點，以生成不同走廊的替代路線。"""
    dx, dy = end[0] - start[0], end[1] - start[1]
    sl = (dx * dx + dy * dy) ** 0.5
    if sl < 1e-6:
        return []
    ux, uy = -dy / sl, dx / sl  # 垂直單位向量
    mid = [(start[0] + end[0]) / 2, (start[1] + end[1]) / 2]
    base = min(0.011, max(0.003, sl * 0.14))  # 偏移量（度），隨距離縮放並設上限
    vias = []
    for off in (base, -base, base * 1.5, -base * 1.5):
        vias.append([mid[0] + ux * off, mid[1] + uy * off])
    return vias


def get_routes(
    start: list[float],
    end: list[float],
    alternatives: bool = True,
    timeout: Optional[float] = None,
) -> dict:
    """取得起訖點之間的一條或多條路線。

    回傳 {"routes": [{"geometry": [[lon,lat],...], "duration_s", "distance_m"}...],
          "source": "osrm"|"fallback", "degraded": bool, "error": str|None}
    """
    timeout = timeout if timeout is not None else settings.EXTERNAL_TIMEOUT_S

    # 1) 直接路線（OSRM 原生替代路線，通常 1–2 條）
    direct = _osrm_call([start, end], alternatives=alternatives, timeout=timeout)
    routes: list[dict] = list(direct["routes"])

    # 2) 不足三條時，用側向途經點產生不同走廊的替代路線（皆為真實道路路線）
    #    只保留「繞路不過度」的候選：行車時間不超過最快路線的 1.5 倍，避免出現
    #    為了極小風險差而繞遠路的不合理選項。
    if alternatives and len(routes) < 3 and routes:
        fastest_dur = min(r["duration_s"] for r in routes)
        for via in _lateral_vias(start, end):
            if len(routes) >= 3:
                break
            extra = _osrm_call([start, via, end], alternatives=False, timeout=timeout)
            for r in extra["routes"]:
                if _is_new(r, routes) and r["duration_s"] <= fastest_dur * 1.5:
                    routes.append(r)

    if routes:
        return {"routes": routes[:4], "source": "osrm", "degraded": False, "error": None}

    # 3) OSRM 完全不可用 → 起訖直線內插 Fallback（流程不中斷）
    try:
        raise RuntimeError(direct.get("error") or "OSRM 無可用路線")
    except Exception as exc:  # noqa: BLE001
        geom = _interpolate(start, end)
        dist = _haversine_m(start, end)
        # 市區粗估 20 km/h → 估計行車秒數（僅 Fallback 佔位）
        dur = dist / (20_000 / 3600)
        steps = [
            {"text": "出發", "type": "depart", "modifier": "", "street": "",
             "location": [start[0], start[1]], "distance_m": round(dist, 1),
             "duration_s": round(dur, 1)},
            {"text": "抵達目的地", "type": "arrive", "modifier": "", "street": "",
             "location": [end[0], end[1]], "distance_m": 0.0, "duration_s": 0.0},
        ]
        return {
            "routes": [
                {
                    "geometry": geom,
                    "duration_s": round(dur, 1),
                    "distance_m": round(dist, 1),
                    "steps": steps,
                }
            ],
            "source": "fallback",
            "degraded": True,
            "error": f"{type(exc).__name__}: {exc}",
        }
