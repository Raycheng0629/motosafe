"""自然語言風險說明：規則式 Fallback（預設）＋ 可選 Google Gemini。

語氣規範（對應報告限制章節）：
- 僅用「相關 / 偏高 / 與…有關」等**關聯性**語言，禁止「因為…所以…」等因果斷定。
- SHAP 僅反映統計關聯，說明文字不得宣稱特徵「造成」事故。

預設走規則式 Fallback（不需金鑰、必定可用）；設定 GEMINI_API_KEY 後改用 Gemini，
失敗時自動退回規則式，確保流程不中斷。
"""
from __future__ import annotations

from collections import Counter

from ..config import settings

_LEVEL_WORD = {0: "低風險", 1: "中風險", 2: "高風險", 3: "極高風險"}


def _aggregate_factors(hotspots: list[dict], top_k: int = 3) -> list[str]:
    counter: Counter[str] = Counter()
    for h in hotspots:
        for f in h.get("top_factors", []):
            if f.get("label"):
                counter[f["label"]] += 1
    return [label for label, _ in counter.most_common(top_k)]


def rule_based_explanation(summary: dict, hotspots: list[dict], weather: dict) -> str:
    """不需金鑰的規則式說明（2–3 句，關聯性語氣）。"""
    n = summary.get("intersections_on_route", 0)
    high = summary.get("level_counts", {}).get("2", 0) + summary.get("level_counts", {}).get("3", 0)
    max_label = summary.get("max_risk_label", "低風險")

    s1 = f"此路線沿途行經 {n} 個路口，其中約 {high} 個屬高或極高風險，整體最高為{max_label}。"

    factors = _aggregate_factors(hotspots)
    if factors:
        s2 = "與沿途高風險路口相關的主要因素包括：" + "、".join(factors) + "（為統計關聯，非因果）。"
    else:
        s2 = "沿途各路口風險相對平均，未見特別突出的高風險路段。"

    if weather.get("is_raining"):
        s3 = "目前為雨天，沿途對濕滑較敏感的路口風險已上調，建議放慢車速、加大安全距離並注意路面。"
    else:
        s3 = "建議行經高風險路口時提高警覺、減速慢行。"

    return " ".join([s1, s2, s3])


def _gemini_explanation(summary: dict, hotspots: list[dict], weather: dict) -> str:
    """以 Gemini 生成說明；任何失敗都往外丟由呼叫端退回規則式。"""
    import google.generativeai as genai  # 需 pip install google-generativeai

    genai.configure(api_key=settings.GEMINI_API_KEY)
    model = genai.GenerativeModel(settings.GEMINI_MODEL)

    factors = _aggregate_factors(hotspots, top_k=4)
    prompt = (
        "你是機車路線安全提醒助理。請用繁體中文寫 2–3 句口語化提醒。\n"
        "嚴格要求：只用『相關、偏高、與…有關』等關聯性語氣，"
        "禁止使用『因為…所以』『導致』『造成』等因果斷定。\n"
        f"路線摘要：沿途 {summary.get('intersections_on_route')} 個路口，"
        f"最高風險為 {summary.get('max_risk_label')}，"
        f"高/極高風險路口數 "
        f"{summary.get('level_counts',{}).get('2',0)+summary.get('level_counts',{}).get('3',0)} 個。\n"
        f"相關因素：{'、'.join(factors) if factors else '無特別突出因素'}。\n"
        f"天氣：{'雨天' if weather.get('is_raining') else '晴天'}。\n"
        "請直接輸出提醒文字，不要前言。"
    )
    resp = model.generate_content(prompt)
    text = (resp.text or "").strip()
    if not text:
        raise ValueError("Gemini 回傳空字串")
    return text


def generate_explanation(summary: dict, hotspots: list[dict], weather: dict) -> dict:
    """回傳 {"text", "source": "gemini"|"rule_based", "error": str|None}。"""
    if settings.GEMINI_API_KEY:
        try:
            return {
                "text": _gemini_explanation(summary, hotspots, weather),
                "source": "gemini",
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "text": rule_based_explanation(summary, hotspots, weather),
                "source": "rule_based",
                "error": f"Gemini 失敗退回規則式：{type(exc).__name__}: {exc}",
            }
    return {
        "text": rule_based_explanation(summary, hotspots, weather),
        "source": "rule_based",
        "error": None,
    }
