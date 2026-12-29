"""滚动调仓组合仿真引擎（仅依赖标准库，复用 qlib_factors 与 trade_guard 规则，无未来信息）。

支持：
- 按 dates[offset::15] 收盘信号、次日开盘成交，每日收盘盯市至回测区间最后一天；
- 10 万元独立账户、Top8-Drop2 滚动换仓、100 股一手、A 股 T+1、双边佣金与卖出印花税；
- 复用 trade_guard 拟真撮合边界（停牌/一字涨跌停）、事前风控闸门与回撤熔断试探恢复；
- dynamic=False 等额配置；dynamic=True 按 regime exposure 总仓位上限与 20 日波动率反比配置，
  并在弱市/超配时主动减持。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

if __package__:
    from . import qlib_factors, trade_guard
else:
    import qlib_factors
    import trade_guard

DEFAULT_INITIAL_CASH = 100_000.0
DEFAULT_TOPK = 8
DEFAULT_N_DROP = 2
DEFAULT_REBALANCE_STEP = 15
DEFAULT_VOL_FALLBACK = 0.02
MIN_VOL_FLOOR = 0.005
EXPOSURE_TRIM_BUFFER = 1.02


def _to_finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _normalize_dates(dates: Sequence[int]) -> list[int]:
    cleaned = sorted(
        {
            int(d)
            for d in dates
            if isinstance(d, (int, float)) and not isinstance(d, bool) and math.isfinite(float(d))
        }
    )
    return cleaned


def _normalize_ranking(
    raw_items: Sequence[Sequence[Any]] | None,
) -> list[tuple[float, str, float | None]]:
    """标准化单日排名列表为按分降序的 [(score, code, vol)]。"""
    if not raw_items:
        return []
    parsed: list[tuple[float, str, float | None]] = []
    for item in raw_items:
        if not isinstance(item, Sequence) or isinstance(item, (str, bytes)) or len(item) < 2:
            continue
        score = _to_finite(item[0])
        if score is None:
            continue
        code = str(item[1]).strip()
        if not code:
            continue
        vol = _to_finite(item[2]) if len(item) >= 3 else None
        if vol is not None and vol <= 0:
            vol = None
        parsed.append((score, code, vol))
    parsed.sort(key=lambda x: (-x[0], x[1]))
    return parsed


def _parse_regime(raw_regime: Mapping[str, Any] | None) -> tuple[str, float]:
    if not isinstance(raw_regime, Mapping):
        return "neutral", 1.0
    state = str(raw_regime.get("state") or "neutral").strip().lower()
    if state not in ("bull", "bear", "neutral"):
        state = "neutral"
    exp = _to_finite(raw_regime.get("exposure"))
    if exp is None:
        exp = 1.0
    exp = max(0.0, min(1.0, exp))
    return state, exp


def _extract_exits(names: Any) -> dict[str, int]:
    """安全提取可选的 names.exits 映射 {股票代码: 最后可交易日ms}。"""
    raw_exits = getattr(names, "exits", None)
    if not isinstance(raw_exits, Mapping):
        return {}
    exits: dict[str, int] = {}
    for raw_code, raw_day in raw_exits.items():
        code = str(raw_code).strip()
        day_val = _to_finite(raw_day)
        if not code or day_val is None:
            continue
        exits[code] = int(day_val)
    return exits


def _extract_list_date(names: Any, code: str) -> str | None:
    """安全提取可选的 names.members[code][1] 上市日期（YYYY-MM-DD）。"""
    members = getattr(names, "members", None)
    if not isinstance(members, Mapping):
        return None
    rec = members.get(code)
    if isinstance(rec, Sequence) and not isinstance(rec, (str, bytes)) and len(rec) >= 2:
        val = rec[1]
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _bar_open_price(bar: Sequence[Any] | None) -> float | None:
    if not bar or len(bar) < 1:
        return None
    val = _to_finite(bar[0])
    return val if (val is not None and val > 0) else None


def _bar_close_price(bar: Sequence[Any] | None) -> float | None:
    if not bar or len(bar) < 2:
        return None
    val = _to_finite(bar[1])
    return val if (val is not None and val > 0) else None


def _estimate_mv(
    holdings: Mapping[str, dict[str, Any]],
    day_bars: Mapping[str, Sequence[Any]],
) -> float:
    """按当日开盘价（无则沿用前收 last_price）估算当前持仓市值，仅使用开盘前已知信息。"""
    mv = 0.0
    for code, pos in holdings.items():
        op = _bar_open_price(day_bars.get(code))
        price = op if op is not None else float(pos["last_price"])
        mv += int(pos["shares"]) * price
    return mv


def _compute_inverse_vol_weights(
    codes: Sequence[str],
    vol_map: Mapping[str, float | None],
    max_single_weight: float,
) -> dict[str, float]:
    """按 20 日波动率反比计算归一化权重，并对极端单票权重做上限约束。"""
    if not codes:
        return {}
    valid_vols = sorted(v for v in (vol_map.get(c) for c in codes) if v is not None and v > 0)
    fallback_vol = valid_vols[len(valid_vols) // 2] if valid_vols else DEFAULT_VOL_FALLBACK

    raw_weights: dict[str, float] = {}
    for code in codes:
        v = vol_map.get(code)
        eff_vol = max(MIN_VOL_FLOOR, v if (v is not None and v > 0) else fallback_vol)
        raw_weights[code] = 1.0 / eff_vol

    total_raw = sum(raw_weights.values())
    if total_raw <= 0:
        equal = min(max_single_weight, 1.0 / len(codes))
        return {c: equal for c in codes}

    weights = {c: raw_weights[c] / total_raw for c in codes}
    if max_single_weight <= 0 or max_single_weight >= 1.0:
        return weights

    # 迭代裁剪超过单票上限的权重，并将余量按反波动率比例分配给未触顶标的
    capped: dict[str, float] = {}
    remaining = dict(raw_weights)
    budget_weight = 1.0
    while remaining:
        rem_sum = sum(remaining.values())
        if rem_sum <= 0 or budget_weight <= 1e-12:
            for c in remaining:
                capped[c] = 0.0
            break
        over = [c for c, rw in remaining.items() if (rw / rem_sum) * budget_weight > max_single_weight]
        if not over:
            for c, rw in remaining.items():
                capped[c] = (rw / rem_sum) * budget_weight
            break
        for c in over:
            capped[c] = max_single_weight
            budget_weight = max(0.0, budget_weight - max_single_weight)
            remaining.pop(c, None)

    return capped


def simulate(
    dates: Sequence[int],
    rankings: Mapping[int, Sequence[Sequence[Any]]],
    bars: Mapping[int, Mapping[str, Sequence[Any]]],
    names: Mapping[str, str],
    regimes: Mapping[int, Mapping[str, Any]],
    offset: int = 0,
    dynamic: bool = False,
    *,
    initial_cash: float = DEFAULT_INITIAL_CASH,
    topk: int = DEFAULT_TOPK,
    n_drop: int = DEFAULT_N_DROP,
    rebalance_step: int = DEFAULT_REBALANCE_STEP,
    drawdown_circuit_pct: float = 20.0,
    drawdown_scale_pct: float = 12.0,
    max_daily_buys: int | None = None,
    slippage_bps: float = trade_guard.DEFAULT_SLIPPAGE_BPS,
    enable_circuit_recovery: bool = True,
    circuit_cooldown_steps: int = 3,
    circuit_probe_scale: float = 0.5,
    circuit_probe_steps: int = 3,
) -> dict[str, Any]:
    """执行单个 offset 的滚动调仓仿真并返回绩效指标、每日净值与交易流水。"""
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset 必须为非负整数")
    if topk < 1 or n_drop < 0 or n_drop >= topk:
        raise ValueError("topk 与 n_drop 参数不合法")
    if rebalance_step < 1:
        raise ValueError("rebalance_step 必须为正整数")
    if initial_cash <= 0:
        raise ValueError("initial_cash 必须为正数")

    sorted_dates = _normalize_dates(dates)
    if not sorted_dates:
        return {
            "return_pct": 0.0,
            "max_drawdown": 0.0,
            "trade_count": 0,
            "avg_exposure_pct": 0.0,
            "nav": [],
            "trades": [],
            "writeoffs": [],
            "final_equity": round(float(initial_cash), 2),
            "total_fees": 0.0,
            "execution_stats": {
                "blocked_limit_up": 0,
                "blocked_limit_down": 0,
                "blocked_suspension": 0,
                "blocked_risk_gate": 0,
                "scaled_buys": 0,
                "active_trims": 0,
                "circuit_triggers": 0,
                "circuit_recoveries": 0,
                "probe_buys": 0,
                "writeoff_count": 0,
                "writeoff_amount": 0.0,
                "final_risk_state": "normal",
                "final_risk_peak_equity": round(float(initial_cash), 2),
            },
        }

    # 按 dates[offset::rebalance_step] 收盘信号，严格在次一交易日开盘执行（避免未来信息）
    date_pos = {d: i for i, d in enumerate(sorted_dates)}
    signal_dates = sorted_dates[offset::rebalance_step]
    exec_to_signal: dict[int, int] = {}
    for sig_ms in signal_dates:
        next_idx = date_pos[sig_ms] + 1
        if next_idx < len(sorted_dates):
            exec_to_signal[sorted_dates[next_idx]] = sig_ms

    exits = _extract_exits(names)
    cash = float(initial_cash)
    holdings: dict[str, dict[str, Any]] = {}  # code -> {shares, cost, last_price, buy_date_ms}
    trades: list[dict[str, Any]] = []
    writeoffs: list[dict[str, Any]] = []
    nav: list[float] = []
    daily_exposures: list[float] = []
    peak_equity = cash
    max_drawdown = 0.0
    total_fees = 0.0

    dd_guard = trade_guard.DrawdownCircuitGuard(
        initial_equity=cash,
        drawdown_circuit_pct=drawdown_circuit_pct,
        drawdown_scale_pct=drawdown_scale_pct,
        enable_recovery=enable_circuit_recovery,
        cooldown_steps=circuit_cooldown_steps,
        probe_scale_factor=circuit_probe_scale,
        probe_steps=circuit_probe_steps,
    )
    eff_max_daily_buys = topk if max_daily_buys is None else int(max_daily_buys)
    max_single_pct = max(35.0, 100.0 / topk + 5.0)
    risk_limits = trade_guard.RiskLimits(
        max_single_position_pct=max_single_pct,
        max_sector_positions=0,
        max_daily_buys=eff_max_daily_buys,
        drawdown_scale_pct=drawdown_scale_pct,
        drawdown_circuit_pct=drawdown_circuit_pct,
    )
    exec_stats: dict[str, Any] = {
        "blocked_limit_up": 0,
        "blocked_limit_down": 0,
        "blocked_suspension": 0,
        "blocked_risk_gate": 0,
        "scaled_buys": 0,
        "active_trims": 0,
        "circuit_triggers": 0,
        "circuit_recoveries": 0,
        "probe_buys": 0,
        "writeoff_count": 0,
        "writeoff_amount": 0.0,
        "final_risk_state": "normal",
        "final_risk_peak_equity": round(cash, 2),
    }

    lot_size = qlib_factors.LOT_SIZE

    def security_name(day, code):
        return (names.at(day,code) if hasattr(names,"at") else names.get(code)) or code

    def _writeoff_delisted(
        d_ms: int,
        d_ymd: str,
        day_bars: Mapping[str, Sequence[Any]],
    ) -> None:
        """对超过最后可交易日且无行情的退市持仓做零回收压力测试核销（不伪造成交）。"""
        if not exits or not holdings:
            return
        for code in sorted(holdings.keys()):
            last_day_ms = exits.get(code)
            if last_day_ms is None or d_ms <= last_day_ms:
                continue
            bar = day_bars.get(code)
            if _bar_open_price(bar) is not None or _bar_close_price(bar) is not None:
                continue
            pos = holdings.pop(code)
            held_shares = int(pos["shares"])
            last_price = float(pos["last_price"])
            writeoff_amount = round(held_shares * last_price, 2)
            cost_amount = round(float(pos["cost"]) * held_shares, 2)
            last_quote_ms = pos.get("last_quote_ms", pos["buy_date_ms"])
            last_ymd = qlib_factors._ms_to_ymd(last_quote_ms)
            stock_name = (
                (names.at(d_ms, code) if hasattr(names, "at") else names.get(code))
                or (names.at(last_day_ms, code) if hasattr(names, "at") else None)
                or names.get(code)
                or code
            )
            writeoffs.append(
                {
                    "date": d_ymd,
                    "date_ms": d_ms,
                    "code": code,
                    "name": stock_name,
                    "shares": held_shares,
                    "last_price": round(last_price, 2),
                    "amount": writeoff_amount,
                    "cost_amount": cost_amount,
                    "pnl": round(-cost_amount, 2),
                    "recovery": 0.0,
                    "last_tradable_date": last_ymd,
                    "last_tradable_date_ms": last_quote_ms,
                    "reason": f"超过最后可交易日({last_ymd})且无行情，按退市零回收压力测试核销",
                }
            )
            exec_stats["writeoff_count"] += 1
            exec_stats["writeoff_amount"] = round(exec_stats["writeoff_amount"] + writeoff_amount, 2)

    def _execute_sell(
        code: str,
        shares_to_sell: int,
        exec_ms: int,
        exec_ymd: str,
        day_bars: Mapping[str, Sequence[Any]],
        reason: str,
    ) -> bool:
        nonlocal cash, total_fees
        pos = holdings.get(code)
        if not pos or pos["buy_date_ms"] >= exec_ms:
            return False
        bar = day_bars.get(code)
        if not bar or len(bar) < 6:
            exec_stats["blocked_suspension"] += 1
            return False
        can_sell, block_reason = trade_guard.check_open_execution(
            side="sell",
            open_price=bar[0],
            volume=bar[4],
            prev_close=bar[5],
            code=code,
            name=security_name(exec_ms, code),
            list_date=_extract_list_date(names, code),
            trade_date=exec_ymd,
        )
        if not can_sell:
            if "跌停" in block_reason:
                exec_stats["blocked_limit_down"] += 1
            else:
                exec_stats["blocked_suspension"] += 1
            return False

        open_p = trade_guard.apply_slippage(float(bar[0]), "sell", slippage_bps)
        held_shares = int(pos["shares"])
        qty = min(held_shares, int(shares_to_sell))
        if qty <= 0:
            return False

        gross = round(open_p * qty, 2)
        fee = qlib_factors._sell_fee(gross, trade_date_ymd=exec_ymd, code=code)
        net_in = round(gross - fee, 2)
        pnl = round(net_in - float(pos["cost"]) * qty, 2)
        cash = round(cash + net_in, 2)
        total_fees = round(total_fees + fee, 2)

        remaining_shares = held_shares - qty
        if remaining_shares <= 0:
            holdings.pop(code, None)
        else:
            pos["shares"] = remaining_shares
            pos["last_price"] = open_p

        trades.append(
            {
                "date": exec_ymd,
                "date_ms": exec_ms,
                "side": "sell",
                "code": code,
                "name": security_name(exec_ms, code),
                "price": round(open_p, 2),
                "shares": qty,
                "fee": fee,
                "pnl": pnl,
                "reason": reason,
            }
        )
        return True

    for d_ms in sorted_dates:
        d_ymd = qlib_factors._ms_to_ymd(d_ms)
        day_bars = bars.get(d_ms) or {}

        # 0. 退市零回收核销：仅在严格超过最后可交易日且当日无价时触发，绝不预先使用未来退市信息
        _writeoff_delisted(d_ms, d_ymd, day_bars)

        # 若当日是调仓执行日，仅读取前一日收盘信号（rankings[sig_ms] 与 regimes[sig_ms]）并在开盘执行
        sig_ms = exec_to_signal.get(d_ms)
        if sig_ms is not None:
            ranked = _normalize_ranking(rankings.get(sig_ms))
            rank_pos = {code: idx for idx, (_, code, _) in enumerate(ranked)}
            score_map = {code: sc for sc, code, _ in ranked}
            vol_map = {code: vol for _, code, vol in ranked}
            regime_state, target_exposure = _parse_regime(regimes.get(sig_ms))

            # 1. TopK-Dropout 卖出：跌出前 topk 且满足 T+1 的最弱最多 n_drop 只
            if n_drop > 0 and holdings:
                sell_cands: list[tuple[int, str]] = []
                for code, pos in holdings.items():
                    if pos["buy_date_ms"] >= d_ms:
                        continue
                    r_idx = rank_pos.get(code, 999999)
                    if r_idx >= topk:
                        sell_cands.append((r_idx, code))
                sell_cands.sort(key=lambda x: (-x[0], x[1]))
                for r_idx, code in sell_cands[:n_drop]:
                    rank_label = f"#{r_idx + 1}" if r_idx < 999999 else "榜外"
                    _execute_sell(
                        code=code,
                        shares_to_sell=int(holdings[code]["shares"]),
                        exec_ms=d_ms,
                        exec_ymd=d_ymd,
                        day_bars=day_bars,
                        reason=f"跌出前{topk}名（{rank_label}）换弱卖出",
                    )

            # 2. 动态风控模式：弱市/超配主动减持，使持仓市值不超过 target_exposure 上限
            if dynamic and holdings:
                current_mv = _estimate_mv(holdings, day_bars)
                total_eq_est = cash + current_mv
                max_total_mv = total_eq_est * target_exposure

                if target_exposure <= 1e-6:
                    trim_order = sorted(
                        (
                            (rank_pos.get(c, 999999), c)
                            for c, p in holdings.items()
                            if p["buy_date_ms"] < d_ms
                        ),
                        key=lambda x: (-x[0], x[1]),
                    )
                    for _, code in trim_order:
                        if code not in holdings:
                            continue
                        ok = _execute_sell(
                            code=code,
                            shares_to_sell=int(holdings[code]["shares"]),
                            exec_ms=d_ms,
                            exec_ymd=d_ymd,
                            day_bars=day_bars,
                            reason=f"弱市({regime_state})目标仓位上限0%，主动清仓避险",
                        )
                        if ok:
                            exec_stats["active_trims"] += 1
                elif current_mv > max_total_mv * EXPOSURE_TRIM_BUFFER:
                    excess_mv = current_mv - max_total_mv
                    trim_order = sorted(
                        (
                            (rank_pos.get(c, 999999), c)
                            for c, p in holdings.items()
                            if p["buy_date_ms"] < d_ms
                        ),
                        key=lambda x: (-x[0], x[1]),
                    )
                    for _, code in trim_order:
                        if excess_mv <= 0 or code not in holdings:
                            break
                        pos = holdings[code]
                        op = _bar_open_price(day_bars.get(code))
                        if op is None:
                            exec_stats["blocked_suspension"] += 1
                            continue
                        held_shares = int(pos["shares"])
                        pos_val = held_shares * op
                        if pos_val <= excess_mv or held_shares <= lot_size:
                            sell_qty = held_shares
                        else:
                            lots_needed = int(math.ceil(excess_mv / (op * lot_size)))
                            sell_qty = min(held_shares, max(lot_size, lots_needed * lot_size))
                            if held_shares - sell_qty < lot_size:
                                sell_qty = held_shares
                        ok = _execute_sell(
                            code=code,
                            shares_to_sell=sell_qty,
                            exec_ms=d_ms,
                            exec_ymd=d_ymd,
                            day_bars=day_bars,
                            reason=f"弱市({regime_state})目标仓位上限{target_exposure * 100:.0f}%，主动减持",
                        )
                        if ok:
                            exec_stats["active_trims"] += 1
                            excess_mv -= sell_qty * op

            # 3. 买入补足 TopK（dynamic=False 等额；dynamic=True 按 exposure 上限与波动率反比配置）
            slots = topk - len(holdings)
            day_buys = 0
            if slots > 0 and cash > 1000.0 and (not dynamic or target_exposure > 1e-6):
                buy_pool: list[str] = []
                for _, code, _ in ranked[: topk * 2]:
                    if code in holdings:
                        continue
                    bar = day_bars.get(code)
                    if not bar or len(bar) < 6:
                        continue
                    if hasattr(names, "can_enter") and not names.can_enter(d_ms, code):
                        continue
                    can_buy, block_reason = trade_guard.check_open_execution(
                        side="buy",
                        open_price=bar[0],
                        volume=bar[4],
                        prev_close=bar[5],
                        code=code,
                        name=security_name(d_ms, code),
                        list_date=_extract_list_date(names, code),
                        trade_date=d_ymd,
                    )
                    if not can_buy:
                        if "涨停" in block_reason:
                            exec_stats["blocked_limit_up"] += 1
                        else:
                            exec_stats["blocked_suspension"] += 1
                        continue
                    buy_pool.append(code)
                    if len(buy_pool) >= slots:
                        break

                inv_weights: dict[str, float] = {}
                if dynamic and buy_pool:
                    target_codes = list(holdings.keys()) + buy_pool
                    max_w = max(0.10, (max_single_pct - 1.0) / 100.0)
                    inv_weights = _compute_inverse_vol_weights(target_codes, vol_map, max_w)

                for code in buy_pool:
                    if slots <= 0:
                        break
                    bar = day_bars.get(code)
                    if not bar:
                        continue
                    open_p = trade_guard.apply_slippage(float(bar[0]), "buy", slippage_bps)
                    current_mv = _estimate_mv(holdings, day_bars)
                    total_eq_est = cash + current_mv

                    if dynamic:
                        remaining_mv_room = max(0.0, total_eq_est * target_exposure - current_mv)
                        if remaining_mv_room < open_p * lot_size:
                            continue
                        weight = inv_weights.get(code, 1.0 / max(1, topk))
                        target_val = total_eq_est * target_exposure * weight
                        budget = min(cash * 0.995, remaining_mv_room, target_val)
                    else:
                        budget = min(cash * 0.995, total_eq_est / topk)

                    dd_guard.check_pre_buy(total_eq_est)
                    gate = trade_guard.evaluate_pre_trade_risk(
                        code=code,
                        planned_amount=budget,
                        total_equity=total_eq_est,
                        peak_equity=dd_guard.risk_peak_equity,
                        daily_buy_count=day_buys,
                        limits=risk_limits,
                        circuit_open=dd_guard.is_circuit_open,
                        scale_cap=dd_guard.position_scale_cap,
                    )
                    if not gate["allowed"]:
                        exec_stats["blocked_risk_gate"] += 1
                        continue
                    if gate["scale_factor"] < 1.0:
                        budget *= gate["scale_factor"]
                        exec_stats["scaled_buys"] += 1

                    lots = int(budget // (open_p * lot_size))
                    shares = lots * lot_size
                    if shares < lot_size:
                        continue

                    gross = round(open_p * shares, 2)
                    fee = qlib_factors._buy_fee(gross, trade_date_ymd=d_ymd, code=code)
                    if gross + fee > cash:
                        shares -= lot_size
                        if shares < lot_size:
                            continue
                        gross = round(open_p * shares, 2)
                        fee = qlib_factors._buy_fee(gross, trade_date_ymd=d_ymd, code=code)
                        if gross + fee > cash:
                            continue

                    cash = round(cash - gross - fee, 2)
                    total_fees = round(total_fees + fee, 2)
                    day_buys += 1
                    dd_guard.record_buy()
                    holdings[code] = {
                        "shares": shares,
                        "cost": (gross + fee) / shares,
                        "last_price": open_p,
                        "buy_date_ms": d_ms,
                    }
                    slots -= 1

                    if dynamic:
                        vol_val = vol_map.get(code)
                        vol_text = f"{vol_val:.4f}" if vol_val is not None else "默认"
                        w_pct = inv_weights.get(code, 0.0) * 100.0
                        reason = (
                            f"动态风控({regime_state}/上限{target_exposure * 100:.0f}%)按波动率反比"
                            f"(vol={vol_text},权重{w_pct:.1f}%)建仓"
                        )
                    else:
                        reason = f"Alpha分 {score_map.get(code, 0.0):.1f} 进入前{topk}等额建仓"

                    trades.append(
                        {
                            "date": d_ymd,
                            "date_ms": d_ms,
                            "side": "buy",
                            "code": code,
                            "name": security_name(d_ms, code),
                            "price": round(open_p, 2),
                            "shares": shares,
                            "fee": fee,
                            "pnl": None,
                            "reason": reason,
                        }
                    )

        # 4. 每日收盘盯市估值
        mv = 0.0
        for code, pos in holdings.items():
            cp = _bar_close_price(day_bars.get(code))
            if cp is not None:
                pos["last_price"] = cp
                pos["last_quote_ms"] = d_ms
            mv += int(pos["shares"]) * float(pos["last_price"])

        equity = round(cash + mv, 2)
        if equity > peak_equity:
            peak_equity = equity
        dd_pct = ((peak_equity - equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0
        if dd_pct > max_drawdown:
            max_drawdown = dd_pct

        exposure_ratio = (mv / equity) if equity > 0 else 0.0
        daily_exposures.append(exposure_ratio)
        nav.append(equity)

        dd_guard.on_period_end(equity, has_holdings=bool(holdings))

    exec_stats.update(dd_guard.snapshot())

    final_equity = nav[-1] if nav else round(cash, 2)
    return_pct = round((final_equity / initial_cash - 1.0) * 100.0, 2)
    avg_exposure_pct = round((sum(daily_exposures) / len(daily_exposures)) * 100.0, 2) if daily_exposures else 0.0

    return {
        "return_pct": return_pct,
        "max_drawdown": round(max_drawdown, 2),
        "trade_count": len(trades),
        "avg_exposure_pct": avg_exposure_pct,
        "nav": nav,
        "trades": trades,
        "writeoffs": writeoffs,
        "final_equity": final_equity,
        "total_fees": round(total_fees, 2),
        "execution_stats": exec_stats,
    }
