# 機車路線風險評估 — 後端 API（第 11 週：外部 API 串接）

在第 10 週後端之上，串接三個外部服務並組成完整流程：

```
起訖點 → OSRM 路線 → 氣象署天氣 → 沿途路口風險 → 天氣情境調整 → 自然語言說明
```

**核心設計：任一外部服務失敗皆走 Fallback，整條流程不中斷。**

## 外部服務與 Fallback

| 服務 | 用途 | 金鑰 | 失敗/未設金鑰時 |
|---|---|---|---|
| OSRM | 起訖點路線幾何 | 免（公開 demo）| 起訖點直線內插，標 `degraded` |
| 中央氣象署 CWA | 當前天氣（降雨）| 需自行申請 | 晴天 Fallback |
| Google Gemini | 2–3 句自然語言說明 | 需自行申請 | 規則式說明（由 SHAP 因子組句）|

> 金鑰請自行到 `opendata.cwa.gov.tw`（CWA）與 `aistudio.google.com`（Gemini）申請後填入 `.env`。
> **不填也能完整跑**，只是天氣用晴天預設、說明用規則式。

## 新增端點（相較第 10 週）

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/api/weather/current?lat=&lon=` | 最近測站天氣（含 Fallback）|
| POST | `/api/route/plan` | **完整管線**：路線＋天氣＋風險＋調整＋說明 |

`/api/route/plan` 回傳：
- `routes[]`：每條路線的風險摘要、`mean_risk_score_adjusted`（天氣調整後）、hotspots、geometry
- `recommended`：`fastest_route_index` / `safest_route_index`（第 12 週擴充為三路線 Pareto 比較）
- `weather`、`explanation`、`explanation_source`、`data_quality`（標示各服務是否降級）

## 天氣動態風險調整（誠實標註）

雨天時依各路口「歷史雨天／濕滑路面事故比例」對風險分數加權：
```
multiplier = 1 + 0.10 + 0.40 × max(雨天比, 濕滑比)
score_adjusted = min(100, score × multiplier)
```
**這是情境加權，不是讓模型以雨天重新推論**（模型為靜態歷史訓練）。報告與 UI 須如此標示。

## 啟動（PowerShell）

```powershell
py -3.13 -m pip install -r requirements.txt
py -3.13 -m uvicorn app.main:app --reload --port 8000
```

開 `http://localhost:8000/docs` 測試。用 Gemini 需另裝 `google-generativeai` 並設 `GEMINI_API_KEY`。

## 測試（免金鑰、免網路，全走 Fallback）

```powershell
py -3.13 ..\tests\smoke_test.py
```

## 交接給第 12 週

- `/api/route/plan` 已回多條路線與 fastest/safest 索引；第 12 週把這些做成「最快／最安全／折衷」三路線比較 UI 與 Risk Reduction 呈現。
- 說明語氣已鎖定關聯性（禁因果），前端可直接顯示 `explanation`。
