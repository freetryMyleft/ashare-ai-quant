"""五年因子与书籍策略融合回测只读审计模块（仅使用 Python 标准库）。

对 book_lab.replay 返回的单账户账本字典进行一致性与稳健性审计：
- 校验净值序列长度与有限正值；
- 校验每笔交易 signal_date < entry_date < exit_date 且均在交易日历区间内；
- 校验交易信号日市况合法，并在指定 only 时确认全部信号均符合该市况；
- 无未平仓时，按 10 万元初始资金核对期末净值与已实现净盈亏之和；
- 输出前半段收益%、后半段收益%及剔除最大 5 笔正盈利后的剩余净盈亏（元）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from typing import Any

INITIAL_CASH = 100_000.0
RECONCILE_TOL = 0.01
VALID_STATES = frozenset(("bull", "bear", "neutral"))


def _round2(value: float) -> float:
    rounded = round(float(value), 2)
    return 0.0 if rounded == 0.0 else rounded


def _to_finite_float(value: Any, err_msg: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(err_msg)
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(err_msg)
    return num


def _validate_dates(dates: Any) -> list[str]:
    if not isinstance(dates, list) or len(dates) < 2:
        raise ValueError("dates 必须为至少包含 2 个交易日的 ISO 日期字符串列表")
    prev: date | None = None
    cleaned: list[str] = []
    for idx, item in enumerate(dates):
        if not isinstance(item, str) or len(item) != 10:
            raise ValueError(f"第 {idx} 个日期不是合法 ISO 日期字符串: {item!r}")
        try:
            parsed = date.fromisoformat(item)
        except ValueError as exc:
            raise ValueError(f"第 {idx} 个日期格式非法: {item!r}") from exc
        if prev is not None and parsed <= prev:
            raise ValueError("dates 必须严格递增")
        prev = parsed
        cleaned.append(item)
    return cleaned


def audit(
    ledger: Mapping[str, Any],
    dates: list[str],
    states: Mapping[str, str],
    only: str | None = None,
) -> dict[str, float]:
    """审计 book_lab.replay 返回的单账户账本并返回分段收益与去极值盈亏。

    Args:
        ledger: book_lab.replay 返回的第二项字典，含 nav、trades、open_codes。
        dates: ISO 日期字符串列表（YYYY-MM-DD），严格递增。
        states: ISO 日期字符串到市场状态（bull/bear/neutral）的映射。
        only: None 或指定市场状态（bull/bear/neutral）。

    Returns:
        dict(first_pct=前半段净值收益百分数,
             second_pct=后半段收益百分数,
             without_top5=扣掉最大的5笔正盈利后剩余已实现净盈亏元)
    """
    if only is not None and (not isinstance(only, str) or only not in VALID_STATES):
        raise ValueError(f"only 必须为 None 或 {sorted(VALID_STATES)} 之一: {only!r}")

    if not isinstance(ledger, Mapping):
        raise ValueError("ledger 必须为字典")
    if not isinstance(states, Mapping):
        raise ValueError("states 必须为映射")

    clean_dates = _validate_dates(dates)
    date_set = set(clean_dates)

    for key in ("nav", "trades", "open_codes"):
        if key not in ledger:
            raise ValueError(f"ledger 缺少必要字段: {key}")

    raw_nav = ledger["nav"]
    raw_trades = ledger["trades"]
    raw_open = ledger["open_codes"]

    if not isinstance(raw_nav, list):
        raise ValueError("ledger['nav'] 必须为列表")
    if not isinstance(raw_trades, list):
        raise ValueError("ledger['trades'] 必须为列表")
    if not isinstance(raw_open, list) or any(not isinstance(c, str) or not c.strip() for c in raw_open):
        raise ValueError("ledger['open_codes'] 必须为非空字符串列表")

    if len(raw_nav) != len(clean_dates):
        raise ValueError(f"净值长度({len(raw_nav)})与日期长度({len(clean_dates)})不一致")

    nav: list[float] = []
    for idx, val in enumerate(raw_nav):
        num = _to_finite_float(val, f"第 {idx} 个净值非有限数值")
        if num <= 0.0:
            raise ValueError(f"第 {idx} 个净值必须为正数: {num}")
        nav.append(num)

    pnls: list[float] = []
    for idx, trade in enumerate(raw_trades):
        if not isinstance(trade, Mapping):
            raise ValueError(f"第 {idx} 笔交易必须为字典")

        sig = trade.get("signal_date")
        ent = trade.get("entry_date")
        ext = trade.get("exit_date")
        if not (isinstance(sig, str) and isinstance(ent, str) and isinstance(ext, str)):
            raise ValueError(f"第 {idx} 笔交易缺少合法日期字段")

        if sig not in date_set or ent not in date_set or ext not in date_set:
            raise ValueError(f"第 {idx} 笔交易日期超出区间: {sig}, {ent}, {ext}")
        if not (sig < ent < ext):
            raise ValueError(f"第 {idx} 笔交易日期不满足 signal_date < entry_date < exit_date")

        if sig not in states:
            raise ValueError(f"第 {idx} 笔交易信号日 {sig} 缺少市场状态")
        sig_state = states[sig]
        if not isinstance(sig_state, str) or sig_state not in VALID_STATES:
            raise ValueError(f"第 {idx} 笔交易信号日 {sig} 市场状态非法: {sig_state!r}")
        if only is not None and sig_state != only:
            raise ValueError(f"第 {idx} 笔交易信号日市况为 {sig_state}，不符合 only={only}")

        if "net_pnl" not in trade:
            raise ValueError(f"第 {idx} 笔交易缺少 net_pnl")
        pnls.append(_to_finite_float(trade["net_pnl"], f"第 {idx} 笔交易 net_pnl 非有限数值"))

    total_pnl = sum(pnls)
    if not raw_open and abs(nav[-1] - INITIAL_CASH - total_pnl) > RECONCILE_TOL:
        raise ValueError(
            f"无未平仓时账目对账不符: 期末净值={nav[-1]}, 理论值={INITIAL_CASH + total_pnl:.2f}"
        )

    mid = len(nav) // 2
    first_pct = _round2((nav[mid] / nav[0] - 1.0) * 100.0)
    second_pct = _round2((nav[-1] / nav[mid] - 1.0) * 100.0)

    top5_positive = sorted((p for p in pnls if p > 0.0), reverse=True)[:5]
    without_top5 = _round2(total_pnl - sum(top5_positive))

    return {
        "first_pct": first_pct,
        "second_pct": second_pct,
        "without_top5": without_top5,
    }
