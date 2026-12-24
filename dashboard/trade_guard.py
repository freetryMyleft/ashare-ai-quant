"""RQAlpha 拟真撮合边界与 vn.py 事前风控闸门（纯函数，无网络、无副作用）。

统一服务于：
1. Qlib TopK-Dropout 回测 (`qlib_factors.py`)
2. 形态策略滚动回放 (`replay_engine.py`)
3. 滚动调仓仿真引擎 (`rolling_sim.py`)
4. AI 模拟仓提案与风控核验 (`sim_portfolio.py` / `server.py`)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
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


def is_open_limit_up(
    open_price: float,
    prev_close: float | None,
    code: str,
    name: str = "",
) -> bool:
    """判断开盘价是否处于涨停封板（仅使用开盘已知信息，禁止用日内高低点预判开板）。"""
    if prev_close is None or prev_close <= 0 or open_price <= 0:
        return False
    ratio = limit_ratio_for_code(code, name)
    limit_up = prev_close * (1.0 + ratio)
    tol = max(0.015, prev_close * 0.002)
    return open_price >= limit_up - tol


def is_open_limit_down(
    open_price: float,
    prev_close: float | None,
    code: str,
    name: str = "",
) -> bool:
    """判断开盘价是否处于跌停封板（仅使用开盘已知信息，禁止用日内高低点预判开板）。"""
    if prev_close is None or prev_close <= 0 or open_price <= 0:
        return False
    ratio = limit_ratio_for_code(code, name)
    limit_down = prev_close * (1.0 - ratio)
    tol = max(0.015, prev_close * 0.002)
    return open_price <= limit_down + tol


def check_open_execution(
    *,
    side: str,
    open_price: Any,
    volume: Any,
    prev_close: Any,
    code: str,
    name: str = "",
) -> tuple[bool, str]:
    """开盘撮合边界检查：仅用开盘已知信息检查停牌无量、开盘涨停买与开盘跌停卖。"""
    vol = _to_float(volume)
    op = _to_float(open_price)
    pc = _to_float(prev_close)

    if vol is None or vol <= 0 or op is None or op <= 0:
        return False, "停牌或无有效成交量"
    if side == "buy" and is_open_limit_up(op, pc, code, name):
        return False, "开盘涨停封板，无法买入成交"
    if side == "sell" and is_open_limit_down(op, pc, code, name):
        return False, "开盘跌停封板，无法卖出成交"
    return True, ""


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
    circuit_open: bool = False,
    scale_cap: float | None = None,
) -> dict[str, Any]:
    """vn.py 风格事前风控闸门：开仓前校验回撤熔断、单日开仓上限、单票集中度与板块上限。"""
    reasons: list[str] = []
    warnings: list[str] = []
    scale_factor = 1.0

    safe_equity = max(0.0, float(total_equity or 0.0))
    safe_peak = max(safe_equity, float(peak_equity or 0.0))
    dd_pct = ((safe_peak - safe_equity) / safe_peak * 100.0) if safe_peak > 0 else 0.0

    if circuit_open:
        reasons.append(
            f"账户处于回撤熔断冷静期（当前风控回撤 {dd_pct:.2f}%，熔断线 {limits.drawdown_circuit_pct:.1f}%），暂停新开仓"
        )
    elif limits.drawdown_circuit_pct > 0 and dd_pct >= limits.drawdown_circuit_pct:
        reasons.append(f"账户回撤 {dd_pct:.2f}% 触及 {limits.drawdown_circuit_pct:.1f}% 熔断线，暂停新开仓")
    elif limits.drawdown_scale_pct > 0 and dd_pct >= limits.drawdown_scale_pct:
        scale_factor = limits.scale_factor_on_drawdown
        warnings.append(f"账户回撤 {dd_pct:.2f}% 超过 {limits.drawdown_scale_pct:.1f}%，新开仓预算自动缩容为 {int(scale_factor * 100)}%")

    if not circuit_open and scale_cap is not None and 0.0 < scale_cap < scale_factor:
        scale_factor = float(scale_cap)
        warnings.append(f"熔断冷静期后半仓试探恢复，新开仓预算自动缩容为 {int(round(scale_factor * 100))}%")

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


@dataclass
class DrawdownCircuitGuard:
    """回撤熔断与空仓冷静期试探恢复状态机。

    独立维护风控峰值 `risk_peak_equity`（与全局最大回撤峰值解耦）：
    - 触发回撤熔断后进入 `circuit_open`，暂停新开仓并记录熔断次数；
    - 启用恢复（`enable_recovery=True`）时，在空仓（无持仓）连续经过 `cooldown_steps` 个周期后，
      重置独立风控峰值为当前净值并进入 `probe` 半仓试探恢复；
    - 试探期允许半仓开仓，若再次触及熔断线可再次熔断并累加次数；
    - 试探期持仓运行满 `probe_steps` 个周期且回撤健康后恢复 `normal`。
    - 禁用恢复（`enable_recovery=False`）时保持原永久锁死基线行为，便于长测对照。
    """

    initial_equity: float
    drawdown_circuit_pct: float = 20.0
    drawdown_scale_pct: float = 12.0
    enable_recovery: bool = True
    cooldown_steps: int = 3
    probe_scale_factor: float = 0.5
    probe_steps: int = 3

    risk_peak_equity: float = field(init=False)
    state: str = field(default="normal", init=False)
    flat_cooldown_elapsed: int = field(default=0, init=False)
    probe_steps_elapsed: int = field(default=0, init=False)
    probe_base_equity: float = field(default=0.0, init=False)
    circuit_trigger_count: int = field(default=0, init=False)
    circuit_recovery_count: int = field(default=0, init=False)
    probe_buy_count: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.initial_equity = max(0.0, float(self.initial_equity or 0.0))
        self.risk_peak_equity = self.initial_equity
        self.cooldown_steps = max(1, int(self.cooldown_steps))
        self.probe_steps = max(1, int(self.probe_steps))
        self.probe_scale_factor = min(1.0, max(0.1, float(self.probe_scale_factor)))

    @property
    def is_circuit_open(self) -> bool:
        return self.state == "circuit_open"

    @property
    def is_probe(self) -> bool:
        return self.state == "probe"

    @property
    def position_scale_cap(self) -> float | None:
        return self.probe_scale_factor if self.state == "probe" else None

    def current_drawdown_pct(self, equity: float) -> float:
        safe_eq = max(0.0, float(equity or 0.0))
        safe_peak = max(safe_eq, self.risk_peak_equity)
        return ((safe_peak - safe_eq) / safe_peak * 100.0) if safe_peak > 0 else 0.0

    def _enter_circuit_open(self) -> None:
        self.state = "circuit_open"
        self.flat_cooldown_elapsed = 0
        self.probe_steps_elapsed = 0
        self.circuit_trigger_count += 1

    def check_pre_buy(self, equity: float) -> None:
        """开仓前根据当前估算净值刷新风控状态，避免盘中跳空击穿熔断线时仍新开仓。"""
        if self.drawdown_circuit_pct <= 0:
            return
        safe_eq = max(0.0, float(equity or 0.0))
        if self.state in ("normal", "probe"):
            if safe_eq > self.risk_peak_equity:
                self.risk_peak_equity = safe_eq
            if self.current_drawdown_pct(safe_eq) >= self.drawdown_circuit_pct:
                self._enter_circuit_open()
        elif self.state == "circuit_open" and not self.enable_recovery:
            if safe_eq > self.risk_peak_equity:
                self.risk_peak_equity = safe_eq
            if self.current_drawdown_pct(safe_eq) < self.drawdown_circuit_pct:
                self.state = "normal"

    def record_buy(self) -> None:
        if self.state == "probe":
            self.probe_buy_count += 1

    def on_period_end(self, equity: float, *, has_holdings: bool) -> dict[str, Any]:
        """每个交易日/调仓周期收盘盯市后推进风控状态机。"""
        safe_eq = max(0.0, float(equity or 0.0))
        event = "none"

        if self.drawdown_circuit_pct <= 0:
            if safe_eq > self.risk_peak_equity:
                self.risk_peak_equity = safe_eq
            return {"state": self.state, "event": event, "risk_peak_equity": round(self.risk_peak_equity, 2)}

        if self.state == "normal":
            if safe_eq > self.risk_peak_equity:
                self.risk_peak_equity = safe_eq
            if self.current_drawdown_pct(safe_eq) >= self.drawdown_circuit_pct:
                self._enter_circuit_open()
                event = "circuit_triggered"
        elif self.state == "probe":
            if safe_eq > self.risk_peak_equity:
                self.risk_peak_equity = safe_eq
            dd = self.current_drawdown_pct(safe_eq)
            if dd >= self.drawdown_circuit_pct:
                self._enter_circuit_open()
                event = "circuit_retriggered"
            else:
                if has_holdings:
                    self.probe_steps_elapsed += 1
                if self.probe_steps_elapsed >= self.probe_steps and (
                    self.drawdown_scale_pct <= 0 or dd < self.drawdown_scale_pct
                ):
                    self.state = "normal"
                    self.probe_steps_elapsed = 0
                    event = "probe_graduated"
        elif self.state == "circuit_open":
            if not self.enable_recovery:
                if safe_eq > self.risk_peak_equity:
                    self.risk_peak_equity = safe_eq
                if self.current_drawdown_pct(safe_eq) < self.drawdown_circuit_pct:
                    self.state = "normal"
                    event = "rebound_cleared"
            elif not has_holdings:
                self.flat_cooldown_elapsed += 1
                if self.flat_cooldown_elapsed >= self.cooldown_steps:
                    self.state = "probe"
                    self.risk_peak_equity = safe_eq
                    self.probe_base_equity = safe_eq
                    self.flat_cooldown_elapsed = 0
                    self.probe_steps_elapsed = 0
                    self.circuit_recovery_count += 1
                    event = "probe_recovered"
            else:
                self.flat_cooldown_elapsed = 0
                if safe_eq >= self.risk_peak_equity:
                    self.risk_peak_equity = safe_eq
                    self.state = "normal"
                    event = "rebound_cleared"

        return {
            "state": self.state,
            "event": event,
            "risk_peak_equity": round(self.risk_peak_equity, 2),
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "circuit_triggers": self.circuit_trigger_count,
            "circuit_recoveries": self.circuit_recovery_count,
            "probe_buys": self.probe_buy_count,
            "final_risk_state": self.state,
            "final_risk_peak_equity": round(self.risk_peak_equity, 2),
        }
