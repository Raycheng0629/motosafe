"""FastAPI 入口：機車路口風險評估 API。

資料層已換為最終模型 platform_data.json（XGB64 路口分級 + XGBoost Poisson 路段），
路線規劃改為路網圖論 Dijkstra（成本 t + λ·r）。

端點一覽：
    GET  /health                         健康檢查
    GET  /api/meta                       模型與資料後設資訊
    GET  /api/intersection/{osmid}       依 OSM 路口 ID 查風險（含 explain 主因）
    GET  /api/intersection/nearest       依經緯度查最近路口
    GET  /api/intersections/bbox         地圖框內風險點（依 lv 分級）
    GET  /api/intersections/top          全市排行（依期望事故數 mu）
    POST /api/route/plan                 圖論路線規劃（最快／平衡／較安全）
    GET  /api/geocode                    地址→座標
    GET  /api/weather/current            座標天氣
"""
from __future__ import annotations

import time

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import BACKEND_DIR, settings
from .platform_store import get_pstore
from .schemas import RoutePlanRequest, WeatherInfo
from .services import geocode, weather

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "整合機器學習與地理資訊之機車路線風險評估平台 — 後端 API。\n\n"
        "最終模型：路口風險分級 XGBoost（64 特徵）、路段期望事故數 XGBoost Poisson。"
        "離線預測、線上查表＋路網圖論路線規劃。"
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_timing_header(request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Process-Time-ms"] = f"{(time.perf_counter() - t0) * 1000:.2f}"
    return response


@app.on_event("startup")
def _startup() -> None:
    get_pstore()  # 預先載入 platform_data 並建圖，避免首個請求變慢


# ---------- 基本 ----------
@app.get("/health")
def health() -> dict:
    return {"status": "ok", "intersections_loaded": get_pstore().count}


@app.get("/api/meta")
def meta() -> dict:
    """模型與資料後設資訊（數字為最終模型：XGB64 路口 + XGBoost Poisson 路段）。"""
    ps = get_pstore()
    return {
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "model_name": "XGBoost（Poisson 迴歸）",
        "feature_count": 64,
        "risk_labels": {0: "低風險", 1: "中風險", 2: "高風險", 3: "極高風險"},
        # 評估指標（最終模型）
        "cv_macro_f1": 0.541,                 # 時序 CV
        "holdout_macro_f1": 0.536,            # 113 年測試
        "holdout_recall_level_3": 0.703,      # 極高風險 recall（113 年測試）
        # 比較基準（沿用去年等級）
        "baseline_macro_f1": 0.492,
        "baseline_recall_level_3": 0.635,
        # 路口數
        "intersection_count_eval": 10393,     # 模型評估涵蓋
        "intersection_count_map": ps.count,   # 地圖資料涵蓋（路網範圍內）
        "data_source": "交通部道路交通事故 A1／A2 類明細 + OpenStreetMap 路網",
        "data_period": "民國 109–113 年（2020–2024）・臺北市",
        "notes": "模型預測之路口風險等級，非事故發生機率；主要影響因子為統計關聯，非因果。",
    }


# ---------- 路口查詢 ----------
@app.get("/api/intersection/nearest")
def nearest_intersection(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    max_distance_m: float | None = Query(None),
) -> dict:
    ps = get_pstore()
    rec = ps.nearest_real(lat, lon, max_distance_m)
    return {
        "matched": rec is not None,
        "query": {"lat": lat, "lon": lon,
                  "max_distance_m": max_distance_m or settings.DEFAULT_SNAP_RADIUS_M},
        "intersection": rec,
    }


@app.get("/api/intersections/bbox")
def intersections_bbox(
    min_lon: float = Query(...),
    min_lat: float = Query(...),
    max_lon: float = Query(...),
    max_lat: float = Query(...),
    min_level: int = Query(0, ge=0, le=3),
    max_points: int = Query(2500, ge=1, le=10000),
) -> dict:
    """地圖可視範圍內的路口風險點（依 lv 分級，供前端畫圖層）。"""
    pts = get_pstore().points_in_bbox(min_lon, min_lat, max_lon, max_lat, min_level, max_points)
    return {"count": len(pts), "points": pts}


@app.get("/api/intersections/top")
def intersections_top(n: int = Query(20, ge=1, le=200)) -> list[dict]:
    """全市期望事故數最高的前 n 個路口（依 mu 由高到低）。"""
    return get_pstore().top_by_mu(n)


@app.get("/api/intersection/{osmid}")
def intersection_by_id(osmid: int) -> dict:
    rec = get_pstore().get_detail(osmid)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"查無此路口：osmid={osmid}")
    return rec


# ---------- 路線規劃（圖論 Dijkstra）----------
@app.post("/api/route/plan")
def route_plan(req: RoutePlanRequest) -> dict:
    """路網圖論規劃：最快（λ=0）／平衡（λ=5）／較安全（λ=10）。

    邊成本 = 行車秒數 t + λ × 期望事故數 r。天氣僅作情境顯示與 Σr 整體加權。
    """
    ps = get_pstore()

    # 天氣（Demo 可用 weather_override 切換晴/雨）
    mid_lat = (req.start[1] + req.end[1]) / 2
    mid_lon = (req.start[0] + req.end[0]) / 2
    override = req.weather_override.model_dump() if req.weather_override else None
    wx = weather.get_weather(mid_lat, mid_lon, override)
    rain_mult = (1.0 + settings.RAIN_BASE_UPLIFT) if wx["is_raining"] else 1.0

    try:
        plan = ps.plan(req.start, req.end, rain_mult)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    routes = plan["routes"]
    rec = plan["recommended"]
    rf = routes[rec["fastest_route_index"]]
    rs = routes[rec["safest_route_index"]]

    # 規則式說明（以較安全路線為主體，誠信用語）
    if rs["route_index"] != rf["route_index"]:
        dmin = round((rs["duration_s"] - rf["duration_s"]) / 60)
        tpart = f"時間多約 {dmin} 分鐘" if dmin > 0 else ("時間相近" if dmin == 0 else f"反而快約 {-dmin} 分鐘")
        explanation = (
            f"較安全路線沿途期望事故數約 {rs['sum_r']} 件、經過 {rs['extreme_count']} 處極高風險路口，"
            f"低於最快路線的 {rf['sum_r']} 件（{rf['extreme_count']} 處極高）；{tpart}。"
            "數字為模型對該路段 113 年的期望事故數，非個人事故機率。"
        )
    else:
        explanation = (
            f"此路線沿途期望事故數約 {rf['sum_r']} 件、經過 {rf['extreme_count']} 處極高風險路口。"
            "最快與較安全路線一致，已是兼顧時間與風險的選擇。"
        )

    return {
        "weather": wx,
        "routes": routes,
        "recommended": rec,
        "explanation": explanation,
        "explanation_source": "rule_based",
        "data_quality": {
            "engine": "graph",
            "weather": wx["source"],
            "explanation": "rule_based",
            "degraded": bool(wx["degraded"]),
        },
    }


# ---------- 外部服務 ----------
@app.get("/api/weather/current", response_model=WeatherInfo)
def weather_current(lat: float = Query(...), lon: float = Query(...)) -> WeatherInfo:
    return WeatherInfo(**weather.get_weather(lat, lon))


@app.get("/api/geocode")
def geocode_lookup(q: str = Query(..., min_length=1)) -> dict:
    """地址 → 經緯度。Google Geocoding 優先、Photon/Nominatim 後備。金鑰留伺服器端。"""
    hit = geocode.geocode(q)
    if not hit:
        return {"found": False, "query": q}
    return {
        "found": True, "query": q,
        "lon": hit["lon"], "lat": hit["lat"],
        "label": hit["label"], "source": hit["source"],
    }


# ---------- 靜態前端（MapLibre 地圖平台）----------
_WEB_DIR = BACKEND_DIR / "web"
if _WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(_WEB_DIR), html=True), name="web")
