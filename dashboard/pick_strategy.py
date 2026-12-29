"""A 股已完成前复权日线形态评估纯函数（无网络、无模型、无未来数据）。

仅提供两个核心形态：
- breakout：上升趋势中的放量突破（拒绝追高与大幅跳空）
- pullback：上升趋势中的缩量回踩支撑（右侧条件触发，拒绝接飞刀）
"""

from __future__ import annotations

import math
import re
from statistics import mean
from typing import Any, Sequence

MIN_BARS = 30
REQUIRED_BAR_FIELDS = (
    "date_ms",
    "open_price",
    "close_price",
    "high_price",
    "low_price",
    "volume",
)

# 排除 ST / *ST / S*ST / SST / 退市 / PT 标的
_EXCLUDED_NAME_RE = re.compile(r"(?:^|\s)(?:\*?ST|S\*?ST|PT)|退市|退$", re.IGNORECASE)

# 异常量价与过热阈值
_MAX_SINGLE_DAY_CHANGE_RATIO = 0.22  # 单日涨跌幅超过 22% 视为极端异常或异动过热
_MAX_SINGLE_DAY_RANGE_RATIO = 0.25   # 单日振幅超过 25% 视为异常波动
_MAX_5D_RETURN_RATIO = 0.18          # 近 5 日累计涨幅超过 18% 视为短期过热
_MAX_MA20_BIAS_RATIO = 0.12          # 相对 MA20 乖离超过 12% 视为过热追高风险
_MIN_STOP_RISK_RATIO = 0.025         # 止损距离过窄易被正常波动反复扫出
_MAX_STOP_RISK_RATIO = 0.095         # 单笔结构止损距离上限（超过则风险过大放弃）


def _to_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if not math.isfinite(val):
        return None
    return val


def _is_excluded_name(name: str) -> bool:
    cleaned = name.strip()
    if not cleaned:
        return True
    upper = cleaned.upper().replace(" ", "")
    if "ST" in upper and (
        upper.startswith("ST")
        or upper.startswith("*ST")
        or upper.startswith("SST")
        or upper.startswith("S*ST")
    ):
        return True
    return bool(_EXCLUDED_NAME_RE.search(cleaned))


def parse_history(bars: Any) -> list[dict[str, float]] | None:
    """严格校验已完成前复权日线序列：按 date_ms 升序、量价有效且无坏点。"""
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)):
        return None
    if len(bars) < MIN_BARS:
        return None

    cleaned: list[dict[str, float]] = []
    prev_date: float | None = None

    for raw in bars:
        if not isinstance(raw, dict):
            return None
        row: dict[str, float] = {}
        for field in REQUIRED_BAR_FIELDS:
            num = _to_finite_float(raw.get(field))
            if num is None:
                return None
            row[field] = num

        date_ms = row["date_ms"]
        o = row["open_price"]
        c = row["close_price"]
        h = row["high_price"]
        l = row["low_price"]
        v = row["volume"]

        if date_ms <= 0:
            return None
        if prev_date is not None and date_ms <= prev_date:
            return None
        prev_date = date_ms

        if o <= 0 or c <= 0 or h <= 0 or l <= 0:
            return None
        if v < 0:
            return None
        if h < max(o, c) or l > min(o, c) or h < l:
            return None

        cleaned.append(row)

    return cleaned


def _parse_and_validate_bars(bars: Any) -> list[dict[str, float]] | None:
    cleaned = parse_history(bars)
    if not cleaned:
        return None
    # 校验近期量价有效性（最近 20 根不允许出现停牌零量、极端异常涨跌幅或一字僵死）
    recent = cleaned[-20:]
    recent_vols = [b["volume"] for b in recent]
    if recent_vols[-1] <= 0:
        return None
    if sum(1 for v in recent_vols if v <= 0) > 1:
        return None

    for idx in range(max(1, len(cleaned) - 20), len(cleaned)):
        prev_c = cleaned[idx - 1]["close_price"]
        cur = cleaned[idx]
        day_change = abs(cur["close_price"] - prev_c) / prev_c
        day_range = (cur["high_price"] - cur["low_price"]) / prev_c
        if day_change > _MAX_SINGLE_DAY_CHANGE_RATIO or day_range > _MAX_SINGLE_DAY_RANGE_RATIO:
            return None

    # 最后一根不能是一字板（无流动性博弈空间）
    last = cleaned[-1]
    if math.isclose(last["high_price"], last["low_price"], rel_tol=1e-9, abs_tol=1e-9):
        return None

    return cleaned


def _sma(values: Sequence[float], window: int) -> float:
    return mean(values[-window:])


def _atr(bars: Sequence[dict[str, float]], period: int = 14) -> float:
    """计算基于历史已完成日线的平均真实波幅 ATR。"""
    trs: list[float] = []
    start = max(1, len(bars) - period)
    for i in range(start, len(bars)):
        cur = bars[i]
        prev_c = bars[i - 1]["close_price"]
        tr = max(
            cur["high_price"] - cur["low_price"],
            abs(cur["high_price"] - prev_c),
            abs(cur["low_price"] - prev_c),
        )
        trs.append(tr)
    return mean(trs) if trs else 0.0


def _round_price(value: float) -> float:
    return round(float(value), 2)


def _clamp_score(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 1)


def _evaluate_breakout(
    code: str,
    name: str,
    bars: list[dict[str, float]],
    *,
    ma10: float,
    ma20: float,
    ma20_prev5: float,
    atr14: float,
    vol_ma20: float,
) -> dict[str, Any] | None:
    last = bars[-1]
    prev = bars[-2]
    close = last["close_price"]
    open_p = last["open_price"]
    high = last["high_price"]
    low = last["low_price"]
    vol = last["volume"]

    # 1. 上升趋势与阳线确认
    if not (close > open_p and close > ma20 and ma10 >= ma20 * 0.995 and ma20 > ma20_prev5):
        return None

    # 2. 平台结构：取前 20 根（不含当日）的高点与箱体紧凑度
    lookback = bars[-21:-1]
    pivot_high = max(b["high_price"] for b in lookback)
    pivot_low = min(b["low_price"] for b in lookback)
    box_amplitude = (pivot_high - pivot_low) / pivot_low
    if box_amplitude > 0.25:
        return None

    # 有效站上平台高点，但不追高（离平台高点不超过 5%）
    if close <= pivot_high * 1.001:
        return None
    extension_above_pivot = (close - pivot_high) / pivot_high
    if extension_above_pivot > 0.05:
        return None

    # 3. 跳空放弃：不接受大幅向上跳空远离前高/平台
    if open_p > pivot_high * 1.02:
        return None
    if low > prev["high_price"] * 1.012:
        return None

    # 4. 放量确认与 K 线质量（排除天量滞涨与长上影）
    vol_ratio = vol / vol_ma20
    if vol_ratio < 1.5 or vol_ratio > 6.0:
        return None
    bar_range = high - low
    close_pos = (close - low) / bar_range if bar_range > 0 else 0.0
    if close_pos < 0.55:
        return None

    # 5. 计算条件触发价与结构+波动止损位
    # 触发价设在当前收盘上方微小确认位，避免追高
    entry = _round_price(max(close, high * 0.998) * 1.002)
    # 结构支撑：取突破日低点与平台低点/MA20 的较高者，再结合 ATR14 留出波动缓冲
    recent_struct_low = min(b["low_price"] for b in bars[-5:])
    struct_support = max(recent_struct_low, ma20 * 0.99)
    raw_stop = min(struct_support - 0.35 * atr14, entry - 1.35 * atr14)
    stop = _round_price(raw_stop)

    if not (entry > stop > 0):
        return None
    risk_ratio = (entry - stop) / entry
    if risk_ratio < _MIN_STOP_RISK_RATIO or risk_ratio > _MAX_STOP_RISK_RATIO:
        return None

    # 6. 结构综合评分（非胜率预测）
    ma20_slope = (ma20 - ma20_prev5) / ma20_prev5
    score = 62.0
    score += min(12.0, (vol_ratio - 1.5) * 6.0)
    score += min(10.0, max(0.0, (0.05 - extension_above_pivot) * 200.0))
    score += min(8.0, max(0.0, (close_pos - 0.55) * 18.0))
    score += min(8.0, max(0.0, ma20_slope * 400.0))
    if len(bars) >= 60:
        ma60 = _sma([b["close_price"] for b in bars], 60)
        if close > ma60 and ma20 >= ma60:
            score += 4.0

    reason = (
        f"处于MA20上行趋势，当日放量（约为20日均量的{vol_ratio:.2f}倍）阳线站上近20日平台高点{pivot_high:.2f}，"
        f"收盘位于当日振幅上部且未远离平台；止损结合近期结构低点、MA20与14日ATR波动缓冲测算。"
        "局限：仅依据历史已完成前复权日线量价结构，未纳入基本面、资金面与大盘环境，不代表未来表现或任何胜率承诺。"
    )
    timing = (
        f"条件触发观察：等待价格在触发价{entry:.2f}附近企稳确认，严格不追高；"
        f"若次日出现明显高开或向上跳空远离{entry:.2f}，直接放弃本次信号。"
    )
    invalidation = (
        f"若有效跌破结构止损位{stop:.2f}（对应距触发价风险约{risk_ratio * 100:.1f}%），"
        "或放量跌回突破平台与MA20下方，说明突破结构失效，应立即作废原计划。"
    )

    target = _round_price(entry + 2.0 * (entry - stop))

    return {
        "code": code,
        "name": name,
        "strategy": "breakout",
        "price": _round_price(close),
        "entry": float(entry),
        "stop": float(stop),
        "target": float(target),
        "score": _clamp_score(score),
        "reason": reason,
        "timing": timing,
        "invalidation": invalidation,
    }


def _has_pullback_stop_fall(bar: dict[str, float], day_ret: float) -> bool:
    """回踩当日止跌确认：收阳，或长下影探底回升且跌幅不深于 -1%。"""
    open_p = bar["open_price"]
    close = bar["close_price"]
    high = bar["high_price"]
    low = bar["low_price"]
    if close >= open_p:
        return True
    bar_range = high - low
    if bar_range <= 0:
        return False
    lower_shadow = min(open_p, close) - low
    return (
        lower_shadow >= 0.45 * bar_range
        and (close - low) / bar_range >= 0.55
        and day_ret >= -0.01
    )


def _evaluate_pullback(
    code: str,
    name: str,
    bars: list[dict[str, float]],
    *,
    ma10: float,
    ma20: float,
    ma20_prev5: float,
    atr14: float,
    vol_ma20: float,
) -> dict[str, Any] | None:
    last = bars[-1]
    prev = bars[-2]
    close = last["close_price"]
    high = last["high_price"]
    low = last["low_price"]
    vol = last["volume"]

    # 1. 明确上升趋势前提
    if not (ma10 > ma20 and ma20 > ma20_prev5):
        return None
    # 收盘未有效跌破 MA20 支撑
    if close < ma20 * 0.99:
        return None

    # 2. 近 20 日内有过阶段高点，且当前处于温和回撤区间（3% ~ 12%）
    recent_window = bars[-20:]
    recent_high = max(b["high_price"] for b in recent_window[:-1])
    pullback_depth = (recent_high - close) / recent_high
    if pullback_depth < 0.03 or pullback_depth > 0.12:
        return None

    # 3. 精准回踩 MA10 / MA20 支撑区域
    touched_support = (low <= ma10 * 1.015) or (low <= ma20 * 1.02)
    if not touched_support:
        return None

    # 4. 缩量止跌：当日量能萎缩至 20 日均量 80% 以内，且不能放量长阴杀跌
    vol_ratio = vol / vol_ma20
    if vol_ratio > 0.80:
        return None
    day_ret = (close - prev["close_price"]) / prev["close_price"]
    if day_ret < -0.035:
        return None
    # 当日无大幅向上跳空追高
    if last["open_price"] > prev["high_price"] * 1.02:
        return None
    # 当日止跌确认：收阳或长下影探底回升（且跌幅不深于 -1%）
    if not _has_pullback_stop_fall(last, day_ret):
        return None

    # 5. 条件触发价与结构+波动止损位
    # 右侧条件触发：突破回踩日高点略上方确认止跌转强，避免左侧接飞刀
    entry = _round_price(high * 1.003)
    if entry > recent_high * 1.01:
        return None
    # 结构止损：取近 5 日低点与 MA20 较低者下方留出 ATR14 波动缓冲
    pullback_low = min(b["low_price"] for b in bars[-5:])
    struct_floor = min(pullback_low, ma20)
    raw_stop = min(struct_floor - 0.5 * atr14, entry - 1.25 * atr14)
    stop = _round_price(raw_stop)

    if not (entry > stop > 0):
        return None
    risk_ratio = (entry - stop) / entry
    if risk_ratio < _MIN_STOP_RISK_RATIO or risk_ratio > _MAX_STOP_RISK_RATIO:
        return None

    # 6. 结构综合评分（非胜率预测）
    ma20_slope = (ma20 - ma20_prev5) / ma20_prev5
    score = 60.0
    score += min(14.0, max(0.0, (0.80 - vol_ratio) * 35.0))
    score += min(10.0, max(0.0, (0.095 - risk_ratio) * 140.0))
    score += min(8.0, max(0.0, ma20_slope * 400.0))
    if close >= last["open_price"]:
        score += 4.0
    if len(bars) >= 60:
        ma60 = _sma([b["close_price"] for b in bars], 60)
        if close > ma60 and ma20 >= ma60:
            score += 4.0

    reason = (
        f"处于MA10/MA20多头趋势，自近20日高点{recent_high:.2f}温和回撤{pullback_depth * 100:.1f}%至均线支撑区，"
        f"当日明显缩量（约为20日均量的{vol_ratio:.2f}倍）、未有效跌破MA20并出现收阳/长下影止跌确认；"
        "止损结合回踩结构低点与14日ATR波动缓冲测算。"
        "局限：仅依据历史已完成前复权日线量价结构，未纳入基本面、板块联动与大盘情绪，不构成未来表现或胜率承诺。"
    )
    timing = (
        f"右侧条件触发：等待价格向上越过触发价{entry:.2f}确认止跌转强，不提前盲接、不追高；"
        f"若次日大幅高开或跳空越过{entry:.2f}则放弃本次机会。"
    )
    invalidation = (
        f"若有效跌破结构止损位{stop:.2f}（对应距触发价风险约{risk_ratio * 100:.1f}%），"
        "或出现放量跌破MA20支撑的破位走势，回踩逻辑即刻失效。"
    )

    target = _round_price(entry + 2.0 * (entry - stop))

    return {
        "code": code,
        "name": name,
        "strategy": "pullback",
        "price": _round_price(close),
        "entry": float(entry),
        "stop": float(stop),
        "target": float(target),
        "score": _clamp_score(score),
        "reason": reason,
        "timing": timing,
        "invalidation": invalidation,
    }


def evaluate(code: str, name: str, bars: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """评估已完成前复权日线是否符合趋势放量突破或趋势缩量回踩形态。

    参数:
        code: 标的代码（如 '600519.SH'）
        name: 标的名称（自动排除 ST / *ST / 退市等）
        bars: 按 date_ms 升序排列的已完成前复权日线列表（最少 30 根）
    返回:
        命中时返回包含 code/name/strategy/price/entry/stop/score/reason/timing/invalidation 的字典，
        否则返回 None。
    """
    if not isinstance(code, str) or not isinstance(name, str):
        return None
    clean_code = code.strip()
    clean_name = name.strip()
    if not clean_code or _is_excluded_name(clean_name):
        return None

    valid_bars = _parse_and_validate_bars(bars)
    if valid_bars is None:
        return None

    closes = [b["close_price"] for b in valid_bars]
    vols = [b["volume"] for b in valid_bars]

    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma20_prev5 = _sma(closes[:-5], 20)
    atr14 = _atr(valid_bars, 14)

    # 均量取前 20 日（不含当日），避免当日异常放量扭曲基准
    vol_ma20 = _sma(vols[:-1], 20)
    if vol_ma20 <= 0 or atr14 <= 0:
        return None

    # 过热过滤：近 5 日累计涨幅过大或相对 MA20 乖离过高直接排除
    close_now = closes[-1]
    close_5d_ago = closes[-6]
    ret_5d = (close_now - close_5d_ago) / close_5d_ago
    ma20_bias = (close_now - ma20) / ma20
    if ret_5d > _MAX_5D_RETURN_RATIO or ma20_bias > _MAX_MA20_BIAS_RATIO:
        return None

    # 优先评估趋势放量突破，再评估趋势缩量回踩
    breakout_res = _evaluate_breakout(
        clean_code,
        clean_name,
        valid_bars,
        ma10=ma10,
        ma20=ma20,
        ma20_prev5=ma20_prev5,
        atr14=atr14,
        vol_ma20=vol_ma20,
    )
    if breakout_res is not None:
        return breakout_res

    return _evaluate_pullback(
        clean_code,
        clean_name,
        valid_bars,
        ma10=ma10,
        ma20=ma20,
        ma20_prev5=ma20_prev5,
        atr14=atr14,
        vol_ma20=vol_ma20,
    )


def score_stock(code: str, name: str, bars: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """对任意股票进行策略结构打分，命中返回 60~100 分及计划，未命中返回 0~59 分与诊断原因。"""
    clean_code = str(code or "").strip().upper()
    clean_name = str(name or clean_code).strip() or clean_code

    matched = evaluate(clean_code, clean_name, bars)
    if matched is not None:
        return {"qualified": True, "reasons": [], **matched}

    if _is_excluded_name(clean_name):
        return {
            "qualified": False,
            "code": clean_code,
            "name": clean_name,
            "strategy": None,
            "price": None,
            "entry": None,
            "stop": None,
            "target": None,
            "score": 0.0,
            "reasons": ["标的名称含 ST / 退市 / PT 风险标识，策略自动排除"],
            "reason": "标的名称含 ST / 退市 / PT 风险标识，策略自动排除。",
        }

    cleaned = parse_history(bars)
    if not cleaned:
        return {
            "qualified": False,
            "code": clean_code,
            "name": clean_name,
            "strategy": None,
            "price": None,
            "entry": None,
            "stop": None,
            "target": None,
            "score": 0.0,
            "reasons": ["有效前复权日线不足 30 根或存在停牌/异常数据"],
            "reason": "有效前复权日线不足 30 根或存在停牌/异常数据，无法完成策略评分。",
        }

    closes = [b["close_price"] for b in cleaned]
    vols = [b["volume"] for b in cleaned]
    close_now = closes[-1]
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma20_prev5 = _sma(closes[:-5], 20)
    atr14 = _atr(cleaned, 14)
    vol_ma20 = _sma(vols[:-1], 20)

    def _clamp(val: float, lo: float, hi: float) -> float:
        return max(lo, min(hi, val))

    def _lerp(val: float, x0: float, x1: float, y0: float, y1: float) -> float:
        if x1 == x0:
            return y0
        ratio = _clamp((val - x0) / (x1 - x0), 0.0, 1.0)
        return y0 + (y1 - y0) * ratio

    score = 7.0
    reasons: list[str] = []
    breakdown: list[dict[str, Any]] = []

    low_20d = min(b["low_price"] for b in cleaned[-20:])
    dist_low_20d = (close_now - low_20d) / low_20d if low_20d > 0 else 0.0
    ma10_vs_ma20 = (ma10 - ma20) / ma20 if ma20 > 0 else 0.0
    ma20_slope = (ma20 - ma20_prev5) / ma20_prev5 if ma20_prev5 > 0 else 0.0

    # 1. 趋势分（0~14）：MA10 与 MA20 多头斜率连续打分
    trend_up = ma10 > ma20 and ma20 > ma20_prev5
    if trend_up:
        trend_pts = 14.0
    else:
        trend_pts = _lerp(ma10_vs_ma20, -0.08, 0.02, 0.0, 8.0) + _lerp(ma20_slope, -0.04, 0.02, 0.0, 6.0)
        reasons.append(
            f"MA10({_round_price(ma10)}) 与 MA20({_round_price(ma20)}) 尚未多头向上"
            f"（差值 {ma10_vs_ma20 * 100:+.1f}%，5日斜率 {ma20_slope * 100:+.1f}%）"
        )
    score += trend_pts
    breakdown.append({
        "key": "trend",
        "label": "趋势斜率",
        "score": round(trend_pts, 1),
        "max": 14.0,
        "detail": f"MA10 {_round_price(ma10)} / MA20 {_round_price(ma20)}（{ma10_vs_ma20 * 100:+.1f}%）",
    })

    # 2. 均线位置分（0~12）：相对 MA20 位置连续打分
    ma20_bias = (close_now - ma20) / ma20 if ma20 > 0 else 0.0
    ma20_pts = _lerp(ma20_bias, -0.12, 0.03, 0.0, 12.0)
    score += ma20_pts
    if close_now < ma20 * 0.99:
        reasons.append(
            f"现价 {_round_price(close_now)} 低于 MA20({_round_price(ma20)}) {abs(ma20_bias) * 100:.1f}%"
            f"，距20日低点 {_round_price(low_20d)} 空间 {dist_low_20d * 100:+.1f}%"
        )
    breakdown.append({
        "key": "ma20",
        "label": "均线位置",
        "score": round(ma20_pts, 1),
        "max": 12.0,
        "detail": f"偏离MA20 {ma20_bias * 100:+.1f}% · 距低点 {dist_low_20d * 100:+.1f}%",
    })

    # 3. 防追高/乖离分（0~8）
    ret_5d = (close_now - closes[-6]) / closes[-6] if closes[-6] > 0 else 0.0
    if ret_5d <= _MAX_5D_RETURN_RATIO and ma20_bias <= _MAX_MA20_BIAS_RATIO:
        bias_pts = 8.0
    else:
        over_5d = max(0.0, ret_5d - _MAX_5D_RETURN_RATIO)
        over_bias = max(0.0, ma20_bias - _MAX_MA20_BIAS_RATIO)
        penalty = _lerp(max(over_5d, over_bias), 0.0, 0.15, 0.0, 6.0)
        bias_pts = 8.0 - penalty
        reasons.append(f"短期偏热（近5日 {ret_5d * 100:+.1f}% / 相对MA20乖离 {ma20_bias * 100:+.1f}%）")
    score += bias_pts
    breakdown.append({
        "key": "bias",
        "label": "防追高",
        "score": round(bias_pts, 1),
        "max": 8.0,
        "detail": f"近5日 {ret_5d * 100:+.1f}%",
    })

    # 4. 回撤健康度分（0~10）
    recent_high = max(b["high_price"] for b in cleaned[-20:])
    pullback_depth = (recent_high - close_now) / recent_high if recent_high > 0 else 0.0
    if pullback_depth < 0.03:
        pb_pts = 8.0
        reasons.append(f"距近20日高点({_round_price(recent_high)})回撤仅 {pullback_depth * 100:.1f}%，但尚未放量突破平台")
    elif pullback_depth > 0.12:
        pb_pts = _lerp(pullback_depth, 0.12, 0.28, 10.0, 0.0)
        reasons.append(f"距近20日高点({_round_price(recent_high)})回撤 {pullback_depth * 100:.1f}%（超12%温和回踩上限）")
    else:
        pb_pts = 10.0
    score += pb_pts
    breakdown.append({
        "key": "pullback",
        "label": "回撤健康",
        "score": round(pb_pts, 1),
        "max": 10.0,
        "detail": f"距高点 -{pullback_depth * 100:.1f}%（高 {_round_price(recent_high)}）",
    })

    # 5. 量价配合分（0~8）
    vol_ratio = (vols[-1] / vol_ma20) if vol_ma20 > 0 else 1.0
    is_bull_bar = close_now >= cleaned[-1]["open_price"]
    prev_close = cleaned[-2]["close_price"]
    day_ret = (close_now - prev_close) / prev_close if prev_close > 0 else 0.0
    if (
        trend_up
        and 0.03 <= pullback_depth <= 0.12
        and not is_bull_bar
        and not _has_pullback_stop_fall(cleaned[-1], day_ret)
    ):
        reasons.append("回踩当日收阴且缺乏长下影承接，尚未出现止跌确认")
    if vols[-1] <= 0:
        vol_pts = 0.0
        reasons.append("最新交易日无有效成交量")
    elif is_bull_bar and vol_ratio >= 1.2:
        vol_pts = _lerp(vol_ratio, 1.2, 2.0, 6.0, 8.0)
    elif is_bull_bar and vol_ratio <= 0.85:
        vol_pts = _lerp(vol_ratio, 0.4, 0.85, 7.0, 5.5)
    elif not is_bull_bar and vol_ratio >= 1.2:
        vol_pts = _lerp(vol_ratio, 1.2, 2.2, 3.0, 1.0)
    elif not is_bull_bar and vol_ratio <= 0.8:
        vol_pts = _lerp(vol_ratio, 0.4, 0.8, 6.0, 4.5)
    else:
        vol_pts = 5.0 if is_bull_bar else 4.0
        if 0.80 < vol_ratio < 1.50:
            reasons.append(f"量能处于中性区间（20日均量的 {vol_ratio:.2f} 倍），既未明显放量突破也未缩量回踩")
    score += vol_pts
    breakdown.append({
        "key": "volume",
        "label": "量价配合",
        "score": round(vol_pts, 1),
        "max": 8.0,
        "detail": f"{'阳线' if is_bull_bar else '阴线'} · 量比 {vol_ratio:.2f}x",
    })

    # 给出客观参考支撑止损与 2:1 止盈参考位
    low_5d = min(b["low_price"] for b in cleaned[-5:])
    ref_entry = _round_price(cleaned[-1]["high_price"] * 1.003)
    ref_stop = _round_price(max(0.01, min(low_5d, ma20) - 0.5 * atr14)) if atr14 > 0 else _round_price(low_5d * 0.96)
    ref_target = _round_price(ref_entry + 2.0 * max(ref_entry - ref_stop, close_now * 0.03))

    if not reasons:
        reasons.append("量价位置、止损风险比或均线斜率未同时满足突破/回踩全部触发条件")

    final_score = round(_clamp(score, 1.0, 59.0), 1)
    summary = "未命中自动选股条件：" + "；".join(reasons[:3]) + "。"
    return {
        "qualified": False,
        "code": clean_code,
        "name": clean_name,
        "strategy": None,
        "price": _round_price(close_now),
        "entry": float(ref_entry),
        "stop": float(ref_stop),
        "target": float(ref_target),
        "score": final_score,
        "reasons": reasons,
        "reason": summary,
        "breakdown": breakdown,
    }
