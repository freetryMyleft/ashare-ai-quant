"""T-P2-05 Walk-Forward 样本外实证脚本（对应风险 R-01）。

运行方式（仓库根目录）：
    python3 -B scripts/exp_walk_forward.py

口径说明（统一新底座）：
- PIT 退市池 + 逐日 ST/退市整理判定 + 退市零回收核销（delisted_writeoff）
- 分段印花税（2023-08-28 前 0.1%，此后 0.05%）+ 双边过户费 0.001% + 佣金万 2.5（最低 5 元）
- 默认单边滑点 10 bps
- 仅使用开盘已知信息检查涨跌停/停牌，无日内高低点前视

约束：
- 只读访问 dashboard/.daily-picks/history/20261218/ 与 pit/20261218/membership.json
- 严禁写入 dashboard/.daily-picks/ 或 dashboard/.sim-portfolio/
- 不输出本机用户名绝对路径
"""

from __future__ import annotations

import json
import math
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dashboard import (  # noqa: E402
    book_lab,
    book_scan,
    long_history,
    pick_feed,
    qlib_factors,
    replay_engine as engine,
    rolling,
    strategy_lab,
)

DAY = "20261218"
RANKING = "ratio"
SLIPPAGE_BPS = 10.0
STRESS_EXTRA_COST_RATE = 0.001  # 与 book_lab.WINDOWS 中 stress 压力组一致：双边各加 0.1%
MIN_TRAIN_TRADES = 10
FOLDS: tuple[tuple[str, tuple[int, ...], int], ...] = (
    ("2022→2023", (2022,), 2023),
    ("2022–2023→2024", (2022, 2023), 2024),
    ("2022–2024→2025", (2022, 2023, 2024), 2025),
    ("2022–2025→2026", (2022, 2023, 2024, 2025), 2026),
)


def _spearman_corr(x: list[float], y: list[float]) -> tuple[float | None, float | None]:
    """返回 Spearman 秩相关系数及双侧近似 t 统计量。"""
    n = len(x)
    if n < 5:
        return None, None
    xa = np.asarray(x, dtype=np.float64)
    ya = np.asarray(y, dtype=np.float64)
    rx = qlib_factors._rank_array(xa)
    ry = qlib_factors._rank_array(ya)
    rx -= rx.mean()
    ry -= ry.mean()
    denom = float(np.sqrt(np.sum(rx * rx) * np.sum(ry * ry)))
    if denom <= 1e-12:
        return None, None
    rho = float(np.sum(rx * ry) / denom)
    if not math.isfinite(rho):
        return None, None
    if abs(rho) >= 1.0 - 1e-12:
        t_stat = math.copysign(float("inf"), rho)
    else:
        t_stat = rho * math.sqrt((n - 2) / max(1e-12, 1.0 - rho * rho))
    return round(rho, 4), (round(t_stat, 2) if math.isfinite(t_stat) else None)


def _quantile(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    return round(float(np.quantile(np.asarray(vals, dtype=np.float64), q)), 2)


def _replay_new_base(
    key: str,
    dates: list[int],
    queues: dict[Any, list[Any]],
    pool: Any,
    stocks: dict[str, Any],
    states: dict[str, str],
    *,
    extra_cost_rate: float = 0.0,
    slippage_bps: float = SLIPPAGE_BPS,
    list_date_at: Any = None,
) -> dict[str, Any]:
    """按统一新底座口径运行单条书籍规则的独立账户回放。"""
    account = engine._Portfolio(
        key,
        extra_cost_rate=extra_cost_rate,
        slippage_bps=slippage_bps,
        name_at=pool.at,
        list_date_at=list_date_at,
        exits=pool.exits,
    )
    labels = [pool.day_keys[d] for d in dates]
    years = [int(s[:4]) for s in labels]
    horizon = 60 if key == "09a" else engine.HOLD_HORIZON_DAYS
    source = book_lab.BASE if key in book_lab.CONTROLS else key
    nav: list[float] = []
    pause_until = -1

    for i, ms in enumerate(dates):
        account.pending_signals = [
            (j, s) for j, s in account.pending_signals if pool.can_enter(ms, s["code"])
        ]
        for code, pos in account.positions.items():
            pos.name = pool.at(ms, code) or pos.name
        before = len(account.closed_trades)
        account.step_day(
            day_idx=i,
            day_ms=ms,
            day_str=labels[i],
            day_year=years[i],
            date_strs=labels,
            prepared_map=stocks,
        )
        if key == "09a":
            for pos in account.positions.values():
                pos.max_exit_idx = pos.entry_idx - 1 + horizon
        nav.append(
            round(
                account.cash + sum(p.shares * p.last_close for p in account.positions.values()),
                2,
            )
        )
        if key == "22a" and any(t["net_pnl"] < 0 for t in account.closed_trades[before:]):
            pause_until = i + 2
        if (
            i + (60 if key == "09b" else horizon) >= len(dates)
            or i <= pause_until
            or (key == "06a" and i % 5)
        ):
            continue
        account.queue_signals(i, book_lab.orders(key, queues.get((ms, source), ()), pool, ms))

    result = account.finalize(start_ms=dates[0])
    trades = result["trades"]
    summary = result["summary"]
    open_count = len(account.positions)
    ledger_diff = 0.0
    if not open_count:
        ledger_diff = round(nav[-1] - engine.INITIAL_CASH - sum(t["net_pnl"] for t in trades), 4)
        if abs(ledger_diff) > 0.05:
            raise ValueError(f"账目不平: {key} {labels[0]}~{labels[-1]} diff={ledger_diff}")

    writeoff_trades = [t for t in trades if t.get("exit_reason") == "delisted_writeoff"]
    total_fees = round(sum(float(t.get("fees") or 0.0) for t in trades), 2)
    ret_pct = summary["return_pct"]
    if ret_pct is None:
        ret_pct = 0.0
    max_dd = summary["max_drawdown"]
    if max_dd is None:
        max_dd = 0.0

    return {
        "key": key,
        "title": book_lab.RULES[key],
        "is_control": key in book_lab.CONTROLS,
        "start": labels[0],
        "end": labels[-1],
        "days": len(dates),
        "return_pct": round(float(ret_pct), 2),
        "max_drawdown": round(float(max_dd), 2),
        "win_rate": summary["win_rate"],
        "trades": int(summary["trades"]),
        "signals": int(summary["signals"]),
        "open_count": open_count,
        "writeoff_count": int(account.writeoff_count),
        "writeoff_amount": round(float(account.writeoff_amount), 2),
        "writeoff_codes": [t["code"] for t in writeoff_trades],
        "total_fees": total_fees,
        "final_equity": round(float(nav[-1]), 2),
        "ledger_diff": ledger_diff,
    }


def _train_score(row: dict[str, Any]) -> float:
    return round(float(row["return_pct"]) - 0.5 * float(row["max_drawdown"]), 4)


def _select_top_k(
    train_rows: dict[str, dict[str, Any]],
    *,
    k: int,
    metric: str,
    min_trades: int = MIN_TRAIN_TRADES,
) -> tuple[list[str], int]:
    """严格仅依据训练期指标选取 Top-K；若满足 min_trades 的规则不足 k 条，回退到 trades>=1。"""
    eligible = [r for r in train_rows.values() if r["trades"] >= min_trades]
    used_min = min_trades
    if len(eligible) < k:
        eligible = [r for r in train_rows.values() if r["trades"] >= 1]
        used_min = 1

    def sort_key(r: dict[str, Any]) -> tuple[float, float, str]:
        if metric == "score":
            return (-_train_score(r), -float(r["return_pct"]), r["key"])
        return (-float(r["return_pct"]), float(r["max_drawdown"]), r["key"])

    ranked = sorted(eligible, key=sort_key)
    return [r["key"] for r in ranked[:k]], used_min


def _summarize_basket(
    keys: list[str],
    train_rows: dict[str, dict[str, Any]],
    oos_rows: dict[str, dict[str, Any]],
    stress_rows: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    items = []
    for k in keys:
        tr = train_rows[k]
        oo = oos_rows[k]
        st = stress_rows[k]
        passed, reason = strategy_lab.verdict(oo, st)
        if oo["open_count"] or st["open_count"]:
            passed, reason = False, "存在未平仓"
        items.append(
            {
                "key": k,
                "title": tr["title"],
                "train_score": round(_train_score(tr), 2),
                "train_return_pct": tr["return_pct"],
                "train_max_dd": tr["max_drawdown"],
                "train_win_rate": tr["win_rate"],
                "train_trades": tr["trades"],
                "train_writeoffs": tr["writeoff_count"],
                "oos_return_pct": oo["return_pct"],
                "oos_max_dd": oo["max_drawdown"],
                "oos_win_rate": oo["win_rate"],
                "oos_trades": oo["trades"],
                "oos_open": oo["open_count"],
                "oos_writeoffs": oo["writeoff_count"],
                "oos_fees": oo["total_fees"],
                "stress_return_pct": st["return_pct"],
                "passed": passed,
                "reason": reason,
            }
        )
    oos_rets = [x["oos_return_pct"] for x in items]
    oos_dds = [x["oos_max_dd"] for x in items]
    win_rates = [x["oos_win_rate"] for x in items if x["oos_win_rate"] is not None]
    return {
        "keys": keys,
        "items": items,
        "equal_weight_oos_return_pct": round(float(statistics.mean(oos_rets)), 2) if oos_rets else None,
        "median_oos_return_pct": round(float(statistics.median(oos_rets)), 2) if oos_rets else None,
        "avg_oos_max_dd": round(float(statistics.mean(oos_dds)), 2) if oos_dds else None,
        "avg_oos_win_rate": round(float(statistics.mean(win_rates)), 2) if win_rates else None,
        "total_oos_trades": sum(x["oos_trades"] for x in items),
        "total_oos_writeoffs": sum(x["oos_writeoffs"] for x in items),
        "total_oos_open": sum(x["oos_open"] for x in items),
        "positive_count": sum(1 for r in oos_rets if r > 0),
        "passed_count": sum(1 for x in items if x["passed"]),
    }


def _run_book_walk_forward(
    pool: Any,
    periods: list[Any],
    stocks: dict[str, Any],
    queues: dict[Any, list[Any]],
    states: dict[str, str],
) -> dict[str, Any]:
    all_dates = periods[0][1]
    dates_by_year: dict[int, list[int]] = defaultdict(list)
    for ms in all_dates:
        yr = int(pool.day_keys[ms][:4])
        dates_by_year[yr].append(ms)

    list_date_at = lambda code: pool.members[code][1] if code in pool.members else None
    rule_keys = list(book_lab.RULES.keys())

    # 预先缓存各年独立 OOS 与 OOS+额外成本回放，避免多折重复计算
    oos_cache: dict[int, dict[str, dict[str, Any]]] = {}
    stress_cache: dict[int, dict[str, dict[str, Any]]] = {}
    for test_yr in sorted({f[2] for f in FOLDS}):
        test_dates = dates_by_year[test_yr]
        oos_cache[test_yr] = {
            k: _replay_new_base(
                k,
                test_dates,
                queues,
                pool,
                stocks,
                states,
                extra_cost_rate=0.0,
                slippage_bps=SLIPPAGE_BPS,
                list_date_at=list_date_at,
            )
            for k in rule_keys
        }
        stress_cache[test_yr] = {
            k: _replay_new_base(
                k,
                test_dates,
                queues,
                pool,
                stocks,
                states,
                extra_cost_rate=STRESS_EXTRA_COST_RATE,
                slippage_bps=SLIPPAGE_BPS,
                list_date_at=list_date_at,
            )
            for k in rule_keys
        }

    fold_reports: list[dict[str, Any]] = []
    chained_top3_score = 1.0
    chained_top5_score = 1.0
    chained_top3_ret = 1.0
    chained_top5_ret = 1.0
    chained_all_eq = 1.0

    for fold_name, train_years, test_year in FOLDS:
        train_dates: list[int] = []
        for y in train_years:
            train_dates.extend(dates_by_year[y])
        test_dates = dates_by_year[test_year]

        train_rows = {
            k: _replay_new_base(
                k,
                train_dates,
                queues,
                pool,
                stocks,
                states,
                extra_cost_rate=0.0,
                slippage_bps=SLIPPAGE_BPS,
                list_date_at=list_date_at,
            )
            for k in rule_keys
        }
        oos_rows = oos_cache[test_year]
        stress_rows = stress_cache[test_year]

        top3_score_keys, top3_min = _select_top_k(train_rows, k=3, metric="score")
        top5_score_keys, top5_min = _select_top_k(train_rows, k=5, metric="score")
        top3_ret_keys, _ = _select_top_k(train_rows, k=3, metric="return")
        top5_ret_keys, _ = _select_top_k(train_rows, k=5, metric="return")

        b_top3_score = _summarize_basket(top3_score_keys, train_rows, oos_rows, stress_rows)
        b_top5_score = _summarize_basket(top5_score_keys, train_rows, oos_rows, stress_rows)
        b_top3_ret = _summarize_basket(top3_ret_keys, train_rows, oos_rows, stress_rows)
        b_top5_ret = _summarize_basket(top5_ret_keys, train_rows, oos_rows, stress_rows)

        # 全量规则当年 OOS 分布与通过率
        all_oos = list(oos_rows.values())
        all_rets = [r["return_pct"] for r in all_oos]
        active_oos = [r for r in all_oos if r["trades"] > 0]
        active_rets = [r["return_pct"] for r in active_oos]

        passed_strict = 0
        passed_relaxed_10 = 0
        passed_strict_keys: list[str] = []
        oos_verdict_reasons: Counter[str] = Counter()
        for k in rule_keys:
            oo = oos_rows[k]
            st = stress_rows[k]
            ok, rsn = strategy_lab.verdict(oo, st)
            if oo["open_count"] or st["open_count"]:
                ok, rsn = False, "存在未平仓"
            if ok:
                passed_strict += 1
                passed_strict_keys.append(k)
            else:
                oos_verdict_reasons[rsn] += 1
            if (
                oo["trades"] >= 10
                and oo["return_pct"] > 0
                and st["return_pct"] > 0
                and oo["max_drawdown"] <= 25.0
                and not oo["open_count"]
                and not st["open_count"]
            ):
                passed_relaxed_10 += 1

        # 秩相关（RankIC）：严格使用训练期指标 vs 下一年 OOS 收益
        pair_all_score_x = [_train_score(train_rows[k]) for k in rule_keys]
        pair_all_ret_x = [train_rows[k]["return_pct"] for k in rule_keys]
        pair_all_y = [oos_rows[k]["return_pct"] for k in rule_keys]
        ic_score_all, t_score_all = _spearman_corr(pair_all_score_x, pair_all_y)
        ic_ret_all, t_ret_all = _spearman_corr(pair_all_ret_x, pair_all_y)

        # 仅统计训练期 trades>=10 且 OOS 期 trades>=10 的活跃可比规则，避免 0 笔规则干扰
        active_keys = [
            k for k in rule_keys if train_rows[k]["trades"] >= MIN_TRAIN_TRADES and oos_rows[k]["trades"] >= MIN_TRAIN_TRADES
        ]
        ic_score_act, t_score_act = _spearman_corr(
            [_train_score(train_rows[k]) for k in active_keys],
            [oos_rows[k]["return_pct"] for k in active_keys],
        )
        ic_ret_act, t_ret_act = _spearman_corr(
            [train_rows[k]["return_pct"] for k in active_keys],
            [oos_rows[k]["return_pct"] for k in active_keys],
        )

        # 市况分布（按信号日 states）
        train_states = Counter(states[pool.day_keys[d]] for d in train_dates)
        test_states = Counter(states[pool.day_keys[d]] for d in test_dates)

        # 年度 Top-3 实际表现最佳与最差规则（仅用于事后诊断，不参与选股）
        oos_sorted = sorted(all_oos, key=lambda r: (-r["return_pct"], r["key"]))

        # 串接等权组合复利
        all_mean_oos = float(statistics.mean(all_rets))
        chained_top3_score *= 1.0 + (b_top3_score["equal_weight_oos_return_pct"] or 0.0) / 100.0
        chained_top5_score *= 1.0 + (b_top5_score["equal_weight_oos_return_pct"] or 0.0) / 100.0
        chained_top3_ret *= 1.0 + (b_top3_ret["equal_weight_oos_return_pct"] or 0.0) / 100.0
        chained_top5_ret *= 1.0 + (b_top5_ret["equal_weight_oos_return_pct"] or 0.0) / 100.0
        chained_all_eq *= 1.0 + all_mean_oos / 100.0

        fold_reports.append(
            {
                "fold": fold_name,
                "train_span": f"{pool.day_keys[train_dates[0]]} ~ {pool.day_keys[train_dates[-1]]}",
                "train_days": len(train_dates),
                "test_span": f"{pool.day_keys[test_dates[0]]} ~ {pool.day_keys[test_dates[-1]]}",
                "test_days": len(test_dates),
                "train_states": dict(train_states),
                "test_states": dict(test_states),
                "min_train_trades_used": {"top3": top3_min, "top5": top5_min},
                "top3_score": b_top3_score,
                "top5_score": b_top5_score,
                "top3_return": b_top3_ret,
                "top5_return": b_top5_ret,
                "all_rules_oos": {
                    "total_rules": len(rule_keys),
                    "active_rules": len(active_oos),
                    "median_return_pct": round(float(statistics.median(all_rets)), 2),
                    "mean_return_pct": round(all_mean_oos, 2),
                    "p25_return_pct": _quantile(all_rets, 0.25),
                    "p75_return_pct": _quantile(all_rets, 0.75),
                    "active_median_return_pct": (
                        round(float(statistics.median(active_rets)), 2) if active_rets else None
                    ),
                    "positive_count": sum(1 for r in all_rets if r > 0),
                    "positive_ratio_all_pct": round(sum(1 for r in all_rets if r > 0) / len(all_rets) * 100.0, 1),
                    "positive_ratio_active_pct": (
                        round(sum(1 for r in active_rets if r > 0) / len(active_rets) * 100.0, 1)
                        if active_rets
                        else None
                    ),
                    "passed_strict_count": passed_strict,
                    "passed_strict_pct": round(passed_strict / len(rule_keys) * 100.0, 1),
                    "passed_strict_keys": passed_strict_keys,
                    "passed_relaxed_10_count": passed_relaxed_10,
                    "passed_relaxed_10_pct": round(passed_relaxed_10 / len(rule_keys) * 100.0, 1),
                    "total_trades": sum(r["trades"] for r in all_oos),
                    "total_writeoffs": sum(r["writeoff_count"] for r in all_oos),
                    "total_open_accounts": sum(1 for r in all_oos if r["open_count"] > 0),
                    "median_max_dd": round(float(statistics.median(r["max_drawdown"] for r in all_oos)), 2),
                    "oos_best3": [
                        {"key": r["key"], "return_pct": r["return_pct"], "trades": r["trades"], "max_dd": r["max_drawdown"]}
                        for r in oos_sorted[:3]
                    ],
                    "oos_worst3": [
                        {"key": r["key"], "return_pct": r["return_pct"], "trades": r["trades"], "max_dd": r["max_drawdown"]}
                        for r in oos_sorted[-3:]
                    ],
                },
                "rank_ic": {
                    "all_score_vs_oos_ret": ic_score_all,
                    "all_score_t": t_score_all,
                    "all_ret_vs_oos_ret": ic_ret_all,
                    "all_ret_t": t_ret_all,
                    "all_n": len(rule_keys),
                    "active_score_vs_oos_ret": ic_score_act,
                    "active_score_t": t_score_act,
                    "active_ret_vs_oos_ret": ic_ret_act,
                    "active_ret_t": t_ret_act,
                    "active_n": len(active_keys),
                },
            }
        )

    # 同时补充各年度全期独立账户中退市核销的汇总（去重规则视角 + 账户次视角）
    writeoff_events_by_year: dict[int, int] = {}
    for yr, rows in oos_cache.items():
        writeoff_events_by_year[yr] = sum(r["writeoff_count"] for r in rows.values())

    return {
        "ranking": RANKING,
        "slippage_bps": SLIPPAGE_BPS,
        "stress_extra_cost_rate": STRESS_EXTRA_COST_RATE,
        "total_rules": len(rule_keys),
        "entry_rules": len(rule_keys) - len(book_lab.CONTROLS),
        "control_rules": len(book_lab.CONTROLS),
        "min_train_trades": MIN_TRAIN_TRADES,
        "rank_metric_primary": "train_score = return_pct - 0.5 * max_drawdown",
        "rank_metric_secondary": "return_pct",
        "folds": fold_reports,
        "chained_2023_2026_pct": {
            "top3_score_ew": round((chained_top3_score - 1.0) * 100.0, 2),
            "top5_score_ew": round((chained_top5_score - 1.0) * 100.0, 2),
            "top3_return_ew": round((chained_top3_ret - 1.0) * 100.0, 2),
            "top5_return_ew": round((chained_top5_ret - 1.0) * 100.0, 2),
            "all_64_ew": round((chained_all_eq - 1.0) * 100.0, 2),
        },
        "mean_rank_ic": {
            "all_score_vs_oos_ret": round(
                float(statistics.mean(f["rank_ic"]["all_score_vs_oos_ret"] for f in fold_reports if f["rank_ic"]["all_score_vs_oos_ret"] is not None)),
                4,
            ),
            "all_ret_vs_oos_ret": round(
                float(statistics.mean(f["rank_ic"]["all_ret_vs_oos_ret"] for f in fold_reports if f["rank_ic"]["all_ret_vs_oos_ret"] is not None)),
                4,
            ),
            "active_score_vs_oos_ret": round(
                float(statistics.mean(f["rank_ic"]["active_score_vs_oos_ret"] for f in fold_reports if f["rank_ic"]["active_score_vs_oos_ret"] is not None)),
                4,
            ),
            "active_ret_vs_oos_ret": round(
                float(statistics.mean(f["rank_ic"]["active_ret_vs_oos_ret"] for f in fold_reports if f["rank_ic"]["active_ret_vs_oos_ret"] is not None)),
                4,
            ),
        },
        "oos_writeoff_events_by_year": writeoff_events_by_year,
    }


def _compute_annual_mtm_stats(
    nav_curve: list[dict[str, Any]],
    initial_cash: float,
    circuit_trigger_dates: list[str],
    writeoffs: list[dict[str, Any]],
    factor_annual_stats: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_year_nav: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for pt in nav_curve:
        by_year_nav[int(pt["date"][:4])].append(pt)

    circuit_by_year = Counter(int(d[:4]) for d in circuit_trigger_dates)
    wo_count_by_year: Counter[int] = Counter()
    wo_amt_by_year: defaultdict[int, float] = defaultdict(float)
    for wo in writeoffs:
        yr = int(wo["date"][:4])
        wo_count_by_year[yr] += 1
        wo_amt_by_year[yr] += float(wo.get("amount") or 0.0)

    fac_by_year = {int(row["year"]): row for row in factor_annual_stats}

    rows: list[dict[str, Any]] = []
    prev_end_eq = float(initial_cash)
    for yr in sorted(by_year_nav):
        pts = by_year_nav[yr]
        start_eq = prev_end_eq
        end_eq = float(pts[-1]["equity"])
        yr_ret = round((end_eq / start_eq - 1.0) * 100.0, 2) if start_eq > 0 else 0.0

        # 年内逐日盯市最大回撤（以上年末收盘净值作为年初高水位起点）
        peak = start_eq
        max_dd = 0.0
        for pt in pts:
            eq = float(pt["equity"])
            if eq > peak:
                peak = eq
            dd = ((peak - eq) / peak * 100.0) if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd

        fac = fac_by_year.get(yr, {})
        rows.append(
            {
                "year": yr,
                "span": f"{pts[0]['date']} ~ {pts[-1]['date']}",
                "trading_days": len(pts),
                "start_equity": round(start_eq, 2),
                "end_equity": round(end_eq, 2),
                "return_pct": yr_ret,
                "max_drawdown_pct": round(max_dd, 2),
                "circuit_triggers": int(circuit_by_year.get(yr, 0)),
                "writeoff_count": int(wo_count_by_year.get(yr, 0)),
                "writeoff_amount": round(float(wo_amt_by_year.get(yr, 0.0)), 2),
                "ic_sample_days": fac.get("sample_days"),
                "alpha_ic_5d": fac.get("alpha_ic_5d"),
                "q5_minus_q1_5d": fac.get("q5_minus_q1_5d"),
                "best_factor": fac.get("best_factor"),
                "best_factor_ic": fac.get("best_factor_ic"),
            }
        )
        prev_end_eq = end_eq
    return rows


def _run_qlib_long_history(paths: list[Path], pool: Any, calendar: list[int]) -> dict[str, Any]:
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
        "slippage_bps": SLIPPAGE_BPS,
        "enable_circuit_recovery": True,
        "circuit_cooldown_steps": 2,
        "circuit_probe_scale": 0.5,
        "circuit_probe_steps": 2,
    }
    factor_report, topk_report = qlib_factors.evaluate_long_history(
        paths,
        pool,
        calendar,
        **params,
    )
    es = topk_report["execution_stats"]
    writeoffs_list = topk_report.get("writeoffs", [])
    writeoffs_truncated = len(writeoffs_list) < int(es.get("writeoff_count", 0))

    annual = _compute_annual_mtm_stats(
        topk_report["nav_curve"],
        topk_report["initial_cash"],
        es.get("circuit_trigger_dates", []),
        writeoffs_list,
        factor_report.get("annual_stats", []),
    )

    alpha_fac = next(
        (f for f in factor_report["factors"] if f["key"] == "alpha_score"),
        {},
    )
    return {
        "params": params,
        "span": f"{topk_report['nav_curve'][0]['date']} ~ {topk_report['nav_curve'][-1]['date']}",
        "nav_days": len(topk_report["nav_curve"]),
        "factor_span": factor_report["span"],
        "factor_sample_days": factor_report["sample_days"],
        "avg_universe_per_day": factor_report["avg_universe_per_day"],
        "rebalance_step": factor_report["rebalance_step"],
        "mtm_frequency": topk_report["mtm_frequency"],
        "universe": topk_report["universe"],
        "initial_cash": topk_report["initial_cash"],
        "final_equity": topk_report["final_equity"],
        "total_return_pct": topk_report["total_return_pct"],
        "max_drawdown_pct": topk_report["max_drawdown_pct"],
        "trade_count": topk_report["trade_count"],
        "closed_trades": topk_report["closed_trades"],
        "win_rate_pct": topk_report["win_rate_pct"],
        "execution_stats": es,
        "writeoffs_truncated": writeoffs_truncated,
        "writeoffs_detail": [
            {
                "date": w["date"],
                "code": w["code"],
                "name": w["name"],
                "shares": w["shares"],
                "last_price": w["last_price"],
                "amount": w["amount"],
                "cost_amount": w["cost_amount"],
                "last_tradable_date": w["last_tradable_date"],
            }
            for w in writeoffs_list
        ],
        "alpha_factor_summary": alpha_fac,
        "quantile_summary": factor_report["quantile_summary"],
        "quantiles": factor_report["quantiles"],
        "factors": factor_report["factors"],
        "annual": annual,
    }


def main() -> None:
    t0 = time.perf_counter()
    print("[1/3] 调用 book_scan.scan('20261218', 'ratio') 加载 5 年日线与 PIT 股票池...", flush=True)
    t_scan0 = time.perf_counter()
    pool, periods, stocks, queues, states, breadth = book_scan.scan(DAY, RANKING)
    t_scan = time.perf_counter() - t_scan0
    print(
        f"      完成: 覆盖 {len(stocks)} 只 / 池内 {len(pool)} 只 / 退市退出 {len(pool.extra)} 只 / "
        f"总交易日 {len(periods[0][1])} 天 / 耗时 {t_scan:.1f}s",
        flush=True,
    )

    print("[2/3] 运行书籍策略 4 折扩展 Walk-Forward（64 条规则，统一新底座口径）...", flush=True)
    t_wf0 = time.perf_counter()
    wf_result = _run_book_walk_forward(pool, periods, stocks, queues, states)
    t_wf = time.perf_counter() - t_wf0
    print(f"      完成: 耗时 {t_wf:.1f}s", flush=True)

    # 释放大对象以控制峰值内存
    del stocks, queues, states, breadth
    paths, _, calendar = long_history.prepare(
        pick_feed.CACHE / DAY, lambda _: None, historical=True
    )

    print("[3/3] 运行 Qlib evaluate_long_history（5 年，historical PIT 池，slippage_bps=10.0）...", flush=True)
    t_ql0 = time.perf_counter()
    qlib_result = _run_qlib_long_history(paths, pool, calendar)
    t_ql = time.perf_counter() - t_ql0
    t_total = time.perf_counter() - t0
    print(f"      完成: 耗时 {t_ql:.1f}s | 总耗时 {t_total:.1f}s", flush=True)

    payload = {
        "meta": {
            "run_date": "2026-12-29",
            "day": DAY,
            "pit_members": len(pool.members),
            "pit_exits": len(pool.extra),
            "pool_active_size": len(pool),
            "calendar_days": len(calendar),
            "five_year_days": len(periods[0][1]),
            "five_year_span": f"{rolling.iso(periods[0][1][0])} ~ {rolling.iso(periods[0][1][-1])}",
            "history_gz_batches": len(paths),
            "timings_sec": {
                "book_scan": round(t_scan, 2),
                "book_walk_forward": round(t_wf, 2),
                "qlib_long_history": round(t_ql, 2),
                "total": round(t_total, 2),
            },
        },
        "book_walk_forward": wf_result,
        "qlib_long_history": qlib_result,
    }
    print("===JSON_START===")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print("===JSON_END===")


if __name__ == "__main__":
    main()
