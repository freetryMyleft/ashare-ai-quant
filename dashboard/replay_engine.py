"""A 股历史形态策略滚动回放引擎（纯函数、无网络、无文件读写、严格无未来信息）。

复用 pick_strategy.evaluate 在指定回放区间（默认最近 20 个拥有完整 10 日后续交易日的信号日，
或自 start_ms 起直至最后一个拥有完整 10 日后续交易日的信号日）逐日截断历史并回放：
- 仅传入当日及之前最多 60 根已完成日线（覆盖策略最大回看窗口 MA60），禁止未来信息并优化长测性能；
- 支持 all / breakout / pullback 三种策略口径，独立过滤后再每日按技术分取前 5（同分按代码升序），独立资金核算；
- 提供 backtest_all 一次扫描共享信号计算，返回三种策略的独立回放结果；
- 仅在信号次日条件触发（开盘价 <= 触发价 且 盘中最高价 >= 触发价），向上跳空放弃；
- 遵循 A 股 T+1（买入当日不可卖出）、100 股整数倍、同票不重复持仓、现金上限不透支；
- 退出顺序：跳空低开止损用开盘价 -> 同日双触先止损 -> 止盈（跳空高开用开盘价） -> 10 日到期收盘退出；
- 计入双边佣金（万 2.5，单笔最低 5 元）与卖出印花税（万 5）；
- 按日收盘持仓盯市计算组合净值、最大回撤及分年度（年末盯市）收益与成交笔数。
"""

from __future__ import annotations

from array import array
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Mapping, Sequence

if __package__:
    from . import pick_strategy, trade_guard
else:
    import pick_strategy, trade_guard

SH_TZ = timezone(timedelta(hours=8))

SIGNAL_WINDOW_DAYS = 20
HOLD_HORIZON_DAYS = 10
DAILY_TOP_K = 5
# pick_strategy.evaluate 最大回看窗口为 MA60（60 根日线），其余指标均 <= 25 根
EVAL_WINDOW_BARS = 60

VALID_STRATEGIES = ("all", "breakout", "pullback")
_STRATEGY_LABELS = {
    "all": "全部形态（breakout + pullback）",
    "breakout": "仅放量突破（breakout）",
    "pullback": "仅缩量回踩（pullback）",
}

INITIAL_CASH = 100_000.0
MAX_POSITION_WEIGHT = 0.20
CPR_RISK_RATIO = 0.02
CPR_MAX_SINGLE_WEIGHT = 0.30
MIN_CPR_ORDER_AMOUNT = 2500.0
VALID_SIZING_MODES = ("fixed_weight", "cpr_risk")
LOT_SIZE = 100

COMMISSION_RATE = trade_guard.COMMISSION_RATE
MIN_COMMISSION = trade_guard.MIN_COMMISSION
STAMP_TAX_RATE = trade_guard.STAMP_TAX_RATE_CURRENT
TRANSFER_FEE_RATE = trade_guard.TRANSFER_FEE_RATE
DEFAULT_SLIPPAGE_BPS = trade_guard.DEFAULT_SLIPPAGE_BPS

_EPS = 1e-9
_DEFAULT_EVALUATE = pick_strategy.evaluate


@dataclass(slots=True)
class _PreparedStock:
    """单只股票的紧凑只读预计算索引（使用 array 降低长测内存占用，绝不引入未来信息）。"""

    code: str
    name: str
    raw_bars: Sequence[dict[str, Any]]
    offset: int
    n_bars: int
    date_ms: array
    closes: array
    vols: array
    close_ps: array
    vol_ps: array
    invalid_indices: list[int]
    has_order_error: bool
    fallback_date_to_idx: dict[int, int] | None


@dataclass(slots=True)
class _Position:
    """回放期间的在途持仓。"""

    code: str
    name: str
    strategy: str
    reason: str
    signal_date: str
    entry_date: str
    entry_idx: int
    max_exit_idx: int
    entry: float
    stop: float
    target: float
    shares: int
    buy_cost: float
    last_close: float
    partial_taken: bool = False


@dataclass(slots=True)
class _Portfolio:
    """单一策略口径的独立资金组合状态。"""

    strategy: str
    cash: float = INITIAL_CASH
    positions: dict[str, _Position] = field(default_factory=dict)
    pending_signals: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    closed_trades: list[dict[str, Any]] = field(default_factory=list)
    total_signals: int = 0
    circuit: trade_guard.DrawdownCircuitGuard = field(default_factory=lambda:
        trade_guard.DrawdownCircuitGuard(INITIAL_CASH,drawdown_circuit_pct=25,drawdown_scale_pct=15))
    peak_equity: float = INITIAL_CASH
    max_drawdown_pct: float = 0.0
    current_year: int | None = None
    year_start_equity: float = INITIAL_CASH
    year_last_equity: float = INITIAL_CASH
    year_trades: int = 0
    annual: list[dict[str, Any]] = field(default_factory=list)
    extra_cost_rate: float = 0.0
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS
    sizing_mode: str = "fixed_weight"
    partial_take_profit: bool = False
    # PIT 逐日简称查询 name_at(day_ms, code)；返回 None 表示当日不在股票池。未提供时沿用信号内静态简称。
    name_at: Any = None
    # 可选上市日期查询 list_date_at(code) -> "YYYY-MM-DD" | None，用于新股首 5 日无涨跌幅豁免。
    list_date_at: Any = None
    # 退市最后可交易日 {code: ms}，用于零回收核销停牌退市持仓。
    exits: dict[str, int] = field(default_factory=dict)
    writeoff_count: int = 0
    writeoff_amount: float = 0.0

    def _list_date(self, code: str) -> str | None:
        if callable(self.list_date_at):
            return self.list_date_at(code)
        return None

    def _day_name(self, day_ms: int, code: str, fallback: str) -> str | None:
        """当日有效简称；无 PIT 查询时返回 fallback，PIT 查询为 None 时返回 None。"""
        if self.name_at is None:
            return fallback
        return self.name_at(day_ms, code)

    def _writeoff_delisted(self, day_ms: int, day_str: str, prepared_map: Mapping[str, _PreparedStock]) -> None:
        """超过最后可交易日且无行情的持仓按零回收核销（不伪造成交，计为 -100% 亏损）。"""
        if not self.exits or not self.positions:
            return
        for code in sorted(self.positions):
            last_day = self.exits.get(code)
            if last_day is None or day_ms <= last_day:
                continue
            stock = prepared_map.get(code)
            if stock is not None and _extract_valid_bar(stock, day_ms) is not None:
                continue
            pos = self.positions.pop(code)
            loss = _round2(pos.buy_cost)
            self.writeoff_count += 1
            self.writeoff_amount = _round2(self.writeoff_amount + pos.shares * pos.last_close)
            self.year_trades += 1
            self.closed_trades.append(
                {
                    "code": pos.code,
                    "name": pos.name,
                    "strategy": pos.strategy,
                    "signal_date": pos.signal_date,
                    "entry_date": pos.entry_date,
                    "exit_date": day_str,
                    "entry": pos.entry,
                    "stop": pos.stop,
                    "target": pos.target,
                    "exit": 0.0,
                    "shares": pos.shares,
                    "fees": _round2(pos.buy_cost - pos.shares * pos.entry),
                    "net_pnl": -loss,
                    "exit_reason": "delisted_writeoff",
                    "return_pct": -100.0,
                    "reason": pos.reason,
                }
            )

    def _flush_year(self) -> None:
        if self.current_year is None:
            return
        ret_pct = (
            _round2((self.year_last_equity - self.year_start_equity) / self.year_start_equity * 100.0)
            if self.year_start_equity > 0.0
            else 0.0
        )
        self.annual.append(
            {
                "year": self.current_year,
                "return_pct": ret_pct,
                "trades": self.year_trades,
            }
        )
        self.year_start_equity = self.year_last_equity
        self.year_trades = 0

    def step_day(
        self,
        *,
        day_idx: int,
        day_ms: int,
        day_str: str,
        day_year: int,
        date_strs: Sequence[str],
        prepared_map: Mapping[str, _PreparedStock],
    ) -> None:
        if self.current_year is None:
            self.current_year = day_year
            self.year_start_equity = INITIAL_CASH
            self.year_last_equity = INITIAL_CASH
            self.year_trades = 0
        elif day_year != self.current_year:
            self._flush_year()
            self.current_year = day_year

        # 1. 开盘/盘中执行前一日 Top 5 信号的次日条件触发（同票不重复、跳空/涨停放弃、事前风控、现金上限）
        if self.pending_signals:
            current_equity = self.cash + sum(p.shares * p.last_close for p in self.positions.values())
            day_buys = 0
            max_single_pct = (CPR_MAX_SINGLE_WEIGHT * 100.0) if self.sizing_mode == "cpr_risk" else 25.0
            risk_limits = trade_guard.RiskLimits(
                max_single_position_pct=max_single_pct,
                max_sector_positions=0,
                max_daily_buys=DAILY_TOP_K,
                drawdown_scale_pct=15.0,
                drawdown_circuit_pct=25.0,
            )
            self.circuit.check_pre_buy(current_equity)
            for sig_idx, sig in self.pending_signals:
                if self.circuit.is_circuit_open:
                    break
                code = sig["code"]
                if code in self.positions:
                    continue
                stock = prepared_map.get(code)
                if stock is None:
                    continue
                bar = _extract_valid_bar(stock, day_ms)
                if bar is None:
                    continue
                sig_name = str(sig.get("name") or "")
                day_name = self._day_name(day_ms, code, sig_name)
                if self.name_at is not None and (
                    not day_name or "ST" in day_name.upper() or "退" in day_name
                ):
                    # 开盘生效的 ST/退市整理状态禁止新买（不限制卖出）。
                    continue
                if day_name:
                    sig_name = day_name
                o, c, h, l, v = bar
                entry = float(sig["entry"])
                stop = float(sig["stop"])
                target = float(sig["target"])
                if not (entry > stop > 0 and target > entry):
                    continue

                # 次日向上跳空越过触发价直接放弃；仅开盘即触及或盘中触及触发价才成交
                if o > entry or h < entry:
                    continue

                # 统一仅使用开盘已知信息检查停牌/涨停封板，消除用全天 high/low 判定一字板的前视偏差
                prev_c = _extract_prev_close(stock, day_ms)
                can_buy, _ = trade_guard.check_open_execution(
                    side="buy",
                    open_price=o,
                    volume=v,
                    prev_close=prev_c,
                    code=code,
                    name=sig_name,
                    list_date=self._list_date(code),
                    trade_date=day_str,
                )
                if not can_buy:
                    continue

                fill_entry = _round2(trade_guard.apply_slippage(entry, "buy", self.slippage_bps))
                if self.sizing_mode == "cpr_risk":
                    risk_per_share = fill_entry - stop
                    if risk_per_share <= 0:
                        continue
                    risk_budget = current_equity * CPR_RISK_RATIO
                    risk_amount = (risk_budget / risk_per_share) * fill_entry
                    budget = min(self.cash, current_equity * CPR_MAX_SINGLE_WEIGHT, risk_amount)
                else:
                    budget = min(self.cash, current_equity * MAX_POSITION_WEIGHT)
                gate = trade_guard.evaluate_pre_trade_risk(
                    code=code,
                    planned_amount=budget,
                    total_equity=current_equity,
                    peak_equity=self.circuit.risk_peak_equity,
                    daily_buy_count=day_buys,
                    limits=risk_limits,
                )
                if not gate["allowed"]:
                    continue
                budget *= min(gate["scale_factor"],self.circuit.position_scale_cap or 1.0)
                shares, buy_cost = _calc_buy_shares(
                    budget,
                    self.cash,
                    fill_entry,
                    self.extra_cost_rate,
                    trade_date_ymd=day_str,
                    code=code,
                )
                if shares <= 0:
                    continue
                if self.sizing_mode == "cpr_risk" and (shares * fill_entry) < MIN_CPR_ORDER_AMOUNT:
                    continue

                day_buys += 1
                self.circuit.record_buy()
                self.cash = _round2(self.cash - buy_cost)
                self.positions[code] = _Position(
                    code=code,
                    name=sig_name or str(sig["name"]),
                    strategy=str(sig["strategy"]),
                    reason=str(sig.get("reason") or ""),
                    signal_date=date_strs[sig_idx],
                    entry_date=day_str,
                    entry_idx=day_idx,
                    max_exit_idx=sig_idx + HOLD_HORIZON_DAYS,
                    entry=fill_entry,
                    stop=_round2(stop),
                    target=_round2(target),
                    shares=shares,
                    buy_cost=buy_cost,
                    last_close=c,
                    partial_taken=False,
                )
            self.pending_signals = []

        # 1.5 退市零回收核销：停牌至退市的持仓不再永久沿用停牌前收盘价虚挂净值
        self._writeoff_delisted(day_ms, day_str, prepared_map)

        # 2. 已有持仓（满足 T+1，即 entry_idx < day_idx）的退出判定
        to_close: list[tuple[str, float, str]] = []
        for code, pos in self.positions.items():
            stock = prepared_map.get(code)
            bar = _extract_valid_bar(stock, day_ms) if stock is not None else None
            if bar is not None:
                o, c, h, l, v = bar
                pos.last_close = c
            else:
                continue

            # T+1 限制与涨跌停/停牌限制：统一仅按开盘已知信息检查跌停/停牌，杜绝全天 high/low 前视
            if pos.entry_idx >= day_idx:
                continue
            prev_c = _extract_prev_close(stock, day_ms) if stock is not None else None
            pos_name = self._day_name(day_ms, code, pos.name) or pos.name
            can_sell_open, _ = trade_guard.check_open_execution(
                side="sell",
                open_price=o,
                volume=v,
                prev_close=prev_c,
                code=code,
                name=pos_name,
                list_date=self._list_date(code),
                trade_date=day_str,
            )
            if not can_sell_open:
                continue

            if o <= pos.stop:
                to_close.append((code, o, "gap_stop"))
            elif o >= pos.target and (not pos.partial_taken or not self.partial_take_profit):
                to_close.append((code, o, "take_profit"))
            elif l <= pos.stop:
                # 同日双触止损与止盈时优先止损
                to_close.append((code, pos.stop, "stop_loss"))
            elif h >= pos.target and (not pos.partial_taken or not self.partial_take_profit):
                to_close.append((code, pos.target, "take_profit"))
            elif day_idx >= pos.max_exit_idx:
                to_close.append((code, c, "time_exit"))

        for code, exit_price, exit_reason in to_close:
            pos = self.positions.get(code)
            if pos is None:
                continue
            raw_exit_px = trade_guard.apply_slippage(exit_price, "sell", self.slippage_bps)
            exit_px = _round2(raw_exit_px)

            do_partial = False
            sell_shares = pos.shares
            if self.partial_take_profit and exit_reason == "take_profit" and not pos.partial_taken:
                half_shares = (pos.shares // LOT_SIZE // 2) * LOT_SIZE
                if LOT_SIZE <= half_shares < pos.shares:
                    do_partial = True
                    sell_shares = half_shares

            recorded_stop = pos.stop
            if do_partial:
                alloc_buy_cost = _round2(pos.buy_cost * (sell_shares / pos.shares))
                rem_shares = pos.shares - sell_shares
                rem_buy_cost = _round2(pos.buy_cost - alloc_buy_cost)
                pos.shares = rem_shares
                pos.buy_cost = rem_buy_cost
                # 剩余仓位止损上移至每股含费成本价保护（不低于原止损）
                breakeven_stop = _round2(rem_buy_cost / rem_shares)
                if breakeven_stop > pos.stop:
                    pos.stop = breakeven_stop
                pos.partial_taken = True
                actual_reason = "partial_take_profit"
            else:
                self.positions.pop(code, None)
                alloc_buy_cost = pos.buy_cost
                actual_reason = exit_reason

            sell_notional = sell_shares * exit_px
            sell_fee = _sell_fee(sell_notional, trade_date_ymd=day_str, code=code) + _round2(
                sell_notional * self.extra_cost_rate
            )
            sell_net = _round2(sell_notional - sell_fee)
            self.cash = _round2(self.cash + sell_net)
            self.year_trades += 1

            trade_ret_pct = _round2((sell_net - alloc_buy_cost) / alloc_buy_cost * 100.0)
            self.closed_trades.append(
                {
                    "code": pos.code,
                    "name": pos.name,
                    "strategy": pos.strategy,
                    "signal_date": pos.signal_date,
                    "entry_date": pos.entry_date,
                    "exit_date": day_str,
                    "entry": pos.entry,
                    "stop": recorded_stop,
                    "target": pos.target,
                    "exit": exit_px,
                    "shares": sell_shares,
                    "fees": _round2(alloc_buy_cost - sell_shares * pos.entry + sell_fee),
                    "net_pnl": _round2(sell_net - alloc_buy_cost),
                    "exit_reason": actual_reason,
                    "return_pct": trade_ret_pct,
                    "reason": pos.reason,
                }
            )

        # 3. 收盘持仓盯市与组合最大回撤更新
        market_value = sum(p.shares * p.last_close for p in self.positions.values())
        equity = self.cash + market_value
        if equity > self.peak_equity:
            self.peak_equity = equity
        elif self.peak_equity > 0.0:
            dd_pct = (self.peak_equity - equity) / self.peak_equity * 100.0
            if dd_pct > self.max_drawdown_pct:
                self.max_drawdown_pct = dd_pct
        self.circuit.on_period_end(equity,has_holdings=bool(self.positions))
        self.year_last_equity = equity

    def queue_signals(self, day_idx: int, candidates: list[dict[str, Any]]) -> None:
        if not candidates:
            return
        candidates.sort(key=lambda r: (-float(r["score"]), str(r["code"])))
        top_signals = candidates[:DAILY_TOP_K]
        self.total_signals += len(top_signals)
        self.pending_signals = [(day_idx, sig) for sig in top_signals]

    def finalize(self, *, start_ms: int | None) -> dict[str, Any]:
        self._flush_year()
        self.closed_trades.sort(key=lambda t: (t["entry_date"], t["exit_date"], t["code"]))
        trade_count = len(self.closed_trades)

        if trade_count == 0 and not self.positions:
            return {
                "summary": {
                    "signals": self.total_signals,
                    "trades": 0,
                    "win_rate": None,
                    "return_pct": None,
                    "max_drawdown": None,
                },
                "trades": [],
                "annual": [],
                "assumptions": _build_assumptions(strategy=self.strategy, start_ms=start_ms),
            }

        final_equity = self.cash + sum(p.shares * p.last_close for p in self.positions.values())
        win_rate = (
            _round2(sum(1 for t in self.closed_trades if t["return_pct"] > 0) / trade_count * 100.0)
            if trade_count > 0
            else None
        )
        total_return_pct = _round2((final_equity - INITIAL_CASH) / INITIAL_CASH * 100.0)

        return {
            "summary": {
                "signals": self.total_signals,
                "trades": trade_count,
                "win_rate": win_rate,
                "return_pct": total_return_pct,
                "max_drawdown": _round2(self.max_drawdown_pct),
                **({"writeoff_count": self.writeoff_count, "writeoff_amount": self.writeoff_amount}
                   if self.writeoff_count else {}),
            },
            "trades": self.closed_trades,
            "annual": self.annual,
            "assumptions": _build_assumptions(strategy=self.strategy, start_ms=start_ms),
        }


def _ms_to_ymd(date_ms: int) -> str:
    return datetime.fromtimestamp(date_ms / 1000.0, SH_TZ).strftime("%Y-%m-%d")


def _to_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if not math.isfinite(val):
        return None
    return val


def _to_valid_date_ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        val = int(value)
    else:
        val = int(value)
    return val if val > 0 else None


def _round2(value: float) -> float:
    return round(float(value), 2)


def _buy_fee(notional: float, trade_date_ymd: str | None = None, code: str = "") -> float:
    return trade_guard.calc_ashare_total_fee("buy", notional, trade_date_ymd=trade_date_ymd, code=code)


def _sell_fee(notional: float, trade_date_ymd: str | None = None, code: str = "") -> float:
    return trade_guard.calc_ashare_total_fee("sell", notional, trade_date_ymd=trade_date_ymd, code=code)


def _find_bar_window_bounds(
    bars: Sequence[Any],
    first_needed_ms: int,
    last_needed_ms: int,
) -> tuple[int, int] | None:
    """对按 date_ms 升序排列的长历史做 O(log N) 窗口定位，仅保留预热与回放区间。

    若检测到样本非单调或首尾异常，返回 (0, len(bars)) 退回全量扫描以保证严谨性。
    若整只股票完全落在回放区间之外，返回 None 直接跳过。
    """
    n = len(bars)
    if n == 0:
        return None
    if n <= EVAL_WINDOW_BARS + 32:
        return 0, n

    first_raw = bars[0]
    last_raw = bars[-1]
    if not isinstance(first_raw, dict) or not isinstance(last_raw, dict):
        return 0, n
    first_ms = _to_valid_date_ms(first_raw.get("date_ms"))
    last_ms = _to_valid_date_ms(last_raw.get("date_ms"))
    if first_ms is None or last_ms is None or first_ms > last_ms:
        return 0, n

    # 二分定位首个 >= first_needed_ms 的位置（遇非字典/无序即安全退回全量扫描）
    lo, hi = 0, n
    while lo < hi:
        mid = (lo + hi) // 2
        raw = bars[mid]
        if not isinstance(raw, dict):
            return 0, n
        mid_ms = _to_valid_date_ms(raw.get("date_ms"))
        if mid_ms is None:
            return 0, n
        if mid_ms < first_needed_ms:
            lo = mid + 1
        else:
            hi = mid
    first_pos = lo

    # 二分定位最后一个 <= last_needed_ms 的位置 + 1
    lo2, hi2 = first_pos, n
    while lo2 < hi2:
        mid = (lo2 + hi2) // 2
        raw = bars[mid]
        if not isinstance(raw, dict):
            return 0, n
        mid_ms = _to_valid_date_ms(raw.get("date_ms"))
        if mid_ms is None:
            return 0, n
        if mid_ms <= last_needed_ms:
            lo2 = mid + 1
        else:
            hi2 = mid
    end_pos = lo2

    # 快速确认首尾与定位点满足升序，防止乱序数据被误裁剪
    if first_pos < n and first_pos > 0:
        prev_raw = bars[first_pos - 1]
        cur_raw = bars[first_pos]
        if not isinstance(prev_raw, dict) or not isinstance(cur_raw, dict):
            return 0, n
        p_ms = _to_valid_date_ms(prev_raw.get("date_ms"))
        c_ms = _to_valid_date_ms(cur_raw.get("date_ms"))
        if p_ms is None or c_ms is None or p_ms >= c_ms:
            return 0, n

    if first_pos >= n and last_ms < first_needed_ms:
        return None
    if end_pos == 0 and first_ms > last_needed_ms:
        return None

    start_pos = max(0, first_pos - (EVAL_WINDOW_BARS - 1))
    return start_pos, max(start_pos, end_pos)


def _prepare_stock(
    code: str,
    name: str,
    bars: Any,
    *,
    skip_excluded_name: bool,
    first_needed_ms: int,
    last_needed_ms: int,
) -> _PreparedStock | None:
    if not isinstance(code, str) or not isinstance(name, str):
        return None
    clean_code = code.strip()
    clean_name = name.strip()
    if not clean_code:
        return None
    if skip_excluded_name and pick_strategy._is_excluded_name(clean_name):
        return None
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)) or not bars:
        return None

    bounds = _find_bar_window_bounds(bars, first_needed_ms, last_needed_ms)
    if bounds is None:
        return None
    offset, end_pos = bounds
    if end_pos <= offset:
        return None

    date_ms_arr = array("q")
    closes = array("d")
    vols = array("d")
    close_ps = array("d", [0.0])
    vol_ps = array("d", [0.0])
    invalid_indices: list[int] = []

    prev_date: int | None = None
    has_order_error = False
    has_any_valid_date = False
    c_acc = 0.0
    v_acc = 0.0

    for local_idx, raw_idx in enumerate(range(offset, end_pos)):
        raw = bars[raw_idx]
        if not isinstance(raw, dict):
            invalid_indices.append(local_idx)
            date_ms_arr.append(-1)
            closes.append(0.0)
            vols.append(0.0)
            close_ps.append(c_acc)
            vol_ps.append(v_acc)
            has_order_error = True
            continue

        d_ms = _to_valid_date_ms(raw.get("date_ms"))
        o = _to_finite_float(raw.get("open_price"))
        c = _to_finite_float(raw.get("close_price"))
        h = _to_finite_float(raw.get("high_price"))
        l = _to_finite_float(raw.get("low_price"))
        v = _to_finite_float(raw.get("volume"))

        bar_valid = (
            d_ms is not None
            and o is not None
            and c is not None
            and h is not None
            and l is not None
            and v is not None
            and o > 0
            and c > 0
            and h > 0
            and l > 0
            and v >= 0
            and h >= max(o, c)
            and l <= min(o, c)
            and h >= l
        )

        if d_ms is not None:
            has_any_valid_date = True
            if prev_date is not None and d_ms <= prev_date:
                bar_valid = False
                has_order_error = True
            prev_date = d_ms
            date_ms_arr.append(d_ms)
        else:
            date_ms_arr.append(-1)
            has_order_error = True

        if not bar_valid:
            invalid_indices.append(local_idx)

        c_val = c if (c is not None and c > 0) else 0.0
        v_val = v if (v is not None and v >= 0) else 0.0
        closes.append(c_val)
        vols.append(v_val)
        c_acc += c_val
        v_acc += v_val
        close_ps.append(c_acc)
        vol_ps.append(v_acc)

    if not has_any_valid_date:
        return None

    fallback_map: dict[int, int] | None = None
    if has_order_error:
        fallback_map = {}
        prev_d: int | None = None
        for local_idx, d_ms in enumerate(date_ms_arr):
            if d_ms <= 0:
                continue
            if prev_d is not None and d_ms <= prev_d:
                prev_d = d_ms
                continue
            if d_ms not in fallback_map:
                fallback_map[d_ms] = local_idx
            prev_d = d_ms
        if not fallback_map:
            return None

    return _PreparedStock(
        code=clean_code,
        name=clean_name,
        raw_bars=bars,
        offset=offset,
        n_bars=end_pos - offset,
        date_ms=date_ms_arr,
        closes=closes,
        vols=vols,
        close_ps=close_ps,
        vol_ps=vol_ps,
        invalid_indices=invalid_indices,
        has_order_error=has_order_error,
        fallback_date_to_idx=fallback_map,
    )


def _locate_local_idx(stock: _PreparedStock, day_ms: int) -> int | None:
    if stock.fallback_date_to_idx is not None:
        return stock.fallback_date_to_idx.get(day_ms)
    pos = bisect_left(stock.date_ms, day_ms)
    if pos < stock.n_bars and stock.date_ms[pos] == day_ms:
        return pos
    return None


def _has_invalid_in_window(stock: _PreparedStock, local_start: int, local_idx: int) -> bool:
    inv = stock.invalid_indices
    if not inv:
        return False
    pos = bisect_left(inv, local_start)
    return pos < len(inv) and inv[pos] <= local_idx


def _passes_prefilter(stock: _PreparedStock, idx: int, strategy: str) -> bool:
    """与 pick_strategy.evaluate 严格一致的 O(1) 必要条件预筛（零漏报）。"""
    raw_idx = stock.offset + idx
    if raw_idx + 1 < pick_strategy.MIN_BARS:
        return False

    # 若存在乱序错误，交给 evaluate_fn 做精确判定，避免误杀
    if stock.has_order_error:
        return True

    window_start_raw = max(0, raw_idx + 1 - EVAL_WINDOW_BARS)
    local_start = window_start_raw - stock.offset
    if _has_invalid_in_window(stock, local_start, idx):
        return False

    vol = stock.vols[idx]
    if vol <= 0.0:
        return False

    vol_ps = stock.vol_ps
    vol_ma20 = (vol_ps[idx] - vol_ps[idx - 20]) * 0.05
    if vol_ma20 <= 0.0:
        return False

    # 优先过滤量比中性区间（约占日常交易日 50%+），大幅减少后续均线计算
    vol_ratio = vol / vol_ma20
    maybe_breakout = (1.5 - _EPS) <= vol_ratio <= (6.0 + _EPS)
    maybe_pullback = vol_ratio <= 0.80 + _EPS
    if strategy == "breakout":
        if not maybe_breakout:
            return False
    elif strategy == "pullback":
        if not maybe_pullback:
            return False
    elif not (maybe_breakout or maybe_pullback):
        return False

    close_ps = stock.close_ps
    ma20 = (close_ps[idx + 1] - close_ps[idx - 19]) * 0.05
    ma20_prev5 = (close_ps[idx - 4] - close_ps[idx - 24]) * 0.05
    if ma20 <= ma20_prev5 - _EPS:
        return False

    ma10 = (close_ps[idx + 1] - close_ps[idx - 9]) * 0.1
    if ma10 < ma20 * 0.995 - _EPS:
        return False

    close = stock.closes[idx]
    if close < ma20 * 0.99 - _EPS:
        return False

    # 共同过热过滤（近 5 日涨幅 <= 18%，相对 MA20 乖离 <= 12%）
    close_5d_ago = stock.closes[idx - 5]
    if (close - close_5d_ago) / close_5d_ago > 0.18 + _EPS:
        return False
    if (close - ma20) / ma20 > 0.12 + _EPS:
        return False

    raw_bar = stock.raw_bars[raw_idx]
    high = float(raw_bar["high_price"])
    low = float(raw_bar["low_price"])
    if math.isclose(high, low, rel_tol=1e-9, abs_tol=1e-9):
        return False

    if maybe_breakout:
        open_p = float(raw_bar["open_price"])
        if close <= open_p - _EPS:
            return False
    else:
        # maybe_pullback：上升趋势明确且盘中回踩至 MA10/MA20 支撑区域
        if ma10 <= ma20 - _EPS:
            return False
        if low > ma10 * 1.015 + _EPS and low > ma20 * 1.02 + _EPS:
            return False

    return True


def _extract_valid_bar(stock: _PreparedStock, date_ms: int) -> tuple[float, float, float, float, float] | None:
    local_idx = _locate_local_idx(stock, date_ms)
    if local_idx is None:
        return None
    raw = stock.raw_bars[stock.offset + local_idx]
    if not isinstance(raw, dict):
        return None
    o = _to_finite_float(raw.get("open_price"))
    c = _to_finite_float(raw.get("close_price"))
    h = _to_finite_float(raw.get("high_price"))
    l = _to_finite_float(raw.get("low_price"))
    v = _to_finite_float(raw.get("volume"))
    if (
        o is None
        or c is None
        or h is None
        or l is None
        or v is None
        or o <= 0
        or c <= 0
        or h <= 0
        or l <= 0
        or v < 0
        or h < max(o, c)
        or l > min(o, c)
    ):
        return None
    return o, c, h, l, v


def _extract_prev_close(stock: _PreparedStock, date_ms: int) -> float | None:
    local_idx = _locate_local_idx(stock, date_ms)
    if local_idx is None or local_idx <= 0:
        return None
    pc = stock.closes[local_idx - 1]
    return float(pc) if pc > 0 else None


def _calc_buy_shares(
    budget: float,
    cash: float,
    entry: float,
    extra_cost_rate: float = 0.0,
    *,
    trade_date_ymd: str | None = None,
    code: str = "",
) -> tuple[int, float]:
    """按 100 股整数倍计算可买股数与含费用总成本，严格不超过预算与可用现金。"""
    cap = min(budget, cash)
    if cap <= MIN_COMMISSION or entry <= 0:
        return 0, 0.0
    lot_notional = entry * LOT_SIZE
    lots = int(cap // lot_notional)
    while lots > 0:
        shares = lots * LOT_SIZE
        notional = shares * entry
        total_cost = _round2(
            notional
            + _buy_fee(notional, trade_date_ymd=trade_date_ymd, code=code)
            + _round2(notional * extra_cost_rate)
        )
        if total_cost <= cap + 1e-9:
            return shares, total_cost
        lots -= 1
    return 0, 0.0


def _build_assumptions(*, strategy: str = "all", start_ms: int | None = None) -> list[str]:
    strategy_label = _STRATEGY_LABELS.get(strategy, strategy)
    if start_ms is None:
        window_desc = (
            f"回放窗口选取最近 {SIGNAL_WINDOW_DAYS} 个拥有完整 {HOLD_HORIZON_DAYS} 个后续交易日的信号日，"
            f"按策略口径（{strategy_label}）独立过滤后每日按技术分从高到低取前 {DAILY_TOP_K} 个信号。"
        )
    else:
        start_ymd = _ms_to_ymd(start_ms)
        window_desc = (
            f"回放区间从 {start_ymd}（含，非交易日顺延至下一交易日）起直至最后一个拥有完整 {HOLD_HORIZON_DAYS} 个后续交易日的信号日，"
            f"起始日之前历史数据仅用于指标预热；按策略口径（{strategy_label}）独立过滤后每日按技术分从高到低取前 {DAILY_TOP_K} 个信号。"
        )
    return [
        f"信号生成严格按交易日滚动截断历史日线，每次仅传入当日及之前最多 {EVAL_WINDOW_BARS} 根已完成日线（覆盖策略最大回看窗口 MA60）调用 pick_strategy.evaluate，严格杜绝未来信息。",
        window_desc,
        "回撤达25%暂停新开仓，连续空仓3个交易日后按半额预算试探，保留全期最大回撤。",
        "仅在信号次日检查入场条件：次日开盘价 <= 触发价且盘中最高价 >= 触发价时按触发价成交；若次日向上跳空、停牌无量或开盘涨停封板则放弃；开盘止损/止盈遇开盘跌停或停牌顺延，非开盘卖出遇一字跌停顺延至下一可成交交易日。",
        "严格执行 A 股 T+1 制度（买入当日不可卖出），单票不重复建仓；各策略独立核算初始资金 10 万元，单笔目标仓位不超过当前组合总权益的 20% 且不超过可用现金，按 100 股整数倍买入，并在组合回撤 >= 15% 时自动减半仓、>= 25% 触发事前风控暂停新开仓。",
        "退出判定按优先级执行：跳空低开至止损位及以下按开盘价止损（gap_stop）；盘中同时触及止损与止盈时优先按止损价止损（stop_loss）；未触止损且触及止盈位按止盈价卖出（跳空高开越过止盈位按开盘价，take_profit）；持有至信号后第 10 个交易日收盘仍未触发则按当日收盘价退出（time_exit）。",
        "交易成本按双边佣金万分之 2.5（单笔最低 5 元）、双边过户费 0.001%、卖出印花税（2023-08-28 前 0.1%，此后 0.05%）及默认单边滑点 10 bps 计提；组合净值、最大回撤及分年度 annual 收益均按日收盘持仓盯市计算（按东八区日历年，以上年末总权益为次年基数，trades 按平仓年份统计），无有效数据或无成交时统计指标返回 null 不伪造。",
    ]


def _empty_result(*, strategy: str = "all", start_ms: int | None = None) -> dict[str, Any]:
    return {
        "summary": {
            "signals": 0,
            "trades": 0,
            "win_rate": None,
            "return_pct": None,
            "max_drawdown": None,
        },
        "trades": [],
        "annual": [],
        "assumptions": _build_assumptions(strategy=strategy, start_ms=start_ms),
    }


def _normalize_dates(dates: Any) -> list[int]:
    if not isinstance(dates, Sequence) or isinstance(dates, (str, bytes)):
        return []
    cleaned: list[int] = []
    seen: set[int] = set()
    for raw in dates:
        ms = _to_valid_date_ms(raw)
        if ms is None or ms in seen:
            continue
        seen.add(ms)
        cleaned.append(ms)
    cleaned.sort()
    return cleaned


def _validate_strategy(strategy: Any) -> str:
    if not isinstance(strategy, str) or strategy not in VALID_STRATEGIES:
        raise ValueError(f"Unsupported strategy {strategy!r}; expected one of {VALID_STRATEGIES}")
    return strategy


def _run_backtest(
    histories: Mapping[str, Sequence[dict[str, Any]]] | None,
    names: Mapping[str, str] | None,
    dates: Sequence[int] | None,
    *,
    start_ms: int | None,
    strategies: tuple[str, ...],
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    sizing_mode: str = "fixed_weight",
    partial_take_profit: bool = False,
) -> dict[str, dict[str, Any]]:
    if sizing_mode not in VALID_SIZING_MODES:
        raise ValueError(f"Unsupported sizing_mode {sizing_mode!r}; expected one of {VALID_SIZING_MODES}")
    valid_start_ms: int | None = None
    if start_ms is not None:
        valid_start_ms = _to_valid_date_ms(start_ms)
        if valid_start_ms is None:
            return {s: _empty_result(strategy=s, start_ms=None) for s in strategies}

    date_list = _normalize_dates(dates)
    if not date_list or not isinstance(histories, Mapping) or not isinstance(names, Mapping):
        return {s: _empty_result(strategy=s, start_ms=valid_start_ms) for s in strategies}

    total_days = len(date_list)
    max_sig_idx = total_days - 1 - HOLD_HORIZON_DAYS
    if max_sig_idx < 0:
        return {s: _empty_result(strategy=s, start_ms=valid_start_ms) for s in strategies}

    if valid_start_ms is None:
        start_sig_idx = max(0, max_sig_idx - (SIGNAL_WINDOW_DAYS - 1))
    else:
        start_sig_idx = bisect_left(date_list, valid_start_ms)
        if start_sig_idx > max_sig_idx:
            return {s: _empty_result(strategy=s, start_ms=valid_start_ms) for s in strategies}

    sim_end_idx = max_sig_idx + HOLD_HORIZON_DAYS
    first_needed_ms = date_list[start_sig_idx]
    last_needed_ms = date_list[sim_end_idx]

    evaluate_fn = pick_strategy.evaluate
    use_prefilter = evaluate_fn is _DEFAULT_EVALUATE
    prefilter_mode = strategies[0] if len(strategies) == 1 else "all"

    prepared_map: dict[str, _PreparedStock] = {}
    for code, bars in histories.items():
        name = names.get(code, "")
        stock = _prepare_stock(
            code,
            name,
            bars,
            skip_excluded_name=use_prefilter,
            first_needed_ms=first_needed_ms,
            last_needed_ms=last_needed_ms,
        )
        if stock is not None:
            prepared_map[stock.code] = stock

    if not prepared_map:
        return {s: _empty_result(strategy=s, start_ms=valid_start_ms) for s in strategies}

    prepared_stocks = list(prepared_map.values())
    cursors = [0] * len(prepared_stocks)
    date_strs = [_ms_to_ymd(ms) for ms in date_list]
    date_years = [int(s[:4]) for s in date_strs]

    members_map = getattr(names, "members", None)
    def _list_date_lookup(code: str) -> str | None:
        if not isinstance(members_map, Mapping):
            return None
        rec = members_map.get(code)
        if isinstance(rec, Sequence) and not isinstance(rec, (str, bytes)) and len(rec) >= 2:
            val = rec[1]
            if isinstance(val, str) and val.strip():
                return val.strip()
        return None
    portfolios = {
        s: _Portfolio(
            strategy=s,
            slippage_bps=slippage_bps,
            sizing_mode=sizing_mode,
            partial_take_profit=partial_take_profit,
            list_date_at=_list_date_lookup if isinstance(members_map, Mapping) else None,
        )
        for s in strategies
    }
    want_all = "all" in portfolios
    want_breakout = "breakout" in portfolios
    want_pullback = "pullback" in portfolios

    # 从首个信号日推进至最后一个信号日的第 10 个后续交易日
    for day_idx in range(start_sig_idx, sim_end_idx + 1):
        day_ms = date_list[day_idx]
        day_str = date_strs[day_idx]
        day_year = date_years[day_idx]

        # 1~3. 各策略独立执行入场、T+1 退出与收盘盯市
        for portfolio in portfolios.values():
            portfolio.step_day(
                day_idx=day_idx,
                day_ms=day_ms,
                day_str=day_str,
                day_year=day_year,
                date_strs=date_strs,
                prepared_map=prepared_map,
            )

        # 4. 收盘后在信号日窗口内共享扫描一次，滚动截断历史并分发给各策略独立取 Top 5
        if day_idx <= max_sig_idx:
            all_candidates: list[dict[str, Any]] = []
            breakout_candidates: list[dict[str, Any]] = []
            pullback_candidates: list[dict[str, Any]] = []

            for s_i, stock in enumerate(prepared_stocks):
                if stock.fallback_date_to_idx is not None:
                    local_idx = stock.fallback_date_to_idx.get(day_ms)
                    if local_idx is None:
                        continue
                else:
                    pos = cursors[s_i]
                    d_arr = stock.date_ms
                    n_bars = stock.n_bars
                    while pos < n_bars and d_arr[pos] < day_ms:
                        pos += 1
                    cursors[s_i] = pos
                    if pos >= n_bars or d_arr[pos] != day_ms:
                        continue
                    local_idx = pos

                if use_prefilter and not _passes_prefilter(stock, local_idx, prefilter_mode):
                    continue

                # 严格截断至当日且仅保留策略最大回看窗口（60 根日线），杜绝未来信息并避免长测 O(N^2)
                raw_idx = stock.offset + local_idx
                slice_start = max(0, raw_idx + 1 - EVAL_WINDOW_BARS)
                result = evaluate_fn(stock.code, stock.name, stock.raw_bars[slice_start : raw_idx + 1])
                if result is None:
                    continue

                if want_all:
                    all_candidates.append(result)
                sig_strategy = result.get("strategy")
                if want_breakout and sig_strategy == "breakout":
                    breakout_candidates.append(result)
                elif want_pullback and sig_strategy == "pullback":
                    pullback_candidates.append(result)

            if want_all and all_candidates:
                portfolios["all"].queue_signals(day_idx, all_candidates)
            if want_breakout and breakout_candidates:
                portfolios["breakout"].queue_signals(day_idx, breakout_candidates)
            if want_pullback and pullback_candidates:
                portfolios["pullback"].queue_signals(day_idx, pullback_candidates)

    return {s: portfolios[s].finalize(start_ms=valid_start_ms) for s in strategies}


def backtest(
    histories: Mapping[str, Sequence[dict[str, Any]]] | None,
    names: Mapping[str, str] | None,
    dates: Sequence[int] | None,
    *,
    start_ms: int | None = None,
    strategy: str = "all",
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    sizing_mode: str = "fixed_weight",
    partial_take_profit: bool = False,
) -> dict[str, Any]:
    """执行历史形态策略滚动回放并返回汇总统计、逐笔成交、年度盯市与假设说明。"""
    clean_strategy = _validate_strategy(strategy)
    results = _run_backtest(
        histories,
        names,
        dates,
        start_ms=start_ms,
        strategies=(clean_strategy,),
        slippage_bps=slippage_bps,
        sizing_mode=sizing_mode,
        partial_take_profit=partial_take_profit,
    )
    return results[clean_strategy]


def backtest_all(
    histories: Mapping[str, Sequence[dict[str, Any]]] | None,
    names: Mapping[str, str] | None,
    dates: Sequence[int] | None,
    start_ms: int | None = None,
    *,
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    sizing_mode: str = "fixed_weight",
    partial_take_profit: bool = False,
) -> dict[str, dict[str, Any]]:
    """共享单次信号扫描，同时返回 all / breakout / pullback 三种策略的独立回放结果。"""
    return _run_backtest(
        histories,
        names,
        dates,
        start_ms=start_ms,
        strategies=VALID_STRATEGIES,
        slippage_bps=slippage_bps,
        sizing_mode=sizing_mode,
        partial_take_profit=partial_take_profit,
    )
