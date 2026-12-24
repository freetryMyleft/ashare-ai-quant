"""按市场牛熊震荡状态对 strategy_lab 逐笔交易分组统计。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

STATES: tuple[str, ...] = ("bull", "bear", "neutral")


def _round2(value: float) -> float:
    """保留两位小数，并将 -0.0 规范为 0.0。"""
    rounded = round(float(value), 2)
    return 0.0 if rounded == 0.0 else rounded


def group_trades(
    trades: Iterable[Mapping[str, Any]],
    states: Mapping[str, str],
) -> dict[str, dict[str, int | float | None]]:
    """按 signal_date 对应的市场状态对逐笔交易分组并汇总绩效指标。

    Args:
        trades: strategy_lab 产出的逐笔平仓记录序列，每条记录需包含
            signal_date、net_pnl 与 return_pct 字段。
        states: ISO 日期字符串（YYYY-MM-DD）到市场状态（bull/bear/neutral）的映射。

    Returns:
        包含 bull、bear、neutral 三个键的汇总字典，每个状态包含：
        - trades: 成交笔数（int）
        - win_rate: 胜率百分数（float，空样本为 None）
        - net_pnl: 净盈亏合计，单位元（float）
        - mean_pct: 单笔平均收益率百分数（float，空样本为 None）

    Raises:
        KeyError: 交易缺少 signal_date 或 signal_date 不在 states 中。
        ValueError: states 中的状态值不属于 bull/bear/neutral。
    """
    buckets: dict[str, list[Mapping[str, Any]]] = {state: [] for state in STATES}

    for trade in trades:
        signal_date = trade["signal_date"]
        if signal_date not in states:
            raise KeyError(f"未知信号日期: {signal_date}")
        state = states[signal_date]
        if state not in buckets:
            raise ValueError(f"不支持的市场状态: {state!r} (signal_date={signal_date})")
        buckets[state].append(trade)

    summary: dict[str, dict[str, int | float | None]] = {}
    for state in STATES:
        rows = buckets[state]
        count = len(rows)
        if count == 0:
            summary[state] = {
                "trades": 0,
                "win_rate": None,
                "net_pnl": 0.0,
                "mean_pct": None,
            }
            continue

        wins = sum(1 for row in rows if float(row["return_pct"]) > 0.0)
        total_pnl = sum(float(row["net_pnl"]) for row in rows)
        total_pct = sum(float(row["return_pct"]) for row in rows)

        summary[state] = {
            "trades": count,
            "win_rate": _round2(wins / count * 100.0),
            "net_pnl": _round2(total_pnl),
            "mean_pct": _round2(total_pct / count),
        }

    return summary
