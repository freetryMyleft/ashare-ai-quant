#!/usr/bin/env python3
"""23 册书驱动的 AI 复审精选与单股深度分析单元测试。"""

from __future__ import annotations

import http.client
import json
import sys
import unittest
from http.server import ThreadingHTTPServer
import threading
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import ai_book_advisor as advisor  # noqa: E402
import server  # noqa: E402


def _sample_pool() -> list[dict]:
    items = []
    specs = [
        ("000922.SZ", "佳电股份", "电机", 93.0, 9.58, 9.69, 9.12, 10.83, "《笑傲牛熊》"),
        ("600930.SH", "华电新能", "电力", 92.9, 4.13, 4.18, 4.01, 4.52, "《笑傲股市》"),
        ("600066.SH", "宇通客车", "汽车整车", 91.7, 31.95, 32.57, 30.98, 35.75, "《以交易为生II：卖出的艺术》"),
        ("601727.SH", "上海电气", "通用设备", 90.0, 6.17, 6.21, 5.92, 6.79, "《走进我的交易室》"),
        ("688825.SH", "长鑫科技", "半导体", 88.5, 50.0, 50.5, 48.0, 55.5, "《专业投机原理（珍藏版）》"),
        ("002511.SZ", "中顺洁柔", "美容护理", 87.0, 8.0, 8.1, 7.7, 8.9, "《技术分析（原书第4版）》"),
    ]
    for code, name, sec, score, px, entry, stop, target, book in specs:
        items.append(
            {
                "code": code,
                "name": name,
                "strategy": "pullback",
                "sector_name": sec,
                "sector_score": 70.0,
                "tech_score": score - 3.0,
                "score": score,
                "price": px,
                "entry": entry,
                "stop": stop,
                "target": target,
                "pe_ttm": 25.0,
                "reason": "回撤4.5%，均量的0.55倍",
                "graph": {
                    "mode": "local",
                    "books": 23,
                    "evidence": [{"book": book, "locator": "L10-L15", "point": "上升趋势缩量回踩支撑"}],
                },
            }
        )
    return items


class TestAiBookAdvisor(unittest.TestCase):
    def test_review_and_select_picks_disabled_falls_back_to_rules(self) -> None:
        pool = _sample_pool()
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("RISK_NEON_CLI", None)
            selected, meta = advisor.review_and_select_picks(pool, max_items=5)
        self.assertFalse(meta["used_model"])
        self.assertEqual(meta["mode"], "rules")
        self.assertEqual(len(selected), 5)
        self.assertEqual(selected[0]["code"], "000922.SZ")

    def test_review_and_select_picks_reorders_preserves_prices_and_filters_fake_books(self) -> None:
        pool = _sample_pool()

        def ok_runner(cmd, cwd, timeout):
            payload = {
                "selected": [
                    {
                        "idx": 4,
                        "ai_score": 94,
                        "thesis": "半导体板块趋势强度高，回踩支撑缩量明显，契合第二阶段顺势原则。",
                        "risk": "若缩量后转为放量跌破支撑结构则需警惕洗盘演化为破位。",
                        "confirm": "次日放量站稳触发价且不出现大幅跳空。",
                        "books": ["《专业投机原理（珍藏版）》", "《不存在的假书》"],
                    },
                    {
                        "idx": 0,
                        "ai_score": 91,
                        "thesis": "电机板块领涨且回撤温和，止损结构清晰且风报比充足。",
                        "risk": "窄幅缓冲易受短期波动干扰，跌破防守线结构即失效。",
                        "confirm": "观察回踩后阳线实体收复昨日高点确认企稳。",
                        "books": ["《笑傲牛熊》"],
                    },
                ],
                "eliminated_note": "优先保留板块与趋势更强、风报比更优的半导体和电机龙头。",
            }
            return 0, json.dumps(payload, ensure_ascii=False), ""

        selected, meta = advisor.review_and_select_picks(pool, max_items=5, runner=ok_runner)
        self.assertTrue(meta["used_model"])
        self.assertEqual(meta["mode"], "neon")
        self.assertEqual(len(selected), 2)
        self.assertEqual(meta["selected_count"], 2)
        # AI 把 idx=4 排到了首位
        self.assertEqual(selected[0]["code"], "688825.SH")
        # 价格、买点、止损、止盈绝对保持原样
        self.assertEqual((selected[0]["price"], selected[0]["entry"], selected[0]["stop"], selected[0]["target"]), (50.0, 50.5, 48.0, 55.5))
        # 伪造书名被过滤
        self.assertEqual(selected[0]["ai_review"]["books"], ["《专业投机原理（珍藏版）》"])
        self.assertIn("半导体板块趋势强度高", selected[0]["model_note"])

    def test_review_and_select_supports_empty_shortlist(self) -> None:
        def abstain_runner(cmd, cwd, timeout):
            return 0, '{"selected":[]}', ""

        selected, meta = advisor.review_and_select_picks(_sample_pool(), runner=abstain_runner)
        self.assertEqual(selected, [])
        self.assertTrue(meta["used_model"])
        self.assertEqual(meta["selected_count"], 0)

    def test_review_and_select_rejects_trade_commands_and_falls_back(self) -> None:
        pool = _sample_pool()

        def bad_runner(cmd, cwd, timeout):
            payload = {
                "selected": [
                    {
                        "idx": 0,
                        "ai_score": 99,
                        "thesis": "立即买入全仓干，保证稳赚翻倍！",
                        "risk": "无风险",
                        "confirm": "直接下单",
                        "books": ["《笑傲牛熊》"],
                    }
                ],
                "eliminated_note": "稳赚",
            }
            return 0, json.dumps(payload, ensure_ascii=False), ""

        selected, meta = advisor.review_and_select_picks(pool, max_items=5, runner=bad_runner)
        self.assertFalse(meta["used_model"])
        self.assertEqual(meta["mode"], "rules")
        self.assertEqual(selected[0]["code"], "000922.SZ")

    def test_analyze_single_stock_neon_and_fallback(self) -> None:
        score_info = {
            "qualified": True,
            "code": "000922.SZ",
            "name": "佳电股份",
            "strategy": "pullback",
            "price": 9.58,
            "entry": 9.69,
            "stop": 9.12,
            "target": 10.83,
            "score": 83.4,
            "reasons": [],
        }

        def good_runner(cmd, cwd, timeout):
            return 0, json.dumps({
                "verdict": "处于上升趋势中的温和缩量回踩，结构完整、盈亏比符合计划要求。",
                "book_match": "符合《笑傲牛熊》与《以交易为生II：卖出的艺术》中回抽支撑与缩量止跌原则。",
                "risk_warning": "需注意《走进我的交易室》提示的缩量转放量破位风险。",
                "watch_plan": "次日观察成交量温和放大并有效站稳条件触发价附近再确认。",
                "cited_books": ["《笑傲牛熊》", "《以交易为生II：卖出的艺术》", "《假书》"],
            }, ensure_ascii=False), ""

        res = advisor.analyze_single_stock(score_info, runner=good_runner, use_cache=False)
        self.assertEqual(res["analysis"]["mode"], "neon")
        self.assertEqual(res["analysis"]["cited_books"], ["《笑傲牛熊》", "《以交易为生II：卖出的艺术》"])
        self.assertGreater(res["graph_books"], 0)
        self.assertTrue(res["evidence"])

        def fail_runner(cmd, cwd, timeout):
            return 1, "", "error"

        fb = advisor.analyze_single_stock(score_info, runner=fail_runner, use_cache=False)
        self.assertEqual(fb["analysis"]["mode"], "rules")
        self.assertIn("放量突破" if False else "缩量回踩", fb["analysis"]["verdict"])


class TestPickAiAnalysisHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_http_pick_ai_analysis_and_cross_site_guard(self) -> None:
        fake_score = {
            "qualified": True,
            "code": "000922.SZ",
            "name": "佳电股份",
            "strategy": "pullback",
            "price": 9.58,
            "entry": 9.69,
            "stop": 9.12,
            "target": 10.83,
            "score": 83.4,
            "reasons": [],
            "live_price": 9.62,
        }
        with mock.patch.object(server, "handle_pick_score", return_value=fake_score):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                conn.request("GET", "/api/pick-ai-analysis?thscode=000922.SZ")
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200)
                self.assertTrue(body["ok"])
                self.assertEqual(body["data"]["score_info"]["code"], "000922.SZ")
                self.assertIn("analysis", body["data"])

                conn.request("GET", "/api/pick-ai-analysis?thscode=000922.SZ", headers={"Origin": "https://evil.example"})
                resp2 = conn.getresponse()
                resp2.read()
                self.assertEqual(resp2.status, 403)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
