"""FastAPI 入口：機車路口風險評估 API（第 10 週：後端 API 建置）。

端點一覽：
    GET  /health                         健康檢查
    GET  /api/meta                       模型與資料後設資訊
    GET  /api/intersection/{osmid}       依 OSM 路口 ID 查風險
    GET  /api/intersection/nearest       依經緯度查最近路口風險
    POST /api/route/risk                 給路線座標序列 → 沿途路口風險與摘要
    POST /api/predict                    （可選）即時模型推論，示範載入 model_final.pkl
"""
from __future__ import annotations

import json
import time

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import BACKEND_DIR, settings
from .model_service import model_service
from .risk_store import get_store
from .schemas import (
    DataQuality,
    IntersectionRisk,
    MetaResponse,
    NearestResponse,
    PredictRequest,
    PredictResponse,
    RouteOption,
    RoutePlanRequest,
    RoutePlanResponse,
    RouteRiskRequest,
    RouteRiskResponse,
    WeatherInfo,
)
from .services import explain, geocode, osrm, risk_adjust, weather

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "整合機器學習與地理資訊之機車路線風險評估平台 — 後端 API。\n\n"
        "架構：離線預測、線上查表。路口風險與 SHAP 主因子已離線算好，"
        "本服務以記憶體索引 + BallTree 最近鄰提供毫秒級查詢。"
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
    """每個回應加上處理耗時（毫秒），方便驗證 100ms 延遲目標。"""
    t0 = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Process-Time-ms"] = f"{(time.perf_counter() - t0) * 1000:.2f}"
    return response


@app.on_event("startup")
def _startup() -> None:
    get_store()  # 預先載入預測表，避免首個請求變慢
    if model_service.enabled:
        model_service.load()


def _load_metadata() -> dict:
    try:
        return json.loads(settings.METADATA_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


# ---------- 基本 ----------
@app.get("/health")
def health() -> dict:
    store = get_store()
    return {"status": "ok", "intersections_loaded": store.count}


@app.get("/api/meta", response_model=MetaResponse)
def meta() -> MetaResponse:
    store = get_store()
    md = _load_metadata()
    cv = md.get("cv_metrics", {})
    holdout = md.get("development_holdout_metrics", {})
    return MetaResponse(
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        model_name=md.get("display_name", "Random Forest"),
        risk_labels={0: "低風險", 1: "中風險", 2: "高風險", 3: "極高風險"},
        feature_count=len(md.get("feature_columns", [])),
        intersection_count=store.count,
        cv_macro_f1=cv.get("mean_fold_macro_f1"),
        development_holdout_macro_f1=holdout.get("macro_f1"),
        cv_recall_level_3=cv.get("recall_level_3"),
        cv_recall_high_or_extreme=cv.get("recall_high_or_extreme_2_3"),
        holdout_recall_high_or_extreme=holdout.get("recall_high_or_extreme_2_3"),
        extreme_alert_f1=(md.get("development_holdout_extreme_alert_metrics", {}) or {}).get("f1"),
        data_source="交通部道路交通事故 A1／A2 類明細 + OpenStreetMap 路網",
        data_period="民國 109–113 年（2020–2024）・臺北市",
        live_inference_enabled=model_service.enabled,
        notes=(
            "risk_score_0_100 為風險等級縮放值，非事故發生機率；"
            "SHAP 為統計關聯非因果。113 年為 development holdout（非一次性測試）。"
        ),
    )


# ---------- 路口查詢 ----------
@app.get("/api/intersection/nearest", response_model=NearestResponse)
def nearest_intersection(
    lat: float = Query(..., description="緯度 WGS84", ge=-90, le=90),
    lon: float = Query(..., description="經度 WGS84", ge=-180, le=180),
    max_distance_m: float | None = Query(
        None, description="吸附半徑（公尺），預設 100m"
    ),
) -> NearestResponse:
    store = get_store()
    rec = store.nearest(lat, lon, max_distance_m)
    return NearestResponse(
        matched=rec is not None,
        query={
            "lat": lat,
            "lon": lon,
            "max_distance_m": max_distance_m or settings.DEFAULT_SNAP_RADIUS_M,
        },
        intersection=IntersectionRisk(**rec) if rec else None,
    )


@app.get("/api/intersections/bbox")
def intersections_bbox(
    min_lon: float = Query(..., description="左下經度"),
    min_lat: float = Query(..., description="左下緯度"),
    max_lon: float = Query(..., description="右上經度"),
    max_lat: float = Query(..., description="右上緯度"),
    min_level: int = Query(0, ge=0, le=3, description="只回傳此等級以上的路口"),
    max_points: int = Query(2500, ge=1, le=10000),
) -> dict:
    """地圖可視範圍內的路口風險點（輕量，供前端畫圖層）。"""
    store = get_store()
    pts = store.in_bbox(min_lon, min_lat, max_lon, max_lat, min_level, max_points)
    return {"count": len(pts), "points": pts}


@app.get("/api/intersections/top", response_model=list[IntersectionRisk])
def intersections_top(n: int = Query(50, ge=1, le=200)) -> list[IntersectionRisk]:
    """全市風險最高的前 n 個路口（含 SHAP 主因子）。"""
    store = get_store()
    return [IntersectionRisk(**r) for r in store.top_risk(n)]


@app.get("/api/intersection/{osmid}", response_model=IntersectionRisk)
def intersection_by_id(osmid: int) -> IntersectionRisk:
    store = get_store()
    rec = store.get_by_osmid(osmid)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"查無此路口：osmid={osmid}")
    return IntersectionRisk(**rec)


# ---------- 路線風險 ----------
@app.post("/api/route/risk", response_model=RouteRiskResponse)
def route_risk(req: RouteRiskRequest) -> RouteRiskResponse:
    store = get_store()
    for p in req.points:
        if len(p) != 2:
            raise HTTPException(status_code=422, detail="每個座標需為 [lon, lat] 兩個數值")
    try:
        result = store.route_risk(req.points, req.snap_radius_m)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RouteRiskResponse(**result)


# ========== 第 11 週：外部 API 串接 ==========
@app.get("/api/weather/current", response_model=WeatherInfo)
def weather_current(
    lat: float = Query(..., description="緯度 WGS84"),
    lon: float = Query(..., description="經度 WGS84"),
) -> WeatherInfo:
    """查詢座標所在之最近測站天氣（無金鑰時回晴天 Fallback）。"""
    return WeatherInfo(**weather.get_weather(lat, lon))


@app.get("/api/geocode")
def geocode_lookup(
    q: str = Query(..., min_length=1, description="地址或地標（中文或英文）"),
) -> dict:
    """地址 → 經緯度。Google Geocoding 優先、Nominatim 後備（皆查無回 found=False）。

    金鑰留在伺服器端，前端僅取座標結果，不接觸金鑰。
    """
    hit = geocode.geocode(q)
    if not hit:
        return {"found": False, "query": q}
    return {
        "found": True,
        "query": q,
        "lon": hit["lon"],
        "lat": hit["lat"],
        "label": hit["label"],
        "source": hit["source"],
    }


@app.post("/api/route/plan", response_model=RoutePlanResponse)
def route_plan(req: RoutePlanRequest) -> RoutePlanResponse:
    """完整管線：解析輸入 → OSRM 路線 → 天氣 → 沿途風險 → 情境調整 → 自然語言說明。

    任一外部服務失敗皆走 Fallback，流程不中斷（以 data_quality 標示降級）。
    """
    store = get_store()

    # 1) 天氣（Demo 可用 weather_override 切換晴/雨）
    mid_lat = (req.start[1] + req.end[1]) / 2
    mid_lon = (req.start[0] + req.end[0]) / 2
    override = req.weather_override.model_dump() if req.weather_override else None
    wx = weather.get_weather(mid_lat, mid_lon, override)

    # 2) OSRM 路線（可多條替代路線）
    osrm_result = osrm.get_routes(req.start, req.end, alternatives=req.alternatives)

    # 3)+4) 每條路線計算沿途風險並做天氣情境調整
    options: list[RouteOption] = []
    for i, r in enumerate(osrm_result["routes"]):
        risk = store.route_risk(r["geometry"], req.snap_radius_m)
        adjusted = risk_adjust.adjust_intersections(risk["intersections"], wx["is_raining"])
        adjusted_hotspots = risk_adjust.adjust_intersections(risk["hotspots"], wx["is_raining"])
        options.append(
            RouteOption(
                route_index=i,
                duration_s=r["duration_s"],
                distance_m=r["distance_m"],
                route_source=osrm_result["source"],
                summary=risk["summary"],
                mean_risk_score_adjusted=risk_adjust.adjusted_route_mean(adjusted),
                hotspots=[IntersectionRisk(**h) for h in adjusted_hotspots],
                geometry=r["geometry"],
                steps=r.get("steps", []),
            )
        )

    # 5) 推薦三路線：最快 / 最安全 / 折衷
    #    最快   = 行車時間最短
    #    最安全 = 調整後平均風險最低
    #    折衷   = 時間與風險各正規化到 [0,1] 後加權（各 0.5）最小者
    fastest = min(range(len(options)), key=lambda k: options[k].duration_s)
    safest = min(range(len(options)), key=lambda k: options[k].mean_risk_score_adjusted)

    def _norm(vals: list[float]) -> list[float]:
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9:
            return [0.0] * len(vals)
        return [(v - lo) / (hi - lo) for v in vals]

    dur_n = _norm([o.duration_s for o in options])
    risk_n = _norm([o.mean_risk_score_adjusted for o in options])
    balanced = min(range(len(options)), key=lambda k: 0.5 * dur_n[k] + 0.5 * risk_n[k])

    # 6) 以「最安全路線」為主體生成自然語言說明
    safe_opt = options[safest]
    exp = explain.generate_explanation(
        safe_opt.summary.model_dump(),
        [h.model_dump() for h in safe_opt.hotspots],
        wx,
    )

    return RoutePlanResponse(
        weather=WeatherInfo(**wx),
        routes=options,
        recommended={
            "fastest_route_index": fastest,
            "safest_route_index": safest,
            "balanced_route_index": balanced,
        },
        explanation=exp["text"],
        explanation_source=exp["source"],
        data_quality=DataQuality(
            osrm=osrm_result["source"],
            weather=wx["source"],
            explanation=exp["source"],
            degraded=bool(osrm_result["degraded"] or wx["degraded"]),
        ),
    )


# ---------- 可選即時推論 ----------
@app.post("/api/predict", response_model=PredictResponse)
def predict(req: PredictRequest) -> PredictResponse:
    if not model_service.enabled:
        raise HTTPException(
            status_code=503,
            detail="即時推論未啟用。請設定 MODEL_LIVE_INFERENCE=1 與 MODEL_BUNDLE_PATH。",
        )
    try:
        out = model_service.predict(req.features)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return PredictResponse(**out)


# ---------- 靜態前端（MapLibre 地圖平台）----------
# 所有 API 路由已於上方註冊，優先比對；最後把 web/ 掛在根路徑供地圖 UI。
_WEB_DIR = BACKEND_DIR / "web"
if _WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(_WEB_DIR), html=True), name="web")
