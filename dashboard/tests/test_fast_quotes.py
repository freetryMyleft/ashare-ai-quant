#!/usr/bin/env python3
"""极速行情模块 fast_quotes 与 server.handle_watchlist 自动加速/回退单元测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import fast_quotes as fq  # noqa: E402
import server  # noqa: E402


class TestFastQuotes(unittest.TestCase):
    def test_thscode_to_tencent_mapping(self) -> None:
        self.assertEqual(fq.thscode_to_tencent("600519.SH"), "sh600519")
        self.assertEqual(fq.thscode_to_tencent("002685.sz"), "sz002685")
        self.assertEqual(fq.thscode_to_tencent("830799.BJ"), "bj830799")
        self.assertEqual(fq.thscode_to_tencent("518850.SH"), "sh518850")
        self.assertIsNone(fq.thscode_to_tencent("invalid"))
        self.assertIsNone(fq.thscode_to_tencent("600519"))

    def test_parse_tencent_payload_ashare_and_etf(self) -> None:
        parts_stock = [""] * 48
        parts_stock[1] = "华东重机"
        parts_stock[2] = "002685"
        parts_stock[3] = "7.05"
        parts_stock[4] = "7.50"
        parts_stock[5] = "7.10"
        parts_stock[6] = "1000"  # 手 -> 100000 股
        parts_stock[30] = "20261218110754"
        parts_stock[32] = "-6.00"
        parts_stock[33] = "7.34"
        parts_stock[34] = "6.94"
        parts_stock[37] = "13110"  # 万元 -> 131100000 元
        parts_stock[39] = "78.96"
        parts_stock[46] = "4.28"

        parts_etf = [""] * 48
        parts_etf[1] = "黄金ETF华夏"
        parts_etf[2] = "518850"
        parts_etf[3] = "7.633"
        parts_etf[4] = "7.642"
        parts_etf[5] = "7.673"
        parts_etf[6] = "500"
        parts_etf[30] = "20261218110754"
        parts_etf[32] = "-0.12"
        parts_etf[33] = "7.703"
        parts_etf[34] = "7.630"
        parts_etf[37] = "24934"
        parts_etf[46] = "0.00"

        raw = (
            f'v_sz002685="{"~".join(parts_stock)}";\n'
            f'v_sh518850="{"~".join(parts_etf)}";\n'
        )
        parsed = fq.parse_tencent_payload(raw, ["002685.SZ", "518850.SH"])
        self.assertEqual(set(parsed.keys()), {"002685.SZ", "518850.SH"})
        stk = parsed["002685.SZ"]
        self.assertEqual(stk["name"], "华东重机")
        self.assertEqual(stk["last_price"], 7.05)
        self.assertEqual(stk["prev_price"], 7.50)
        self.assertEqual(stk["volume"], 100000.0)
        self.assertEqual(stk["amount"], 131100000.0)
        self.assertEqual(stk["pe_ttm"], 78.96)
        self.assertEqual(stk["pb_mrq"], 4.28)
        self.assertGreater(stk["quote_ts"], 0)

        etf = parsed["518850.SH"]
        self.assertEqual(etf["name"], "黄金ETF华夏")
        self.assertEqual(etf["last_price"], 7.633)
        self.assertNotIn("pe_ttm", etf)
        self.assertNotIn("pb_mrq", etf)

    def test_handle_watchlist_uses_fast_quotes_and_falls_back_for_missing(self) -> None:
        fast_hit = {
            "002685.SZ": {
                "thscode": "002685.SZ",
                "name": "华东重机",
                "last_price": 7.05,
                "prev_price": 7.50,
                "quote_ts": 1797563274000,
                "source": "tencent",
            }
        }
        with (
            mock.patch.object(server.fast_quotes, "fetch_tencent_quotes", return_value=fast_hit),
            mock.patch.object(server, "run_cli") as cli_mock,
        ):
            res = server.handle_watchlist({"thscodes": ["002685.SZ"]}, False)
            cli_mock.assert_not_called()
            self.assertEqual(len(res["item"]), 1)
            self.assertEqual(res["names"]["002685.SZ"], "华东重机")

        def fake_cli(args, ttl=0, refresh=False):
            if args[0] == "market":
                return {"timestamp": 1797563280000, "item": [{"thscode": "600519.SH", "last_price": 1500.0}]}
            if args[0] == "valuation":
                return {"item": [{"thscode": "600519.SH", "name": "贵州茅台"}]}
            return {"item": []}

        with (
            mock.patch.object(server.fast_quotes, "fetch_tencent_quotes", return_value=fast_hit),
            mock.patch.object(server, "run_cli", side_effect=fake_cli) as cli_mock2,
        ):
            res2 = server.handle_watchlist({"thscodes": ["002685.SZ,600519.SH"]}, False)
            self.assertEqual(cli_mock2.call_count, 2)
            self.assertEqual([it["thscode"] for it in res2["item"]], ["002685.SZ", "600519.SH"])


if __name__ == "__main__":
    unittest.main()
