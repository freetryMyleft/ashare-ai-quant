"""QuantStats 风格的模拟仓绩效分析模块（仅依赖 Python 标准库与 NumPy）。

提供两个核心入口：
- compute_performance_report: 根据净值曲线、可选成交明细与沪深300基准计算确定性绩效指标；
- build_sim_performance: 从 sim_portfolio.build_portfolio_view 输出提取净值与成交摘要，
  按需通过 cli 拉取 000300.SH 历史行情并输出绩效报告。
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

import numpy as np

SH_TZ = timezone(timedelta(hours=8))
TRADING_DAYS_PER_YEAR = 242
BENCHMARK_CODE = "000300.SH"
DEFAULT_RF_ANNUAL = 0.02
_EPS = 1e-12


def _to_finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _safe_round(val: float | None, ndigits: int = 2) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    rounded = round(num, ndigits)
    return 0.0 if rounded == 0.0 else rounded


def _parse_date_str(raw: Any) -> str | None:
    if isinstance(raw, datetime):
        return raw.astimezone(SH_TZ).date().isoformat() if raw.tzinfo else raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    if not isinstance(raw, str):
        return None
    text = raw.strip().replace("/", "-")
    if len(text) < 10:
        return None
    candidate = text[:10]
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError:
        return None


def _date_ms_to_iso(raw: Any) -> str | None:
    ts = _to_finite_float(raw)
    if ts is None or ts <= 0:
        return None
    try:
        # 兼容毫秒时间戳与秒时间戳
        sec = ts / 1000.0 if ts >= 1e11 else ts
        return datetime.fromtimestamp(sec, tz=SH_TZ).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _clean_series(
    points: Sequence[Mapping[str, Any]] | None,
    value_keys: tuple[str, ...],
) -> list[tuple[str, float]]:
    if not points or isinstance(points, (str, bytes)):
        return []
    by_date: dict[str, float] = {}
    for row in points:
        if not isinstance(row, Mapping):
            continue
        d_str = _parse_date_str(row.get("date"))
        if d_str is None:
            d_str = _date_ms_to_iso(row.get("date_ms"))
        if d_str is None:
            d_str = _parse_date_str(row.get("time"))
        if d_str is None:
            continue

        val: float | None = None
        for key in value_keys:
            if key in row:
                val = _to_finite_float(row.get(key))
                if val is not None:
                    break
        if val is None or val <= 0:
            continue
        by_date[d_str] = val

    return sorted(by_date.items(), key=lambda item: item[0])


def _extract_closed_pnls(trades: Sequence[Mapping[str, Any]] | None) -> list[float]:
    if not trades or isinstance(trades, (str, bytes)):
        return []
    pnls: list[float] = []
    for row in trades:
        if not isinstance(row, Mapping):
            continue
        side = str(row.get("side") or "").strip().lower()
        if side and side != "sell":
            continue
        raw_pnl = row.get("realized_pnl")
        if raw_pnl is None:
            raw_pnl = row.get("pnl")
        pnl = _to_finite_float(raw_pnl)
        if pnl is not None:
            pnls.append(pnl)
    return pnls


def _percentile(sorted_vals: Sequence[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    idx = (len(sorted_vals) - 1) * q
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def _pick_first_float(row: Mapping[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key in row:
            val = _to_finite_float(row.get(key))
            if val is not None:
                return val
    return None


def compute_r_mae_stats(trades: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    """计算已平仓交易的 R 乘数与盈利单 MAE_R（最大不利偏移 / 初始风险）汇总。

    对缺少 entry/exit 或有效 initial_risk/stop 或 min_price 的旧流水安全跳过，对应字段返回 None。
    """
    empty_r_q = {"p10": None, "p25": None, "p50": None, "p75": None, "p90": None}
    empty_sub_q = {"p25": None, "p50": None, "p75": None}
    if not trades or isinstance(trades, (str, bytes)):
        return {
            "trade_metrics": [],
            "r_sample_count": 0,
            "avg_r": None,
            "win_r_count": 0,
            "loss_r_count": 0,
            "r_quantiles": dict(empty_r_q),
            "win_r_quantiles": dict(empty_sub_q),
            "loss_r_quantiles": dict(empty_sub_q),
            "win_mae_r_count": 0,
            "win_mae_r_median": None,
            "win_mae_r_p75": None,
            "win_mae_r_max": None,
        }

    trade_metrics: list[dict[str, Any]] = []
    all_rs: list[float] = []
    win_rs: list[float] = []
    loss_rs: list[float] = []
    win_mae_rs: list[float] = []

    for row in trades:
        if not isinstance(row, Mapping):
            continue
        side = str(row.get("side") or "").strip().lower()
        if side and side != "sell":
            continue

        entry_price = _pick_first_float(row, ("entry_price", "buy_price", "avg_cost"))
        exit_price = _pick_first_float(row, ("exit_price", "price", "sell_price"))
        raw_pnl = _pick_first_float(row, ("realized_pnl", "pnl"))

        initial_risk = _pick_first_float(row, ("initial_risk",))
        if initial_risk is None or initial_risk <= _EPS:
            stop_price = _pick_first_float(row, ("initial_stop", "stop_price", "stop"))
            if entry_price is not None and stop_price is not None and entry_price > stop_price > 0:
                initial_risk = entry_price - stop_price
            else:
                initial_risk = None

        r_multiple: float | None = None
        if (
            entry_price is not None
            and exit_price is not None
            and entry_price > 0
            and exit_price > 0
            and initial_risk is not None
            and initial_risk > _EPS
        ):
            r_multiple = (exit_price - entry_price) / initial_risk

        min_price = _pick_first_float(row, ("min_price", "lowest_price", "holding_low", "mae_price"))
        mae_r: float | None = None
        if (
            entry_price is not None
            and entry_price > 0
            and min_price is not None
            and min_price > 0
            and initial_risk is not None
            and initial_risk > _EPS
        ):
            adverse = max(0.0, entry_price - min_price)
            mae_r = adverse / initial_risk

        if raw_pnl is not None:
            is_win: bool | None = raw_pnl > 0
        elif r_multiple is not None:
            is_win = r_multiple > 0
        else:
            is_win = None

        if r_multiple is not None and math.isfinite(r_multiple):
            all_rs.append(r_multiple)
            if r_multiple > 0:
                win_rs.append(r_multiple)
            elif r_multiple < 0:
                loss_rs.append(r_multiple)

        if is_win is True and mae_r is not None and math.isfinite(mae_r):
            win_mae_rs.append(mae_r)

        trade_metrics.append(
            {
                "code": row.get("code") or row.get("thscode"),
                "date": row.get("date"),
                "initial_risk": _safe_round(initial_risk, 4),
                "r_multiple": _safe_round(r_multiple, 4),
                "mae_r": _safe_round(mae_r, 4),
                "is_win": is_win,
            }
        )

    all_sorted = sorted(all_rs)
    win_sorted = sorted(win_rs)
    loss_sorted = sorted(loss_rs)
    mae_sorted = sorted(win_mae_rs)

    r_quantiles = {
        "p10": _safe_round(_percentile(all_sorted, 0.10), 4),
        "p25": _safe_round(_percentile(all_sorted, 0.25), 4),
        "p50": _safe_round(_percentile(all_sorted, 0.50), 4),
        "p75": _safe_round(_percentile(all_sorted, 0.75), 4),
        "p90": _safe_round(_percentile(all_sorted, 0.90), 4),
    }
    win_r_quantiles = {
        "p25": _safe_round(_percentile(win_sorted, 0.25), 4),
        "p50": _safe_round(_percentile(win_sorted, 0.50), 4),
        "p75": _safe_round(_percentile(win_sorted, 0.75), 4),
    }
    loss_r_quantiles = {
        "p25": _safe_round(_percentile(loss_sorted, 0.25), 4),
        "p50": _safe_round(_percentile(loss_sorted, 0.50), 4),
        "p75": _safe_round(_percentile(loss_sorted, 0.75), 4),
    }

    return {
        "trade_metrics": trade_metrics,
        "r_sample_count": len(all_rs),
        "avg_r": _safe_round(sum(all_rs) / len(all_rs), 4) if all_rs else None,
        "win_r_count": len(win_rs),
        "loss_r_count": len(loss_rs),
        "r_quantiles": r_quantiles,
        "win_r_quantiles": win_r_quantiles,
        "loss_r_quantiles": loss_r_quantiles,
        "win_mae_r_count": len(mae_sorted),
        "win_mae_r_median": _safe_round(_percentile(mae_sorted, 0.50), 4),
        "win_mae_r_p75": _safe_round(_percentile(mae_sorted, 0.75), 4),
        "win_mae_r_max": _safe_round(mae_sorted[-1], 4) if mae_sorted else None,
    }


def _compute_trade_stats(trades: Sequence[Mapping[str, Any]] | None) -> tuple[float | None, float | None]:
    pnls = _extract_closed_pnls(trades)
    if not pnls:
        return None, None
    wins = sum(1 for p in pnls if p > 0)
    win_rate = (wins / len(pnls)) * 100.0
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    profit_factor: float | None = None
    if gross_loss > _EPS:
        profit_factor = gross_profit / gross_loss
    return _safe_round(win_rate, 2), _safe_round(profit_factor, 2)


def _compute_drawdown_stats(
    dates: list[date],
    equities: np.ndarray,
) -> tuple[float | None, int | None]:
    if equities.size < 2:
        return None, None
    peaks = np.maximum.accumulate(equities)
    dd = equities / peaks - 1.0
    trough_idx = int(np.argmin(dd))
    max_dd = float(dd[trough_idx])
    max_dd_pct = abs(max_dd) * 100.0

    if max_dd >= -_EPS:
        return 0.0, 0

    peak_val = float(peaks[trough_idx])
    recovery_days: int | None = None
    for idx in range(trough_idx + 1, equities.size):
        if float(equities[idx]) >= peak_val - _EPS:
            recovery_days = (dates[idx] - dates[trough_idx]).days
            break
    return _safe_round(max_dd_pct, 2), recovery_days


def _compute_monthly_returns(series: list[tuple[str, float]]) -> list[dict[str, Any]]:
    if len(series) < 2:
        return []
    month_end: dict[str, float] = {}
    for d_str, eq in series:
        month_end[d_str[:7]] = eq

    out: list[dict[str, Any]] = []
    prev_eq = series[0][1]
    for month in sorted(month_end.keys()):
        end_eq = month_end[month]
        if prev_eq > 0:
            pct = (end_eq / prev_eq - 1.0) * 100.0
            rounded = _safe_round(pct, 2)
            if rounded is not None:
                out.append({"month": month, "pct": rounded})
        prev_eq = end_eq
    return out


def _compute_benchmark_return(
    nav_start: date,
    nav_end: date,
    benchmark_points: Sequence[Mapping[str, Any]] | None,
) -> float | None:
    bench = _clean_series(benchmark_points, ("close", "close_price"))
    if len(bench) < 2:
        return None

    bench_dates = [date.fromisoformat(d) for d, _ in bench]
    bench_closes = [c for _, c in bench]

    # 优先取 nav_start 当天或之前 7 天内的最后一个收盘价作为基准起点；否则取区间内首个点。
    start_idx: int | None = None
    for idx, bd in enumerate(bench_dates):
        if bd <= nav_start and (nav_start - bd).days <= 7:
            start_idx = idx
    if start_idx is None:
        for idx, bd in enumerate(bench_dates):
            if nav_start <= bd <= nav_end:
                start_idx = idx
                break

    # 终点取 nav_end 当天或之前的最后一个基准点。
    end_idx: int | None = None
    for idx, bd in enumerate(bench_dates):
        if bd <= nav_end:
            end_idx = idx

    if start_idx is None or end_idx is None or end_idx <= start_idx:
        return None
    start_close = bench_closes[start_idx]
    end_close = bench_closes[end_idx]
    if start_close <= 0 or end_close <= 0:
        return None
    return _safe_round((end_close / start_close - 1.0) * 100.0, 2)


def compute_performance_report(
    nav_points: Sequence[Mapping[str, Any]] | None,
    *,
    trades: Sequence[Mapping[str, Any]] | None = None,
    benchmark_points: Sequence[Mapping[str, Any]] | None = None,
    rf_annual: float = DEFAULT_RF_ANNUAL,
) -> dict[str, Any]:
    """根据净值序列计算 QuantStats 风格的确定性绩效报告。

    所有未定义比率（样本不足、零波动、无下行偏差、无亏损等）统一返回 None，避免 NaN/Inf。
    """
    rf = _to_finite_float(rf_annual)
    if rf is None:
        rf = DEFAULT_RF_ANNUAL

    series = _clean_series(nav_points, ("equity", "nav", "value"))
    points_count = len(series)
    win_rate_pct, profit_factor = _compute_trade_stats(trades)
    r_mae = compute_r_mae_stats(trades)

    base: dict[str, Any] = {
        "total_return_pct": None,
        "annual_return_pct": None,
        "annual_volatility_pct": None,
        "sharpe": None,
        "sortino": None,
        "calmar": None,
        "max_drawdown_pct": None,
        "max_dd_recovery_days": None,
        "win_rate_pct": win_rate_pct,
        "profit_factor": profit_factor,
        "benchmark_return_pct": None,
        "excess_return_pct": None,
        "monthly_returns": [],
        "points_count": points_count,
        "r_sample_count": r_mae["r_sample_count"],
        "avg_r": r_mae["avg_r"],
        "win_r_count": r_mae["win_r_count"],
        "loss_r_count": r_mae["loss_r_count"],
        "r_quantiles": r_mae["r_quantiles"],
        "win_r_quantiles": r_mae["win_r_quantiles"],
        "loss_r_quantiles": r_mae["loss_r_quantiles"],
        "win_mae_r_count": r_mae["win_mae_r_count"],
        "win_mae_r_median": r_mae["win_mae_r_median"],
        "win_mae_r_p75": r_mae["win_mae_r_p75"],
        "win_mae_r_max": r_mae["win_mae_r_max"],
        "trade_r_metrics": r_mae["trade_metrics"],
        "note": "",
    }

    if points_count == 0:
        base["note"] = "暂无有效净值记录，无法计算绩效指标。"
        return base

    if points_count == 1:
        base["note"] = "仅 1 个净值点，需至少 2 个日期数据才能计算收益率与回撤。"
        return base

    parsed_dates = [date.fromisoformat(d) for d, _ in series]
    equities = np.array([eq for _, eq in series], dtype=np.float64)
    rets = equities[1:] / equities[:-1] - 1.0
    span_days = (parsed_dates[-1] - parsed_dates[0]).days

    total_ratio = float(equities[-1] / equities[0])
    total_return_raw = (total_ratio - 1.0) * 100.0
    total_return_pct = _safe_round(total_return_raw, 2)

    annual_return_raw: float | None = None
    if span_days >= 1 and total_ratio > 0:
        years = span_days / 365.25
        annual_return_raw = (total_ratio ** (1.0 / years) - 1.0) * 100.0
    annual_return_pct = _safe_round(annual_return_raw, 2)

    annual_vol_pct: float | None = None
    sharpe: float | None = None
    sortino: float | None = None

    if rets.size >= 2 and np.all(np.isfinite(rets)):
        rf_daily = rf / TRADING_DAYS_PER_YEAR
        excess_rets = rets - rf_daily
        std_daily = float(np.std(excess_rets, ddof=1))
        if math.isfinite(std_daily):
            annual_vol_pct = _safe_round(std_daily * math.sqrt(TRADING_DAYS_PER_YEAR) * 100.0, 2)
            if std_daily > _EPS:
                mean_excess = float(np.mean(excess_rets))
                sharpe = _safe_round((mean_excess / std_daily) * math.sqrt(TRADING_DAYS_PER_YEAR), 2)

                downside = np.minimum(excess_rets, 0.0)
                downside_rms = math.sqrt(float(np.mean(downside ** 2)))
                downside_annual = downside_rms * math.sqrt(TRADING_DAYS_PER_YEAR)
                if downside_annual > _EPS:
                    mean_excess_annual = mean_excess * TRADING_DAYS_PER_YEAR
                    sortino = _safe_round(mean_excess_annual / downside_annual, 2)

    max_drawdown_pct, max_dd_recovery_days = _compute_drawdown_stats(parsed_dates, equities)

    calmar: float | None = None
    if annual_return_raw is not None and max_drawdown_pct is not None and max_drawdown_pct > _EPS:
        calmar = _safe_round(annual_return_raw / abs(max_drawdown_pct), 2)

    benchmark_return_pct = _compute_benchmark_return(parsed_dates[0], parsed_dates[-1], benchmark_points)
    excess_return_pct: float | None = None
    if total_return_pct is not None and benchmark_return_pct is not None:
        excess_return_pct = _safe_round(total_return_pct - benchmark_return_pct, 2)

    monthly_returns = _compute_monthly_returns(series)

    notes: list[str] = []
    if points_count == 2:
        notes.append("仅 2 个净值点，需至少 3 个净值点才能计算波动率、夏普与索提诺比率。")
    elif span_days < 14:
        notes.append(f"当前仅覆盖 {span_days} 天（{points_count} 个净值点），年化与风险比率仅供参考。")
    else:
        notes.append(f"基于 {points_count} 个净值点（覆盖 {span_days} 天）计算，无风险年化利率 {rf * 100:.1f}%。")

    if benchmark_return_pct is None:
        notes.append("暂无可对齐的沪深300基准数据，超额收益暂缺。")

    base.update(
        {
            "total_return_pct": total_return_pct,
            "annual_return_pct": annual_return_pct,
            "annual_volatility_pct": annual_vol_pct,
            "sharpe": sharpe,
            "sortino": sortino,
            "calmar": calmar,
            "max_drawdown_pct": max_drawdown_pct,
            "max_dd_recovery_days": max_dd_recovery_days,
            "benchmark_return_pct": benchmark_return_pct,
            "excess_return_pct": excess_return_pct,
            "monthly_returns": monthly_returns,
            "note": " ".join(notes),
        }
    )
    return base


def _extract_nav_from_sim_view(sim_view: Mapping[str, Any]) -> list[dict[str, Any]]:
    # 若上游已提供完整净值曲线，直接使用。
    for key in ("nav_points", "equity_curve", "nav_history"):
        existing = sim_view.get(key)
        if isinstance(existing, Sequence) and not isinstance(existing, (str, bytes)) and len(existing) > 0:
            cleaned = _clean_series(existing, ("equity", "nav", "value"))
            if cleaned:
                return [{"date": d, "equity": eq} for d, eq in cleaned]

    summary = sim_view.get("summary") if isinstance(sim_view.get("summary"), Mapping) else {}
    initial_cash = _to_finite_float(summary.get("initial_cash"))
    total_equity = _to_finite_float(summary.get("total_equity"))
    today_str = _parse_date_str(sim_view.get("today"))
    trades = sim_view.get("trades") if isinstance(sim_view.get("trades"), Sequence) else []

    by_date: dict[str, float] = {}
    if initial_cash is not None and initial_cash > 0:
        dated_trades: list[tuple[str, str, Mapping[str, Any]]] = []
        for tr in trades:
            if not isinstance(tr, Mapping):
                continue
            d_str = _parse_date_str(tr.get("date")) or _parse_date_str(tr.get("time"))
            if d_str is None:
                continue
            dated_trades.append((d_str, str(tr.get("time") or d_str), tr))
        dated_trades.sort(key=lambda item: (item[0], item[1]))

        if dated_trades:
            first_date = date.fromisoformat(dated_trades[0][0])
            baseline_date = (first_date - timedelta(days=1)).isoformat()
            by_date[baseline_date] = initial_cash

            running_realized = 0.0
            for d_str, _, tr in dated_trades:
                side = str(tr.get("side") or "").strip().lower()
                if side == "sell":
                    rp = _to_finite_float(tr.get("realized_pnl"))
                    if rp is not None:
                        running_realized += rp
                by_date[d_str] = round(initial_cash + running_realized, 2)

    if today_str is not None and total_equity is not None and total_equity > 0:
        by_date[today_str] = round(total_equity, 2)

    return [{"date": d, "equity": by_date[d]} for d in sorted(by_date.keys())]


def _fetch_benchmark_points(
    start_date_str: str,
    end_date_str: str,
    cli: Any,
) -> list[dict[str, Any]]:
    if cli is None:
        return []
    try:
        start_d = date.fromisoformat(start_date_str) - timedelta(days=7)
        end_d = date.fromisoformat(end_date_str)
    except ValueError:
        return []
    start_ms = int(datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0, tzinfo=SH_TZ).timestamp() * 1000)
    end_ms = int(datetime(end_d.year, end_d.month, end_d.day, 23, 59, 59, tzinfo=SH_TZ).timestamp() * 1000)
    args = [
        "index",
        "history",
        "--thscode",
        BENCHMARK_CODE,
        "--start-ms",
        str(start_ms),
        "--end-ms",
        str(end_ms),
    ]

    data: Any = None
    try:
        if callable(cli):
            try:
                data = cli(args, 300)
            except TypeError:
                data = cli(args)
        elif hasattr(cli, "run_json") and callable(cli.run_json):
            data = cli.run_json(args)
        else:
            return []
    except Exception:
        return []

    rows: Any = None
    if isinstance(data, Mapping):
        rows = data.get("item") if isinstance(data.get("item"), list) else data.get("items")
    elif isinstance(data, list):
        rows = data
    if not isinstance(rows, list):
        return []

    points: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        d_str = _parse_date_str(row.get("date")) or _date_ms_to_iso(row.get("date_ms"))
        close = _to_finite_float(row.get("close"))
        if close is None:
            close = _to_finite_float(row.get("close_price"))
        if d_str is not None and close is not None and close > 0:
            points.append({"date": d_str, "close": close})
    return points


def build_sim_performance(
    sim_view: Mapping[str, Any] | None,
    *,
    cli: Callable[..., Any] | Any = None,
) -> dict[str, Any]:
    """从 sim_portfolio.build_portfolio_view 输出生成模拟仓绩效报告。"""
    if not isinstance(sim_view, Mapping):
        return compute_performance_report([])

    nav_points = _extract_nav_from_sim_view(sim_view)
    raw_trades = sim_view.get("trades")
    trades = raw_trades if isinstance(raw_trades, Sequence) and not isinstance(raw_trades, (str, bytes)) else []

    benchmark_points: list[dict[str, Any]] = []
    cleaned_nav = _clean_series(nav_points, ("equity", "nav", "value"))
    if cli is not None and len(cleaned_nav) >= 2 and cleaned_nav[0][0] < cleaned_nav[-1][0]:
        benchmark_points = _fetch_benchmark_points(cleaned_nav[0][0], cleaned_nav[-1][0], cli)

    return compute_performance_report(
        nav_points,
        trades=trades,
        benchmark_points=benchmark_points or None,
    )
