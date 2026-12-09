"""風險資料層：載入離線預測表，提供查表與空間最近鄰查詢。

設計：離線預測、線上查表。
10,393 個路口的風險等級、四類機率與 SHAP 主因子已由 ml/predict.py 離線算好，
本層只負責載入、建索引與查詢，故單次查詢延遲遠低於 100ms。
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from typing import Optional

import numpy as np
import pandas as pd
from sklearn.neighbors import BallTree

from .config import settings

EARTH_RADIUS_M = 6_371_000.0

RISK_LABELS = {0: "低風險", 1: "中風險", 2: "高風險", 3: "極高風險"}


def _parse_shap(raw: str) -> list[dict]:
    """把 CSV 內的 top_shap_factors JSON 字串轉成前端可用的因子清單。"""
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        items = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    for it in items:
        out.append(
            {
                "feature": it.get("feature", ""),
                "label": it.get("label", ""),
                "value": float(it.get("value", 0.0)),
                "shap_value": float(it.get("shap_value", 0.0)),
                "effect": it.get("effect", ""),
                "target_label": it.get("target_label", ""),
            }
        )
    return out


class RiskStore:
    """記憶體內的路口風險索引。"""

    def __init__(self, predictions_csv=None):
        self.path = predictions_csv or settings.PREDICTIONS_CSV
        self._df: Optional[pd.DataFrame] = None
        self._by_osmid: dict[int, dict] = {}
        self._tree: Optional[BallTree] = None
        self._tree_osmids: np.ndarray | None = None
        self.load()

    # ---------- 載入與建索引 ----------
    def load(self) -> None:
        df = pd.read_csv(self.path, encoding="utf-8-sig", low_memory=False)
        # 只保留有座標的路口（預測表內均有 x/y）
        df = df.dropna(subset=["x", "y"]).reset_index(drop=True)
        self._df = df

        records = {}
        for row in df.itertuples(index=False):
            rec = self._row_to_record(row)
            records[rec["osmid"]] = rec
        self._by_osmid = records

        # BallTree（haversine 需弧度，順序為 (lat, lon)）
        coords = np.radians(df[["y", "x"]].to_numpy(dtype=float))
        self._tree = BallTree(coords, metric="haversine")
        self._tree_osmids = df["osmid"].to_numpy()

    def _row_to_record(self, row) -> dict:
        level = int(getattr(row, "policy_risk_level"))
        return {
            "osmid": int(getattr(row, "osmid")),
            "lat": float(getattr(row, "y")),
            "lon": float(getattr(row, "x")),
            "street_count": (
                int(getattr(row, "street_count"))
                if not pd.isna(getattr(row, "street_count", np.nan))
                else None
            ),
            "risk_level": level,
            "risk_label": RISK_LABELS.get(level, str(level)),
            "risk_score_0_100": round(float(getattr(row, "model_risk_score_0_100")), 2),
            "extreme_risk_score": round(float(getattr(row, "extreme_risk_score")), 4),
            "extreme_risk_alert": bool(getattr(row, "extreme_risk_alert")),
            "probabilities": {
                "低": round(float(getattr(row, "proba_0_low")), 4),
                "中": round(float(getattr(row, "proba_1_mid")), 4),
                "高": round(float(getattr(row, "proba_2_high")), 4),
                "極高": round(float(getattr(row, "proba_3_extreme")), 4),
            },
            "top_factors": _parse_shap(getattr(row, "top_shap_factors", "")),
        }

    # ---------- 查詢 ----------
    @property
    def count(self) -> int:
        return len(self._by_osmid)

    def get_by_osmid(self, osmid: int) -> Optional[dict]:
        return self._by_osmid.get(int(osmid))

    def nearest(self, lat: float, lon: float, radius_m: float | None = None) -> Optional[dict]:
        """回傳半徑內最近的路口風險；超出半徑回 None。"""
        radius_m = radius_m if radius_m is not None else settings.DEFAULT_SNAP_RADIUS_M
        q = np.radians([[lat, lon]])
        dist, idx = self._tree.query(q, k=1)
        dist_m = float(dist[0][0]) * EARTH_RADIUS_M
        if dist_m > radius_m:
            return None
        osmid = int(self._tree_osmids[idx[0][0]])
        rec = dict(self._by_osmid[osmid])
        rec["snap_distance_m"] = round(dist_m, 1)
        return rec

    def in_bbox(
        self,
        min_lon: float,
        min_lat: float,
        max_lon: float,
        max_lat: float,
        min_level: int = 0,
        max_points: int = 2500,
    ) -> list[dict]:
        """回傳地圖框（bounding box）內的路口輕量風險點，供前端畫圖層。

        點過多時，優先保留高風險路口（依 risk_level、score 排序後截斷）。
        """
        df = self._df
        m = (
            (df["x"] >= min_lon)
            & (df["x"] <= max_lon)
            & (df["y"] >= min_lat)
            & (df["y"] <= max_lat)
            & (df["policy_risk_level"] >= min_level)
        )
        sub = df[m]
        if len(sub) > max_points:
            sub = sub.sort_values(
                ["policy_risk_level", "model_risk_score_0_100"], ascending=False
            ).head(max_points)
        out = []
        for row in sub.itertuples(index=False):
            lvl = int(getattr(row, "policy_risk_level"))
            out.append(
                {
                    "osmid": int(getattr(row, "osmid")),
                    "lat": float(getattr(row, "y")),
                    "lon": float(getattr(row, "x")),
                    "risk_level": lvl,
                    "risk_score_0_100": round(float(getattr(row, "model_risk_score_0_100")), 1),
                    "extreme_risk_alert": bool(getattr(row, "extreme_risk_alert")),
                }
            )
        return out

    def top_risk(self, n: int = 50) -> list[dict]:
        """全市風險最高的前 n 個路口（含 SHAP 主因子），供探索模式熱點清單。"""
        df = self._df.sort_values(
            ["policy_risk_level", "model_risk_score_0_100"], ascending=False
        ).head(n)
        return [self._by_osmid[int(o)] for o in df["osmid"].to_numpy()]

    def route_risk(self, points: list[list[float]], radius_m: float | None = None) -> dict:
        """把路線座標序列吸附到沿途路口，計算路線層級風險摘要。

        points: [[lon, lat], ...]（與 GeoJSON／OSRM 幾何一致）
        """
        radius_m = radius_m if radius_m is not None else settings.DEFAULT_SNAP_RADIUS_M
        if not points:
            raise ValueError("points 不可為空")

        q = np.radians([[p[1], p[0]] for p in points])  # 轉成 (lat, lon)
        dist, idx = self._tree.query(q, k=1)

        ordered: list[dict] = []
        seen: set[int] = set()
        unmatched = 0
        for i in range(len(points)):
            dist_m = float(dist[i][0]) * EARTH_RADIUS_M
            if dist_m > radius_m:
                unmatched += 1
                continue
            osmid = int(self._tree_osmids[idx[i][0]])
            if osmid in seen:
                continue
            seen.add(osmid)
            rec = dict(self._by_osmid[osmid])
            rec["snap_distance_m"] = round(dist_m, 1)
            ordered.append(rec)

        level_counts = {0: 0, 1: 0, 2: 0, 3: 0}
        for r in ordered:
            level_counts[r["risk_level"]] += 1
        scores = [r["risk_score_0_100"] for r in ordered]
        max_level = max((r["risk_level"] for r in ordered), default=0)
        extreme_alerts = sum(1 for r in ordered if r["extreme_risk_alert"])

        hotspots = sorted(
            ordered, key=lambda r: (r["risk_level"], r["risk_score_0_100"]), reverse=True
        )[:5]

        return {
            "summary": {
                "intersections_on_route": len(ordered),
                "points_unmatched": unmatched,
                "max_risk_level": max_level,
                "max_risk_label": RISK_LABELS.get(max_level, str(max_level)),
                "mean_risk_score_0_100": round(float(np.mean(scores)), 2) if scores else 0.0,
                "level_counts": {str(k): v for k, v in level_counts.items()},
                "extreme_alert_count": extreme_alerts,
            },
            "hotspots": hotspots,
            "intersections": ordered,
        }


@lru_cache(maxsize=1)
def get_store() -> RiskStore:
    """單例：整個行程只載入一次預測表。"""
    return RiskStore()
