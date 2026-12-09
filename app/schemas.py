"""API 輸入／輸出的 Pydantic 結構（即契約文件）。"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


# ---------- 共用 ----------
class ShapFactor(BaseModel):
    feature: str = Field(..., description="特徵英文代號")
    label: str = Field(..., description="特徵中文標籤")
    value: float = Field(..., description="該路口此特徵的實際值")
    shap_value: float = Field(..., description="SHAP 值（對目標類別模型輸出的貢獻）")
    effect: str = Field(..., description="提高／降低 之文字說明")
    target_label: str = Field(..., description="SHAP 解釋針對的風險類別")


class IntersectionRisk(BaseModel):
    osmid: int = Field(..., description="OSM 路口節點 ID")
    lat: float = Field(..., description="緯度 (WGS84)")
    lon: float = Field(..., description="經度 (WGS84)")
    street_count: Optional[int] = Field(None, description="岔路數")
    risk_level: int = Field(..., description="風險等級 0=低 1=中 2=高 3=極高（已套用 policy）")
    risk_label: str = Field(..., description="風險等級中文")
    risk_score_0_100: float = Field(..., description="風險分數 0–100（非事故發生機率）")
    extreme_risk_score: float = Field(..., description="極高風險類別機率")
    extreme_risk_alert: bool = Field(..., description="是否觸發極高風險警示")
    probabilities: dict = Field(..., description="四類別機率 {低,中,高,極高}")
    top_factors: List[ShapFactor] = Field(
        default_factory=list, description="SHAP 主要影響因子（預先計算）"
    )
    snap_distance_m: Optional[float] = Field(
        None, description="查詢點到此路口的距離（僅最近鄰查詢時回傳）"
    )
    # 天氣情境調整（僅 /api/route/plan 回傳；為情境加權，非模型重算）
    weather_multiplier: Optional[float] = Field(
        None, description="天氣風險乘數（晴天=1；雨天依歷史雨天敏感度上調）"
    )
    risk_score_adjusted: Optional[float] = Field(
        None, description="天氣情境調整後的風險分數 0–100"
    )


# ---------- /api/intersection/nearest ----------
class NearestResponse(BaseModel):
    matched: bool = Field(..., description="是否在吸附半徑內找到路口")
    query: dict = Field(..., description="原始查詢點與半徑")
    intersection: Optional[IntersectionRisk] = None


# ---------- /api/route/risk ----------
class RouteRiskRequest(BaseModel):
    points: List[List[float]] = Field(
        ...,
        description="路線座標序列，每點為 [lon, lat]（Week 11 將由 OSRM 提供）",
        min_length=1,
    )
    snap_radius_m: Optional[float] = Field(
        None, description="路口吸附半徑（公尺），預設 100m"
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "points": [[121.5425, 25.0945], [121.5440, 25.0960], [121.5455, 25.0975]],
                "snap_radius_m": 100,
            }
        }
    }


class RouteLevelSummary(BaseModel):
    intersections_on_route: int = Field(..., description="路線沿途命中的不重複路口數")
    points_unmatched: int = Field(..., description="找不到鄰近路口的查詢點數")
    max_risk_level: int = Field(..., description="沿途最高風險等級")
    max_risk_label: str
    mean_risk_score_0_100: float = Field(..., description="沿途路口平均風險分數")
    level_counts: dict = Field(..., description="各風險等級的路口數 {0,1,2,3}")
    extreme_alert_count: int = Field(..., description="觸發極高風險警示的路口數")


class RouteRiskResponse(BaseModel):
    summary: RouteLevelSummary
    hotspots: List[IntersectionRisk] = Field(
        ..., description="沿途風險最高的前幾個路口（供地圖標示與說明卡片）"
    )
    intersections: List[IntersectionRisk] = Field(
        ..., description="沿途所有命中路口（去重，依路線順序）"
    )


# ---------- /api/predict（可選即時推論）----------
class PredictRequest(BaseModel):
    features: dict = Field(..., description="單一路口的特徵字典（鍵需符合 feature_columns）")


class PredictResponse(BaseModel):
    risk_level: int
    risk_label: str
    probabilities: dict
    inference_ms: float = Field(..., description="本次推論耗時（毫秒）")


# ========== 第 11 週：外部 API 串接 ==========
class WeatherInfo(BaseModel):
    is_raining: bool
    condition: str
    precipitation_mm: Optional[float] = None
    temperature_c: Optional[float] = None
    station: Optional[str] = None
    source: str = Field(..., description="override | cwa | fallback")
    degraded: bool
    error: Optional[str] = None


class WeatherOverride(BaseModel):
    is_raining: bool
    precipitation_mm: Optional[float] = None
    temperature_c: Optional[float] = None


class RoutePlanRequest(BaseModel):
    start: List[float] = Field(..., description="起點 [lon, lat]", min_length=2, max_length=2)
    end: List[float] = Field(..., description="終點 [lon, lat]", min_length=2, max_length=2)
    alternatives: bool = Field(True, description="是否取多條替代路線")
    snap_radius_m: Optional[float] = Field(None, description="路口吸附半徑（公尺）")
    weather_override: Optional[WeatherOverride] = Field(
        None, description="Demo 晴/雨切換；設定後略過氣象署查詢"
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "start": [121.5425, 25.0945],
                "end": [121.5205, 25.0760],
                "alternatives": True,
                "weather_override": {"is_raining": True},
            }
        }
    }


class NavStep(BaseModel):
    text: str = Field(..., description="繁中轉彎指示（供跟隨導航播報）")
    type: str = Field("", description="OSRM maneuver 類型")
    modifier: str = Field("", description="OSRM maneuver 方向修飾")
    street: str = Field("", description="道路名稱")
    location: List[float] = Field(..., description="轉彎點 [lon, lat]")
    distance_m: float = Field(0.0, description="此步段長度（公尺）")
    duration_s: float = Field(0.0, description="此步段估計時間（秒）")


class RouteOption(BaseModel):
    route_index: int
    duration_s: float
    distance_m: float
    route_source: str = Field(..., description="osrm | fallback")
    summary: RouteLevelSummary
    mean_risk_score_adjusted: float = Field(..., description="天氣情境調整後的平均風險分")
    hotspots: List[IntersectionRisk]
    geometry: List[List[float]] = Field(..., description="路線座標序列 [lon,lat]")
    steps: List[NavStep] = Field(
        default_factory=list, description="逐步轉彎指示序列（供跟隨導航）"
    )


class DataQuality(BaseModel):
    osrm: str
    weather: str
    explanation: str
    degraded: bool = Field(..., description="是否有任一外部服務走 Fallback")


class RoutePlanResponse(BaseModel):
    weather: WeatherInfo
    routes: List[RouteOption]
    recommended: dict = Field(
        ..., description="{fastest_route_index, safest_route_index}（Week 12 將擴充為三路線比較）"
    )
    explanation: str = Field(..., description="自然語言安全提醒")
    explanation_source: str = Field(..., description="gemini | rule_based")
    data_quality: DataQuality


# ---------- /api/meta ----------
class MetaResponse(BaseModel):
    app: str
    version: str
    model_name: str
    risk_labels: dict
    feature_count: int
    intersection_count: int
    cv_macro_f1: Optional[float] = None
    development_holdout_macro_f1: Optional[float] = None
    cv_recall_level_3: Optional[float] = None
    cv_recall_high_or_extreme: Optional[float] = None
    holdout_recall_high_or_extreme: Optional[float] = None
    extreme_alert_f1: Optional[float] = None
    data_source: str = ""
    data_period: str = ""
    live_inference_enabled: bool
    notes: str
