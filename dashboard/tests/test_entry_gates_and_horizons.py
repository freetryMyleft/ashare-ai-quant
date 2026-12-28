"""锁定止损计划、四层入场门控、分周期选股后验胜率榜单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dashboard import entry_gates, pick_tracking, sim_portfolio

SH_TZ = timezone(timedelta(hours=8))


class StopLossLockTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.acc_path = Path(self._tmp.name) / "account.json"
        self.t0 = datetime(2026, 12, 10, 10, 0, tzinfo=SH_TZ)
        sim_portfolio.execute_trade(
            side="buy",
            thscode="600519.SH",
            name="贵州茅台",
            shares=100,
            price=100.0,
            stop_price=95.0,
            target_price=115.0,
            account_path=self.acc_path,
            now=self.t0,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lock_forbids_lower_clear_unlock_and_allows_raise_and_review_due(self) -> None:
        # 锁定止损（不传 stop_price 时自动沿用原止损 95.0）
        acc = sim_portfolio.update_position_plan(
            thscode="600519.SH",
            target_price=115.0,
            lock_stop=True,
            account_path=self.acc_path,
            now=self.t0,
        )
        pos = acc["positions"]["600519.SH"]
        self.assertTrue(pos["stop_locked"])
        self.assertEqual(pos["stop_price"], 95.0)

        # 禁止下移
        with self.assertRaisesRegex(ValueError, "仅允许上移"):
            sim_portfolio.update_position_plan(
                thscode="600519.SH",
                stop_price=94.0,
                target_price=115.0,
                account_path=self.acc_path,
                now=self.t0 + timedelta(days=1),
            )

        # 禁止清空
        with self.assertRaisesRegex(ValueError, "禁止清除止损位"):
            sim_portfolio.update_position_plan(
                thscode="600519.SH",
                stop_price=None,
                target_price=115.0,
                account_path=self.acc_path,
                now=self.t0 + timedelta(days=1),
            )

        # 禁止解锁
        with self.assertRaisesRegex(ValueError, "不可解锁"):
            sim_portfolio.update_position_plan(
                thscode="600519.SH",
                stop_price=95.0,
                target_price=115.0,
                lock_stop=False,
                account_path=self.acc_path,
                now=self.t0 + timedelta(days=1),
            )

        # 满 7 自然日未复核时提示到期
        view_due = sim_portfolio.build_portfolio_view(
            sim_portfolio.load_account(self.acc_path),
            {"600519.SH": {"price": 102.0, "prev_close": 101.0}},
            "2026-12-17",
        )
        p_due = view_due["positions"][0]
        self.assertTrue(p_due["stop_locked"])
        self.assertEqual(p_due["stop_locked_days"], 7)
        self.assertTrue(p_due["stop_review_due"])

        # 允许上移止损，且刷新锁定日期
        acc2 = sim_portfolio.update_position_plan(
            thscode="600519.SH",
            stop_price=98.0,
            target_price=120.0,
            account_path=self.acc_path,
            now=self.t0 + timedelta(days=7),
        )
        self.assertEqual(acc2["positions"]["600519.SH"]["stop_price"], 98.0)
        self.assertTrue(acc2["positions"]["600519.SH"]["stop_locked"])
        view_after = sim_portfolio.build_portfolio_view(
            acc2,
            {"600519.SH": {"price": 102.0, "prev_close": 101.0}},
            "2026-12-17",
        )
        self.assertFalse(view_after["positions"][0]["stop_review_due"])


class EntryGatesTest(unittest.TestCase):
    def test_block_when_limit_down_exceeds_limit_up(self) -> None:
        res = entry_gates.evaluate_entry_gates(
            {
                "direction": "偏弱",
                "limit_up": 53,
                "limit_down": 56,
                "break_rate_pct": 22.0,
                "breadth": {"median_pct": -0.51, "up_pct": 36.4},
            },
            {"qualified": True, "score": 82.0},
            sim_summary={"position_ratio": 50.0},
        )
        self.assertEqual(res["verdict"], "block")
        mkt = next(g for g in res["gates"] if g["key"] == "market")
        self.assertEqual(mkt["level"], "red")

    def test_caution_when_weak_but_no_red(self) -> None:
        res = entry_gates.evaluate_entry_gates(
            {
                "direction": "偏弱",
                "limit_up": 40,
                "limit_down": 10,
                "break_rate_pct": 30.0,
                "breadth": {"median_pct": -0.3, "up_pct": 42.0},
            },
            {"qualified": True, "score": 76.0},
            sim_summary={"position_ratio": 72.0},
        )
        self.assertEqual(res["verdict"], "caution")

    def test_pass_when_all_healthy(self) -> None:
        res = entry_gates.evaluate_entry_gates(
            {
                "direction": "偏强",
                "limit_up": 85,
                "limit_down": 3,
                "break_rate_pct": 14.0,
                "breadth": {"median_pct": 1.2, "up_pct": 68.0},
            },
            {"qualified": True, "score": 78.0},
            sim_summary={"position_ratio": 45.0},
        )
        self.assertEqual(res["verdict"], "pass")
        self.assertTrue(all(g["level"] == "green" for g in res["gates"]))

    def test_public_demo_hides_private_position(self) -> None:
        res = entry_gates.evaluate_entry_gates(
            {
                "direction": "偏强",
                "limit_up": 80,
                "limit_down": 2,
                "break_rate_pct": 15.0,
                "breadth": {"median_pct": 0.9, "up_pct": 60.0},
            },
            {"qualified": True, "score": 75.0},
            sim_summary={"position_ratio": 99.0},
            is_public_demo=True,
        )
        pos_gate = next(g for g in res["gates"] if g["key"] == "position")
        self.assertEqual(pos_gate["level"], "neutral")
        self.assertNotIn("99", pos_gate["summary"])
        self.assertEqual(res["verdict"], "pass")


class PickHorizonsSummaryTest(unittest.TestCase):
    def test_summarize_horizons_exact_metrics_and_strategy_grouping(self) -> None:
        rows = [
            {
                "as_of": "2026-12-10",
                "created_at": "2026-12-10T16:00:00+08:00",
                "status": "已达目标",
                "item": {"code": "600519.SH", "name": "贵州茅台", "strategy": "breakout", "score": 80.0, "price": 100.0},
                "returns": {1: 2.15, 3: 4.15, 5: 6.15, 10: None},
                "mfe": 7.0,
                "mae": -1.0,
            },
            {
                "as_of": "2026-12-11",
                "created_at": "2026-12-11T16:00:00+08:00",
                "status": "已止损",
                "item": {"code": "000001.SZ", "name": "平安银行", "strategy": "pullback", "score": 68.0, "price": 10.0},
                "returns": {1: -1.85, 3: -3.85, 5: None, 10: None},
                "mfe": 1.0,
                "mae": -5.0,
            },
            {
                "as_of": "2026-12-12",
                "created_at": "2026-12-12T16:00:00+08:00",
                "status": "已触发",
                "item": {"code": "300033.SZ", "name": "同花顺", "strategy": "breakout", "score": 76.0, "price": 200.0},
                "returns": {1: 0.15, 3: 2.15, 5: None, 10: None},
                "mfe": 3.0,
                "mae": -0.5,
            },
        ]
        summary = pick_tracking.summarize_horizons(rows, round_trip_fee_pct=0.15)
        self.assertEqual(summary["total_records"], 3)

        h1 = next(h for h in summary["horizons"] if h["horizon"] == 1)
        # 扣费 0.15% 后：[2.0, -2.0, 0.0] -> 仅 2.0 > 0 为胜
        self.assertEqual(h1["sample_count"], 3)
        self.assertEqual(h1["win_count"], 1)
        self.assertEqual(h1["win_rate_pct"], 33.33)
        self.assertEqual(h1["avg_net_return_pct"], 0.0)
        self.assertEqual(h1["median_net_return_pct"], 0.0)
        self.assertEqual(h1["p10_net_return_pct"], -1.6)

        h3_breakout = summary["by_strategy"]["3"]["breakout"]
        # breakout 3日扣费后：[4.0, 2.0]
        self.assertEqual(h3_breakout["sample_count"], 2)
        self.assertEqual(h3_breakout["win_rate_pct"], 100.0)
        self.assertEqual(h3_breakout["avg_net_return_pct"], 3.0)

        h10 = next(h for h in summary["horizons"] if h["horizon"] == 10)
        self.assertEqual(h10["sample_count"], 0)
        self.assertIsNone(h10["win_rate_pct"])
        self.assertEqual(summary["recent_items"][0]["code"], "300033.SZ")


if __name__ == "__main__":
    unittest.main()
