"""地址 → 經緯度（地理編碼）服務。

策略（與專案「免金鑰可跑、有金鑰更準」一致）：
1. 設定 GOOGLE_MAPS_API_KEY → 用 Google Geocoding（對台灣中文門牌最準）。
2. 未設定或 Google 查無 → 退回 Nominatim（免金鑰）。
   Nominatim 對台灣中文地址解析能力弱，僅作後備；以 countrycodes=tw +
   viewbox 偏好框降低誤配國外地點的機率。

金鑰只在伺服器端使用，前端一律走 /api/geocode 代理，不外洩金鑰。
回傳格式：{"lon": float, "lat": float, "label": str, "source": str} 或 None。
"""
from __future__ import annotations

from typing import Optional

import httpx

from ..config import settings

# 通用 client 名稱（Nominatim 使用政策要求 User-Agent；不放任何個人資訊）
_UA = "MotoSafe-RouteRisk/1.0 (academic project; contact via app)"


def _bias_box() -> Optional[tuple[float, float, float, float]]:
    """解析偏好框 min_lon,min_lat,max_lon,max_lat。"""
    try:
        a, b, c, d = (float(x) for x in settings.GEOCODE_BIAS_BOX.split(","))
        return a, b, c, d
    except Exception:
        return None


def _google(q: str, timeout: float) -> Optional[dict]:
    """Google Geocoding。失敗或查無回傳 None。"""
    params = {
        "address": q,
        "key": settings.GOOGLE_MAPS_API_KEY,
        "language": "zh-TW",
        "region": "tw",
    }
    box = _bias_box()
    if box:
        # Google 用 bounds=lat,lng|lat,lng（南西|北東）作偏好（非硬性限制）
        params["bounds"] = f"{box[1]},{box[0]}|{box[3]},{box[2]}"
    resp = httpx.get(settings.GOOGLE_GEOCODE_URL, params=params, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    status = data.get("status")
    if status == "OK" and data.get("results"):
        top = data["results"][0]
        loc = top["geometry"]["location"]
        return {
            "lon": float(loc["lng"]),
            "lat": float(loc["lat"]),
            "label": top.get("formatted_address", q),
            "source": "google",
        }
    # ZERO_RESULTS → None（讓呼叫端退回 Nominatim）；其他狀態視為查無
    if status in ("REQUEST_DENIED", "OVER_QUERY_LIMIT", "INVALID_REQUEST"):
        # 金鑰或配額問題：拋出讓上層記錄，再退回 Nominatim
        raise RuntimeError(f"Google Geocoding status={status}: {data.get('error_message','')}")
    return None


def _nominatim(q: str, timeout: float) -> Optional[dict]:
    """Nominatim 後備。countrycodes=tw + viewbox 偏好（非硬性 bounded）。"""
    params = {
        "q": q,
        "format": "json",
        "limit": "1",
        "accept-language": "zh-TW",
        "countrycodes": "tw",
    }
    box = _bias_box()
    if box:
        params["viewbox"] = f"{box[0]},{box[3]},{box[2]},{box[1]}"  # left,top,right,bottom
    resp = httpx.get(settings.NOMINATIM_URL, params=params, timeout=timeout,
                     headers={"User-Agent": _UA})
    resp.raise_for_status()
    arr = resp.json()
    if arr:
        top = arr[0]
        return {
            "lon": float(top["lon"]),
            "lat": float(top["lat"]),
            "label": top.get("display_name", q),
            "source": "nominatim",
        }
    return None


def _photon(q: str, timeout: float) -> Optional[dict]:
    """Photon（komoot）後備。對雲端／資料中心 IP 友善（Nominatim 會封鎖雲端 IP，
    故部署到伺服器後優先用 Photon）。以台北都會區中心做偏好，並過濾僅留台灣結果。"""
    params = {"q": q, "limit": "5", "lang": "default"}
    box = _bias_box()
    if box:
        # Photon 以 lat/lon 做「就近優先」的軟性偏好（非硬性過濾）
        params["lat"] = (box[1] + box[3]) / 2
        params["lon"] = (box[0] + box[2]) / 2
    resp = httpx.get(settings.PHOTON_URL, params=params, timeout=timeout,
                     headers={"User-Agent": _UA})
    resp.raise_for_status()
    feats = (resp.json() or {}).get("features") or []
    for f in feats:
        props = f.get("properties", {}) or {}
        cc = props.get("countrycode")
        if cc and cc != "TW":  # 只接受台灣；無國碼者也接受
            continue
        coords = (f.get("geometry", {}) or {}).get("coordinates")
        if coords and len(coords) == 2:
            parts = [props.get("name"), props.get("street"), props.get("district"), props.get("city")]
            label = ", ".join([p for p in parts if p]) or q
            return {"lon": float(coords[0]), "lat": float(coords[1]), "label": label, "source": "photon"}
    return None


def geocode(q: str) -> Optional[dict]:
    """地址→座標。Google（有金鑰時）優先；免金鑰後備依序 Photon → Nominatim。

    伺服器部署後 Nominatim 會封鎖雲端 IP，故後備以 Photon 為先（對雲端友善）。
    全部查無回傳 None。
    """
    q = (q or "").strip()
    if not q:
        return None
    timeout = settings.EXTERNAL_TIMEOUT_S

    if settings.GOOGLE_MAPS_API_KEY:
        try:
            hit = _google(q, timeout)
            if hit:
                return hit
        except Exception:
            # Google 失敗（金鑰/配額/網路）→ 靜默退回免金鑰後備，不中斷使用者
            pass

    # 免金鑰後備：Photon（雲端可用）優先，Nominatim 次之；各自失敗就換下一個
    for fn in (_photon, _nominatim):
        try:
            hit = fn(q, timeout)
            if hit:
                return hit
        except Exception:
            continue
    return None
