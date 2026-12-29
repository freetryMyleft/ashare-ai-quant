"""dashboard.vibe_shadow 单元测试。"""

from __future__ import annotations

import copy
import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from dashboard import sim_portfolio
from dashboard.vibe_shadow import replay


class VibeShadowTests(unittest.TestCase):
    def test_empty_trades_returns_zeros(self):
        res = replay([], 15)
        self.assertEqual(
            res,
            {
                "count": 0,
                "gross": 0.0,
                "fees": 0.0,
                "extra": 0.0,
                "shadow_fees": 0.0,
                "by_code": [],
            },
        )
        # 确认结果可直接序列化为 JSON
        self.assertEqual(json.loads(json.dumps(res)), res)

    def test_zero_and_max_bps(self):
        trades = [
            {"side": "buy", "thscode": "600519.SH", "gross": 10000.0, "total_fee": 5.0},
            {"side": "sell", "thscode": "600519.SH", "gross": 10500.0, "total_fee": 10.25},
        ]
        res_zero = replay(trades, 0)
        self.assertEqual(res_zero["count"], 2)
        self.assertEqual(res_zero["gross"], 20500.0)
        self.assertEqual(res_zero["fees"], 15.25)
        self.assertEqual(res_zero["extra"], 0.0)
        self.assertEqual(res_zero["shadow_fees"], 15.25)
        self.assertEqual(
            res_zero["by_code"],
            [{"code": "600519.SH", "count": 2, "extra": 0.0}],
        )

        res_max = replay(trades, 100)
        self.assertEqual(res_max["extra"], 205.0)
        self.assertEqual(res_max["shadow_fees"], 220.25)
        self.assertEqual(
            res_max["by_code"],
            [{"code": "600519.SH", "count": 2, "extra": 205.0}],
        )

    def test_per_trade_half_up_rounding_and_immutability(self):
        # 105.00 * 5 bps = 0.0525 -> 0.05
        # 110.00 * 5 bps = 0.0550 -> 0.06 (ROUND_HALF_UP，若用银行家舍入会成 0.06，再测 130.00)
        # 130.00 * 5 bps = 0.0650 -> 0.07 (ROUND_HALF_UP 为 0.07，ROUND_HALF_EVEN 会错成 0.06)
        # 逐笔相加：0.05 + 0.06 + 0.07 = 0.18；若汇总后再算：345 * 0.0005 = 0.1725 -> 0.17
        trades = [
            {"side": "buy", "thscode": "000001.SZ", "gross": 105.0, "total_fee": 5.0},
            {"side": "sell", "thscode": "000001.SZ", "gross": 110.0, "total_fee": 5.06},
            {"side": "buy", "thscode": "600036.SH", "gross": 130.0, "total_fee": 5.0},
        ]
        snapshot = copy.deepcopy(trades)

        res = replay(trades, Decimal("5"))
        # 保持入参成交记录完全不变
        self.assertEqual(trades, snapshot)

        self.assertEqual(res["count"], 3)
        self.assertEqual(res["gross"], 345.0)
        self.assertEqual(res["fees"], 15.06)
        self.assertEqual(res["extra"], 0.18)
        self.assertEqual(res["shadow_fees"], 15.24)
        self.assertEqual(
            res["by_code"],
            [
                {"code": "000001.SZ", "count": 2, "extra": 0.11},
                {"code": "600036.SH", "count": 1, "extra": 0.07},
            ],
        )

    def test_with_sim_portfolio_real_trade_schema(self):
        # 用临时账本生成标准 sim_portfolio trades 结构，验证完全兼容且不碰真实账本
        from datetime import datetime, timedelta, timezone

        sh_tz = timezone(timedelta(hours=8))
        with TemporaryDirectory() as tmpdir:
            acct_path = Path(tmpdir) / "account.json"
            sim_portfolio.reset_account(initial_cash=100000, account_path=acct_path)
            sim_portfolio.execute_trade(
                side="buy",
                thscode="600519.SH",
                name="贵州茅台",
                shares=100,
                price=100.0,
                account_path=acct_path,
                now=datetime(2026, 1, 5, 10, 0, tzinfo=sh_tz),
            )
            sim_portfolio.execute_trade(
                side="sell",
                thscode="600519.SH",
                name="贵州茅台",
                shares=100,
                price=110.0,
                account_path=acct_path,
                now=datetime(2026, 1, 6, 10, 0, tzinfo=sh_tz),
            )
            raw_account = json.loads(acct_path.read_text(encoding="utf-8"))
            trades = raw_account["trades"]

        res = replay(trades, 10)  # 10 bps = 0.1%
        # 买入 10000 -> extra 10.00, 费用 5.00 + 过户费 0.10 = 5.10
        # 卖出 11000 -> extra 11.00, 费用 5.00 + 5.50 + 过户费 0.11 = 10.61
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["gross"], 21000.0)
        self.assertEqual(res["fees"], 15.71)
        self.assertEqual(res["extra"], 21.0)
        self.assertEqual(res["shadow_fees"], 36.71)
        self.assertEqual(
            res["by_code"],
            [{"code": "600519.SH", "count": 2, "extra": 21.0}],
        )

    def test_bad_inputs_raise_value_error(self):
        valid_trade = {
            "side": "buy",
            "thscode": "600519.SH",
            "gross": 10000.0,
            "total_fee": 5.0,
        }

        # 非法 extra_bps
        for bad_bps in (-1, -0.01, 100.01, 101, True, False, None, "abc", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                replay([valid_trade], bad_bps)
            with self.assertRaises(ValueError):
                replay([], bad_bps)

        # 非法 trades 容器
        for bad_trades in (None, {}, "[]", 123, (valid_trade,)):
            with self.assertRaises(ValueError):
                replay(bad_trades, 10)  # type: ignore[arg-type]

        # 单笔坏数据
        bad_records = [
            "not-a-dict",
            {**valid_trade, "side": "hold"},
            {**valid_trade, "side": None},
            {**valid_trade, "thscode": ""},
            {**valid_trade, "thscode": "600519;rm"},
            {**valid_trade, "thscode": 600519},
            {**valid_trade, "gross": 0},
            {**valid_trade, "gross": -100},
            {**valid_trade, "gross": True},
            {**valid_trade, "gross": float("nan")},
            {k: v for k, v in valid_trade.items() if k != "gross"},
            {**valid_trade, "total_fee": -1},
            {**valid_trade, "total_fee": False},
            {**valid_trade, "total_fee": float("inf")},
            {k: v for k, v in valid_trade.items() if k != "total_fee"},
        ]
        for bad in bad_records:
            with self.assertRaises(ValueError):
                replay([bad], 10)


if __name__ == "__main__":
    unittest.main()
