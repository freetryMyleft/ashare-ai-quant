"""dashboard.book_groups 单元测试。"""

from __future__ import annotations

import unittest

from dashboard.book_groups import STATES, group_trades


def _make_trade(
    signal_date: str,
    net_pnl: float,
    return_pct: float,
    *,
    entry_date: str = "2026-01-05",
    exit_date: str = "2026-01-12",
    code: str = "600519.SH",
) -> dict[str, object]:
    """构造与 strategy_lab / replay_engine 字段一致的逐笔记录。"""
    return {
        "code": code,
        "name": "贵州茅台",
        "strategy": "breakout",
        "signal_date": signal_date,
        "entry_date": entry_date,
        "exit_date": exit_date,
        "entry": 100.0,
        "stop": 95.0,
        "target": 110.0,
        "exit": 105.0,
        "shares": 100,
        "fees": 12.5,
        "net_pnl": net_pnl,
        "exit_reason": "target",
        "return_pct": return_pct,
        "reason": "breakout 收盘量价分 88",
    }


class TestGroupTrades(unittest.TestCase):
    """验证按市场状态分组统计逐笔交易的核心行为与边界条件。"""

    def test_groups_all_three_states(self) -> None:
        states = {
            "2026-01-02": "bull",
            "2026-01-03": "bull",
            "2026-01-06": "bear",
            "2026-01-07": "neutral",
            "2026-01-08": "neutral",
        }
        trades = [
            _make_trade("2026-01-02", 1200.55, 6.0),
            _make_trade("2026-01-03", -300.15, -1.5),
            _make_trade("2026-01-03", 500.0, 2.5),
            _make_trade("2026-01-06", -800.0, -4.0),
            _make_trade("2026-01-07", 0.0, 0.0),
            _make_trade("2026-01-08", 400.0, 2.0),
        ]

        res = group_trades(trades, states)

        self.assertEqual(tuple(res.keys()), STATES)
        self.assertEqual(
            res["bull"],
            {
                "trades": 3,
                "win_rate": 66.67,
                "net_pnl": 1400.4,
                "mean_pct": 2.33,
            },
        )
        self.assertEqual(
            res["bear"],
            {
                "trades": 1,
                "win_rate": 0.0,
                "net_pnl": -800.0,
                "mean_pct": -4.0,
            },
        )
        self.assertEqual(
            res["neutral"],
            {
                "trades": 2,
                "win_rate": 50.0,
                "net_pnl": 400.0,
                "mean_pct": 1.0,
            },
        )

    def test_empty_trades_returns_none_ratios(self) -> None:
        res = group_trades([], {"2026-01-02": "bull"})

        for state in STATES:
            self.assertEqual(
                res[state],
                {
                    "trades": 0,
                    "win_rate": None,
                    "net_pnl": 0.0,
                    "mean_pct": None,
                },
            )

    def test_partial_empty_states(self) -> None:
        states = {"2026-02-10": "bull"}
        trades = [_make_trade("2026-02-10", 250.0, 1.25)]

        res = group_trades(trades, states)

        self.assertEqual(
            res["bull"],
            {
                "trades": 1,
                "win_rate": 100.0,
                "net_pnl": 250.0,
                "mean_pct": 1.25,
            },
        )
        self.assertEqual(
            res["bear"],
            {"trades": 0, "win_rate": None, "net_pnl": 0.0, "mean_pct": None},
        )
        self.assertEqual(
            res["neutral"],
            {"trades": 0, "win_rate": None, "net_pnl": 0.0, "mean_pct": None},
        )

    def test_groups_strictly_by_signal_date_not_entry_or_exit(self) -> None:
        states = {
            "2026-03-01": "bull",
            "2026-03-02": "bear",
            "2026-03-09": "neutral",
        }
        trades = [
            _make_trade(
                signal_date="2026-03-01",
                entry_date="2026-03-02",
                exit_date="2026-03-09",
                net_pnl=300.0,
                return_pct=3.0,
            )
        ]

        res = group_trades(trades, states)

        self.assertEqual(res["bull"]["trades"], 1)
        self.assertEqual(res["bear"]["trades"], 0)
        self.assertEqual(res["neutral"]["trades"], 0)

    def test_zero_return_not_counted_as_win_and_no_negative_zero(self) -> None:
        states = {"2026-04-01": "neutral"}
        trades = [
            _make_trade("2026-04-01", -0.0, 0.0),
            _make_trade("2026-04-01", -100.0, -1.0),
            _make_trade("2026-04-01", 100.0, 1.0),
        ]

        res = group_trades(trades, states)

        self.assertEqual(res["neutral"]["trades"], 3)
        self.assertEqual(res["neutral"]["win_rate"], 33.33)
        self.assertEqual(res["neutral"]["net_pnl"], 0.0)
        self.assertEqual(str(res["neutral"]["net_pnl"]), "0.0")
        self.assertEqual(res["neutral"]["mean_pct"], 0.0)
        self.assertEqual(str(res["neutral"]["mean_pct"]), "0.0")

    def test_unknown_signal_date_raises_key_error(self) -> None:
        states = {"2026-05-01": "bull"}
        trades = [_make_trade("2026-05-02", 100.0, 1.0)]

        with self.assertRaises(KeyError):
            group_trades(trades, states)

    def test_missing_signal_date_field_raises_key_error(self) -> None:
        states = {"2026-05-01": "bull"}
        trades = [{"net_pnl": 100.0, "return_pct": 1.0}]

        with self.assertRaises(KeyError):
            group_trades(trades, states)

    def test_invalid_state_value_raises_value_error(self) -> None:
        states = {"2026-05-01": "sideways"}
        trades = [_make_trade("2026-05-01", 100.0, 1.0)]

        with self.assertRaises(ValueError):
            group_trades(trades, states)


if __name__ == "__main__":
    unittest.main()
