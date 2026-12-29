"""Kronos 金融 K 线预测模块与 API 路由单元测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import kronos_forecast
import server


def _sample_bars(n: int = 40, start_price: float = 100.0) -> list[dict]:
    bars = []
    p = start_price
    for i in range(n):
        # 2026-11-02 是周一，跳过周末生成交易日
        day_offset = (i // 5) * 7 + (i % 5)
        ms = (1793577600 + day_offset * 86400) * 1000  # 2026-11-02 UTC+0
        o = round(p, 2)
        c = round(p * (1.0 + ((i % 3) - 1) * 0.008), 2)
        h = round(max(o, c) * 1.01, 2)
        l = round(min(o, c) * 0.99, 2)
        bars.append(
            {
                "date_ms": ms,
                "open_price": o,
                "high_price": h,
                "low_price": l,
                "close_price": c,
                "volume": 100000 + i * 1000,
                "turnover": 10000000.0 + i * 50000,
            }
        )
        p = c
    return bars


class TestKronosForecast(unittest.TestCase):
    def setUp(self) -> None:
        kronos_forecast._MEM_CACHE.clear()

    def test_next_trading_dates_skips_weekends(self) -> None:
        # 2026-12-25 是周五；2027-01-01（周五）至 2027-01-03（周日）为元旦法定休市
        dates = kronos_forecast.next_trading_dates("2026-12-25", 5)
        self.assertEqual(
            dates,
            ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"],
        )

    def test_validate_model_key(self) -> None:
        self.assertEqual(kronos_forecast.validate_model_key(None), "Kronos-small")
        self.assertEqual(kronos_forecast.validate_model_key("Kronos-base"), "Kronos-base")
        with self.assertRaises(ValueError):
            kronos_forecast.validate_model_key("Kronos-invalid")

    def test_insufficient_bars_raises(self) -> None:
        with self.assertRaises(ValueError):
            kronos_forecast.forecast_stock("600519.SH", _sample_bars(10), pred_len=5)

    def test_fallback_forecast_schema_and_bounds(self) -> None:
        bars = _sample_bars(40)
        with mock.patch.object(
            kronos_forecast, "kronos_status", return_value={"ready": False}
        ):
            res = kronos_forecast.forecast_stock(
                "600519.SH", bars, pred_len=5, model_key="Kronos-small", samples=4
            )
        self.assertEqual(res["engine"], "fallback-numpy")
        self.assertEqual(res["thscode"], "600519.SH")
        self.assertEqual(len(res["forecast"]), 5)
        self.assertIn("summary", res)
        sm = res["summary"]
        for k in ("pred_close", "expected_return_pct", "max_upside_pct", "max_downside_pct", "up_prob_pct", "direction", "disclaimer"):
            self.assertIn(k, sm)
        for pt in res["forecast"]:
            self.assertLessEqual(pt["lower"], pt["close"])
            self.assertGreaterEqual(pt["upper"], pt["close"])
            self.assertGreaterEqual(pt["high"], pt["low"])

    def test_kronos_worker_success_and_cache(self) -> None:
        bars = _sample_bars(40)
        fake_forecast = [
            {
                "date": d,
                "open": 100.0 + i,
                "high": 102.0 + i,
                "low": 99.0 + i,
                "close": 101.0 + i,
                "upper": 103.0 + i,
                "lower": 98.5 + i,
            }
            for i, d in enumerate(kronos_forecast.next_trading_dates(kronos_forecast.normalize_bars(bars)[-1]["date"], 5))
        ]
        fake_worker_resp = {
            "ok": True,
            "device": "mps",
            "elapsed_ms": 321,
            "up_prob_pct": 80.0,
            "forecast": fake_forecast,
        }
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(kronos_forecast, "CACHE_DIR", Path(td)),
                mock.patch.object(kronos_forecast, "kronos_status", return_value={"ready": True}),
                mock.patch.object(kronos_forecast, "_invoke_worker", return_value=fake_worker_resp) as m_worker,
            ):
                res1 = kronos_forecast.forecast_stock(
                    "600519.SH", bars, pred_len=5, model_key="Kronos-small", samples=5
                )
                res2 = kronos_forecast.forecast_stock(
                    "600519.SH", bars, pred_len=5, model_key="Kronos-small", samples=5
                )
                self.assertEqual(m_worker.call_count, 1)
                self.assertEqual(res1["engine"], "kronos")
                self.assertEqual(res1["device"], "mps")
                self.assertFalse(res1["cached"])
                self.assertTrue(res2["cached"])
                self.assertEqual(res2["summary"]["up_prob_pct"], 80.0)

                # 清空内存缓存后应命中磁盘缓存
                kronos_forecast._MEM_CACHE.clear()
                res3 = kronos_forecast.forecast_stock(
                    "600519.SH", bars, pred_len=5, model_key="Kronos-small", samples=5
                )
                self.assertEqual(m_worker.call_count, 1)
                self.assertTrue(res3["cached"])

    def test_zero_up_prob_not_overwritten(self) -> None:
        bars = _sample_bars(40)
        last_d = kronos_forecast.normalize_bars(bars)[-1]["date"]
        fake_forecast = [
            {"date": d, "open": 95.0, "high": 96.0, "low": 94.0, "close": 95.0, "upper": 96.0, "lower": 94.0}
            for d in kronos_forecast.next_trading_dates(last_d, 5)
        ]
        fake_resp = {"ok": True, "device": "mps", "elapsed_ms": 100, "up_prob_pct": 0.0, "forecast": fake_forecast}
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(kronos_forecast, "CACHE_DIR", Path(td)),
                mock.patch.object(kronos_forecast, "kronos_status", return_value={"ready": True}),
                mock.patch.object(kronos_forecast, "_invoke_worker", return_value=fake_resp),
            ):
                res = kronos_forecast.forecast_stock("600519.SH", bars, pred_len=5)
                self.assertEqual(res["summary"]["up_prob_pct"], 0.0)

    def test_forecast_batch_cache_and_single_worker_call(self) -> None:
        bars_a = _sample_bars(35, 100.0)
        bars_b = _sample_bars(35, 200.0)
        last_d = kronos_forecast.normalize_bars(bars_a)[-1]["date"]
        fut = kronos_forecast.next_trading_dates(last_d, 5)
        fc_a = [{"date": d, "open": 100.0, "high": 103.0, "low": 99.0, "close": 102.0, "upper": 103.0, "lower": 99.0} for d in fut]
        fc_b = [{"date": d, "open": 200.0, "high": 204.0, "low": 195.0, "close": 196.0, "upper": 201.0, "lower": 194.0} for d in fut]
        fake_batch_resp = {
            "ok": True,
            "device": "mps",
            "elapsed_ms": 500,
            "results": {
                "600519.SH": {"up_prob_pct": 80.0, "forecast": fc_a},
                "518850.SH": {"up_prob_pct": 0.0, "forecast": fc_b},
            },
            "errors": {},
        }
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(kronos_forecast, "CACHE_DIR", Path(td)),
                mock.patch.object(kronos_forecast, "kronos_status", return_value={"ready": True}),
                mock.patch.object(kronos_forecast, "_invoke_worker", return_value=fake_batch_resp) as m_worker,
            ):
                # 第一批包含一个数据不足标的 + 两只有效标的
                out1 = kronos_forecast.forecast_batch(
                    {"600519.SH": bars_a, "518850.SH": bars_b, "000001.SZ": bars_a[:5]},
                    pred_len=5,
                )
                self.assertEqual(m_worker.call_count, 1)
                self.assertEqual(out1["engine"], "kronos")
                self.assertEqual(out1["device"], "mps")
                self.assertEqual(out1["count"], 2)
                self.assertIn("000001.SZ", out1["errors"])
                self.assertEqual(out1["items"]["518850.SH"]["summary"]["up_prob_pct"], 0.0)
                self.assertFalse(out1["items"]["600519.SH"]["cached"])

                # 第二次请求相同两只标的应全部命中缓存，不调用 worker
                out2 = kronos_forecast.forecast_batch(
                    {"600519.SH": bars_a, "518850.SH": bars_b},
                    pred_len=5,
                )
                self.assertEqual(m_worker.call_count, 1)
                self.assertTrue(out2["items"]["600519.SH"]["cached"])
                self.assertTrue(out2["items"]["518850.SH"]["cached"])

    def test_forecast_batch_partial_miss_and_fallback(self) -> None:
        bars_a = _sample_bars(35, 100.0)
        bars_b = _sample_bars(35, 50.0)
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(kronos_forecast, "CACHE_DIR", Path(td)),
                mock.patch.object(kronos_forecast, "kronos_status", return_value={"ready": False}),
            ):
                out = kronos_forecast.forecast_batch(
                    {"600519.SH": bars_a, "000001.SZ": bars_b}, pred_len=5
                )
                self.assertEqual(out["engine"], "fallback-numpy")
                self.assertEqual(out["count"], 2)
                self.assertEqual(len(out["items"]["600519.SH"]["forecast"]), 5)

    def test_forecast_batch_limit_max_codes(self) -> None:
        bars = _sample_bars(30)
        many = {f"{600000 + i}.SH": bars for i in range(25)}
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(kronos_forecast, "CACHE_DIR", Path(td)),
                mock.patch.object(kronos_forecast, "kronos_status", return_value={"ready": False}),
            ):
                out = kronos_forecast.forecast_batch(many, pred_len=5)
                self.assertEqual(out["count"], kronos_forecast.MAX_BATCH_CODES)

    def test_action_plan_ordering_clamping_and_branches(self) -> None:
        # 极端下跌路径（-25%）应被安全夹逼，且严格满足 stop < defense < last_close < tp
        bear_fc = [
            {"date": f"2026-12-{25+i}", "open": 80.0, "high": 82.0, "low": 74.0, "close": 75.0, "upper": 83.0, "lower": 73.0}
            for i in range(5)
        ]
        bear_sm = kronos_forecast._build_summary(100.0, bear_fc, 0.0)
        bear_plan = kronos_forecast._build_action_plan(100.0, bear_fc, bear_sm)
        self.assertTrue(bear_plan["clamped"])
        self.assertLess(bear_plan["stop_loss_price"], bear_plan["defense_price"])
        self.assertLess(bear_plan["defense_price"], 100.0)
        self.assertGreater(bear_plan["take_profit_price"], 100.0)
        self.assertGreaterEqual(bear_plan["stop_loss_price"], 90.0)
        self.assertGreaterEqual(bear_plan["defense_price"], 94.0)
        self.assertEqual(bear_plan["action_label"], "控制回撤 / 逢反抽减仓")
        self.assertEqual(bear_plan["action_tone"], "bear")

        # 强偏多且高盈亏比
        bull_fc = [
            {"date": f"2026-12-{25+i}", "open": 100.0, "high": 112.0, "low": 98.0, "close": 108.0, "upper": 113.0, "lower": 97.5}
            for i in range(5)
        ]
        bull_sm = kronos_forecast._build_summary(100.0, bull_fc, 80.0)
        bull_plan = kronos_forecast._build_action_plan(100.0, bull_fc, bull_sm)
        self.assertEqual(bull_plan["action_tone"], "bull")
        self.assertEqual(bull_plan["action_label"], "持有待涨 / 上移防守")
        self.assertGreaterEqual(bull_plan["risk_reward_ratio"], 1.5)

        # 震荡
        flat_fc = [
            {"date": f"2026-12-{25+i}", "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.5, "upper": 102.5, "lower": 97.5}
            for i in range(5)
        ]
        flat_sm = kronos_forecast._build_summary(100.0, flat_fc, 50.0)
        flat_plan = kronos_forecast._build_action_plan(100.0, flat_fc, flat_sm)
        self.assertEqual(flat_plan["action_tone"], "neutral")
        self.assertEqual(flat_plan["action_label"], "区间观望 / 严守防守")

    def test_ensure_plan_backfills_old_cache(self) -> None:
        bars = _sample_bars(35, 100.0)
        last_d = kronos_forecast.normalize_bars(bars)[-1]["date"]
        fc = [
            {"date": d, "open": 100.0, "high": 104.0, "low": 97.0, "close": 102.0, "upper": 105.0, "lower": 96.5}
            for d in kronos_forecast.next_trading_dates(last_d, 5)
        ]
        legacy_cache = {
            "thscode": "600519.SH",
            "engine": "kronos",
            "model": "Kronos-small",
            "device": "mps",
            "pred_len": 5,
            "last_date": last_d,
            "last_close": 100.0,
            "summary": kronos_forecast._build_summary(100.0, fc, 60.0),
            "forecast": fc,
        }
        with tempfile.TemporaryDirectory() as td:
            key = kronos_forecast._cache_key(
                "600519.SH",
                last_d,
                5,
                "Kronos-small",
                5,
                bars=kronos_forecast.normalize_bars(bars),
                model_mtime=kronos_forecast._model_version_tag("Kronos-small"),
            )
            (Path(td) / f"{key}.json").write_text(json.dumps(legacy_cache), encoding="utf-8")
            with mock.patch.object(kronos_forecast, "CACHE_DIR", Path(td)):
                res = kronos_forecast.forecast_stock("600519.SH", bars, pred_len=5, samples=5)
                self.assertTrue(res["cached"])
                self.assertIn("plan", res)
                self.assertIn("defense_price", res["plan"])
                self.assertIn("stop_loss_price", res["plan"])
                self.assertIn("take_profit_price", res["plan"])

    def test_latest_snapshot_save_load_merge_and_feishu(self) -> None:
        bars = _sample_bars(35, 100.0)
        last_d = kronos_forecast.normalize_bars(bars)[-1]["date"]
        fc = [
            {"date": d, "open": 100.0, "high": 105.0, "low": 97.0, "close": 103.0, "upper": 106.0, "lower": 96.5}
            for d in kronos_forecast.next_trading_dates(last_d, 5)
        ]
        sm = kronos_forecast._build_summary(100.0, fc, 70.0)
        batch1 = {
            "engine": "kronos",
            "model": "Kronos-small",
            "device": "mps",
            "pred_len": 5,
            "elapsed_ms": 1200,
            "items": {
                "600519.SH": {
                    "thscode": "600519.SH",
                    "engine": "kronos",
                    "model": "Kronos-small",
                    "device": "mps",
                    "last_close": 100.0,
                    "summary": sm,
                    "forecast": fc,
                }
            },
            "errors": {"000001.SZ": "拉取失败"},
        }
        batch2 = {
            "engine": "kronos",
            "model": "Kronos-small",
            "device": "mps",
            "pred_len": 5,
            "elapsed_ms": 800,
            "items": {
                "000001.SZ": {
                    "thscode": "000001.SZ",
                    "engine": "kronos",
                    "model": "Kronos-small",
                    "device": "mps",
                    "last_close": 100.0,
                    "summary": sm,
                    "forecast": fc,
                }
            },
            "errors": {},
        }
        with tempfile.TemporaryDirectory() as td:
            snap_path = Path(td) / "kronos_latest.json"
            self.assertIsNone(kronos_forecast.load_latest_snapshot(snap_path))
            kronos_forecast.save_latest_snapshot(
                batch1, sources={"600519.SH": "本地持仓"}, ran_at="2026-12-24T15:10:00+08:00", path=snap_path
            )
            kronos_forecast.save_latest_snapshot(
                batch2, sources={"000001.SZ": "AI模拟仓"}, ran_at="2026-12-24T15:12:00+08:00", merge=True, path=snap_path
            )
            loaded = kronos_forecast.load_latest_snapshot(snap_path)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["count"], 2)
            self.assertNotIn("000001.SZ", loaded["errors"])
            self.assertIn("plan", loaded["items"]["600519.SH"])
            msg = kronos_forecast.format_feishu_summary(loaded)
            self.assertIn("600519.SH", msg)
            self.assertIn("本地持仓", msg)
            self.assertIn("AI模拟仓", msg)
            self.assertIn("防 ", msg)
            self.assertIn("损 ", msg)
            self.assertIn("盈 ", msg)

    def test_server_kronos_market_route(self) -> None:
        self.assertIn("/api/kronos/market", server.API_ROUTES)
        self.assertIn("/api/kronos/market/latest", server.API_ROUTES)
        self.assertIn(("000852.SH", "中证1000"), server.MARKET_KRONOS_INDEXES)
        self.assertEqual(len(server.MARKET_KRONOS_INDEXES), 6)
        bars = _sample_bars(35, 3000.0)
        fake_batch = {
            "engine": "kronos",
            "model": "Kronos-mini",
            "device": "mps",
            "elapsed_ms": 950,
            "items": {
                code: {
                    "thscode": code,
                    "last_close": 3000.0,
                    "summary": {
                        "pred_close": 3060.0,
                        "expected_return_pct": 2.0,
                        "up_prob_pct": 80.0,
                        "direction": "偏多",
                    },
                    "plan": {
                        "defense_price": 2940.0,
                        "take_profit_price": 3120.0,
                        "action_tone": "bull",
                    },
                }
                for code, _ in server.MARKET_KRONOS_INDEXES
            },
            "errors": {},
        }
        with tempfile.TemporaryDirectory() as td:
            m_snap = Path(td) / "kronos_market_latest.json"
            with (
                mock.patch.object(server, "run_cli", return_value={"item": bars}),
                mock.patch.object(server.kronos_forecast, "forecast_batch", return_value=fake_batch),
                mock.patch.object(server.kronos_forecast, "LATEST_MARKET_SNAPSHOT_PATH", m_snap),
            ):
                out = server.handle_kronos_market({"days": ["5"], "model": ["Kronos-mini"]}, False)
                loaded = server.handle_kronos_market_latest({}, False)
        self.assertEqual(out["engine"], "kronos")
        self.assertEqual(len(out["indexes"]), 6)
        self.assertEqual(out["market_summary"]["stance"], "大盘整体偏多")
        self.assertEqual(out["market_summary"]["bull_count"], 6)
        self.assertIn("仓位", out["market_summary"]["position_suggestion"])
        self.assertIsNotNone(loaded)
        self.assertEqual(len(loaded["indexes"]), 6)
        self.assertTrue(bool(loaded.get("ran_at")))

        # 飞书摘要应包含大盘定性与仓位建议
        hold_snap = {
            "ran_at": "2026-12-25T15:10:00+08:00",
            "engine": "kronos",
            "model": "Kronos-small",
            "device": "mps",
            "items": {},
        }
        feishu_msg = kronos_forecast.format_feishu_summary(hold_snap, market_snapshot=out)
        self.assertIn("大盘(6指数): 大盘整体偏多", feishu_msg)
        self.assertIn("仓位建议:", feishu_msg)

    def test_server_routes(self) -> None:
        self.assertIn("/api/kronos/status", server.API_ROUTES)
        self.assertIn("/api/kronos/forecast", server.API_ROUTES)
        status = server.handle_kronos_status({}, False)
        self.assertIn("ready", status)
        self.assertIn("models", status)

        fake_res = {
            "thscode": "600519.SH",
            "engine": "kronos",
            "model": "Kronos-small",
            "device": "cpu",
            "pred_len": 5,
            "forecast": [],
            "summary": {},
        }
        with (
            mock.patch.object(server, "handle_stock", return_value={"history": _sample_bars(35)}),
            mock.patch.object(server.kronos_forecast, "forecast_stock", return_value=fake_res) as m_fc,
        ):
            out = server.handle_kronos_forecast(
                {"thscode": ["600519.SH"], "days": ["5"], "model": ["Kronos-small"], "samples": ["3"]},
                False,
            )
            self.assertEqual(out["engine"], "kronos")
            self.assertEqual(m_fc.call_args.kwargs["pred_len"], 5)
            self.assertEqual(m_fc.call_args.kwargs["samples"], 3)


    def test_enforce_ashare_limits_and_cache_version(self) -> None:
        # 缓存 key 必须包含 v2__ 前缀，自动隔离旧的异常预测缓存
        self.assertTrue(
            kronos_forecast._cache_key("002086.SZ", "2026-12-25", 5, "Kronos-base", 5).startswith("v2__")
        )

        # 涨跌停比例校验
        self.assertAlmostEqual(kronos_forecast._daily_limit_for_code("002086.SZ"), 0.10)
        self.assertAlmostEqual(kronos_forecast._daily_limit_for_code("518850.SH"), 0.10)
        self.assertAlmostEqual(kronos_forecast._daily_limit_for_code("300357.SZ"), 0.20)
        self.assertAlmostEqual(kronos_forecast._daily_limit_for_code("688001.SH"), 0.20)
        self.assertAlmostEqual(kronos_forecast._daily_limit_for_code("920001.BJ"), 0.30)
        self.assertAlmostEqual(kronos_forecast._daily_limit_for_code("399006.SZ", is_index=True), 0.05)
        self.assertAlmostEqual(kronos_forecast._daily_limit_for_code("399001.SZ"), 0.05)

        # 复现 002086.SZ 异常 -44.57% 原始预测 -> 主板严格夹逼至 ±10%
        crash_fc = [
            {"date": "2026-12-28", "open": 6.2912, "high": 6.2912, "low": 3.6794, "close": 3.919, "upper": 5.0661, "lower": 2.5926},
            {"date": "2026-12-29", "open": 3.433, "high": 3.8837, "low": 2.7762, "close": 3.3129, "upper": 3.9913, "lower": 2.641},
        ]
        clamped_stock, was_clamped = kronos_forecast._enforce_ashare_limits("002086.SZ", 7.07, crash_fc)
        self.assertTrue(was_clamped)
        day1_ret = (clamped_stock[0]["close"] - 7.07) / 7.07
        self.assertGreaterEqual(day1_ret, -0.1001)
        self.assertLessEqual(day1_ret, 0.1001)
        self.assertGreaterEqual(clamped_stock[0]["open"], 7.07 * 0.97 - 1e-3)
        self.assertLessEqual(clamped_stock[0]["lower"], clamped_stock[0]["close"])
        self.assertGreaterEqual(clamped_stock[0]["upper"], clamped_stock[0]["close"])
        day2_ret = (clamped_stock[1]["close"] - clamped_stock[0]["close"]) / clamped_stock[0]["close"]
        self.assertGreaterEqual(day2_ret, -0.1001)
        self.assertLessEqual(day2_ret, 0.1001)

        # 复现 399006.SZ 创业板指异常 +16.27% 原始预测 -> 宽基指数严格夹逼至 ±5%
        idx_fc = [
            {"date": "2026-12-28", "open": 2381.42, "high": 2657.43, "low": 2366.44, "close": 2572.02, "upper": 2668.20, "lower": 2499.80},
            {"date": "2026-12-29", "open": 2573.07, "high": 2698.85, "low": 2443.76, "close": 2611.70, "upper": 2745.85, "lower": 2510.93},
        ]
        clamped_idx, idx_clamped = kronos_forecast._enforce_ashare_limits("399006.SZ", 2212.191, idx_fc, is_index=True)
        self.assertTrue(idx_clamped)
        idx_day1_ret = (clamped_idx[0]["close"] - 2212.191) / 2212.191
        self.assertLessEqual(idx_day1_ret, 0.0501)
        self.assertGreaterEqual(idx_day1_ret, -0.0501)
        self.assertLessEqual(clamped_idx[0]["open"], 2212.191 * 1.015 + 0.01)

        # 正常温和预测路径不应被改动
        mild_fc = [
            {"date": "2026-12-28", "open": 100.2, "high": 101.8, "low": 99.4, "close": 101.0, "upper": 102.2, "lower": 99.0},
            {"date": "2026-12-29", "open": 101.1, "high": 102.5, "low": 100.3, "close": 101.6, "upper": 103.0, "lower": 99.8},
        ]
        untouched, mild_clamped = kronos_forecast._enforce_ashare_limits("600519.SH", 100.0, mild_fc)
        self.assertFalse(mild_clamped)
        self.assertEqual(untouched[0]["close"], 101.0)
        self.assertEqual(untouched[1]["close"], 101.6)


if __name__ == "__main__":
    unittest.main()
