"""最終模型資料層：載入 platform_data.json（XGB64 路口分級 + XGBoost Poisson 路段期望事故數）。

資料格式（欄位式平行陣列，索引對齊）：
    nodes: lat, lon, osmid, real(1/0), mu(期望事故數/年，real 才有), lv(0-3 或 None)
    edges: u, v(節點索引), t(秒), r(期望事故數), len(公尺)  — 有向邊
    explain: { osmid(str): [[因子, 值, 正負號(+1 升高 / -1 降低)], ...] 最多 4 }

對外提供：
    - 地圖風險點（只取 real 路口，依 lv 分級）
    - 全市排行（依 mu 期望事故數由高到低）
    - 路口明細（含 explain 主因）
    - 圖論 Dijkstra 路線規劃：邊成本 = t + λ·r（λ=0 最快 / 5 平衡 / 10 較安全）

此層取代舊的 risk_store（Random Forest 版）。
"""
from __future__ import annotations

import heapq
import json
import math
from functools import lru_cache
from typing import Optional

import numpy as np
from sklearn.neighbors import BallTree

from .config import BACKEND_DIR, settings

EARTH_RADIUS_M = 6_371_000.0
RISK_LABELS = {0: "低風險", 1: "中風險", 2: "高風險", 3: "極高風險"}

# λ（風險權重）：每一「單位期望事故數」折算成多少秒的繞路成本
LAMBDAS = {"fast": 0.0, "balanced": 5.0, "safer": 10.0}

PLATFORM_JSON = BACKEND_DIR / "data" / "platform_data.json"


def _bearing(a, b):
    """a,b = [lon,lat] → 方位角（度，0=北，順時針）。"""
    lon1, lat1, lon2, lat2 = map(math.radians, [a[0], a[1], b[0], b[1]])
    dlon = lon2 - lon1
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


class PlatformStore:
    def __init__(self, path=None):
        self.path = path or PLATFORM_JSON
        self._load()

    # ---------- 載入與建索引 ----------
    def _load(self) -> None:
        with open(self.path, encoding="utf-8") as f:
            d = json.load(f)
        self.note = d.get("note", "")
        n = d["nodes"]
        self.lat = n["lat"]
        self.lon = n["lon"]
        self.osmid = n["osmid"]
        self.real = n["real"]
        self.mu = n["mu"]
        self.lv = n["lv"]
        self.N = len(self.lat)
        self.explain = d.get("explain", {})

        # osmid → 節點索引
        self.osmid_to_idx = {int(o): i for i, o in enumerate(self.osmid)}

        # real 路口索引
        self.real_idx = [i for i in range(self.N) if self.real[i]]

        # 鄰接表（有向）：adj[u] = [(v, t, r, length), ...]
        e = d["edges"]
        eu, ev, et, er, el = e["u"], e["v"], e["t"], e["r"], e["len"]
        self.adj: list[list[tuple]] = [[] for _ in range(self.N)]
        for k in range(len(eu)):
            self.adj[eu[k]].append((ev[k], float(et[k]), float(er[k]), float(el[k])))
        self.edge_count = len(eu)

        # BallTree（haversine 需弧度，(lat, lon)）
        all_coords = np.radians([[self.lat[i], self.lon[i]] for i in range(self.N)])
        self._tree_all = BallTree(all_coords, metric="haversine")       # 全節點：路線吸附用
        real_coords = np.radians([[self.lat[i], self.lon[i]] for i in self.real_idx])
        self._tree_real = BallTree(real_coords, metric="haversine")     # real 路口：最近鄰查詢用
        self._real_lookup = np.array(self.real_idx)

    # ---------- 基本統計 ----------
    @property
    def count(self) -> int:
        return len(self.real_idx)

    def level_distribution(self) -> dict:
        out = {0: 0, 1: 0, 2: 0, 3: 0}
        for i in self.real_idx:
            out[self.lv[i]] += 1
        return out

    # ---------- 明細 ----------
    def _factors(self, osmid: int) -> list[dict]:
        raw = self.explain.get(str(int(osmid)), [])
        out = []
        for item in raw[:4]:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            label, value, sign = item[0], item[1], item[2]
            up = (sign is not None and float(sign) > 0)
            out.append({
                "label": str(label),
                "value": str(value),
                "up": up,
                "effect": "提高風險" if up else "降低風險",
            })
        return out

    def _node_record(self, i: int) -> dict:
        lv = self.lv[i]
        return {
            "osmid": int(self.osmid[i]),
            "lat": float(self.lat[i]),
            "lon": float(self.lon[i]),
            "risk_level": int(lv) if lv is not None else 0,
            "risk_label": RISK_LABELS.get(lv, "—"),
            "mu": round(float(self.mu[i]), 2) if self.mu[i] is not None else None,
        }

    def get_detail(self, osmid: int) -> Optional[dict]:
        i = self.osmid_to_idx.get(int(osmid))
        if i is None:
            return None
        rec = self._node_record(i)
        rec["factors"] = self._factors(osmid)
        return rec

    def nearest_real(self, lat: float, lon: float, radius_m: float | None = None) -> Optional[dict]:
        radius_m = radius_m if radius_m is not None else settings.DEFAULT_SNAP_RADIUS_M
        dist, idx = self._tree_real.query(np.radians([[lat, lon]]), k=1)
        dist_m = float(dist[0][0]) * EARTH_RADIUS_M
        if dist_m > radius_m:
            return None
        i = int(self._real_lookup[idx[0][0]])
        rec = self.get_detail(int(self.osmid[i]))
        rec["snap_distance_m"] = round(dist_m, 1)
        return rec

    # ---------- 地圖點 ----------
    def points_in_bbox(self, min_lon, min_lat, max_lon, max_lat,
                       min_level: int = 0, max_points: int = 2500) -> list[dict]:
        hits = []
        for i in self.real_idx:
            lo, la, lv = self.lon[i], self.lat[i], self.lv[i]
            if lv < min_level:
                continue
            if min_lon <= lo <= max_lon and min_lat <= la <= max_lat:
                hits.append(i)
        # 點太多時分層抽樣：四級各依數量比例分配名額，讓低/中/高/極高縮小時都看得到
        # （原本只保留高風險，縮小時整個台北都紅橘，視覺上誤導）
        if len(hits) > max_points:
            by_lv = {0: [], 1: [], 2: [], 3: []}
            for i in hits:
                by_lv[self.lv[i]].append(i)
            total = len(hits)
            picked = []
            for lv_val, idxs in by_lv.items():
                if not idxs:
                    continue
                quota = max(1, round(max_points * len(idxs) / total))
                if len(idxs) <= quota:
                    picked.extend(idxs)
                else:
                    # 依 mu 排序後等距取樣，保留該級內高低風險的代表性
                    idxs.sort(key=lambda i: self.mu[i], reverse=True)
                    step = len(idxs) / quota
                    picked.extend(idxs[int(k * step)] for k in range(quota))
            hits = picked
        out = []
        for i in hits:
            lv = self.lv[i]
            out.append({
                "osmid": int(self.osmid[i]),
                "lat": float(self.lat[i]),
                "lon": float(self.lon[i]),
                "risk_level": int(lv),
                "mu": round(float(self.mu[i]), 2),
                "extreme_risk_alert": bool(lv == 3),
            })
        return out

    # ---------- 排行（依 mu） ----------
    def top_by_mu(self, n: int = 20) -> list[dict]:
        order = sorted(self.real_idx, key=lambda i: self.mu[i], reverse=True)[:n]
        return [self._node_record(i) for i in order]

    # ---------- 圖論 Dijkstra ----------
    def _nearest_graph_node(self, lon: float, lat: float) -> int:
        _, idx = self._tree_all.query(np.radians([[lat, lon]]), k=1)
        return int(idx[0][0])

    def _dijkstra(self, src: int, dst: int, lam: float):
        """回傳 (path[節點索引], total_t, total_r, total_len) 或 None。成本 = t + lam*r。"""
        INF = float("inf")
        best = [INF] * self.N
        prev = [-1] * self.N
        best[src] = 0.0
        pq = [(0.0, src)]
        while pq:
            c, u = heapq.heappop(pq)
            if c > best[u]:
                continue
            if u == dst:
                break
            for (v, t, r, ln) in self.adj[u]:
                nc = c + t + lam * r
                if nc < best[v]:
                    best[v] = nc
                    prev[v] = u
                    heapq.heappush(pq, (nc, v))
        if best[dst] == INF:
            return None
        # 回溯路徑
        path = []
        u = dst
        while u != -1:
            path.append(u)
            u = prev[u]
        path.reverse()
        # 沿路累計 t / r / len
        tot_t = tot_r = tot_len = 0.0
        for a, b in zip(path[:-1], path[1:]):
            for (v, t, r, ln) in self.adj[a]:
                if v == b:
                    tot_t += t
                    tot_r += r
                    tot_len += ln
                    break
        return path, tot_t, tot_r, tot_len

    def _steps_from_path(self, coords: list[list[float]]) -> list[dict]:
        """由節點座標串產生簡易轉彎指示（無街名；供語音與進度）。"""
        if len(coords) < 2:
            return []
        steps = [{"text": "出發", "type": "depart", "location": coords[0]}]
        for k in range(1, len(coords) - 1):
            b1 = _bearing(coords[k - 1], coords[k])
            b2 = _bearing(coords[k], coords[k + 1])
            ang = (b2 - b1 + 540) % 360 - 180   # -180..180，正=右轉
            if abs(ang) < 32:
                continue
            if ang >= 100:
                text, mod = "向右急轉", "sharp right"
            elif ang >= 32:
                text, mod = "向右轉", "right"
            elif ang <= -100:
                text, mod = "向左急轉", "sharp left"
            else:
                text, mod = "向左轉", "left"
            steps.append({"text": text, "type": "turn", "modifier": mod, "location": coords[k]})
        steps.append({"text": "抵達目的地", "type": "arrive", "location": coords[-1]})
        return steps

    def _summarize(self, path: list[int], tot_t, tot_r, tot_len, rain_mult: float) -> dict:
        coords = [[float(self.lon[i]), float(self.lat[i])] for i in path]
        reals = [i for i in path if self.real[i] and self.lv[i] is not None]
        level_counts = {0: 0, 1: 0, 2: 0, 3: 0}
        for i in reals:
            level_counts[self.lv[i]] += 1
        max_level = max((self.lv[i] for i in reals), default=0)
        high_count = level_counts[2] + level_counts[3]
        extreme_count = level_counts[3]
        # 熱點：lv>=2 依 mu 由高到低（供導航前方警示與地圖標記）
        hot = sorted([i for i in reals if self.lv[i] >= 2], key=lambda i: self.mu[i], reverse=True)[:8]
        hotspots = [{
            "osmid": int(self.osmid[i]), "lat": float(self.lat[i]), "lon": float(self.lon[i]),
            "risk_level": int(self.lv[i]), "risk_label": RISK_LABELS[self.lv[i]],
            "mu": round(float(self.mu[i]), 2),
        } for i in hot]
        # 導航風險徽章用的 0–100 指標 = 沿途真實路口平均等級 /3 ×100
        avg_idx = round(100 * (sum(self.lv[i] for i in reals) / (3 * len(reals)))) if reals else 0
        sum_r = round(tot_r * rain_mult, 2)
        return {
            "geometry": coords,
            "duration_s": round(tot_t, 1),
            "distance_m": round(tot_len, 1),
            "sum_r": sum_r,
            "high_count": high_count,
            "extreme_count": extreme_count,
            "nodes_on_route": len(reals),
            "mean_risk_score_adjusted": avg_idx,
            "summary": {
                "max_risk_level": max_level,
                "max_risk_label": RISK_LABELS.get(max_level, "—"),
                "level_counts": {str(k): v for k, v in level_counts.items()},
                "intersections_on_route": len(reals),
            },
            "hotspots": hotspots,
            "steps": self._steps_from_path(coords),
            "_path_key": tuple(path),
        }

    def plan(self, start: list[float], end: list[float], rain_mult: float = 1.0) -> dict:
        """三種 λ 規劃路線（去重），回傳 routes 與角色索引。start/end = [lon, lat]。"""
        src = self._nearest_graph_node(start[0], start[1])
        dst = self._nearest_graph_node(end[0], end[1])
        if src == dst:
            raise ValueError("起訖點吸附到同一路網節點，距離過近")

        roles_order = [("fast", LAMBDAS["fast"]), ("balanced", LAMBDAS["balanced"]), ("safer", LAMBDAS["safer"])]
        routes: list[dict] = []
        key_to_idx: dict[tuple, int] = {}
        role_to_idx: dict[str, int] = {}
        for role, lam in roles_order:
            res = self._dijkstra(src, dst, lam)
            if res is None:
                continue
            path, tt, tr, tl = res
            summ = self._summarize(path, tt, tr, tl, rain_mult)
            key = summ.pop("_path_key")
            if key in key_to_idx:
                role_to_idx[role] = key_to_idx[key]
                continue
            idx = len(routes)
            summ["route_index"] = idx
            routes.append(summ)
            key_to_idx[key] = idx
            role_to_idx[role] = idx

        if not routes:
            raise ValueError("找不到連通路線（起訖點可能不在路網範圍內）")

        return {
            "routes": routes,
            "recommended": {
                "fastest_route_index": role_to_idx.get("fast", 0),
                "balanced_route_index": role_to_idx.get("balanced", role_to_idx.get("fast", 0)),
                "safest_route_index": role_to_idx.get("safer", role_to_idx.get("balanced", 0)),
            },
        }


@lru_cache(maxsize=1)
def get_pstore() -> PlatformStore:
    return PlatformStore()
