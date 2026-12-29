"""市场牛熊震荡状态与出货日/跟进日（SIG-04）识别模块（无未来函数）。

1) 市场宽度牛熊震荡（classify，原默认行为保持不变）：
   基于全市场站上 60 日均线的股票比例（market breadth），按交易日升序逐日判定市场状态：
   - 连续 3 日 >= 0.6：bull（牛市，目标仓位 1.0）
   - 连续 3 日 <= 0.4：bear（熊市，目标仓位 0.3）
   - 其余情况（含观察期、中间区间、缺失数据）：neutral（震荡，目标仓位 0.65）

2) 大盘出货日/跟进日状态机（SIG-04，detect_distribution_and_ftd / classify_sig04）：
   复用宽基指数/大盘日线，严格按时间升序因果推进：
   - 出货日（Distribution Day）：指数收盘跌幅 >= 0.2% 且成交量大于前一日；
   - 警戒/红灯（alert）：最近 25 个交易日内累计出货日 >= 5，禁止新开仓（allow_entry=False）；
   - 跟进日（FTD, Follow-Through Day）：警戒期内自触底最低收盘价反弹第 4–10 个交易日内，
     指数放量收涨 >= 1.5% 时解除警戒，重置出货日滑窗并恢复允许开仓（allow_entry=True）。
"""

from __future__ import annotations

from collections import deque
import math
from typing import Any, Mapping, Sequence

BULL_THRESHOLD: float = 0.6
BEAR_THRESHOLD: float = 0.4
CONFIRM_DAYS: int = 3

EXPOSURE_BY_STATE: dict[str, float] = {
    "bull": 1.0,
    "neutral": 0.65,
    "bear": 0.3,
}

# SIG-04 经典参数（固定参考值，不做网格寻优）
DIST_WINDOW_DAYS: int = 25
DIST_DROP_THRESHOLD: float = 0.002
DIST_ALERT_COUNT: int = 5
FTD_MIN_GAIN: float = 0.015
FTD_MIN_DAY: int = 4
FTD_MAX_DAY: int = 10


def _normalize_breadth(value: object) -> float | None:
    """将原始宽度值规范化为有限浮点数或 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if math.isfinite(num):
            return num
    return None


def _to_finite_pos(value: object) -> float | None:
    """将价格或成交量规范化为正有限浮点数或 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if math.isfinite(num) and num > 0.0:
            return num
    return None


def _extract_bar_field(bar: Mapping[str, Any], *keys: str) -> object:
    """按候选字段名读取 K 线值，兼容 close/close_price 等常见命名。"""
    for key in keys:
        if key in bar and bar[key] is not None:
            return bar[key]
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


def detect_distribution_and_ftd(
    bars: Sequence[Mapping[str, Any]],
    *,
    window_days: int = DIST_WINDOW_DAYS,
    drop_threshold: float = DIST_DROP_THRESHOLD,
    alert_count: int = DIST_ALERT_COUNT,
    ftd_min_gain: float = FTD_MIN_GAIN,
    ftd_min_day: int = FTD_MIN_DAY,
    ftd_max_day: int = FTD_MAX_DAY,
) -> list[dict[str, Any]]:
    """逐日识别宽基指数出货日、警戒红灯与跟进日（SIG-04），严格无未来数据。

    Args:
        bars: 按交易日升序排列的指数日线字典序列。支持字段：
            date_ms / date（可选）、close_price / close、volume / vol。
        window_days: 出货日滚动统计窗口交易日数（默认 25）。
        drop_threshold: 出货日最小收盘跌幅（默认 0.002，即 0.2%）。
        alert_count: 窗口内触发警戒的出货日数量阈值（默认 5）。
        ftd_min_gain: 跟进日最小收盘涨幅（默认 0.015，即 1.5%）。
        ftd_min_day: 跟进日距离触底日最小交易日数（默认 4）。
        ftd_max_day: 跟进日距离触底日最大交易日数（默认 10）。

    Returns:
        与输入等长的逐日状态字典列表，仅依赖当日及此前 K 线。
    """
    records: list[dict[str, Any]] = []
    dist_indices: deque[int] = deque()
    prev_close: float | None = None
    prev_vol: float | None = None
    in_alert = False
    trough_close: float | None = None
    trough_idx: int | None = None

    for idx, bar in enumerate(bars):
        date_ms = _extract_bar_field(bar, "date_ms")
        date_str = _extract_bar_field(bar, "date")
        close = _to_finite_pos(_extract_bar_field(bar, "close_price", "close"))
        vol = _to_finite_pos(_extract_bar_field(bar, "volume", "vol"))

        # 剔除超出 25 个交易日滚动窗口（含当日）的旧出货日
        while dist_indices and idx - dist_indices[0] >= window_days:
            dist_indices.popleft()

        is_dist = False
        is_ftd = False
        rally_day = 0
        daily_ret: float | None = None
        reason = "normal"

        if close is not None and vol is not None and prev_close is not None and prev_vol is not None:
            daily_ret = (close - prev_close) / prev_close
            vol_up = vol > prev_vol

            if daily_ret <= -drop_threshold and vol_up:
                is_dist = True
                dist_indices.append(idx)

            if not in_alert:
                if len(dist_indices) >= alert_count:
                    in_alert = True
                    trough_close = close
                    trough_idx = idx
                    rally_day = 0
                    reason = "distribution_alert"
            else:
                if trough_close is None or trough_idx is None or close < trough_close:
                    trough_close = close
                    trough_idx = idx
                    rally_day = 0
                else:
                    rally_day = idx - trough_idx
                    if (
                        ftd_min_day <= rally_day <= ftd_max_day
                        and daily_ret >= ftd_min_gain
                        and vol_up
                    ):
                        is_ftd = True
                        in_alert = False
                        dist_indices.clear()
                        trough_close = None
                        trough_idx = None
                        reason = "ftd_recovery"

        if in_alert and reason == "normal":
            reason = "alert_hold"

        if close is not None and vol is not None:
            prev_close = close
            prev_vol = vol

        state = "alert" if in_alert else "normal"
        records.append(
            {
                "index": idx,
                "date_ms": date_ms,
                "date": date_str,
                "is_distribution_day": is_dist,
                "distribution_count": len(dist_indices),
                "is_ftd": is_ftd,
                "rally_day": rally_day,
                "daily_return": round(daily_ret, 6) if daily_ret is not None else None,
                "state": state,
                "allow_entry": not in_alert,
                "reason": reason,
            }
        )

    return records


def classify_sig04(
    bars: Sequence[Mapping[str, Any]],
    *,
    window_days: int = DIST_WINDOW_DAYS,
    drop_threshold: float = DIST_DROP_THRESHOLD,
    alert_count: int = DIST_ALERT_COUNT,
    ftd_min_gain: float = FTD_MIN_GAIN,
    ftd_min_day: int = FTD_MIN_DAY,
    ftd_max_day: int = FTD_MAX_DAY,
) -> dict[Any, dict[str, Any]]:
    """返回按日期键映射的 SIG-04 状态表，方便前置过滤直接查表。

    键优先使用 date_ms，其次 date，均缺失时使用序号 idx。
    """
    rows = detect_distribution_and_ftd(
        bars,
        window_days=window_days,
        drop_threshold=drop_threshold,
        alert_count=alert_count,
        ftd_min_gain=ftd_min_gain,
        ftd_min_day=ftd_min_day,
        ftd_max_day=ftd_max_day,
    )
    result: dict[Any, dict[str, Any]] = {}
    for row in rows:
        key = row["date_ms"] if row["date_ms"] is not None else (
            row["date"] if row["date"] is not None else row["index"]
        )
        result[key] = row
    return result


def is_sig04_entry_allowed(
    sig04_states: Mapping[Any, Any] | None,
    *keys: Any,
    default: bool = True,
) -> bool:
    """检查给定交易日是否被 SIG-04 允许新开仓。

    兼容字典值（含 allow_entry 或 state 字段）、布尔值或字符串状态（alert/red/normal/green）。
    未传 sig04_states 或未命中键时返回 default（默认 True，保持旧行为不变）。
    """
    if not sig04_states:
        return True
    entry: Any = None
    found = False
    for key in keys:
        if key is not None and key in sig04_states:
            entry = sig04_states[key]
            found = True
            break
    if not found or entry is None:
        return default
    if isinstance(entry, bool):
        return entry
    if isinstance(entry, str):
        norm = entry.strip().lower()
        return norm not in {"alert", "red", "block", "blocked", "distribution_alert", "bear_alert"}
    if isinstance(entry, Mapping):
        if "allow_entry" in entry:
            return bool(entry["allow_entry"])
        state = str(entry.get("state") or "").strip().lower()
        return state not in {"alert", "red", "block", "blocked", "distribution_alert", "bear_alert"}
    return default
