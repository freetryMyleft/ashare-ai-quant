from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import market_intel


class TestMarketIntel(unittest.TestCase):
    def test_fetch_news_hub(self) -> None:
        def fake_cli(args, ttl=0, refresh=False):
            if args[:2] == ["news", "flash-list"]:
                return {"items": [{"id": "1", "title": "快讯A", "summary": "内容A", "encoded_url": "https://news.10jqka.com.cn/a"}]}
            if args[:2] == ["news", "topic-hot-list"]:
                return {"items": [{"id": "2", "title": "话题B", "pin_label": "热点", "propagation_chain": "A->B", "url": "https://news.10jqka.com.cn/b"}]}
            return {}

        res = market_intel.fetch_news_hub(fake_cli)
        self.assertEqual(len(res["flashes"]), 1)
        self.assertEqual(res["flashes"][0]["title"], "快讯A")
        self.assertEqual(len(res["topics"]), 1)
        self.assertEqual(res["topics"][0]["propagation_chain"], "A->B")

    def test_fetch_tactical_signals_sorts_owned_first(self) -> None:
        def fake_cli(args, ttl=0, refresh=False):
            if args[:2] == ["special", "auction-opportunities"]:
                return {
                    "trade_date": "2026-12-24",
                    "item": [
                        {"thscode": "600105.SH", "name": "永鼎股份", "warn_name": "竞价抢筹", "bid_price": 20.18, "bid_change_ratio": 0.0125, "bid_amount": 5000000},
                        {"thscode": "688569.SH", "name": "铁科轨道", "warn_name": "竞价高开", "bid_price": 21.6, "bid_change_ratio": 0.025, "bid_amount": 1000000},
                    ],
                }
            if args[:2] == ["special", "abnormal-monitor"]:
                return {
                    "item": [
                        {"thscode": "688130.SH", "name": "*ST晶华", "monitor_label": "严重异动", "start_date_ms": 1798041600000, "end_date_ms": 1799251200000},
                        {"thscode": "688569.SH", "name": "铁科轨道", "monitor_label": "重点监控", "start_date_ms": 1798041600000, "end_date_ms": 1799251200000},
                    ]
                }
            return {}

        res = market_intel.fetch_tactical_signals(fake_cli, owned_codes={"688569.SH"})
        self.assertEqual(res["mine_hits"], 2)
        self.assertEqual(res["auction"][0]["thscode"], "688569.SH")
        self.assertEqual(res["auction"][0]["bid_change_pct"], 2.5)
        self.assertEqual(res["abnormal"][0]["thscode"], "688569.SH")

    def test_fetch_sector_board_and_constituents(self) -> None:
        def fake_cli(args, ttl=0, refresh=False):
            if args[:2] == ["index", "catalog"]:
                return {"item": [{"thscode": f"88110{i}.TI", "name": f"行业{i}"} for i in range(1, 16)]}
            if args[:2] == ["index", "snapshot"]:
                codes = args[args.index("--thscodes") + 1].split(",")
                return {"item": [{"thscode": c, "last_price": 1000.0, "price_change_ratio_pct": float(i - 5), "turnover": 1e9} for i, c in enumerate(codes)]}
            if args[:2] == ["index", "constituents"]:
                return {"item": [{"thscode": "600519.SH", "name": "贵州茅台"}]}
            return {}

        board = market_intel.fetch_sector_board(fake_cli, tag="industry")
        self.assertEqual(board["total"], 15)
        self.assertGreater(board["gainers"][0]["pct"], board["losers"][0]["pct"])
        cons = market_intel.fetch_sector_constituents(fake_cli, "881101.TI")
        self.assertEqual(cons["items"][0]["thscode"], "600519.SH")
        with self.assertRaises(ValueError):
            market_intel.fetch_sector_board(fake_cli, tag="bad")

    def test_fetch_stock_intel_and_risk_flags(self) -> None:
        def fake_cli(args, ttl=0, refresh=False):
            if args[:2] == ["financials", "indicators"]:
                return {
                    "abilities": [
                        {"ability": "growth", "indicators": [
                            {"index_id": "calculate_operating_income_yoy_growth_ratio", "value": "12.5"},
                            {"index_id": "calculate_parent_holder_net_profit_yoy_growth_ratio", "value": "-35.0"},
                        ]},
                        {"ability": "profitability", "indicators": [
                            {"index_id": "index_weighted_avg_roe", "value": "18.2"},
                            {"index_id": "sale_gross_margin", "value": "42.0"},
                        ]},
                        {"ability": "solvency", "indicators": [{"index_id": "assets_debt_ratio", "value": "74.5"}]},
                        {"ability": "cash-flow", "indicators": [{"index_id": "net_profit_cash_content", "value": "30.0"}]},
                    ]
                }
            if args[:2] == ["news", "stock-timeline-list"]:
                return {"items": [{"title": "公告解读", "source": "同花顺", "summary": "摘要", "publish_time_ms": 1798081887000, "jump_url": "https://news.10jqka.com.cn/c"}]}
            return {}

        res = market_intel.fetch_stock_intel(fake_cli, "600519.SH")
        self.assertIsNotNone(res["report_period"])
        self.assertEqual(res["financials"]["debt_ratio"], 74.5)
        labels = {f["label"] for f in res["risk_flags"]}
        self.assertIn("高负债警惕", labels)
        self.assertIn("净利大降警惕", labels)
        self.assertIn("高ROE", labels)
        self.assertIn("现金流偏弱", labels)
        self.assertEqual(len(res["timeline"]), 1)

    def test_fund_flow_signal_and_batch_parse(self) -> None:
        self.assertEqual(market_intel.classify_flow_signal(100.0, 50.0), ("明暗共振流入", "bull"))
        self.assertEqual(market_intel.classify_flow_signal(-100.0, 50.0), ("明出暗吸", "warn"))
        self.assertEqual(market_intel.classify_flow_signal(100.0, -50.0), ("明拉暗出", "neutral"))
        self.assertEqual(market_intel.classify_flow_signal(-100.0, -50.0), ("明暗共振流出", "bear"))
        self.assertEqual(market_intel.classify_flow_signal(None, 50.0), ("待刷新", "flat"))

        def fake_fetcher(secids):
            self.assertIn("1.600519", secids)
            self.assertIn("0.002086", secids)
            return [
                {"f12": "600519", "f13": 1, "f2": 1530.0, "f3": 0.5, "f6": 1e9, "f62": -2e7, "f184": -2.0, "f66": -3e7, "f72": 1e7, "f78": 2.5e7, "f81": 2.5, "f84": -5e6, "f87": -0.5},
                {"f12": "002086", "f13": 0, "f2": 7.1, "f3": -6.0, "f6": 3e9, "f62": -4e8, "f184": -13.0, "f66": -3.5e8, "f72": -5e7, "f78": -1e8, "f81": -3.3, "f84": 5e8, "f87": 16.0},
            ]

        res = market_intel.fetch_fund_flows_batch(["600519.SH", "002086.SZ"], refresh=True, fetcher=fake_fetcher)
        self.assertEqual(res["600519.SH"]["flow_signal"], "明出暗吸")
        self.assertEqual(res["600519.SH"]["dark_net"], 2.5e7)
        self.assertEqual(res["002086.SZ"]["flow_signal"], "明暗共振流出")

        # 网络异常时应优雅返回空字典
        def broken_fetcher(_secids):
            raise RuntimeError("network down")

        self.assertEqual(
            market_intel.fetch_fund_flows_batch(["600519.SH"], refresh=True, fetcher=broken_fetcher),
            {},
        )


if __name__ == "__main__":
    unittest.main()
