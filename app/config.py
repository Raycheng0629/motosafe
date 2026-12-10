"""設定與路徑解析。

所有可調參數都走環境變數（12-factor），預設值可直接在本機跑起來。
"""
from __future__ import annotations

import os
from pathlib import Path

# backend/ 目錄（app 的上一層）
BACKEND_DIR = Path(__file__).resolve().parents[1]


def _get_path(env_key: str, default: Path) -> Path:
    raw = os.getenv(env_key)
    return Path(raw) if raw else default


class Settings:
    """集中式設定物件。"""

    # ---- 服務資訊 ----
    APP_NAME: str = "機車路口風險評估 API"
    APP_VERSION: str = "0.1.0"  # 第 10 週：後端 API 建置

    # ---- 資料來源（離線預測表，線上查表的核心）----
    DATA_DIR: Path = _get_path("DATA_DIR", BACKEND_DIR / "data")
    PREDICTIONS_CSV: Path = _get_path(
        "PREDICTIONS_CSV", BACKEND_DIR / "data" / "intersection_risk_predictions.csv"
    )
    METADATA_JSON: Path = _get_path(
        "METADATA_JSON", BACKEND_DIR / "data" / "model_metadata.json"
    )

    # ---- 空間最近鄰 ----
    # 路口「吸附」半徑（公尺）：查詢點與最近路口超過此距離視為未命中。
    # 與資料處理組事故聚合半徑一致，預設 100m。
    DEFAULT_SNAP_RADIUS_M: float = float(os.getenv("DEFAULT_SNAP_RADIUS_M", "100"))

    # ---- 可選：即時模型推論（示範載入 model_final.pkl）----
    # 預設關閉，因為載入 152MB RandomForest 會拖慢啟動；開啟時才載入。
    MODEL_LIVE_INFERENCE: bool = os.getenv("MODEL_LIVE_INFERENCE", "0") == "1"
    MODEL_BUNDLE_PATH: Path | None = (
        Path(os.environ["MODEL_BUNDLE_PATH"]) if os.getenv("MODEL_BUNDLE_PATH") else None
    )
    # ml 套件所在的專案根目錄（即時推論需 import ml.risk_model 時使用）
    ML_PROJECT_ROOT: Path | None = (
        Path(os.environ["ML_PROJECT_ROOT"]) if os.getenv("ML_PROJECT_ROOT") else None
    )

    # ---- CORS（前端 Next.js 開發用）----
    CORS_ORIGINS: list[str] = os.getenv(
        "CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")

    # ===== 第 11 週：外部 API 串接 =====
    # 外部請求逾時（秒）
    EXTERNAL_TIMEOUT_S: float = float(os.getenv("EXTERNAL_TIMEOUT_S", "6"))

    # ---- OSRM 路線（免金鑰；可改自架）----
    OSRM_BASE_URL: str = os.getenv("OSRM_BASE_URL", "https://router.project-osrm.org")
    OSRM_PROFILE: str = os.getenv("OSRM_PROFILE", "driving")

    # ---- 中央氣象署 CWA（需自行申請授權碼）----
    CWA_API_KEY: str = os.getenv("CWA_API_KEY", "")
    CWA_BASE_URL: str = os.getenv("CWA_BASE_URL", "https://opendata.cwa.gov.tw")

    # ---- Google Geocoding（地址→經緯度；需自行申請金鑰）----
    # 未設定金鑰時自動退回 Nominatim（免金鑰，但中文門牌精度差）。
    # 金鑰只留在伺服器端，前端走 /api/geocode 代理，不外洩。
    GOOGLE_MAPS_API_KEY: str = os.getenv("GOOGLE_MAPS_API_KEY", "")
    GOOGLE_GEOCODE_URL: str = os.getenv(
        "GOOGLE_GEOCODE_URL", "https://maps.googleapis.com/maps/api/geocode/json"
    )
    NOMINATIM_URL: str = os.getenv(
        "NOMINATIM_URL", "https://nominatim.openstreetmap.org/search"
    )
    # Photon（komoot）免金鑰後備；對雲端 IP 友善，部署後優先於 Nominatim
    PHOTON_URL: str = os.getenv("PHOTON_URL", "https://photon.komoot.io/api/")
    # 查詢偏好框（台北都會區，lon/lat）：min_lon,min_lat,max_lon,max_lat
    GEOCODE_BIAS_BOX: str = os.getenv("GEOCODE_BIAS_BOX", "121.35,24.95,121.70,25.22")

    # ---- Google Gemini（需自行申請 API Key；未設定則用規則式說明）----
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")

    # ---- 天氣動態風險調整（情境加權，非模型重算）----
    RAIN_SENSITIVITY_CSV: Path = _get_path(
        "RAIN_SENSITIVITY_CSV", BACKEND_DIR / "data" / "rain_sensitivity.csv"
    )
    RAIN_BASE_UPLIFT: float = float(os.getenv("RAIN_BASE_UPLIFT", "0.10"))
    RAIN_SENSITIVITY_WEIGHT: float = float(os.getenv("RAIN_SENSITIVITY_WEIGHT", "0.40"))


settings = Settings()
