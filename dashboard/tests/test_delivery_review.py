"""dashboard/delivery_review.py 单元测试（纯标准库，临时目录隔离）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dashboard import delivery_review as dr

SH_TZ = timezone(timedelta(hours=8))


def _ms(date_str: str) -> int:
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(hour=15, tzinfo=SH_TZ)
    return int(dt.timestamp() * 1000)


class TestParseDeliveryCsv(unittest.TestCase):
    def test_utf8_bom_csv_with_title_and_broker_headers(self) -> None:
        raw = (
            "\ufeff某券商交割单明细导出\n"
            "\n"
            '成交日期,证券代码,证券名称,买卖标志,成交价格(元),成交数量,手续费,佣金,印花税,过户费,其他杂费,备注\n'
            '20261201,="600519",贵州茅台,证券买入,1500.00,100,5.00,5.00,0.00,0.15,0.00,底仓\n'
            '2026/12/05,600519,贵州茅台,证券卖出,1550.00,100,5.00,5.00,77.50,0.15,1.00,止盈\n'
            '2026-12-06,600519,贵州茅台,撤单,1560.00,100,0,0,0,0,0,已撤\n'
            '2026-12-07,,-,银证转账,1.00,50000,0,0,0,0,0,转入\n'
            '2026-12-08,600519,贵州茅台,红利入账,1.00,1000,0,0,0,0,0,分红\n'
            '2026-12-09,600519,贵州茅台,利息归本,1.00,5,0,0,0,0,0,活期\n'
            '2026-12-10,600519,贵州茅台,新股配号,1.00,1,0,0,0,0,0,配号\n'
            '2026-12-11,204001,GC001,买入返售,1.50,1000,0,0,0,0,0,逆回购\n'
        ).encode("utf-8")
        rows = dr.parse_delivery_csv(raw)
        self.assertEqual(len(rows), 2)

        buy = rows[0]
        self.assertEqual(buy["date"], "2026-12-01")
        self.assertEqual(buy["thscode"], "600519.SH")
        self.assertEqual(buy["name"], "贵州茅台")
        self.assertEqual(buy["side"], "buy")
        self.assertEqual(buy["shares"], 100)
        self.assertAlmostEqual(buy["price"], 1500.0)
        # 手续费 5.0 与 佣金 5.0 同值去重 -> 5.0 + 0.15 = 5.15
        self.assertAlmostEqual(buy["fees"], 5.15)
        self.assertEqual(buy["source"], "csv")
        self.assertEqual(len(buy["slip_id"]), 12)

        sell = rows[1]
        self.assertEqual(sell["date"], "2026-12-05")
        self.assertEqual(sell["side"], "sell")
        # 5.0 (去重) + 77.5 + 0.15 + 1.0 = 83.65
        self.assertAlmostEqual(sell["fees"], 83.65)
        self.assertEqual(sell["note"], "止盈")

    def test_gbk_and_gb18030_tsv_parsing(self) -> None:
        text = (
            "发生日期\t股票代码\t股票名称\t操作\t成交均价\t发生数量\t手续费\t印花税\t过户费\n"
            "2026-12-02\t000001\t平安银行\t买入\t11.50\t200\t5.00\t0\t0.02\n"
            "2026-12-10\tSZ000001\t平安银行\t卖出\t12.10\t-200\t5.00\t1.21\t0.02\n"
            "2026-12-11\t430047\t诺思兰德\t业务名称buy\t15.00\t100\t1.00\t0\t0\n"
        )
        for enc in ("gbk", "gb18030"):
            with self.subTest(encoding=enc):
                rows = dr.parse_delivery_csv(text.encode(enc))
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[0]["thscode"], "000001.SZ")
                self.assertEqual(rows[0]["source"], "tsv")
                self.assertAlmostEqual(rows[0]["fees"], 5.02)
                self.assertEqual(rows[1]["side"], "sell")
                self.assertEqual(rows[1]["shares"], 200)
                self.assertAlmostEqual(rows[1]["fees"], 6.23)
                self.assertEqual(rows[2]["thscode"], "430047.BJ")
                self.assertEqual(rows[2]["side"], "buy")

    def test_english_headers_and_stable_slip_id(self) -> None:
        csv_text = (
            "trade_date,thscode,name,side,price,shares,fees,note\n"
            "2026-12-03,300750.SZ,宁德时代,buy,250.5,100,12.5,breakout\n"
            "2026-12-09,300750.SZ,宁德时代,sell,260.0,100,25.0,target\n"
        )
        r1 = dr.parse_delivery_csv(csv_text)
        r2 = dr.parse_delivery_csv(csv_text)
        self.assertEqual([x["slip_id"] for x in r1], [x["slip_id"] for x in r2])
        self.assertEqual(r1[0]["fees"], 12.5)
        self.assertEqual(r1[1]["note"], "target")

    def test_empty_or_invalid_csv(self) -> None:
        self.assertEqual(dr.parse_delivery_csv(""), [])
        self.assertEqual(dr.parse_delivery_csv(b"hello,world\n1,2\n"), [])
        self.assertEqual(dr.parse_delivery_csv("成交日期,证券代码,操作,价格,数量\n"), [])


class TestPersistenceCrud(unittest.TestCase):
    def test_import_dedup_list_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "delivery_slips.json"
            records = [
                {"date": "2026-12-01", "thscode": "600519", "name": "贵州茅台", "side": "buy", "shares": 100, "price": 1500.00001, "fees": 5.0},
                {"date": "2026-12-01", "thscode": "600519.SH", "name": "贵州茅台", "side": "buy", "shares": 100, "price": 1500.0, "fees": 5.0},
                {"date": "2026-12-05", "thscode": "000858", "name": "五粮液", "side": "sell", "shares": 200, "price": 140.5, "fees": 10.0},
                {"date": "invalid-date", "thscode": "600519", "side": "buy", "shares": 100, "price": 10.0},
                {"date": "2026-12-02", "thscode": "600519", "side": "dividend", "shares": 100, "price": 10.0},
            ]
            res1 = dr.import_slips(records, path=path)
            self.assertEqual(res1, {"added": 2, "skipped": 1, "total": 2, "invalid": 2})

            # 再次导入全部幂等跳过
            res2 = dr.import_slips(records[:3], path=path)
            self.assertEqual(res2, {"added": 0, "skipped": 3, "total": 2, "invalid": 0})

            listed = dr.list_slips(path=path)
            self.assertEqual(len(listed), 2)
            self.assertEqual(listed[0]["date"], "2026-12-01")
            self.assertEqual(listed[1]["date"], "2026-12-05")

            # 删除存在与不存在的 slip_id
            self.assertTrue(dr.delete_slip(listed[0]["slip_id"], path=path))
            self.assertFalse(dr.delete_slip("nonexistent123", path=path))
            self.assertEqual(len(dr.list_slips(path=path)), 1)


class TestFifoMatchingAndSummary(unittest.TestCase):
    def test_fifo_cross_lot_partial_close_and_open_position(self) -> None:
        slips = [
            # 同日卖出排在买入前输入，验证按同日先买后卖排序
            {"date": "2026-12-01", "thscode": "600519.SH", "name": "贵州茅台", "side": "sell", "shares": 50, "price": 12.0, "fees": 2.0},
            {"date": "2026-12-01", "thscode": "600519.SH", "name": "贵州茅台", "side": "buy", "shares": 100, "price": 10.0, "fees": 4.0},
            {"date": "2026-12-03", "thscode": "600519.SH", "name": "贵州茅台", "side": "buy", "shares": 100, "price": 12.0, "fees": 4.0},
            {"date": "2026-12-06", "thscode": "600519.SH", "name": "贵州茅台", "side": "sell", "shares": 100, "price": 15.0, "fees": 5.0},
        ]
        episodes = dr.match_holding_episodes(slips, today="2026-12-10")
        self.assertEqual(len(episodes), 3)

        by_key = {(e["status"], e["sell_date"]): e for e in episodes}
        # 第 1 笔平仓：消耗 12-01 的 50 股 @10 -> 12-01 卖出 50 股 @12
        ep1 = by_key[("closed", "2026-12-01")]
        self.assertEqual(ep1["buy_date"], "2026-12-01")
        self.assertEqual(ep1["holding_days"], 0)
        self.assertEqual(ep1["shares"], 50)
        self.assertAlmostEqual(ep1["avg_buy_price"], 10.0)
        self.assertAlmostEqual(ep1["avg_sell_price"], 12.0)
        # 费用：买分摊 2.0 + 卖 2.0 = 4.0；盈亏：100 - 4 = 96.0
        self.assertAlmostEqual(ep1["fees"], 4.0)
        self.assertAlmostEqual(ep1["realized_pnl"], 96.0)
        self.assertAlmostEqual(ep1["return_pct"], round(96.0 / 502.0 * 100, 2))

        # 第 2 笔跨批平仓：消耗 12-01 剩 50 股 @10 + 12-03 的 50 股 @12 -> 12-06 卖出 100 股 @15
        ep2 = by_key[("closed", "2026-12-06")]
        self.assertEqual(ep2["buy_date"], "2026-12-01")
        self.assertEqual(ep2["holding_days"], 5)
        self.assertEqual(ep2["shares"], 100)
        self.assertAlmostEqual(ep2["avg_buy_price"], 11.0)
        self.assertAlmostEqual(ep2["avg_sell_price"], 15.0)
        # 费用：买分摊 2.0 + 2.0 + 卖 5.0 = 9.0；盈亏：(1500 - 1100) - 9 = 391.0
        self.assertAlmostEqual(ep2["fees"], 9.0)
        self.assertAlmostEqual(ep2["realized_pnl"], 391.0)
        self.assertEqual(len(ep2["trades"]), 3)

        # 未平仓 open：12-03 剩 50 股 @12
        ep_open = by_key[("open", None)]
        self.assertEqual(ep_open["buy_date"], "2026-12-03")
        self.assertEqual(ep_open["holding_days"], 7)
        self.assertEqual(ep_open["shares"], 50)
        self.assertAlmostEqual(ep_open["avg_buy_price"], 12.0)
        self.assertIsNone(ep_open["avg_sell_price"])
        self.assertIsNone(ep_open["realized_pnl"])
        self.assertIsNone(ep_open["return_pct"])
        self.assertAlmostEqual(ep_open["fees"], 2.0)

        # 总费用严格守恒：4 + 4 + 2 + 5 = 15.0
        self.assertAlmostEqual(sum(e["fees"] for e in episodes), 15.0)

        summary = dr.summarize_episodes(episodes)
        self.assertEqual(summary["total_episodes"], 3)
        self.assertEqual(summary["closed_count"], 2)
        self.assertEqual(summary["open_count"], 1)
        self.assertEqual(summary["win_count"], 2)
        self.assertEqual(summary["loss_count"], 0)
        self.assertAlmostEqual(summary["win_rate_pct"], 100.0)
        self.assertAlmostEqual(summary["total_realized_pnl"], 487.0)
        self.assertAlmostEqual(summary["avg_holding_days"], 2.5)

    def test_unmatched_sell_skipped_and_zero_closed_summary(self) -> None:
        slips = [
            {"date": "2026-12-01", "thscode": "000001.SZ", "side": "sell", "shares": 100, "price": 10.0, "fees": 5.0},
            {"date": "2026-12-02", "thscode": "000001.SZ", "side": "buy", "shares": 200, "price": 11.0, "fees": 5.0},
        ]
        eps = dr.match_holding_episodes(slips, today="2026-12-05")
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0]["status"], "open")
        self.assertEqual(eps[0]["shares"], 200)
        summary = dr.summarize_episodes(eps)
        self.assertEqual(summary["closed_count"], 0)
        self.assertEqual(summary["open_count"], 1)
        self.assertIsNone(summary["win_rate_pct"])
        self.assertIsNone(summary["avg_return_pct"])
        self.assertEqual(summary["total_realized_pnl"], 0.0)


class TestEpisodeContextAndAi(unittest.TestCase):
    def _sample_episode(self) -> dict:
        return {
            "episode_id": "abc123456789",
            "thscode": "600519.SH",
            "name": "贵州茅台",
            "buy_date": "2026-12-10",
            "sell_date": "2026-12-15",
            "holding_days": 5,
            "shares": 100,
            "avg_buy_price": 100.0,
            "avg_sell_price": 110.0,
            "fees": 20.0,
            "realized_pnl": 980.0,
            "return_pct": 9.8,
            "status": "closed",
            "trades": [],
        }

    def test_context_metrics_and_news_window(self) -> None:
        ep = self._sample_episode()
        bars = [
            {"date_ms": _ms("2026-12-10"), "close_price": 102.0, "high_price": 104.0, "low_price": 98.0, "volume": 1000},
            {"date": "2026-12-11", "close": 108.0, "high": 120.0, "low": 95.0, "volume": 2000},
            {"date": "2026-12-12", "close": 106.0, "high": 112.0, "low": 103.0, "volume": 1500},
            {"date": "2026-12-15", "close": 109.0, "high": 115.0, "low": 105.0, "volume": 1500},
            # 卖出后 5 根 K 线
            {"date": "2026-12-16", "close": 112.0, "high": 113.0, "low": 108.0, "volume": 1000},
            {"date": "2026-12-17", "close": 114.0, "high": 115.0, "low": 111.0, "volume": 1000},
            {"date": "2026-12-18", "close": 115.0, "high": 116.0, "low": 113.0, "volume": 1000},
            {"date": "2026-12-19", "close": 118.0, "high": 119.0, "low": 114.0, "volume": 1000},
            {"date": "2026-12-22", "close": 121.0, "high": 122.0, "low": 117.0, "volume": 1000},
            {"date": "2026-12-23", "close": 130.0, "high": 131.0, "low": 125.0, "volume": 1000},
        ]
        bench = [
            {"date": "2026-12-10", "close": 3000.0},
            {"date": "2026-12-15", "close": 3060.0},  # +2.0%
        ]
        news = [
            {"date": "2026-12-06", "title": "窗口外太早"},
            {"publish_time": "2026-12-07 09:00", "title": "前三天边界内消息", "source": "财联社"},
            {"published_at": "2026-12-12T10:30:00", "summary": "持仓期公告摘要"},
            {"time": "2026-12-18 16:00", "title": "后三天边界内消息"},
            {"publish_time_ms": _ms("2026-12-20"), "title": "窗口外太晚"},
        ]
        ctx = dr.build_episode_context(ep, bars, news, bench)
        self.assertAlmostEqual(ctx["buy_day_close"], 102.0)
        self.assertAlmostEqual(ctx["sell_day_close"], 109.0)
        self.assertAlmostEqual(ctx["current_close"], 130.0)
        self.assertAlmostEqual(ctx["mfe_pct"], 20.0)
        self.assertEqual(ctx["mfe_date"], "2026-12-11")
        self.assertAlmostEqual(ctx["mae_pct"], -5.0)
        self.assertEqual(ctx["mae_date"], "2026-12-11")
        # 卖出后第 5 根为 2026-12-22 收盘 121 vs 卖出均价 110 -> +10.0%
        self.assertAlmostEqual(ctx["post_sell_5d_pct"], 10.0)
        self.assertEqual(ctx["post_sell_ref_date"], "2026-12-22")
        self.assertIn("卖飞", ctx["post_sell_label"])
        self.assertAlmostEqual(ctx["benchmark_return_pct"], 2.0)
        self.assertAlmostEqual(ctx["alpha_pct"], 7.8)
        self.assertEqual(len(ctx["matched_news"]), 3)
        self.assertEqual(ctx["fallback_recent_news"], [])

    def test_news_fallback_and_open_episode(self) -> None:
        ep = {**self._sample_episode(), "sell_date": None, "avg_sell_price": None, "realized_pnl": None, "return_pct": None, "status": "open"}
        bars = [
            {"date": "2026-12-10", "close": 100.0, "high": 105.0, "low": 98.0},
            {"date": "2026-12-12", "close": 110.0, "high": 112.0, "low": 101.0},
        ]
        news = [{"date": f"2026-11-0{i}", "title": f"旧消息{i}"} for i in range(1, 8)]
        ctx = dr.build_episode_context(ep, bars, news, today="2026-12-12")
        self.assertEqual(ctx["matched_news"], [])
        self.assertEqual(len(ctx["fallback_recent_news"]), 5)
        self.assertEqual(ctx["fallback_recent_news"][0]["note"], "非持仓期最新消息")
        self.assertIn("非持仓期最新消息", ctx["news_window_note"])
        self.assertIsNone(ctx["post_sell_5d_pct"])
        self.assertAlmostEqual(ctx["open_unrealized_pct"], 10.0)

    def test_analyze_fallback_without_key(self) -> None:
        ctx = dr.build_episode_context(self._sample_episode(), [{"date": "2026-12-10", "close": 102.0}])
        res = dr.analyze_episode_with_ai(ctx, cfg={"api_key": "", "base_url": "http://127.0.0.1:8000/v1"})
        self.assertEqual(res["mode"], "fallback")
        self.assertIn("尚未配置", res["fallback_reason"])
        for heading in (
            "### 一、消息面催化回顾",
            "### 二、持仓区间量价走势",
            "### 三、买卖点客观复盘",
            "### 四、后续纪律改进建议",
            "仅供参考，不构成投资建议",
        ):
            self.assertIn(heading, res["reply"])

    def test_analyze_mock_llm_and_reasoning_split(self) -> None:
        ctx = dr.build_episode_context(self._sample_episode(), [{"date": "2026-12-10", "close": 102.0}])
        captured: dict = {}

        def fake_transport(method: str, url: str, headers: dict, body: dict | None, timeout: float) -> tuple[int, str]:
            captured["url"] = url
            captured["body"] = body
            reply = (
                "<think>核对 MFE 与 Alpha 数值。</think>\n"
                "### 一、消息面催化回顾\n暂无匹配消息。\n"
                "### 二、持仓区间量价走势\n区间最高浮盈见上下文。\n"
                "### 三、买卖点客观复盘\n盈利 980 元。\n"
                "### 四、后续纪律改进建议\n设好防守位。"
            )
            return 200, json.dumps(
                {
                    "model": "mock-qwen",
                    "choices": [{"message": {"content": reply, "reasoning_content": "先检查买卖点"}}],
                },
                ensure_ascii=False,
            )

        res = dr.analyze_episode_with_ai(
            ctx,
            cfg={"base_url": "http://127.0.0.1:9000/v1", "model": "mock-qwen", "api_key": "sk-test"},
            transport=fake_transport,
        )
        self.assertEqual(res["mode"], "llm")
        self.assertEqual(res["model"], "mock-qwen")
        self.assertIsNone(res["fallback_reason"])
        self.assertIn("先检查买卖点", res["reasoning"])
        self.assertIn("核对 MFE 与 Alpha", res["reasoning"])
        self.assertNotIn("<think>", res["reply"])
        self.assertIn("仅供参考，不构成投资建议", res["reply"])
        self.assertEqual(captured["url"], "http://127.0.0.1:9000/v1/chat/completions")

    def test_analyze_ssrf_and_http_error_fallback(self) -> None:
        ctx = dr.build_episode_context(self._sample_episode(), [])
        res_ssrf = dr.analyze_episode_with_ai(
            ctx,
            cfg={"base_url": "https://api.example.com/v1", "api_key": "sk-test"},
        )
        self.assertEqual(res_ssrf["mode"], "fallback")
        self.assertIn("出于安全限制", res_ssrf["fallback_reason"])

        res_pub_ip = dr.analyze_episode_with_ai(
            ctx,
            cfg={"base_url": "https://8.8.8.8/v1", "api_key": "sk-test"},
        )
        self.assertEqual(res_pub_ip["mode"], "fallback")
        self.assertIn("公网", res_pub_ip["fallback_reason"])

        def err_transport(*_args):
            return 500, "internal error"

        res_err = dr.analyze_episode_with_ai(
            ctx,
            cfg={"base_url": "http://127.0.0.1:9000/v1", "api_key": "sk-test"},
            transport=err_transport,
        )
        self.assertEqual(res_err["mode"], "fallback")
        self.assertIn("HTTP 500", res_err["fallback_reason"])


if __name__ == "__main__":
    unittest.main()
