"""市场牛熊震荡状态识别模块（无未来函数）。

基于全市场站上 60 日均线的股票比例（market breadth），按交易日升序逐日判定市场状态：
- 连续 3 日 >= 0.6：bull（牛市，目标仓位 1.0）
- 连续 3 日 <= 0.4：bear（熊市，目标仓位 0.3）
- 其余情况（含观察期、中间区间、缺失数据）：neutral（震荡，目标仓位 0.65）
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

BULL_THRESHOLD: float = 0.6
BEAR_THRESHOLD: float = 0.4
CONFIRM_DAYS: int = 3

EXPOSURE_BY_STATE: dict[str, float] = {
    "bull": 1.0,
    "neutral": 0.65,
    "bear": 0.3,
}


def _normalize_breadth(value: object) -> float | None:
    """将原始宽度值规范化为有限浮点数或 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if math.isfinite(num):
            return num
    return None


def classify(
    dates: Sequence[int],
    breadth: Mapping[int, float | None],
) -> dict[int, dict[str, str | float | None]]:
    """按交易日升序识别全市场牛熊震荡状态，严格不使用未来数据。

    Args:
        dates: 升序排列的交易日时间戳（毫秒整数）列表。
        breadth: 交易日时间戳到全市场站上 60 日均线比例（0~1 或 None）的映射。

    Returns:
        按日期映射的结果字典，每日包含 state、exposure 与 breadth。
    """
    result: dict[int, dict[str, str | float | None]] = {}
    bull_streak = 0
    bear_streak = 0

    for ms in dates:
        val = _normalize_breadth(breadth.get(ms))

        if val is None:
            bull_streak = 0
            bear_streak = 0
            state = "neutral"
        elif val >= BULL_THRESHOLD:
            bull_streak += 1
            bear_streak = 0
            state = "bull" if bull_streak >= CONFIRM_DAYS else "neutral"
        elif val <= BEAR_THRESHOLD:
            bear_streak += 1
            bull_streak = 0
            state = "bear" if bear_streak >= CONFIRM_DAYS else "neutral"
        else:
            bull_streak = 0
            bear_streak = 0
            state = "neutral"

        result[ms] = {
            "state": state,
            "exposure": EXPOSURE_BY_STATE[state],
            "breadth": val,
        }

    return result
