#!/usr/bin/env python3
"""Qlib 轻量化集成（Alpha158 因子、RankIC/五分层体检、TopK-Dropout 回测）单元测试。"""

from __future__ import annotations

import gzip
import http.client
import json
import math
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import auto_review  # noqa: E402
import qlib_factors as qf  # noqa: E402
import server  # noqa: E402


def _make_trend_bars(start: float, daily_step: float, count: int = 50, vol: float = 5_000_000.0) -> list[dict]:
    base_ms = 1767225600000
    bars = []
    for i in range(count):
        c = max(1.0, round(start * ((1.0 + daily_step) ** i), 3))
        o = max(0.9, round(c * 0.995, 3))
        h = round(max(o, c) * 1.01, 3)
        l = round(min(o, c) * 0.99, 3)
        bars.append(
            {
                "date_ms": base_ms + i * 86_400_000,
                "open_price": o,
                "close_price": c,
                "high_price": h,
                "low_price": l,
                "volume": vol * (1.0 + 0.02 * i if daily_step > 0 else 1.0),
            }
        )
    return bars


class TestQlibFactors(unittest.TestCase):
    def test_compute_alpha_factors_fields_and_finite(self) -> None:
        bars = _make_trend_bars(10.0, 0.01, 40)
        res = qf.compute_alpha_factors(bars)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(set(res.keys()), set(qf.FACTOR_KEYS))
        for k, v in res.items():
            self.assertTrue(math.isfinite(v), f"{k} must be finite")
        self.assertGreaterEqual(res["alpha_score"], 0.0)
        self.assertLessEqual(res["alpha_score"], 100.0)
        self.assertIsNone(qf.compute_alpha_factors(bars[:10]))

    def test_evaluate_factors_positive_rankic_and_q5_beats_q1(self) -> None:
        histories = {}
        for i in range(30):
            # 前 15 只弱下行，后 15 只持续强上行 -> 动量与 alpha_score 应呈现显著正 RankIC 且 Q5 > Q1
            step = -0.008 + 0.0008 * i
            histories[f"600{i:03d}.SH"] = _make_trend_bars(10.0 + i * 0.2, step, 55)
        dates = [b["date_ms"] for b in next(iter(histories.values()))]

        report = qf.evaluate_factors(histories, dates, horizons=(5, 10), sample_days=12, mode="momentum")
        self.assertGreater(report["sample_days"], 0)
        self.assertEqual(report["mode"], "momentum")
        alpha_row = next(r for r in report["factors"] if r["key"] == "alpha_score")
        self.assertIsNotNone(alpha_row["ic_5d"])
        self.assertGreater(alpha_row["ic_5d"], 0.2)
        self.assertGreater(report["quantile_summary"]["q5_minus_q1_5d"], 0.0)

    def test_backtest_topk_dropout_rules_and_returns(self) -> None:
        histories = {}
        names = {}
        for i in range(12):
            code = f"000{i:03d}.SZ"
            names[code] = f"样本{i}"
            step = -0.004 + 0.0015 * i
            histories[code] = _make_trend_bars(10.0, step, 50)
        dates = [b["date_ms"] for b in next(iter(histories.values()))]

        res = qf.backtest_topk_dropout(
            histories, names, dates, topk=3, n_drop=1, sample_days=15, initial_cash=100_000.0, mode="momentum"
        )
        self.assertEqual(res["topk"], 3)
        self.assertEqual(res["n_drop"], 1)
        self.assertGreater(res["trade_count"], 0)
        self.assertGreater(len(res["nav_curve"]), 5)
        # 买入股数必须为 100 整数倍，且严格按手续费规则计费
        for tr in res["trades"]:
            self.assertEqual(tr["shares"] % 100, 0)
            self.assertGreaterEqual(tr["fee"], 5.0)
        self.assertGreater(res["total_return_pct"], 0.0)

    def test_evaluate_long_history_streaming_and_annual_stats(self) -> None:
        # 构造跨 2025~2026 的模拟 .json.gz 文件
        with tempfile.TemporaryDirectory() as tmp:
            histories = {}
            names = {}
            for i in range(20):
                code = f"601{i:03d}.SH"
                names[code] = f"长测{i}"
                histories[code] = _make_trend_bars(10.0, -0.005 + 0.0008 * i, 120)
            calendar = [b["date_ms"] for b in next(iter(histories.values()))]
            gz_path = Path(tmp) / "batch1.json.gz"
            with gzip.open(gz_path, "wt", encoding="utf-8") as stream:
                json.dump(histories, stream)

            fr, tk = qf.evaluate_long_history([gz_path], names, calendar, years=1, topk=4, n_drop=1)
            self.assertEqual(fr["years"], 1)
            self.assertEqual(fr["mode"], "reversal")
            self.assertGreater(fr["sample_days"], 5)
            self.assertTrue(fr["annual_stats"])
            self.assertEqual(tk["topk"], 4)
            self.assertTrue(tk["clean_filter"])
            self.assertGreater(tk["trade_count"], 0)

    def test_reversal_mode_smooth_scores_and_universe_filter(self) -> None:
        oversold = _make_trend_bars(12.0, -0.015, 40, vol=5_000_000.0)
        overbought = _make_trend_bars(10.0, 0.020, 40, vol=5_000_000.0)
        f_down = qf.compute_alpha_factors(oversold, mode="reversal")
        f_up = qf.compute_alpha_factors(overbought, mode="reversal")
        self.assertIsNotNone(f_down)
        self.assertIsNotNone(f_up)
        assert f_down is not None and f_up is not None
        # 平滑 tanh 分数严格落在 (0, 100) 内，不硬截断在 100.0 造成扎堆并列
        self.assertGreater(f_down["alpha_score"], 50.0)
        self.assertLess(f_down["alpha_score"], 99.0)
        self.assertLess(f_up["alpha_score"], f_down["alpha_score"])

        # RQAlpha 基础标的过滤应剔除 *ST、低价股 (<3元) 和低流动性股 (<2000万成交额)
        dates = [b["date_ms"] for b in oversold]
        histories = {
            "600001.SH": oversold,                  # *ST -> 应跳过
            "600002.SH": _make_trend_bars(2.0, -0.01, 40, vol=20_000_000.0),  # 低价 -> 应跳过
            "600003.SH": _make_trend_bars(10.0, -0.01, 40, vol=500_000.0),    # 低成交额 -> 应跳过
            "600004.SH": _make_trend_bars(10.0, -0.006, 40, vol=5_000_000.0),
            "600005.SH": _make_trend_bars(10.0, -0.005, 40, vol=5_000_000.0),
            "600006.SH": _make_trend_bars(10.0, 0.004, 40, vol=5_000_000.0),
        }
        names = {
            "600001.SH": "*ST风险",
            "600002.SH": "低价股",
            "600003.SH": "僵尸股",
            "600004.SH": "正常甲",
            "600005.SH": "正常乙",
            "600006.SH": "正常丙",
        }
        bt = qf.backtest_topk_dropout(
            histories, names, dates, topk=3, n_drop=1, sample_days=12, mode="reversal", clean_filter=True
        )
        traded_codes = {tr["code"] for tr in bt["trades"]}
        self.assertNotIn("600001.SH", traded_codes)
        self.assertNotIn("600002.SH", traded_codes)
        self.assertNotIn("600003.SH", traded_codes)

    def test_auto_review_with_qlib_composite_score(self) -> None:
        fake_qlib = {
            "status": "ready",
            "factor_report": {
                "years": 5,
                "span": "2021-09-01 至 2026-12-01",
                "sample_days": 80,
                "factors": [
                    {"key": "roc_5", "label": "5日动量 (ROC5)", "ic_5d": -0.08},
                    {"key": "vstd_ratio", "label": "波动收缩比", "ic_5d": 0.04},
                    {"key": "alpha_score", "label": "Alpha合成评分", "ic_5d": 0.05, "icir_5d": 0.45},
                ],
                "quantile_summary": {"q5_minus_q1_5d": 1.2, "q5_minus_q1_10d": 2.1},
            },
            "topk_report": {"total_return_pct": 18.0, "max_drawdown_pct": 9.5},
        }
        res = auto_review.build({"tracking": [], "events": []}, None, qlib=fake_qlib, env={})
        comp = res["metrics"]["composite_review_score"]
        self.assertGreater(comp["overall"], 60.0)
        self.assertIsNotNone(comp["factor_score"])
        self.assertIn("qlib_factor_health", res["metrics"])
        self.assertTrue(any("Qlib因子体检" in f for f in res["findings"]))


class TestQlibLabHttp(unittest.TestCase):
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

    def test_review_qlib_requires_private_header_and_returns_payload(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", "/api/review/qlib?topk=5&n_drop=1")
            r1 = conn.getresponse()
            r1.read()
            self.assertEqual(r1.status, 403)

            with mock.patch("review_api.qlib_lab", return_value={"status": "ready", "universe": 100}):
                conn.request("GET", "/api/review/qlib?topk=5&n_drop=1", headers={"X-Dashboard-View": "private"})
                r2 = conn.getresponse()
                body = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 200)
                self.assertTrue(body["ok"])
                self.assertEqual(body["data"]["status"], "ready")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
