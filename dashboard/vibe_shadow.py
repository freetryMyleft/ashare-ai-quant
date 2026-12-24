"""只读影子账户历史成交成本回放模块（仅使用 Python 标准库）。

基于本地 sim_portfolio 账本 trades 原始顺序列表，在不修改原成交、
不读写真实账本、不下单的前提下，按额外基点（0 至 100 bps）逐笔计算
影子附加成本（Decimal 逐笔四舍五入到分），并输出扁平 JSON 兼容字典。
"""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

TWO_PLACES = Decimal("0.01")
BPS_DIVISOR = Decimal("10000")
MIN_EXTRA_BPS = Decimal("0")
MAX_EXTRA_BPS = Decimal("100")
VALID_SIDES = frozenset(("buy", "sell"))
THSCODE_RE = re.compile(r"^[0-9A-Za-z._-]+$")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _d2f(value: Decimal) -> float:
    num = float(_q2(value))
    return 0.0 if num == 0 else num


def _to_decimal(value: Any, err_msg: str, *, allow_zero: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(err_msg)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(err_msg)
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(err_msg)
        try:
            dec = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(err_msg) from exc
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError(err_msg)
        try:
            dec = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(err_msg) from exc
        if not dec.is_finite():
            raise ValueError(err_msg)
    else:
        raise ValueError(err_msg)

    if allow_zero:
        if dec < 0:
            raise ValueError(err_msg)
    else:
        if dec <= 0:
            raise ValueError(err_msg)
    return dec


def _validate_extra_bps(extra_bps: Any) -> Decimal:
    bps = _to_decimal(extra_bps, "extra_bps 必须为 0 至 100 之间的有限数值", allow_zero=True)
    if bps < MIN_EXTRA_BPS or bps > MAX_EXTRA_BPS:
        raise ValueError("extra_bps 超出允许范围（0 至 100 基点）")
    return bps


def _validate_code(raw_code: Any) -> str:
    if not isinstance(raw_code, str):
        raise ValueError("成交记录缺少合法证券代码 thscode")
    cleaned = raw_code.strip().upper()
    if not cleaned or len(cleaned) > 32 or not THSCODE_RE.match(cleaned):
        raise ValueError("成交记录证券代码 thscode 非法")
    return cleaned


def _validate_side(raw_side: Any) -> str:
    if not isinstance(raw_side, str):
        raise ValueError("成交记录缺少合法买卖方向 side")
    cleaned = raw_side.strip().lower()
    if cleaned not in VALID_SIDES:
        raise ValueError("成交记录买卖方向 side 必须为 buy 或 sell")
    return cleaned


def replay(trades: list[dict[str, Any]], extra_bps: int | float | Decimal | str) -> dict[str, Any]:
    """按额外基点回放历史成交成本，返回只读扁平汇总结果。

    参数:
        trades: sim_portfolio 账本 trades 原始顺序列表。
        extra_bps: 买卖双边按成交额额外收取的基点数，范围 [0, 100]。

    返回:
        扁平 JSON 字典：
        {
            "count": 成交笔数,
            "gross": 累计成交额,
            "fees": 原费用,
            "extra": 额外总成本,
            "shadow_fees": 含附加费用,
            "by_code": [{"code": 证券代码, "count": 笔数, "extra": 额外成本}, ...],
        }
    """
    bps = _validate_extra_bps(extra_bps)
    if not isinstance(trades, list):
        raise ValueError("trades 必须为列表")

    if not trades:
        return {
            "count": 0,
            "gross": 0.0,
            "fees": 0.0,
            "extra": 0.0,
            "shadow_fees": 0.0,
            "by_code": [],
        }

    rate = bps / BPS_DIVISOR
    total_gross = Decimal("0.00")
    total_fees = Decimal("0.00")
    total_extra = Decimal("0.00")
    by_code_acc: dict[str, list[Any]] = {}

    for idx, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(f"第 {idx} 笔成交记录必须为字典")

        _validate_side(trade.get("side"))
        code = _validate_code(trade.get("thscode"))

        if "gross" not in trade:
            raise ValueError(f"第 {idx} 笔成交记录缺少成交额 gross")
        gross = _to_decimal(trade["gross"], f"第 {idx} 笔成交记录成交额 gross 非法")

        if "total_fee" not in trade:
            raise ValueError(f"第 {idx} 笔成交记录缺少原费用 total_fee")
        fee = _to_decimal(trade["total_fee"], f"第 {idx} 笔成交记录原费用 total_fee 非法", allow_zero=True)

        trade_extra = _q2(gross * rate)

        total_gross += gross
        total_fees += fee
        total_extra += trade_extra

        bucket = by_code_acc.get(code)
        if bucket is None:
            by_code_acc[code] = [1, trade_extra]
        else:
            bucket[0] += 1
            bucket[1] += trade_extra

    shadow_fees = total_fees + total_extra
    by_code = [
        {"code": code, "count": count, "extra": _d2f(extra_dec)}
        for code, (count, extra_dec) in by_code_acc.items()
    ]

    return {
        "count": len(trades),
        "gross": _d2f(total_gross),
        "fees": _d2f(total_fees),
        "extra": _d2f(total_extra),
        "shadow_fees": _d2f(shadow_fees),
        "by_code": by_code,
    }
