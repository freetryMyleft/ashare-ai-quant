#!/usr/bin/env python3
"""T-P1-05 / T-P1-06 / T-P1-09 成本模型、撮合边界、新股规则、CPR/分批止盈与防前视偏差单测。"""

from __future__ import annotations

import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import perf_metrics  # noqa: E402
import pick_strategy  # noqa: E402
import qlib_factors as qf  # noqa: E402
import replay_engine  # noqa: E402
import rolling_data  # noqa: E402
import rolling_sim  # noqa: E402
import sim_portfolio as sim  # noqa: E402
import trade_guard as tg  # noqa: E402

SH_TZ = timezone(timedelta(hours=8))


def _make_dates(count: int, start: datetime | None = None) -> list[int]:
    base = start or datetime(2026, 1, 5, tzinfo=SH_TZ)
    dates: list[int] = []
    cur = base
    while len(dates) < count:
        if cur.weekday() < 5:
            dates.append(int(cur.timestamp() * 1000))
        cur += timedelta(days=1)
    return dates


def _make_bar(
    date_ms: int,
    open_p: float,
    close_p: float,
    high_p: float,
    low_p: float,
    vol: float = 1_000_000.0,
    amount: float | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "date_ms": date_ms,
        "open_price": open_p,
        "close_price": close_p,
        "high_price": high_p,
        "low_price": low_p,
        "volume": vol,
    }
    if amount is not None:
        row["amount"] = amount
    return row


def _make_flat_history(dates: list[int], price: float = 10.0) -> list[dict[str, Any]]:
    return [_make_bar(d, price, price, price * 1.01, price * 0.99) for d in dates]


def _make_signal(
    code: str,
    name: str,
    *,
    entry: float,
    stop: float,
    target: float,
    score: float = 85.0,
    strategy: str = "breakout",
) -> dict[str, Any]:
    return {
        "code": code,
        "name": name,
        "strategy": strategy,
        "score": score,
        "entry": entry,
        "stop": stop,
        "target": target,
        "reason": "test signal",
    }


class _PoolWithMembers(dict):
    """最小模拟 historical_pool.Pool，带 members[code] = (name, start_iso, end_iso)。"""

    def __init__(self, data: dict[str, str], members: dict[str, tuple[str, str, str]]) -> None:
        super().__init__(data)
        self.members = members

    def at(self, _day_ms: int, code: str) -> str | None:
        return self.get(code)

    def can_enter(self, _day_ms: int, code: str) -> bool:
        return code in self


class TestCostModelAndSlippage(unittest.TestCase):
    def test_stamp_tax_cutoff_and_transfer_fee(self) -> None:
        # 2023-08-25（减半前）：卖出 100,000 元 -> 佣金 25.00 + 过户费 1.00 + 印花税 100.00 = 126.00
        pre = tg.calc_ashare_fees("sell", 100_000.0, trade_date_ymd="2023-08-25", code="600519.SH")
        self.assertEqual(pre["commission"], 25.0)
        self.assertEqual(pre["transfer_fee"], 1.0)
        self.assertEqual(pre["stamp_tax"], 100.0)
        self.assertEqual(pre["total"], 126.0)

        # 2023-08-28（减半当日）：卖出 100,000 元 -> 佣金 25.00 + 过户费 1.00 + 印花税 50.00 = 76.00
        post = tg.calc_ashare_fees("sell", 100_000.0, trade_date_ymd="2023-08-28", code="600519.SH")
        self.assertEqual(post["commission"], 25.0)
        self.assertEqual(post["transfer_fee"], 1.0)
        self.assertEqual(post["stamp_tax"], 50.0)
        self.assertEqual(post["total"], 76.0)

        # 未传日期默认按现行 0.05% 印花税
        default_sell = tg.calc_ashare_fees("sell", 100_000.0, code="000001.SZ")
        self.assertEqual(default_sell["stamp_tax"], 50.0)
        self.assertEqual(default_sell["transfer_fee"], 1.0)
        self.assertEqual(default_sell["total"], 76.0)

        # 买入：无印花税，收佣金（最低 5 元）与 0.001% 过户费
        buy_small = tg.calc_ashare_fees("buy", 10_000.0, trade_date_ymd="2023-08-25", code="600519.SH")
        self.assertEqual(buy_small["commission"], 5.0)
        self.assertEqual(buy_small["transfer_fee"], 0.1)
        self.assertEqual(buy_small["stamp_tax"], 0.0)
        self.assertEqual(buy_small["total"], 5.1)

        # sim_portfolio 复用统一费用模型
        with tempfile.TemporaryDirectory() as tmp:
            acc_path = Path(tmp) / "account.json"
            day_pre = datetime(2023, 8, 24, 10, 0, tzinfo=SH_TZ)
            day_sell_pre = datetime(2023, 8, 25, 10, 0, tzinfo=SH_TZ)
            sim.execute_trade(
                side="buy",
                thscode="600519.SH",
                name="测试",
                shares=1000,
                price=10.0,
                account_path=acc_path,
                now=day_pre,
            )
            res = sim.execute_trade(
                side="sell",
                thscode="600519.SH",
                name="测试",
                shares=1000,
                price=10.0,
                account_path=acc_path,
                now=day_sell_pre,
            )
            tr = res["trade"]
            self.assertEqual(tr["commission"], 5.0)
            self.assertEqual(tr["transfer_fee"], 0.1)
            self.assertEqual(tr["stamp_tax"], 10.0)
            self.assertEqual(tr["total_fee"], 15.1)

    def test_slippage_comparison_0_10_20_bps_and_default_10(self) -> None:
        self.assertEqual(replay_engine.DEFAULT_SLIPPAGE_BPS, 10.0)
        self.assertEqual(qf.DEFAULT_SLIPPAGE_BPS, 10.0)

        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]
        bars = _make_flat_history(dates, 10.0)
        bars[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.0, 10.1, 9.85)
        bars[sig_idx + 3] = _make_bar(dates[sig_idx + 3], 10.5, 11.1, 11.2, 10.4)

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.0, stop=9.5, target=11.0, score=90.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            r0 = replay_engine.backtest({"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, slippage_bps=0.0)
            r_def = replay_engine.backtest({"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates)
            r10 = replay_engine.backtest({"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, slippage_bps=10.0)
            r20 = replay_engine.backtest({"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, slippage_bps=20.0)

        self.assertEqual(r_def["summary"]["return_pct"], r10["summary"]["return_pct"])
        self.assertGreater(r0["summary"]["return_pct"], r10["summary"]["return_pct"])
        self.assertGreater(r10["summary"]["return_pct"], r20["summary"]["return_pct"])


class TestQfqToleranceIpoAndAmount(unittest.TestCase):
    def test_qfq_120_over_110_not_misjudged_as_limit_up(self) -> None:
        # 1.20 / 1.10 = +9.09%，主板 10% 涨停价应为 1.21；旧容差 max(0.015, ...) 会误判为涨停
        self.assertFalse(tg.is_open_limit_up(1.20, 1.10, "600519.SH"))
        self.assertFalse(tg.is_one_word_limit_up(1.20, 1.20, 1.20, 1.10, "600519.SH"))
        ok, _ = tg.check_open_execution(side="buy", open_price=1.20, volume=100_000, prev_close=1.10, code="600519.SH")
        self.assertTrue(ok)
        # 真正的 1.21 仍应拦截
        self.assertTrue(tg.is_open_limit_up(1.21, 1.10, "600519.SH"))
        # 一字板振幅容差去掉 0.01 绝对下限：低价股 1.20->1.21 (振幅 0.01 > 1.20*0.001) 不视为一字封死
        self.assertFalse(tg.is_one_word_limit_up(1.21, 1.22, 1.21, 1.10, "600519.SH"))

    def test_ipo_first_5_trading_days_exempt(self) -> None:
        for d in range(1, 6):
            ok_buy, _ = tg.check_open_execution(
                side="buy",
                open_price=15.0,
                volume=500_000,
                prev_close=10.0,
                code="601999.SH",
                trading_days_since_list=d,
            )
            self.assertTrue(ok_buy, f"IPO day {d} should be exempt")
        ok_day6, reason_day6 = tg.check_open_execution(
            side="buy",
            open_price=11.0,
            volume=500_000,
            prev_close=10.0,
            code="601999.SH",
            trading_days_since_list=6,
        )
        self.assertFalse(ok_day6)
        self.assertIn("涨停", reason_day6)

        # 通过 list_date + trade_date（跨周末：周五上市 -> 下周四为第 5 个交易日，下周五为第 6 个）
        self.assertTrue(tg.is_ipo_no_limit(list_date="2026-01-02", trade_date="2026-01-08"))
        self.assertFalse(tg.is_ipo_no_limit(list_date="2026-01-02", trade_date="2026-01-09"))

        # rolling_sim 接入 members[code][1] 上市日
        dates = _make_dates(4, start=datetime(2026, 1, 2, tzinfo=SH_TZ))
        code = "601999.SH"
        names = _PoolWithMembers({code: "新股测试"}, {code: ("新股测试", "2026-01-02", "")})
        rankings = {dates[0]: [(90.0, code, 0.02)]}
        # d1 开盘相对前收 +50%（上市第 2 个交易日）
        bars = {
            dates[0]: {code: (10.0, 10.0, 10.2, 9.8, 100_000.0, 10.0)},
            dates[1]: {code: (15.0, 15.0, 15.5, 14.5, 100_000.0, 10.0)},
            dates[2]: {code: (15.0, 15.0, 15.5, 14.5, 100_000.0, 15.0)},
            dates[3]: {code: (15.0, 15.0, 15.5, 14.5, 100_000.0, 15.0)},
        }
        res_ipo = rolling_sim.simulate(dates, rankings, bars, names, {}, offset=0, dynamic=False, topk=1, n_drop=0, slippage_bps=0.0)
        self.assertEqual(len(res_ipo["trades"]), 1)
        self.assertEqual(res_ipo["execution_stats"]["blocked_limit_up"], 0)

    def test_amount_preferred_over_close_times_volume(self) -> None:
        # 前复权价被压低至 1.0，close * volume = 1,000,000 < 20,000,000，但真实 amount = 30,000,000 达标
        bars_with_amount = [
            _make_bar(i + 1, 5.0, 5.0, 5.1, 4.9, vol=100_000.0, amount=30_000_000.0)
            for i in range(30)
        ]
        self.assertTrue(qf._passes_universe_filter("老白马", bars_with_amount, 29))

        bars_without_amount = [
            _make_bar(i + 1, 5.0, 5.0, 5.1, 4.9, vol=100_000.0)
            for i in range(30)
        ]
        self.assertFalse(qf._passes_universe_filter("老白马", bars_without_amount, 29))

        # rolling_data.features 同步验证
        a = np.array([[5.0, 5.0, 5.1, 4.9, 100_000.0] for _ in range(30)], dtype=float)
        amt = np.full(30, 30_000_000.0, dtype=float)
        s_with, _, _ = rolling_data.features(a, amount=amt)
        s_without, _, _ = rolling_data.features(a)
        self.assertTrue(math.isfinite(s_with[-1]))
        self.assertTrue(math.isnan(s_without[-1]))


class TestNoLookaheadSizingAndPartialTP(unittest.TestCase):
    def test_replay_open_matching_does_not_call_check_bar_execution(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]
        bars = _make_flat_history(dates, 10.0)
        # 入场日：开盘涨停 11.0，但盘中炸板回落至 10.0（触发 entry=10.5）-> 仅看开盘应拦截买入，绝不借用 low
        bars[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 11.0, 10.2, 11.0, 10.0)

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.5, stop=9.5, target=11.5, score=90.0)
            return None

        with (
            mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval),
            mock.patch.object(tg, "check_bar_execution", side_effect=AssertionError("禁止调用 check_bar_execution")),
        ):
            res = replay_engine.backtest({"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates)
        self.assertEqual(res["summary"]["trades"], 0)

    def test_pick_strategy_evaluate_truncated_zero_drift(self) -> None:
        dates = _make_dates(75)
        bars: list[dict[str, Any]] = []
        price = 10.0
        for i, d_ms in enumerate(dates):
            if i < 55:
                price *= 1.003
                bars.append(_make_bar(d_ms, price * 0.995, price, price * 1.008, price * 0.992, vol=1_000_000.0))
            elif i == 55:
                # 放量突破日 T=55
                o = price * 1.002
                c = price * 1.045
                bars.append(_make_bar(d_ms, o, c, c * 1.005, o * 0.995, vol=2_400_000.0))
                price = c
            else:
                # T 日之后注入剧烈极端波动，确保若存在前视必然漂移
                mult = 1.18 if i % 2 == 0 else 0.82
                c = price * mult
                bars.append(_make_bar(d_ms, price, c, max(price, c) * 1.02, min(price, c) * 0.98, vol=5_000_000.0))
                price = c

        t_idx = 55
        res_trunc = pick_strategy.evaluate("000001.SZ", "平安银行", bars[: t_idx + 1])
        res_same_slice = pick_strategy.evaluate("000001.SZ", "平安银行", [dict(b) for b in bars[: t_idx + 1]])
        # 同时通过 replay_engine 截断验证与单独调用结果 100% 一致
        captured: list[dict[str, Any] | None] = []
        orig_eval = pick_strategy.evaluate

        def spy_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            out = orig_eval(code, name, sliced)
            if int(sliced[-1]["date_ms"]) == dates[t_idx]:
                captured.append(out)
            return out

        with mock.patch.object(pick_strategy, "evaluate", side_effect=spy_eval):
            replay_engine.backtest({"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, start_ms=dates[t_idx])

        self.assertEqual(res_trunc, res_same_slice)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0], res_trunc)

    def test_cpr_risk_sizing_and_min_order_amount(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]
        bars = _make_flat_history(dates, 10.0)
        bars[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.0, 10.1, 9.85)
        bars[sig_idx + 3] = _make_bar(dates[sig_idx + 3], 10.5, 11.1, 11.2, 10.4)

        # 情况 1：止损距离大（entry=10.0, stop=9.0, 风险 1.0 元/股）
        # 2% 风险预算 = 2,000 元 -> 预算 20,000 元；2000*10 + 买入手续费 5.20 > 20,000，故按严格不超预算取 1900 股
        def eval_wide(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.0, stop=9.0, target=11.0, score=90.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=eval_wide):
            res_wide = replay_engine.backtest(
                {"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, slippage_bps=0.0, sizing_mode="cpr_risk"
            )
        self.assertEqual(res_wide["trades"][0]["shares"], 1900)

        # 情况 2：止损很紧（entry=10.0, stop=9.8, 风险 0.2 元/股）
        # 风险可买 10,000 股，但受 30% 单票上限（30,000 元）裁剪为 2900 股（3000*10+fee > 30000）
        def eval_tight(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.0, stop=9.8, target=11.0, score=90.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=eval_tight):
            res_tight = replay_engine.backtest(
                {"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, slippage_bps=0.0, sizing_mode="cpr_risk"
            )
        self.assertEqual(res_tight["trades"][0]["shares"], 2900)

        # 情况 3：止损极宽（entry=10.0, stop=0.1, 风险 9.9 元/股）
        # 风险预算仅可买 200 股 = 2,000 元 < 2,500 元最低开仓额 -> 拒绝开仓
        def eval_tiny(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.0, stop=0.1, target=12.0, score=90.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=eval_tiny):
            res_tiny = replay_engine.backtest(
                {"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, slippage_bps=0.0, sizing_mode="cpr_risk"
            )
        self.assertEqual(res_tiny["summary"]["trades"], 0)

    def test_partial_take_profit_sells_half_and_moves_stop_to_breakeven(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]
        bars = _make_flat_history(dates, 10.0)
        # d+1 买入 1900 股 @ 10.0
        bars[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.0, 10.1, 9.85)
        # d+2 触及 target 11.0 -> 卖一半 900 股（partial_take_profit），剩 1000 股止损上移至成本价 ~10.01
        bars[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.2, 10.9, 11.1, 10.1)
        # d+3 回落至 9.95（高于原止损 9.5，但低于成本保护止损 ~10.01）-> 触发 stop_loss 卖出剩余 1000 股
        bars[sig_idx + 3] = _make_bar(dates[sig_idx + 3], 10.6, 10.1, 10.7, 9.95)

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.0, stop=9.5, target=11.0, score=90.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest(
                {"000001.SZ": bars},
                {"000001.SZ": "平安银行"},
                dates,
                slippage_bps=0.0,
                partial_take_profit=True,
            )

        self.assertEqual(len(res["trades"]), 2)
        t1, t2 = res["trades"]
        self.assertEqual(t1["exit_reason"], "partial_take_profit")
        self.assertEqual(t1["shares"], 900)
        self.assertEqual(t2["exit_reason"], "stop_loss")
        self.assertEqual(t2["shares"], 1000)
        self.assertGreater(t2["stop"], 9.5)
        self.assertAlmostEqual(t2["exit"], t2["stop"], places=2)


class TestPerfMetrics242(unittest.TestCase):
    def test_trading_days_per_year_is_242_and_metrics_match(self) -> None:
        self.assertEqual(perf_metrics.TRADING_DAYS_PER_YEAR, 242)
        nav = [
            {"date": "2026-01-05", "equity": 100_000.0},
            {"date": "2026-01-06", "equity": 102_000.0},
            {"date": "2026-01-07", "equity": 100_980.0},
            {"date": "2026-01-08", "equity": 104_009.4},
            {"date": "2026-01-09", "equity": 103_489.35},
        ]
        bench = [
            {"date": "2026-01-05", "close": 4000.0},
            {"date": "2026-01-09", "close": 4080.0},
        ]
        rf_annual = 0.02
        report = perf_metrics.compute_performance_report(nav, benchmark_points=bench, rf_annual=rf_annual)

        eq = np.array([p["equity"] for p in nav], dtype=np.float64)
        rets = eq[1:] / eq[:-1] - 1.0
        excess = rets - rf_annual / 242.0
        std_d = float(np.std(excess, ddof=1))
        expected_vol = round(std_d * math.sqrt(242.0) * 100.0, 2)
        expected_sharpe = round((float(np.mean(excess)) / std_d) * math.sqrt(242.0), 2)
        downside_rms = math.sqrt(float(np.mean(np.minimum(excess, 0.0) ** 2)))
        expected_sortino = round((float(np.mean(excess)) * 242.0) / (downside_rms * math.sqrt(242.0)), 2)

        self.assertEqual(report["annual_volatility_pct"], expected_vol)
        self.assertEqual(report["sharpe"], expected_sharpe)
        self.assertEqual(report["sortino"], expected_sortino)
        self.assertEqual(report["benchmark_return_pct"], 2.0)
        self.assertEqual(report["excess_return_pct"], round(report["total_return_pct"] - 2.0, 2))


if __name__ == "__main__":
    unittest.main()
