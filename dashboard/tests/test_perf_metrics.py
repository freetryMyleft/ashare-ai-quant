from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import perf_metrics


def _assert_no_nan_or_inf(tc: unittest.TestCase, report: dict) -> None:
    for key, val in report.items():
        if isinstance(val, float):
            tc.assertTrue(math.isfinite(val), f"{key} should be finite, got {val}")
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    for k2, v2 in item.items():
                        if isinstance(v2, float):
                            tc.assertTrue(math.isfinite(v2), f"{key}.{k2} should be finite, got {v2}")


class TestPerfMetrics(unittest.TestCase):
    def test_empty_and_single_point(self) -> None:
        empty = perf_metrics.compute_performance_report([])
        self.assertEqual(empty["points_count"], 0)
        self.assertIsNone(empty["total_return_pct"])
        self.assertIsNone(empty["sharpe"])
        self.assertIsNone(empty["sortino"])
        self.assertIsNone(empty["calmar"])
        self.assertIsNone(empty["max_drawdown_pct"])
        self.assertEqual(empty["monthly_returns"], [])
        self.assertIn("暂无", empty["note"])
        _assert_no_nan_or_inf(self, empty)

        single = perf_metrics.compute_performance_report([{"date": "2026-12-01", "equity": 100000}])
        self.assertEqual(single["points_count"], 1)
        self.assertIsNone(single["total_return_pct"])
        self.assertIsNone(single["annual_volatility_pct"])
        self.assertIsNone(single["sharpe"])
        self.assertEqual(single["monthly_returns"], [])
        self.assertIn("1 个净值点", single["note"])
        _assert_no_nan_or_inf(self, single)

    def test_two_points_no_nan(self) -> None:
        report = perf_metrics.compute_performance_report(
            [
                {"date": "2026-12-01", "equity": 100000},
                {"date": "2026-12-11", "equity": 105000},
            ]
        )
        self.assertEqual(report["points_count"], 2)
        self.assertEqual(report["total_return_pct"], 5.0)
        self.assertIsNotNone(report["annual_return_pct"])
        self.assertIsNone(report["annual_volatility_pct"])
        self.assertIsNone(report["sharpe"])
        self.assertIsNone(report["sortino"])
        self.assertEqual(report["max_drawdown_pct"], 0.0)
        self.assertEqual(report["max_dd_recovery_days"], 0)
        self.assertIsNone(report["calmar"])
        self.assertEqual(report["monthly_returns"], [{"month": "2026-12", "pct": 5.0}])
        self.assertIn("至少 3 个", report["note"])
        _assert_no_nan_or_inf(self, report)

    def test_flat_equity_curve_returns_none_for_undefined_ratios(self) -> None:
        nav = [
            {"date": "2026-11-01", "equity": 100000},
            {"date": "2026-11-05", "equity": 100000},
            {"date": "2026-11-10", "equity": 100000},
            {"date": "2026-11-15", "equity": 100000},
        ]
        report = perf_metrics.compute_performance_report(nav)
        self.assertEqual(report["total_return_pct"], 0.0)
        self.assertEqual(report["annual_return_pct"], 0.0)
        self.assertEqual(report["annual_volatility_pct"], 0.0)
        self.assertIsNone(report["sharpe"])
        self.assertIsNone(report["sortino"])
        self.assertIsNone(report["calmar"])
        self.assertEqual(report["max_drawdown_pct"], 0.0)
        self.assertEqual(report["max_dd_recovery_days"], 0)
        _assert_no_nan_or_inf(self, report)

    def test_full_metrics_with_drawdown_recovery_and_benchmark(self) -> None:
        nav = [
            {"date": "2026-10-01", "equity": 100000},
            {"date": "2026-10-15", "equity": 110000},  # 前高
            {"date": "2026-10-25", "equity": 99000},   # 回撤 10%
            {"date": "2026-11-04", "equity": 110000},  # 10 天后收复前高
            {"date": "2026-11-20", "equity": 115500},
            {"date": "2026-12-05", "equity": 112000},
            {"date": "2026-12-20", "equity": 120000},
        ]
        trades = [
            {"side": "buy", "realized_pnl": None},
            {"side": "sell", "realized_pnl": 6000.0},
            {"side": "sell", "realized_pnl": -2000.0},
            {"side": "sell", "realized_pnl": 4000.0},
        ]
        bench = [
            {"date": "2026-09-30", "close": 4000.0},
            {"date": "2026-10-15", "close": 4100.0},
            {"date": "2026-11-20", "close": 4200.0},
            {"date": "2026-12-19", "close": 4400.0},
        ]
        report = perf_metrics.compute_performance_report(
            nav,
            trades=trades,
            benchmark_points=bench,
            rf_annual=0.02,
        )
        self.assertEqual(report["points_count"], 7)
        self.assertEqual(report["total_return_pct"], 20.0)
        self.assertEqual(report["max_drawdown_pct"], 10.0)
        self.assertEqual(report["max_dd_recovery_days"], 10)
        self.assertIsNotNone(report["annual_return_pct"])
        self.assertIsNotNone(report["annual_volatility_pct"])
        self.assertIsNotNone(report["sharpe"])
        self.assertIsNotNone(report["sortino"])
        self.assertIsNotNone(report["calmar"])
        self.assertEqual(report["win_rate_pct"], 66.67)
        self.assertEqual(report["profit_factor"], 5.0)
        self.assertEqual(report["benchmark_return_pct"], 10.0)
        self.assertEqual(report["excess_return_pct"], 10.0)
        # 检查月度收益复利闭合：99000/100000=-1%, 115500/99000=+16.67%, 120000/115500=+3.90%
        self.assertEqual(
            report["monthly_returns"],
            [
                {"month": "2026-10", "pct": -1.0},
                {"month": "2026-11", "pct": 16.67},
                {"month": "2026-12", "pct": 3.9},
            ],
        )
        _assert_no_nan_or_inf(self, report)

    def test_unrecovered_drawdown_and_all_wins_profit_factor(self) -> None:
        nav = [
            {"date": "2026-11-01", "equity": 100000},
            {"date": "2026-11-10", "equity": 120000},
            {"date": "2026-11-20", "equity": 108000},
        ]
        trades = [{"side": "sell", "realized_pnl": 500.0}, {"side": "sell", "realized_pnl": 800.0}]
        report = perf_metrics.compute_performance_report(nav, trades=trades)
        self.assertEqual(report["max_drawdown_pct"], 10.0)
        self.assertIsNone(report["max_dd_recovery_days"])
        self.assertEqual(report["win_rate_pct"], 100.0)
        self.assertIsNone(report["profit_factor"])
        _assert_no_nan_or_inf(self, report)

    def test_unsorted_duplicate_and_invalid_points_cleaned(self) -> None:
        nav = [
            {"date": "2026-12-03", "equity": 103000},
            {"date": "2026-12-01", "equity": 99000},
            {"date": "2026-12-01", "equity": 100000},  # 同日保留后者
            {"date": "2026-12-02", "equity": float("nan")},
            {"date": "2026-12-02", "equity": -5},
            {"date": "bad-date", "equity": 101000},
            {"date": "2026-12-05", "equity": 105000},
        ]
        report = perf_metrics.compute_performance_report(nav)
        self.assertEqual(report["points_count"], 3)
        self.assertEqual(report["total_return_pct"], 5.0)
        _assert_no_nan_or_inf(self, report)

    def test_build_sim_performance_from_portfolio_view_with_cli(self) -> None:
        sim_view = {
            "summary": {
                "initial_cash": 100000.0,
                "total_equity": 106000.0,
            },
            "trades": [
                {"date": "2026-12-18", "time": "2026-12-18T14:30:00+08:00", "side": "sell", "realized_pnl": 2000.0},
                {"date": "2026-12-15", "time": "2026-12-15T10:00:00+08:00", "side": "sell", "realized_pnl": -1000.0},
                {"date": "2026-12-10", "time": "2026-12-10T09:40:00+08:00", "side": "sell", "realized_pnl": 3000.0},
                {"date": "2026-12-09", "time": "2026-12-09T09:35:00+08:00", "side": "buy", "realized_pnl": None},
            ],
            "today": "2026-12-20",
        }
        calls: list[list[str]] = []

        def fake_cli(args: list[str], ttl: int = 0) -> dict:
            calls.append(args)
            self.assertEqual(args[:4], ["index", "history", "--thscode", "000300.SH"])
            return {
                "item": [
                    {"date": "2026-12-08", "close_price": 4000.0},
                    {"date": "2026-12-15", "close_price": 4050.0},
                    {"date": "2026-12-20", "close_price": 4120.0},
                ]
            }

        report = perf_metrics.build_sim_performance(sim_view, cli=fake_cli)
        self.assertEqual(len(calls), 1)
        self.assertEqual(report["total_return_pct"], 6.0)
        self.assertEqual(report["benchmark_return_pct"], 3.0)
        self.assertEqual(report["excess_return_pct"], 3.0)
        self.assertEqual(report["win_rate_pct"], 66.67)
        self.assertEqual(report["profit_factor"], 5.0)
        self.assertGreaterEqual(report["points_count"], 5)
        _assert_no_nan_or_inf(self, report)

    def test_build_sim_performance_handles_cli_error_and_explicit_curve(self) -> None:
        sim_view = {
            "nav_points": [
                {"date": "2026-11-01", "equity": 100000.0},
                {"date": "2026-11-10", "equity": 102000.0},
                {"date": "2026-11-20", "equity": 104000.0},
            ],
            "trades": [],
        }

        def failing_cli(_args: list[str], _ttl: int = 0) -> dict:
            raise RuntimeError("network down")

        report = perf_metrics.build_sim_performance(sim_view, cli=failing_cli)
        self.assertEqual(report["points_count"], 3)
        self.assertEqual(report["total_return_pct"], 4.0)
        self.assertIsNone(report["benchmark_return_pct"])
        self.assertIsNone(report["excess_return_pct"])
        self.assertIn("沪深300", report["note"])
        _assert_no_nan_or_inf(self, report)

        none_report = perf_metrics.build_sim_performance(None)
        self.assertEqual(none_report["points_count"], 0)

    def test_benchmark_date_ms_and_monotonic_up_sortino_none(self) -> None:
        nav = [
            {"date": "2026-12-01", "equity": 100000.0},
            {"date": "2026-12-02", "equity": 101000.0},
            {"date": "2026-12-03", "equity": 103020.0},
        ]
        # 1796054400000 = 2026-12-01 00:00:00+08:00, 1796227200000 = 2026-12-03 00:00:00+08:00
        bench = [
            {"date_ms": 1796054400000, "close_price": 4000.0},
            {"date_ms": 1796227200000, "close_price": 4040.0},
        ]
        report = perf_metrics.compute_performance_report(nav, benchmark_points=bench, rf_annual=0.0)
        self.assertEqual(report["total_return_pct"], 3.02)
        self.assertEqual(report["benchmark_return_pct"], 1.0)
        self.assertEqual(report["excess_return_pct"], 2.02)
        self.assertIsNone(report["sortino"])
        self.assertIsNotNone(report["sharpe"])
        _assert_no_nan_or_inf(self, report)


if __name__ == "__main__":
    unittest.main()
