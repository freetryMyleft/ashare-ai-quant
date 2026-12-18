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

    def test_backtest_topk_circuit_recovery_retrigger_and_global_drawdown(self) -> None:
        # 构造两波暴跌行情（动量模式）：
        # 第1波：A组(0,1)先强势被买入 -> 随后暴跌跌出Top2并卖出清仓触发第1次熔断 -> 空仓冷静2天 -> 半仓试探买入B组(2,3)
        # 第2波：B组(2,3)在试探持仓后继续暴跌 -> 相对独立风控峰值再触发第2次熔断
        base_ms = 1767225600000
        total_days = 65
        dates = [base_ms + i * 86_400_000 for i in range(total_days)]

        def _build_bars(closes: list[float]) -> list[dict]:
            bars = []
            for di, (ms, c) in enumerate(zip(dates, closes)):
                prev = closes[di - 1] if di > 0 else c
                # 开盘价略高于收盘价或接近前收，避免一字涨跌停拦截
                o = round(prev * 0.99 + c * 0.01, 3)
                h = round(max(o, c) * 1.015, 3)
                l = round(min(o, c) * 0.985, 3)
                bars.append(
                    {
                        "date_ms": ms,
                        "open_price": o,
                        "close_price": round(c, 3),
                        "high_price": h,
                        "low_price": l,
                        "volume": 5_000_000.0,
                    }
                )
            return bars

        histories: dict[str, list[dict]] = {}
        names: dict[str, str] = {}
        for idx in range(6):
            code = f"60200{idx}.SH"
            names[code] = f"熔断样本{idx}"
            closes = [20.0]
            for d in range(1, total_days):
                prev = closes[-1]
                if idx in (0, 1):
                    # 前 28 天领涨 -> 第 29~33 天暴跌触发第 1 次熔断并跌出前 2 清仓
                    step = 0.015 if d <= 28 else (-0.09 if d <= 33 else (-0.02 if d == 49 else 0.001))
                elif idx in (2, 3):
                    # 第 29~40 天领涨（冷静期结束后被半仓试探买入）-> 第 41~43 天转弱让位给 C 组
                    if d <= 28:
                        step = 0.002
                    elif d <= 40:
                        step = 0.018
                    elif d <= 43:
                        step = -0.04
                    elif d == 49:
                        step = -0.02
                    else:
                        step = 0.001
                else:
                    # C 组第 41~48 天领涨被买入 -> 第 49~55 天连续急跌触发第 2 次熔断
                    if d <= 40:
                        step = 0.001
                    elif d <= 48:
                        step = 0.025
                    elif d <= 55:
                        step = -0.095
                    else:
                        step = 0.001
                closes.append(max(2.0, prev * (1.0 + step)))
            histories[code] = _build_bars(closes)

        common_kwargs = dict(
            topk=2,
            n_drop=1,
            sample_days=39,
            initial_cash=100_000.0,
            mode="momentum",
            clean_filter=False,
            enable_risk_guard=True,
            drawdown_circuit_pct=15.0,
            circuit_cooldown_steps=2,
            circuit_probe_scale=0.5,
            circuit_probe_steps=2,
        )
        res_rec = qf.backtest_topk_dropout(histories, names, dates, enable_circuit_recovery=True, **common_kwargs)
        res_base = qf.backtest_topk_dropout(histories, names, dates, enable_circuit_recovery=False, **common_kwargs)

        st_rec = res_rec["execution_stats"]
        st_base = res_base["execution_stats"]

        # 启用恢复：成功从空仓冷静期半仓试探恢复，且可再次触发熔断并记录次数
        self.assertTrue(st_rec["circuit_recovery_enabled"])
        self.assertGreaterEqual(st_rec["circuit_recoveries"], 1)
        self.assertGreaterEqual(st_rec["circuit_triggers"], 2)
        self.assertGreater(st_rec["probe_buys"], 0)
        self.assertGreater(st_rec["scaled_buys"], 0)
        # 全局最大回撤保持真实（不因独立风控峰值重置而清零或缩水）
        self.assertGreaterEqual(res_rec["max_drawdown_pct"], 20.0)

        # 禁用恢复作基线：熔断空仓后永久锁死，不恢复、不试探买入
        self.assertFalse(st_base["circuit_recovery_enabled"])
        self.assertEqual(st_base["circuit_recoveries"], 0)
        self.assertEqual(st_base["probe_buys"], 0)
        self.assertEqual(st_base["final_risk_state"], "circuit_open")
        self.assertLess(res_base["trade_count"], res_rec["trade_count"])

    def test_evaluate_long_history_circuit_recovery_vs_disabled_baseline(self) -> None:
        # 长测（1 年步长 step=5）验证：开启恢复可走出空仓锁死并二次熔断，禁用恢复作基线则永久锁死
        base_ms = 1767225600000
        total_days = 170
        calendar = [base_ms + i * 86_400_000 for i in range(total_days)]

        histories: dict[str, list[dict]] = {}
        names: dict[str, str] = {}
        for idx in range(16):
            code = f"603{idx:03d}.SH"
            names[code] = f"长测熔断{idx}"
            closes = [20.0]
            for d in range(1, total_days):
                prev = closes[-1]
                if idx in (0, 1):
                    # 前 28 天领涨（第 24 日信号买入）-> 第 29~39 天暴跌触发熔断并跌出 Top2 清仓至空仓
                    step = 0.015 if d <= 28 else (-0.07 if d <= 39 else 0.0)
                elif idx in (2, 3):
                    # 第 29~75 天领涨（冷静期结束后被半仓试探买入）-> 第 76~85 天转弱让位
                    if d <= 28:
                        step = 0.002
                    elif d <= 75:
                        step = 0.012
                    elif d <= 85:
                        step = -0.04
                    else:
                        step = 0.0
                elif idx in (4, 5):
                    # 第 76~105 天领涨（被全仓买入）-> 第 106~120 天暴跌触发第 2 次熔断
                    if d <= 75:
                        step = 0.001
                    elif d <= 105:
                        step = 0.015
                    elif d <= 120:
                        step = -0.07
                    else:
                        step = 0.0
                else:
                    step = 0.001 if d <= 110 else 0.010
                closes.append(max(2.0, prev * (1.0 + step)))

            bars = []
            for di, (ms, c) in enumerate(zip(calendar, closes)):
                prev = closes[di - 1] if di > 0 else c
                o = round(prev * 0.99 + c * 0.01, 3)
                h = round(max(o, c) * 1.015, 3)
                l = round(min(o, c) * 0.985, 3)
                bars.append(
                    {
                        "date_ms": ms,
                        "open_price": o,
                        "close_price": round(c, 3),
                        "high_price": h,
                        "low_price": l,
                        "volume": 5_000_000.0,
                    }
                )
            histories[code] = bars

        with tempfile.TemporaryDirectory() as tmp:
            gz_path = Path(tmp) / "long_circuit.json.gz"
            with gzip.open(gz_path, "wt", encoding="utf-8") as stream:
                json.dump(histories, stream)

            common_kwargs = dict(
                years=1,
                topk=2,
                n_drop=1,
                initial_cash=100_000.0,
                mode="momentum",
                clean_filter=False,
                enable_risk_guard=True,
                drawdown_circuit_pct=15.0,
                circuit_cooldown_steps=2,
                circuit_probe_scale=0.5,
                circuit_probe_steps=2,
            )
            _, tk_rec = qf.evaluate_long_history([gz_path], names, calendar, enable_circuit_recovery=True, **common_kwargs)
            _, tk_base = qf.evaluate_long_history([gz_path], names, calendar, enable_circuit_recovery=False, **common_kwargs)

            st_rec = tk_rec["execution_stats"]
            st_base = tk_base["execution_stats"]

            self.assertTrue(st_rec["circuit_recovery_enabled"])
            self.assertGreaterEqual(st_rec["circuit_recoveries"], 1)
            self.assertGreaterEqual(st_rec["circuit_triggers"], 2)
            self.assertGreater(st_rec["probe_buys"], 0)
            self.assertGreaterEqual(tk_rec["max_drawdown_pct"], 20.0)

            self.assertFalse(st_base["circuit_recovery_enabled"])
            self.assertEqual(st_base["circuit_recoveries"], 0)
            self.assertEqual(st_base["probe_buys"], 0)
            self.assertEqual(st_base["final_risk_state"], "circuit_open")
            self.assertLess(tk_base["trade_count"], tk_rec["trade_count"])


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
