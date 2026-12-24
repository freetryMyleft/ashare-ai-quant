"""dashboard.fusion_audit 单元测试。"""

from __future__ import annotations

import unittest

from dashboard.fusion_audit import audit


def _make_dates(count: int = 10) -> list[str]:
    return [f"2025-01-{day:02d}" for day in range(1, count + 1)]


class FusionAuditTests(unittest.TestCase):
    def test_valid_closed_ledger_and_without_top5(self):
        dates = _make_dates(10)
        states = {d: ("bull" if i % 2 == 0 else "bear") for i, d in enumerate(dates)}
        # 7 笔正盈利 + 2 笔亏损，净盈亏 = 100+200+300+400+500+600+700 - 150 - 50 = 2600
        # 最大 5 笔正盈利 = 700+600+500+400+300 = 2500 -> without_top5 = 100.0
        pnls = [100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, -150.0, -50.0]
        trades = [
            {
                "signal_date": dates[0],
                "entry_date": dates[1],
                "exit_date": dates[2],
                "net_pnl": pnl,
            }
            for pnl in pnls
        ]
        # mid = 5: nav[0]=100000, nav[5]=101000 (+1.0%), nav[-1]=102600 (+1.58%)
        nav = [
            100000.0, 100200.0, 100400.0, 100600.0, 100800.0,
            101000.0, 101400.0, 101800.0, 102200.0, 102600.0,
        ]
        ledger = {"nav": nav, "trades": trades, "open_codes": []}

        res = audit(ledger, dates, states, only="bull")
        self.assertEqual(
            res,
            {
                "first_pct": 1.0,
                "second_pct": 1.58,
                "without_top5": 100.0,
            },
        )

    def test_fewer_than_five_positive_trades_only_drops_positives(self):
        dates = _make_dates(6)
        states = {d: "neutral" for d in dates}
        trades = [
            {"signal_date": dates[0], "entry_date": dates[1], "exit_date": dates[2], "net_pnl": 500.0},
            {"signal_date": dates[1], "entry_date": dates[2], "exit_date": dates[3], "net_pnl": 300.0},
            {"signal_date": dates[2], "entry_date": dates[3], "exit_date": dates[4], "net_pnl": -250.55},
        ]
        # 总净盈亏 = 549.45，只扣掉 2 笔正盈利（500 + 300），剩余 -250.55
        nav = [100000.0, 100100.0, 100200.0, 100500.0, 100600.0, 100549.45]
        ledger = {"nav": nav, "trades": trades, "open_codes": []}

        res = audit(ledger, dates, states, only="neutral")
        self.assertEqual(res["without_top5"], -250.55)
        self.assertEqual(res["first_pct"], 0.5)
        self.assertEqual(res["second_pct"], 0.05)

    def test_open_positions_skip_cash_reconciliation(self):
        dates = _make_dates(4)
        states = {d: "bull" for d in dates}
        # 有未平仓时，期末净值含浮盈（105000 != 100000 + 0），应允许通过
        ledger = {
            "nav": [100000.0, 101000.0, 102000.0, 105000.0],
            "trades": [],
            "open_codes": ["600519.SH"],
        }
        res = audit(ledger, dates, states)
        self.assertEqual(res["first_pct"], 2.0)
        self.assertEqual(res["second_pct"], 2.94)
        self.assertEqual(res["without_top5"], 0.0)

    def test_nav_validation_errors(self):
        dates = _make_dates(4)
        states = {d: "bull" for d in dates}

        # 长度不匹配
        with self.assertRaises(ValueError):
            audit({"nav": [100000.0, 100000.0], "trades": [], "open_codes": []}, dates, states)

        # 非正值 / 非有限值 / bool
        for bad_val in (0.0, -10.0, float("nan"), float("inf"), True, "100000"):
            with self.assertRaises(ValueError):
                audit(
                    {"nav": [100000.0, bad_val, 100000.0, 100000.0], "trades": [], "open_codes": []},
                    dates,
                    states,
                )

    def test_trade_dates_and_state_filter_errors(self):
        dates = _make_dates(6)
        states = {d: ("bull" if i < 3 else "bear") for i, d in enumerate(dates)}
        base_nav = [100000.0] * 6

        bad_trades = [
            # signal_date == entry_date
            {"signal_date": dates[1], "entry_date": dates[1], "exit_date": dates[2], "net_pnl": 0.0},
            # entry_date >= exit_date
            {"signal_date": dates[0], "entry_date": dates[2], "exit_date": dates[2], "net_pnl": 0.0},
            # 日期超出区间
            {"signal_date": "2024-12-31", "entry_date": dates[1], "exit_date": dates[2], "net_pnl": 0.0},
            # net_pnl 非有限
            {"signal_date": dates[0], "entry_date": dates[1], "exit_date": dates[2], "net_pnl": float("nan")},
        ]
        for bad in bad_trades:
            with self.assertRaises(ValueError):
                audit({"nav": base_nav, "trades": [bad], "open_codes": []}, dates, states)

        # only 市况不符：dates[3] 为 bear，但 only="bull"
        wrong_regime_trade = {
            "signal_date": dates[3],
            "entry_date": dates[4],
            "exit_date": dates[5],
            "net_pnl": 0.0,
        }
        with self.assertRaises(ValueError):
            audit({"nav": base_nav, "trades": [wrong_regime_trade], "open_codes": []}, dates, states, only="bull")

        # 非法 only
        with self.assertRaises(ValueError):
            audit({"nav": base_nav, "trades": [], "open_codes": []}, dates, states, only="sideways")

    def test_reconciliation_mismatch_raises(self):
        dates = _make_dates(4)
        states = {d: "bull" for d in dates}
        trades = [
            {"signal_date": dates[0], "entry_date": dates[1], "exit_date": dates[2], "net_pnl": 100.0},
        ]
        # 无未平仓但期末净值差了 0.02（> 0.01 容差）
        ledger = {
            "nav": [100000.0, 100000.0, 100100.0, 100100.02],
            "trades": trades,
            "open_codes": [],
        }
        with self.assertRaises(ValueError):
            audit(ledger, dates, states)


if __name__ == "__main__":
    unittest.main()
