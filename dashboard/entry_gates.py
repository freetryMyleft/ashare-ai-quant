"""四层入场门控纯函数模块（大盘 / 情绪 / 个股结构 / 仓位额度）。

将“好图形”和“烂环境”同屏展示，避免单一高分掩盖系统性风险：
- green：通过该层检查
- yellow：存在警示，仅宜轻仓试错或观察
- red：硬性风险灯，建议只看不买
- neutral：当前模式无法获取该层数据（如公网沙盒不读私人仓位）
"""

from __future__ import annotations

import math
from typing import Any, Mapping


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _eval_market_gate(market_overview: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(market_overview, Mapping) or not market_overview:
        return {
            "key": "market",
            "label": "大盘环境",
            "level": "neutral",
            "summary": "暂未获取大盘快照",
        }
    breadth = market_overview.get("breadth") if isinstance(market_overview.get("breadth"), Mapping) else {}
    limit_up = _to_float(market_overview.get("limit_up"))
    limit_down = _to_float(market_overview.get("limit_down"))
    median_pct = _to_float(breadth.get("median_pct"))
    up_pct = _to_float(breadth.get("up_pct"))
    direction = str(market_overview.get("direction") or "").strip()

    if limit_up is None and limit_down is None and median_pct is None and up_pct is None and not direction:
        return {
            "key": "market",
            "label": "大盘环境",
            "level": "neutral",
            "summary": "大盘宽度数据不足",
        }

    reasons: list[str] = []
    if limit_down is not None and limit_up is not None and limit_down > limit_up:
        reasons.append(f"跌停 {int(limit_down)} > 涨停 {int(limit_up)}")
    if median_pct is not None and median_pct <= -1.5:
        reasons.append(f"中位数 {median_pct:+.2f}%")
    if up_pct is not None and up_pct < 30.0:
        reasons.append(f"上涨占比 {up_pct:.1f}%")
    if reasons:
        return {
            "key": "market",
            "label": "大盘环境",
            "level": "red",
            "summary": "；".join(reasons),
        }

    warn_reasons: list[str] = []
    if median_pct is not None and median_pct < 0.0:
        warn_reasons.append(f"中位数 {median_pct:+.2f}%")
    if direction == "偏弱":
        warn_reasons.append("方向偏弱")
    if warn_reasons:
        return {
            "key": "market",
            "label": "大盘环境",
            "level": "yellow",
            "summary": "；".join(warn_reasons),
        }

    ok_parts: list[str] = []
    if direction:
        ok_parts.append(direction)
    if median_pct is not None:
        ok_parts.append(f"中位 {median_pct:+.2f}%")
    if up_pct is not None:
        ok_parts.append(f"涨 {up_pct:.1f}%")
    return {
        "key": "market",
        "label": "大盘环境",
        "level": "green",
        "summary": " · ".join(ok_parts) if ok_parts else "市场宽度健康",
    }


def _eval_sentiment_gate(market_overview: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(market_overview, Mapping) or not market_overview:
        return {
            "key": "sentiment",
            "label": "短线情绪",
            "level": "neutral",
            "summary": "暂未获取涨跌停情绪",
        }
    limit_up = _to_float(market_overview.get("limit_up"))
    break_rate = _to_float(market_overview.get("break_rate_pct"))
    if limit_up is None and break_rate is None:
        return {
            "key": "sentiment",
            "label": "短线情绪",
            "level": "neutral",
            "summary": "涨停/炸板数据不足",
        }

    red_reasons: list[str] = []
    if break_rate is not None and break_rate >= 40.0:
        red_reasons.append(f"炸板率 {break_rate:.1f}% 偏高")
    if limit_up is not None and limit_up < 25:
        red_reasons.append(f"涨停仅 {int(limit_up)} 家")
    if red_reasons:
        return {
            "key": "sentiment",
            "label": "短线情绪",
            "level": "red",
            "summary": "；".join(red_reasons),
        }

    warn_reasons: list[str] = []
    if break_rate is not None and break_rate >= 28.0:
        warn_reasons.append(f"炸板率 {break_rate:.1f}%")
    if limit_up is not None and limit_up < 45:
        warn_reasons.append(f"涨停 {int(limit_up)} 家")
    if warn_reasons:
        return {
            "key": "sentiment",
            "label": "短线情绪",
            "level": "yellow",
            "summary": "；".join(warn_reasons),
        }

    ok_parts: list[str] = []
    if limit_up is not None:
        ok_parts.append(f"涨停 {int(limit_up)} 家")
    if break_rate is not None:
        ok_parts.append(f"炸板 {break_rate:.1f}%")
    return {
        "key": "sentiment",
        "label": "短线情绪",
        "level": "green",
        "summary": " · ".join(ok_parts) if ok_parts else "接力情绪活跃",
    }


def _eval_stock_gate(pick_score: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(pick_score, Mapping) or not pick_score:
        return {
            "key": "stock",
            "label": "个股结构",
            "level": "neutral",
            "summary": "暂无策略评分",
        }
    qualified = bool(pick_score.get("qualified"))
    score = _to_float(pick_score.get("score"))
    if score is None:
        return {
            "key": "stock",
            "label": "个股结构",
            "level": "neutral",
            "summary": "缺少有效分数",
        }
    if qualified and score >= 70.0:
        return {
            "key": "stock",
            "label": "个股结构",
            "level": "green",
            "summary": f"命中策略 · {score:.1f} 分",
        }
    if score >= 50.0:
        return {
            "key": "stock",
            "label": "个股结构",
            "level": "yellow",
            "summary": f"{'命中策略' if qualified else '临近达标'} · {score:.1f} 分",
        }
    return {
        "key": "stock",
        "label": "个股结构",
        "level": "red",
        "summary": f"未达标 · {score:.1f} 分",
    }


def _eval_position_gate(
    sim_summary: Mapping[str, Any] | None,
    *,
    is_public_demo: bool = False,
) -> dict[str, str]:
    if is_public_demo or not isinstance(sim_summary, Mapping) or not sim_summary:
        return {
            "key": "position",
            "label": "仓位额度",
            "level": "neutral",
            "summary": "公网/离线模式不读取私人仓位，请自行核对仓位上限",
        }
    pos_ratio = _to_float(sim_summary.get("position_ratio"))
    if pos_ratio is None:
        return {
            "key": "position",
            "label": "仓位额度",
            "level": "neutral",
            "summary": "暂无仓位比例数据",
        }
    if pos_ratio >= 85.0:
        return {
            "key": "position",
            "label": "仓位额度",
            "level": "red",
            "summary": f"当前仓位 {pos_ratio:.1f}%，已接近满仓",
        }
    if pos_ratio >= 70.0:
        return {
            "key": "position",
            "label": "仓位额度",
            "level": "yellow",
            "summary": f"当前仓位 {pos_ratio:.1f}%，剩余空间偏紧",
        }
    return {
        "key": "position",
        "label": "仓位额度",
        "level": "green",
        "summary": f"当前仓位 {pos_ratio:.1f}%，现金缓冲充足",
    }


def evaluate_entry_gates(
    market_overview: Mapping[str, Any] | None,
    pick_score: Mapping[str, Any] | None,
    *,
    sim_summary: Mapping[str, Any] | None = None,
    is_public_demo: bool = False,
) -> dict[str, Any]:
    """综合评估四层入场门控，返回总灯态、结论原因及各层明细。"""
    gates = [
        _eval_market_gate(market_overview),
        _eval_sentiment_gate(market_overview),
        _eval_stock_gate(pick_score),
        _eval_position_gate(sim_summary, is_public_demo=is_public_demo),
    ]

    red_gates = [g for g in gates if g["level"] == "red"]
    yellow_gates = [g for g in gates if g["level"] == "yellow"]

    if red_gates:
        verdict = "block"
        verdict_label = "红灯 · 建议只看不买"
        verdict_reason = "；".join(f"{g['label']}：{g['summary']}" for g in red_gates)
    elif yellow_gates:
        verdict = "caution"
        verdict_label = "黄灯 · 仅轻仓试错"
        verdict_reason = "；".join(f"{g['label']}：{g['summary']}" for g in yellow_gates)
    else:
        verdict = "pass"
        verdict_label = "绿灯 · 通过四层门控"
        verdict_reason = "四层条件均无红黄警示，仍须配合止损位控制单笔风险。"

    return {
        "verdict": verdict,
        "verdict_label": verdict_label,
        "verdict_reason": verdict_reason,
        "gates": gates,
    }
