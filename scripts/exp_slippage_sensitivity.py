#!/usr/bin/env python3
"""T-P2-05 滑点敏感性实证脚本（{0, 10, 20, 30} bps，对应风险 R-02）。

严格只读复用本地 5 年日线与 PIT 退市池，不写入任何缓存或仓库文件。
仅加载一次 5 年行情数据并在内存中共享，横评三类引擎：
1. rolling_sim 滚动调仓（五年全期 / 前三年 / 后两年；15 组换仓偏移；baseline vs dynamic）；
2. qlib_factors.evaluate_long_history 日频盯市回测（五年全期，historical=True）；
3. replay_engine 形态策略代表性规则（10a / 00a / 00b / 20a；fixed_weight vs cpr_risk+partial_take_profit）。

运行方式（在仓库根目录执行）：
    python3 -B scripts/exp_slippage_sensitivity.py
"""

from __future__ import annotations

import contextlib
import gzip
import heapq
import io
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dashboard import (  # noqa: E402
    book_signals,
    historical_pool,
    qlib_factors,
    regime,
    replay_engine,
    rolling,
    rolling_data,
    rolling_sim,
    trade_guard,
)

DAY = "20261218"
SLIPPAGE_GRID = (0.0, 10.0, 20.0, 30.0)
SH_TZ = timezone(timedelta(hours=8))

BOOK_RULES = (
    ("10a", "20日均线上穿60日均线（均线金叉基准）"),
    ("00a", "上升150日线之上，收破前60日高且量比≥1.5（放量突破）"),
    ("00b", "上升150日线之上，回踩5日前的60日阻力±2%，缩量守住（缩量回踩）"),
    ("20a", "上行20日线附近企稳，最低价触线后收回且收阳（均线回踩）"),
)
BOOK_FIELDS = ("open_price", "high_price", "low_price", "close_price", "volume")


class _CachedBars:
    """保留回放所需数值矩阵，按索引返回引擎所需的字典视图。"""

    __slots__ = ("values",)

    def __init__(self, values: np.ndarray) -> None:
        self.values = values

    def __getitem__(self, index: int) -> dict[str, float]:
        return dict(zip(BOOK_FIELDS, self.values[index].tolist()))


class _FakeStream:
    """供缓存钩子使用的只读占位流，携带对应路径键。"""

    __slots__ = ("path",)

    def __init__(self, path: Path) -> None:
        self.path = Path(path).resolve()

    def __enter__(self) -> "_FakeStream":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


@contextlib.contextmanager
def _use_gz_cache(module: Any, cache: dict[Path, dict[str, Any]]) -> Iterator[None]:
    """在内存复用已解析的 .json.gz 内容，避免重复读盘和解压。"""
    orig_gzip = module.gzip
    orig_json = module.json

    class _CachedGzip:
        @staticmethod
        def open(path: Path | str, *args: Any, **kwargs: Any) -> Any:
            p = Path(path).resolve()
            if p in cache:
                return _FakeStream(p)
            return orig_gzip.open(path, *args, **kwargs)

    class _CachedJson:
        @staticmethod
        def load(stream: Any) -> Any:
            if isinstance(stream, _FakeStream):
                return cache[stream.path]
            return orig_json.load(stream)

        def __getattr__(self, name: str) -> Any:
            return getattr(orig_json, name)

    module.gzip = _CachedGzip
    module.json = _CachedJson
    try:
        yield
    finally:
        module.gzip = orig_gzip
        module.json = orig_json


@contextlib.contextmanager
def _capture_qlib_fees() -> Iterator[dict[str, float | int]]:
    """无侵入统计 qlib_factors 单次回测内的精确费用与分项构成。"""
    stats: dict[str, float | int] = {
        "total_fees": 0.0,
        "commission": 0.0,
        "stamp_tax": 0.0,
        "transfer_fee": 0.0,
        "buy_fee_calls": 0,
        "sell_fee_calls": 0,
    }
    orig_buy = qlib_factors._buy_fee
    orig_sell = qlib_factors._sell_fee

    def _rec(side: str, gross: float, trade_date_ymd: str | None = None, code: str = "") -> float:
        detail = trade_guard.calc_ashare_fees(side, gross, trade_date_ymd=trade_date_ymd, code=code)
        stats["total_fees"] = round(float(stats["total_fees"]) + detail["total"], 2)
        stats["commission"] = round(float(stats["commission"]) + detail["commission"], 2)
        stats["stamp_tax"] = round(float(stats["stamp_tax"]) + detail["stamp_tax"], 2)
        stats["transfer_fee"] = round(float(stats["transfer_fee"]) + detail["transfer_fee"], 2)
        key = "buy_fee_calls" if side == "buy" else "sell_fee_calls"
        stats[key] = int(stats[key]) + 1
        return detail["total"]

    qlib_factors._buy_fee = lambda gross, trade_date_ymd=None, code="": _rec("buy", gross, trade_date_ymd, code)
    qlib_factors._sell_fee = lambda gross, trade_date_ymd=None, code="": _rec("sell", gross, trade_date_ymd, code)
    try:
        yield stats
    finally:
        qlib_factors._buy_fee = orig_buy
        qlib_factors._sell_fee = orig_sell


def _estimate_breakeven(points: list[tuple[float, float]]) -> str:
    """在 [0, 30] bps 实测点内线性插值估算盈亏平衡滑点，不向区间外盲目外推。"""
    if not points:
        return "无数据"
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    for x, y in points:
        if abs(y) < 1e-9:
            return f"≈ {x:.1f} bps"
    crossings: list[float] = []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if (y0 > 0 > y1) or (y0 < 0 < y1):
            x_be = x0 + (0.0 - y0) / (y1 - y0) * (x1 - x0)
            crossings.append(x_be)
    if crossings:
        # 通常滑点升高单调下拉收益，若存在多处穿越则全部列示
        if len(crossings) == 1:
            return f"≈ {crossings[0]:.1f} bps（区间线性插值）"
        return " / ".join(f"{v:.1f} bps" for v in crossings) + "（多次穿越）"
    if all(y > 0 for y in ys):
        return f"> {xs[-1]:.0f} bps（{xs[-1]:.0f} bps 下仍为正）"
    if all(y < 0 for y in ys):
        return f"< {xs[0]:.0f} bps（{xs[0]:.0f} bps 下已为负）"
    return "未单调穿越零轴"


def _load_once() -> tuple[historical_pool.Pool, list[int], list[Path], dict[Path, dict[str, Any]], float]:
    t0 = time.perf_counter()
    folder = REPO_ROOT / "dashboard" / ".daily-picks" / DAY
    hist_dir = REPO_ROOT / "dashboard" / ".daily-picks" / "history" / DAY
    calendar_path = hist_dir / "calendar.json"
    if not calendar_path.exists() or not folder.exists():
        raise FileNotFoundError("缺少本地 20261218 历史行情或股票池目录")
    calendar = json.loads(calendar_path.read_text(encoding="utf-8"))
    pool = historical_pool.Pool(folder, calendar)
    if not pool.compiled:
        raise ValueError("缺少已编译 PIT 历史股票池 membership.json")
    paths = sorted(hist_dir.glob("*.json.gz")) + [pool.compiled]
    gz_cache: dict[Path, dict[str, Any]] = {}
    for p in paths:
        rp = p.resolve()
        with gzip.open(rp, "rt", encoding="utf-8") as stream:
            gz_cache[rp] = json.load(stream)
    elapsed = time.perf_counter() - t0
    return pool, calendar, paths, gz_cache, elapsed


def _run_rolling_experiment(
    pool: historical_pool.Pool,
    calendar: list[int],
    paths: list[Path],
    gz_cache: dict[Path, dict[str, Any]],
) -> dict[str, Any]:
    t0 = time.perf_counter()
    windows = rolling.periods(calendar, DAY)[:3]  # 五年全期、前三年、后两年留出期
    with _use_gz_cache(rolling_data, gz_cache):
        prices, scores, vol, breadth, count = rolling_data.prepare(paths, pool, calendar, lambda _m: None)
    regimes = regime.classify(calendar, breadth)
    codes = sorted(pool)
    rankings: dict[int, list[tuple[float, str, float]]] = {}
    bars: dict[int, dict[str, tuple[float, ...]]] = {}
    first_ms = windows[0][1][0]
    for i, d in enumerate(calendar):
        if d < first_ms:
            continue
        order = np.argsort(-scores[i], kind="stable")
        rankings[d] = [(float(scores[i, j]), codes[j], float(vol[i, j])) for j in order[np.isfinite(scores[i, order])]]
        bars[d] = {
            codes[j]: tuple(prices[i, j].tolist())
            for j in np.flatnonzero(np.isfinite(prices[i, :, :5]).all(1) & (prices[i, :, 4] > 0))
        }
    del prices, scores, vol
    prep_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    results: dict[str, Any] = {
        "prep_seconds": round(prep_s, 2),
        "coverage": f"{count}/{len(pool)}",
        "params": {
            "initial_cash": rolling_sim.DEFAULT_INITIAL_CASH,
            "topk": rolling_sim.DEFAULT_TOPK,
            "n_drop": rolling_sim.DEFAULT_N_DROP,
            "rebalance_step": rolling_sim.DEFAULT_REBALANCE_STEP,
            "offsets": 15,
            "drawdown_circuit_pct": 20.0,
            "drawdown_scale_pct": 12.0,
            "enable_circuit_recovery": True,
            "circuit_cooldown_steps": 3,
            "circuit_probe_scale": 0.5,
            "circuit_probe_steps": 3,
        },
        "windows": [],
    }
    for label, dates in windows:
        w_rec: dict[str, Any] = {
            "label": label,
            "start": rolling.iso(dates[0]),
            "end": rolling.iso(dates[-1]),
            "trading_days": len(dates),
            "modes": {},
        }
        for mode in ("baseline", "dynamic"):
            is_dyn = mode == "dynamic"
            rows_by_bps = []
            be_points = []
            for bps in SLIPPAGE_GRID:
                runs = [
                    rolling_sim.simulate(dates, rankings, bars, pool, regimes, offset, is_dyn, slippage_bps=bps)
                    for offset in range(15)
                ]
                rets = [r["return_pct"] for r in runs]
                dds = [r["max_drawdown"] for r in runs]
                fees = [r["total_fees"] for r in runs]
                tcounts = [r["trade_count"] for r in runs]
                exps = [r["avg_exposure_pct"] for r in runs]
                med_ret = round(statistics.median(rets), 2)
                be_points.append((bps, med_ret))
                rows_by_bps.append(
                    {
                        "slippage_bps": int(bps),
                        "median_return_pct": med_ret,
                        "worst_return_pct": round(min(rets), 2),
                        "best_return_pct": round(max(rets), 2),
                        "positive_groups": sum(1 for x in rets if x > 0),
                        "worst_max_drawdown_pct": round(max(dds), 2),
                        "median_max_drawdown_pct": round(statistics.median(dds), 2),
                        "avg_exposure_pct": round(statistics.mean(exps), 2),
                        "median_trades": round(statistics.median(tcounts), 1),
                        "total_fees_sum": round(sum(fees), 2),
                        "median_fees": round(statistics.median(fees), 2),
                        "writeoff_count_sum": sum(len(r["writeoffs"]) for r in runs),
                        "writeoff_amount_sum": round(
                            sum(r["execution_stats"]["writeoff_amount"] for r in runs), 2
                        ),
                        "circuit_triggers_sum": sum(r["execution_stats"]["circuit_triggers"] for r in runs),
                    }
                )
            w_rec["modes"][mode] = {
                "rows": rows_by_bps,
                "breakeven_slippage": _estimate_breakeven(be_points),
            }
        results["windows"].append(w_rec)
    results["sim_seconds"] = round(time.perf_counter() - t1, 2)
    results["total_seconds"] = round(time.perf_counter() - t0, 2)
    return results


def _run_qlib_experiment(
    pool: historical_pool.Pool,
    calendar: list[int],
    paths: list[Path],
    gz_cache: dict[Path, dict[str, Any]],
) -> dict[str, Any]:
    """调用真实 qlib_factors.evaluate_long_history，复用内存缓存且仅执行一次因子扫描。"""
    t0 = time.perf_counter()
    params = {
        "years": 5,
        "topk": 5,
        "n_drop": 1,
        "initial_cash": 100_000.0,
        "mode": "reversal",
        "clean_filter": True,
        "enable_risk_guard": True,
        "drawdown_circuit_pct": 20.0,
        "max_daily_buys": 3,
        "enable_circuit_recovery": True,
        "circuit_cooldown_steps": 2,
        "circuit_probe_scale": 0.5,
        "circuit_probe_steps": 2,
    }
    rows = []
    be_points = []
    factor_meta: dict[str, Any] = {}
    with _use_gz_cache(qlib_factors, gz_cache):
        for bps in SLIPPAGE_GRID:
            r_t0 = time.perf_counter()
            with _capture_qlib_fees() as fee_stats:
                fac_rep, bt_rep = qlib_factors.evaluate_long_history(
                    paths,
                    pool,
                    calendar,
                    slippage_bps=bps,
                    **params,
                )
            if not factor_meta:
                factor_meta = {
                    "span": fac_rep["span"],
                    "rebalance_step": fac_rep["rebalance_step"],
                    "sample_days": fac_rep["sample_days"],
                    "avg_universe_per_day": fac_rep["avg_universe_per_day"],
                    "q5_minus_q1_5d": fac_rep["quantile_summary"]["q5_minus_q1_5d"],
                    "universe": bt_rep["universe"],
                    "mtm_frequency": bt_rep["mtm_frequency"],
                }
            ex = bt_rep["execution_stats"]
            ret = bt_rep["total_return_pct"]
            be_points.append((bps, ret))
            rows.append(
                {
                    "slippage_bps": int(bps),
                    "total_return_pct": ret,
                    "final_equity": bt_rep["final_equity"],
                    "max_drawdown_pct": bt_rep["max_drawdown_pct"],
                    "trade_count": bt_rep["trade_count"],
                    "closed_trades": bt_rep["closed_trades"],
                    "win_rate_pct": bt_rep["win_rate_pct"],
                    "circuit_triggers": ex["circuit_triggers"],
                    "circuit_recoveries": ex["circuit_recoveries"],
                    "circuit_trigger_dates": ex["circuit_trigger_dates"],
                    "probe_buys": ex["probe_buys"],
                    "blocked_limit_up": ex["blocked_limit_up"],
                    "blocked_limit_down": ex["blocked_limit_down"],
                    "blocked_suspension": ex["blocked_suspension"],
                    "blocked_risk_gate": ex["blocked_risk_gate"],
                    "blocked_st_delisting": ex["blocked_st_delisting"],
                    "total_fees": fee_stats["total_fees"],
                    "commission": fee_stats["commission"],
                    "stamp_tax": fee_stats["stamp_tax"],
                    "transfer_fee": fee_stats["transfer_fee"],
                    "writeoff_count": ex["writeoff_count"],
                    "writeoff_amount": ex["writeoff_amount"],
                    "q5_minus_q1_5d_check": fac_rep["quantile_summary"]["q5_minus_q1_5d"],
                    "elapsed_s": round(time.perf_counter() - r_t0, 2),
                }
            )
    return {
        "params": params,
        "factor_meta": factor_meta,
        "rows": rows,
        "breakeven_slippage": _estimate_breakeven(be_points),
        "total_seconds": round(time.perf_counter() - t0, 2),
    }


def _scan_book_rules(
    pool: historical_pool.Pool,
    calendar: list[int],
    paths: list[Path],
    gz_cache: dict[Path, dict[str, Any]],
) -> tuple[list[tuple[str, list[int]]], dict[str, Any], dict[tuple[int, str], list[tuple[float, str, float]]], float]:
    """基于内存行情一次扫描 10a/00a/00b/20a 四条规则信号（量比排序 Top5，无未来信息）。"""
    t0 = time.perf_counter()
    periods = rolling.periods(calendar, DAY)[:3]
    first, last = periods[0][1][0], calendar[-1]
    rule_keys = tuple(k for k, _ in BOOK_RULES)
    queues: dict[tuple[int, str], list[tuple[float, str, float]]] = defaultdict(list)
    stocks: dict[str, Any] = {}

    for path in paths:
        batch = gz_cache[path.resolve()]
        for code, bars in batch.items():
            if code not in pool or not bars:
                continue
            _, start, end = pool.members[code]
            bars = [
                b for b in bars if start <= pool.day_keys[b["date_ms"]] and (not end or pool.day_keys[b["date_ms"]] < end)
            ]
            stock = replay_engine._prepare_stock(
                code,
                code,
                bars,
                skip_excluded_name=False,
                first_needed_ms=first,
                last_needed_ms=last,
            )
            if not stock:
                continue
            if stock.has_order_error or code in stocks:
                raise ValueError(f"异常行情或重复代码: {code}")
            values = np.array([[b.get(k) for k in BOOK_FIELDS] for b in bars], dtype=float)
            stock.raw_bars = _CachedBars(values)
            stocks[code] = stock
            valid = np.isfinite(values).all(axis=1) & (values > 0).all(axis=1)
            valid &= (values[:, 1] >= values[:, [0, 3]].max(axis=1)) & (values[:, 2] <= values[:, [0, 3]].min(axis=1))
            dates = [b["date_ms"] for b, ok in zip(bars, valid) if ok]
            if len(dates) < 60:
                continue
            o, h, l, c, v = values[valid].T
            ma60 = book_signals.window(c, 60)
            eligible = np.array([pool.can_enter(d, code) for d in dates])
            active = eligible & (np.array(dates) >= first) & np.isfinite(ma60)
            with np.errstate(invalid="ignore", divide="ignore"):
                score = v / book_signals.lag(book_signals.window(v, 20))
            signals = book_signals.masks(o, h, l, c, v)
            for key in rule_keys:
                mask = signals[key]
                for i in np.flatnonzero(active & mask & np.isfinite(score)):
                    d = dates[i]
                    heap = queues[d, key]
                    item = (float(score[i]), code, float(h[i]))
                    if len(heap) < replay_engine.DAILY_TOP_K:
                        heapq.heappush(heap, item)
                    elif item > heap[0]:
                        heapq.heapreplace(heap, item)
    elapsed = time.perf_counter() - t0
    return periods, stocks, queues, elapsed


def _build_book_orders(
    key: str,
    title: str,
    items: list[tuple[float, str, float]],
    pool: historical_pool.Pool,
    day_ms: int,
) -> list[dict[str, Any]]:
    orders = []
    for score, code, high in items:
        entry = round(round(high, 2) + 0.01, 2)
        stop = round(entry * 0.94, 2)
        target = round(entry * 1.12, 2)
        if not (entry > stop > 0 and target > entry):
            continue
        orders.append(
            {
                "code": code,
                "name": pool.at(day_ms, code) or code,
                "score": score,
                "entry": entry,
                "stop": stop,
                "target": target,
                "strategy": key,
                "reason": title,
            }
        )
    return orders


def _run_replay_experiment(
    pool: historical_pool.Pool,
    calendar: list[int],
    paths: list[Path],
    gz_cache: dict[Path, dict[str, Any]],
) -> dict[str, Any]:
    periods, stocks, queues, scan_s = _scan_book_rules(pool, calendar, paths, gz_cache)
    t0 = time.perf_counter()
    list_date_lookup = lambda code: pool.members[code][1] if code in pool.members else None
    modes = (
        ("fixed_base", "fixed_weight", False),
        ("cpr_partial", "cpr_risk", True),
    )
    target_windows = (
        ("full", periods[0][0], periods[0][1]),
        ("oos", periods[2][0], periods[2][1]),
    )
    out: dict[str, Any] = {
        "scan_seconds": round(scan_s, 2),
        "covered_stocks": len(stocks),
        "params": {
            "ranking": "ratio (volume / lag MA20_volume)",
            "daily_top_k": replay_engine.DAILY_TOP_K,
            "hold_horizon_days": replay_engine.HOLD_HORIZON_DAYS,
            "stop_ratio": 0.94,
            "target_ratio": 1.12,
            "entry_rule": "round(high, 2) + 0.01",
            "initial_cash": replay_engine.INITIAL_CASH,
            "cpr_risk_ratio": replay_engine.CPR_RISK_RATIO,
            "cpr_max_single_weight": replay_engine.CPR_MAX_SINGLE_WEIGHT,
            "min_cpr_order_amount": replay_engine.MIN_CPR_ORDER_AMOUNT,
            "drawdown_scale_pct": 15.0,
            "drawdown_circuit_pct": 25.0,
        },
        "rules": [],
    }
    for key, title in BOOK_RULES:
        rule_rec: dict[str, Any] = {"key": key, "title": title, "windows": {}}
        for w_key, w_label, dates in target_windows:
            labels = [pool.day_keys[d] for d in dates]
            years = [int(s[:4]) for s in labels]
            w_rec: dict[str, Any] = {
                "label": w_label,
                "start": labels[0],
                "end": labels[-1],
                "trading_days": len(dates),
                "modes": {},
            }
            for mode_key, sizing_mode, partial_tp in modes:
                rows = []
                be_points = []
                for bps in SLIPPAGE_GRID:
                    account = replay_engine._Portfolio(
                        strategy=key,
                        slippage_bps=bps,
                        sizing_mode=sizing_mode,
                        partial_take_profit=partial_tp,
                        name_at=pool.at,
                        list_date_at=list_date_lookup,
                        exits=pool.exits,
                    )
                    for i, ms in enumerate(dates):
                        account.step_day(
                            day_idx=i,
                            day_ms=ms,
                            day_str=labels[i],
                            day_year=years[i],
                            date_strs=labels,
                            prepared_map=stocks,
                        )
                        if i + replay_engine.HOLD_HORIZON_DAYS < len(dates):
                            items = queues.get((ms, key))
                            if items:
                                account.queue_signals(i, _build_book_orders(key, title, items, pool, ms))
                    res = account.finalize(start_ms=dates[0])
                    summ = res["summary"]
                    trades = res["trades"]
                    open_buy_fees = sum(p.buy_cost - p.shares * p.entry for p in account.positions.values())
                    total_fees = round(sum(t["fees"] for t in trades) + open_buy_fees, 2)
                    partial_cnt = sum(1 for t in trades if t["exit_reason"] == "partial_take_profit")
                    ret = summ["return_pct"]
                    be_points.append((bps, ret if ret is not None else 0.0))
                    rows.append(
                        {
                            "slippage_bps": int(bps),
                            "return_pct": ret,
                            "win_rate_pct": summ["win_rate"],
                            "max_drawdown_pct": summ["max_drawdown"],
                            "trades": summ["trades"],
                            "signals": summ["signals"],
                            "open_count": len(account.positions),
                            "partial_tp_count": partial_cnt,
                            "writeoff_count": account.writeoff_count,
                            "writeoff_amount": account.writeoff_amount,
                            "total_fees": total_fees,
                        }
                    )
                w_rec["modes"][mode_key] = {
                    "sizing_mode": sizing_mode,
                    "partial_take_profit": partial_tp,
                    "rows": rows,
                    "breakeven_slippage": _estimate_breakeven(be_points),
                }
            rule_rec["windows"][w_key] = w_rec
        out["rules"].append(rule_rec)
    out["sim_seconds"] = round(time.perf_counter() - t0, 2)
    out["total_seconds"] = round(scan_s + (time.perf_counter() - t0), 2)
    return out


def _print_summary(payload: dict[str, Any]) -> None:
    print("=== T-P2-05 滑点敏感性实证完整结果（JSON） ===")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> None:
    t_all = time.perf_counter()
    print(f"[start] {datetime.now(SH_TZ).strftime('%Y-%m-%d %H:%M:%S %z')} | 加载本地五年日线与 PIT 退市池...", flush=True)
    pool, calendar, paths, gz_cache, load_s = _load_once()
    print(
        f"[loaded] files={len(paths)} calendar={len(calendar)} pool={len(pool)} exits={len(pool.extra)} "
        f"elapsed={load_s:.2f}s",
        flush=True,
    )

    print("[phase 1/3] 运行 rolling_sim 四档滑点横评...", flush=True)
    rolling_res = _run_rolling_experiment(pool, calendar, paths, gz_cache)
    print(f"[phase 1/3 done] {rolling_res['total_seconds']:.2f}s", flush=True)

    print("[phase 2/3] 运行 qlib_factors.evaluate_long_history 四档滑点横评...", flush=True)
    qlib_res = _run_qlib_experiment(pool, calendar, paths, gz_cache)
    print(f"[phase 2/3 done] {qlib_res['total_seconds']:.2f}s", flush=True)

    print("[phase 3/3] 运行 replay_engine 代表性策略四档滑点对照...", flush=True)
    replay_res = _run_replay_experiment(pool, calendar, paths, gz_cache)
    print(f"[phase 3/3 done] {replay_res['total_seconds']:.2f}s", flush=True)

    gz_cache.clear()
    total_s = round(time.perf_counter() - t_all, 2)
    print(f"[all done] total_elapsed={total_s:.2f}s", flush=True)

    payload = {
        "meta": {
            "experiment": "T-P2-05 slippage sensitivity (R-02)",
            "run_date": datetime.now(SH_TZ).date().isoformat(),
            "data_day": DAY,
            "slippage_grid_bps": [int(x) for x in SLIPPAGE_GRID],
            "files_loaded": len(paths),
            "calendar_days": len(calendar),
            "pool_size": len(pool),
            "delisted_exits": len(pool.extra),
            "load_seconds": round(load_s, 2),
            "total_seconds": total_s,
            "fee_basis": {
                "commission_rate": trade_guard.COMMISSION_RATE,
                "min_commission": trade_guard.MIN_COMMISSION,
                "transfer_fee_rate": trade_guard.TRANSFER_FEE_RATE,
                "stamp_tax_cutoff": trade_guard.STAMP_TAX_CUTOFF_YMD,
                "stamp_tax_legacy": trade_guard.STAMP_TAX_RATE_LEGACY,
                "stamp_tax_current": trade_guard.STAMP_TAX_RATE_CURRENT,
            },
        },
        "rolling_sim": rolling_res,
        "qlib_daily_mtm": qlib_res,
        "replay_engine": replay_res,
    }
    _print_summary(payload)


if __name__ == "__main__":
    main()
