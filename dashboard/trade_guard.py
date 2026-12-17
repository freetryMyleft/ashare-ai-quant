"""RQAlpha 拟真撮合边界与 vn.py 事前风控闸门（纯函数，无网络、无副作用）。

统一服务于：
1. Qlib TopK-Dropout 回测 (`qlib_factors.py`)
2. 形态策略滚动回放 (`replay_engine.py`)
3. AI 模拟仓提案与风控核验 (`sim_portfolio.py` / `server.py`)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def limit_ratio_for_code(code: str, name: str = "") -> float:
    """按 A 股板块与 ST 规则返回日内涨跌幅限制比例。"""
    upper_code = str(code or "").strip().upper()
    upper_name = str(name or "").strip().upper()
    digits = upper_code.split(".", 1)[0]

    if upper_code.endswith(".BJ") or digits.startswith(("8", "4", "92")):
        return 0.30
    if (upper_code.endswith(".SZ") and digits.startswith(("300", "301"))) or (
        upper_code.endswith(".SH") and digits.startswith(("688", "689"))
    ):
        return 0.20
    if "ST" in upper_name:
        return 0.05
    return 0.10


def is_one_word_limit_up(
    open_price: float,
    high_price: float,
    low_price: float,
    prev_close: float | None,
    code: str,
    name: str = "",
) -> bool:
    """判断当日是否开盘一字涨停封死（RQAlpha 买单无法成交边界）。"""
    if prev_close is None or prev_close <= 0 or open_price <= 0:
        return False
    ratio = limit_ratio_for_code(code, name)
    limit_up = prev_close * (1.0 + ratio)
    tol = max(0.015, prev_close * 0.002)
    locked_at_open = low_price >= limit_up - tol and open_price >= limit_up - tol
    tiny_range = (high_price - low_price) <= max(0.01, open_price * 0.001)
    return locked_at_open and tiny_range


def is_one_word_limit_down(
    open_price: float,
    high_price: float,
    low_price: float,
    prev_close: float | None,
    code: str,
    name: str = "",
) -> bool:
    """判断当日是否开盘一字跌停封死（RQAlpha 卖单无法成交边界）。"""
    if prev_close is None or prev_close <= 0 or open_price <= 0:
        return False
    ratio = limit_ratio_for_code(code, name)
    limit_down = prev_close * (1.0 - ratio)
    tol = max(0.015, prev_close * 0.002)
    locked_at_open = high_price <= limit_down + tol and open_price <= limit_down + tol
    tiny_range = (high_price - low_price) <= max(0.01, open_price * 0.001)
    return locked_at_open and tiny_range


def check_bar_execution(
    *,
    side: str,
    open_price: Any,
    high_price: Any,
    low_price: Any,
    volume: Any,
    prev_close: Any,
    code: str,
    name: str = "",
) -> tuple[bool, str]:
    """RQAlpha 风格拟真撮合边界检查：停牌无量、一字涨停买、一字跌停卖。"""
    vol = _to_float(volume)
    op = _to_float(open_price)
    hp = _to_float(high_price)
    lp = _to_float(low_price)
    pc = _to_float(prev_close)

    if vol is None or vol <= 0 or op is None or op <= 0:
        return False, "停牌或无有效成交量"
    if hp is None or hp <= 0:
        hp = op
    if lp is None or lp <= 0:
        lp = op

    if side == "buy" and is_one_word_limit_up(op, hp, lp, pc, code, name):
        return False, "一字涨停封板，无法买入成交"
    if side == "sell" and is_one_word_limit_down(op, hp, lp, pc, code, name):
        return False, "一字跌停封板，无法卖出成交"
    return True, ""


def apply_slippage(price: float, side: str, slippage_bps: float = 0.0) -> float:
    """对成交价叠加单边滑点（bps = 万分之一；0 表示无滑点）。"""
    if slippage_bps <= 0 or price <= 0:
        return price
    delta = slippage_bps / 10_000.0
    if side == "buy":
        return price * (1.0 + delta)
    return max(0.01, price * (1.0 - delta))


@dataclass(frozen=True)
class RiskLimits:
    """vn.py 风格事前风控阈值参数。"""

    max_single_position_pct: float = 30.0
    max_sector_positions: int = 2
    max_daily_buys: int = 3
    drawdown_scale_pct: float = 12.0
    drawdown_circuit_pct: float = 20.0
    scale_factor_on_drawdown: float = 0.5


def evaluate_pre_trade_risk(
    *,
    code: str,
    planned_amount: float,
    total_equity: float,
    peak_equity: float,
    existing_position_value: float = 0.0,
    daily_buy_count: int = 0,
    sector: str = "",
    held_sectors: Sequence[str] = (),
    limits: RiskLimits = RiskLimits(),
) -> dict[str, Any]:
    """vn.py 风格事前风控闸门：开仓前校验回撤熔断、单日开仓上限、单票集中度与板块上限。"""
    reasons: list[str] = []
    warnings: list[str] = []
    scale_factor = 1.0

    safe_equity = max(0.0, float(total_equity or 0.0))
    safe_peak = max(safe_equity, float(peak_equity or 0.0))
    dd_pct = ((safe_peak - safe_equity) / safe_peak * 100.0) if safe_peak > 0 else 0.0

    if limits.drawdown_circuit_pct > 0 and dd_pct >= limits.drawdown_circuit_pct:
        reasons.append(f"账户回撤 {dd_pct:.2f}% 触及 {limits.drawdown_circuit_pct:.1f}% 熔断线，暂停新开仓")
    elif limits.drawdown_scale_pct > 0 and dd_pct >= limits.drawdown_scale_pct:
        scale_factor = limits.scale_factor_on_drawdown
        warnings.append(f"账户回撤 {dd_pct:.2f}% 超过 {limits.drawdown_scale_pct:.1f}%，新开仓预算自动缩容为 {int(scale_factor * 100)}%")

    if limits.max_daily_buys > 0 and daily_buy_count >= limits.max_daily_buys:
        reasons.append(f"当日新买入已达 {limits.max_daily_buys} 笔上限，防止集中追仓")

    clean_sector = str(sector or "").strip()
    if clean_sector and limits.max_sector_positions > 0:
        same_sector_count = sum(1 for s in held_sectors if str(s or "").strip() == clean_sector)
        if same_sector_count >= limits.max_sector_positions:
            reasons.append(f"同板块（{clean_sector}）持仓已达 {limits.max_sector_positions} 只上限")

    projected_val = max(0.0, float(existing_position_value or 0.0)) + max(0.0, float(planned_amount or 0.0)) * scale_factor
    projected_pct = (projected_val / safe_equity * 100.0) if safe_equity > 0 else 0.0
    if limits.max_single_position_pct > 0 and projected_pct > limits.max_single_position_pct + 0.5:
        reasons.append(
            f"{code} 买入后单票仓位将达 {projected_pct:.1f}%，超过 {limits.max_single_position_pct:.1f}% 上限"
        )

    allowed = len(reasons) == 0
    risk_level = "blocked" if not allowed else ("caution" if warnings else "normal")
    return {
        "allowed": allowed,
        "risk_level": risk_level,
        "scale_factor": scale_factor,
        "drawdown_pct": round(dd_pct, 2),
        "projected_position_pct": round(projected_pct, 2),
        "reasons": reasons,
        "warnings": warnings,
    }
