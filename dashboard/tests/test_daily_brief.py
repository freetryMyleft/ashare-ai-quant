from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import daily_brief


class TestDailyBrief(unittest.TestCase):
    def test_fetch_market_radar_marks_and_sorts_owned_first(self) -> None:
        def fake_cli(args, ttl=0, refresh=False):
            if args == ["special", "skyrocket"]:
                return {
                    "item": [
                        {"thscode": "688836.SH", "name": "宇树科技", "rank": 1, "heat": "311852.5", "rank_change": 9, "rank_trend": "up"},
                        {"thscode": "688569.SH", "name": "铁科轨道", "rank": 8, "heat": "120000", "rank_change": 15, "rank_trend": "up"},
                    ]
                }
            if args == ["special", "anomaly-list"]:
                return {
                    "item": [
                        {"thscode": "002607.SZ", "stock_name": "中公教育", "analysis_content": "股东股份司法拍卖提示风险。"},
                        {"thscode": "688569.SH", "stock_name": "铁科轨道", "analysis_content": "签订轨道扣件中标合同公告。"},
                    ]
                }
            return {}

        radar = daily_brief.fetch_market_radar(fake_cli, owned_codes={"688569.SH"})
        self.assertEqual(radar["mine_hits"], 2)
        self.assertEqual(radar["skyrocket"][0]["thscode"], "688569.SH")
        self.assertTrue(radar["skyrocket"][0]["is_mine"])
        self.assertEqual(radar["anomalies"][0]["thscode"], "688569.SH")
        self.assertTrue(radar["anomalies"][0]["is_mine"])

    def test_build_daily_brief_formats_all_sections_and_limits_feishu(self) -> None:
        overview = {
            "date": "2026-12-24",
            "session": "break",
            "direction": "分化",
            "heat": "发酵",
            "indices": [{"name": "上证指数", "pct": -0.10}, {"name": "深证成指", "pct": 0.21}],
            "extra_indices": [{"name": "中证1000", "pct": 0.72}],
            "breadth": {"up": 2634, "down": 2732, "flat": 207, "median_pct": 0.0, "total_turnover_yi": 7857.4},
            "limit_up": 55,
            "limit_down": 18,
            "limit_break": 19,
            "break_rate_pct": 25.7,
            "max_board": 6,
            "hot_themes": [{"theme": "人形机器人", "count": 18, "leaders": ["征和工业", "恒工精密"]}],
        }
        radar = {
            "skyrocket": [{"thscode": "688836.SH", "name": "宇树科技", "rank_change": 9, "is_mine": False}],
            "anomalies": [{"thscode": "688569.SH", "name": "铁科轨道", "summary": "中标合同", "is_mine": True}],
            "mine_hits": 1,
        }
        sim = {
            "summary": {"total_equity": 19836.35, "cash": 608.0, "position_pct": 96.9, "total_pnl": -163.65, "total_pnl_pct": -0.82},
            "positions": [{"thscode": "688569.SH", "name": "铁科轨道", "last_price": 21.48, "stop_price": 19.8, "target_price": 21.5}],
        }
        brief = daily_brief.build_daily_brief(overview, radar, sim_portfolio=sim, local_holdings=[{"thscode": "518850.SH"}])
        self.assertIn("2026-12-24", brief["title"])
        self.assertIn("人形机器人 18家", brief["markdown"])
        self.assertIn("宇树科技", brief["markdown"])
        self.assertIn("铁科轨道(近止盈 21.5)", brief["markdown"])
        self.assertLessEqual(len(brief["feishu_text"]), 2200)


if __name__ == "__main__":
    unittest.main()
