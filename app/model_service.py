"""可選的即時模型推論服務（示範「載入序列化模型 model_final.pkl」）。

預設關閉：載入 152MB RandomForest 會拖慢啟動，且線上服務以離線預測查表為主。
開啟方式（環境變數）：
    MODEL_LIVE_INFERENCE=1
    MODEL_BUNDLE_PATH=.../ml/artifacts/run_20260726_235652/model_final.pkl
    ML_PROJECT_ROOT=.../畢專資料處理_train   （需能 import ml.risk_model）

說明：此端點不含 SHAP（即時算 SHAP 會超過 100ms；SHAP 走離線預先計算）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np

from .config import settings
from .risk_store import RISK_LABELS


class ModelService:
    def __init__(self) -> None:
        self._bundle = None
        self._feature_columns: list[str] | None = None
        self._loaded = False
        self._error: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return settings.MODEL_LIVE_INFERENCE

    @property
    def ready(self) -> bool:
        return self._loaded

    @property
    def error(self) -> Optional[str]:
        return self._error

    def load(self) -> None:
        """延遲載入模型 bundle。失敗時記錄錯誤，不讓整個服務崩潰。"""
        if self._loaded or not self.enabled:
            return
        try:
            if settings.ML_PROJECT_ROOT and str(settings.ML_PROJECT_ROOT) not in sys.path:
                sys.path.append(str(settings.ML_PROJECT_ROOT))
            import joblib  # noqa: F401

            path = settings.MODEL_BUNDLE_PATH
            if path is None or not Path(path).exists():
                raise FileNotFoundError(
                    f"找不到模型檔，請設定 MODEL_BUNDLE_PATH（目前：{path}）"
                )
            bundle = joblib.load(path)
            self._bundle = bundle
            self._feature_columns = list(bundle["feature_columns"])
            self._loaded = True
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"

    def predict(self, features: dict) -> dict:
        """對單一特徵字典做即時推論，回傳風險等級、機率與耗時。"""
        if not self.enabled:
            raise RuntimeError("即時推論未啟用（設定 MODEL_LIVE_INFERENCE=1 以開啟）。")
        if not self._loaded:
            self.load()
        if not self._loaded:
            raise RuntimeError(f"模型載入失敗：{self._error}")

        import pandas as pd

        row = {c: float(features.get(c, 0.0)) for c in self._feature_columns}
        X = pd.DataFrame([row], columns=self._feature_columns)

        model = self._bundle["model"]
        t0 = time.perf_counter()
        proba = model.predict_proba(X)[0]
        level = int(np.argmax(proba))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        return {
            "risk_level": level,
            "risk_label": RISK_LABELS.get(level, str(level)),
            "probabilities": {
                "低": round(float(proba[0]), 4),
                "中": round(float(proba[1]), 4),
                "高": round(float(proba[2]), 4),
                "極高": round(float(proba[3]), 4),
            },
            "inference_ms": round(elapsed_ms, 2),
        }


model_service = ModelService()
