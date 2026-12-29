"""T-P1-08: Kronos 交易日历、内容哈希缓存键、多日路径结算与基准对比单元测试。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from dashboard import kronos_eval, kronos_forecast

SH = timezone(timedelta(hours=8))


def _make_bars(n: int = 30, last_close: float = 100.0, last_volume: float = 100000.0) -> list[dict]:
    bars: list[dict] = []
    for i in range(n):
        d = (datetime(2026, 11, 2, tzinfo=SH) + timedelta(days=(i // 5) * 7 + (i % 5))).strftime("%Y-%m-%d")
        c = last_close if i == n - 1 else round(95.0 + i * 0.2, 2)
        v = last_volume if i == n - 1 else 100000.0 + i * 500.0
        bars.append(
            {
                "date": d,
                "open_price": c,
                "high_price": round(c * 1.01, 2),
                "low_price": round(c * 0.99, 2),
                "close_price": c,
                "volume": v,
                "turnover": c * v,
            }
        )
    return bars


def _make_5day_forecast(last_date: str, closes: list[float]) -> list[dict]:
    dates = kronos_forecast.next_trading_dates(last_date, len(closes))
    out = []
    prev_c = closes[0]
    for d, c in zip(dates, closes):
        out.append(
            {
                "date": d,
                "open": round(prev_c, 4),
                "high": round(max(prev_c, c) * 1.01, 4),
                "low": round(min(prev_c, c) * 0.99, 4),
                "close": round(c, 4),
                "upper": round(c * 1.02, 4),
                "lower": round(c * 0.98, 4),
            }
        )
        prev_c = c
    return out


class TestKronosCalendarAndCacheKey(unittest.TestCase):
    def setUp(self) -> None:
        kronos_forecast._MEM_CACHE.clear()

    def test_next_trading_dates_skips_spring_and_national_day_holidays(self) -> None:
        # 2025 春节：1/28(周二)~2/4(周二) 休市，2/5(周三) 开市
        spring_2025 = kronos_forecast.next_trading_dates("2025-01-24", 4, holidays=kronos_forecast.DEFAULT_HOLIDAYS_2025_2027)
        self.assertEqual(spring_2025, ["2025-01-27", "2025-02-05", "2025-02-06", "2025-02-07"])

        # 2026 春节：2/15(周日)~2/23(周一) 休市，2/24(周二) 开市
        spring_2026 = kronos_forecast.next_trading_dates("2026-02-13", 3)
        self.assertEqual(spring_2026, ["2026-02-24", "2026-02-25", "2026-02-26"])

        # 2027 春节：2/5(周五)~2/13(周六) 休市，2/14(周日) 调休周末仍休市，2/15(周一) 开市
        spring_2027 = kronos_forecast.next_trading_dates("2027-02-03", 3)
        self.assertEqual(spring_2027, ["2027-02-04", "2027-02-15", "2027-02-16"])

        # 2025 国庆+中秋连休：10/1~10/8 休市，10/9(周四) 开市
        nd_2025 = kronos_forecast.next_trading_dates("2025-09-29", 3)
        self.assertEqual(nd_2025, ["2025-09-30", "2025-10-09", "2025-10-10"])

        # 2026 国庆：10/1(周四)~10/7(周三) 休市，10/8(周四) 开市
        nd_2026 = kronos_forecast.next_trading_dates("2026-09-29", 3)
        self.assertEqual(nd_2026, ["2026-09-30", "2026-10-08", "2026-10-09"])

        # 2027 清明/端午/中秋/国庆关键单日
        self.assertEqual(
            kronos_forecast.next_trading_dates("2027-06-08", 2),
            ["2027-06-10", "2027-06-11"],
        )
        self.assertEqual(
            kronos_forecast.next_trading_dates("2027-09-14", 2),
            ["2027-09-16", "2027-09-17"],
        )
        self.assertEqual(
            kronos_forecast.next_trading_dates("2027-09-30", 2),
            ["2027-10-08", "2027-10-11"],
        )

    def test_next_trading_dates_custom_calendar_and_local_cache_priority(self) -> None:
        # 注入自定义日历优先级最高（即使落在默认假期区间，按注入日历判断）
        custom_cal = {"2026-10-02", "2026-10-05", "2026-10-09"}
        self.assertEqual(
            kronos_forecast.next_trading_dates("2026-09-30", 3, trading_calendar=custom_cal),
            ["2026-10-02", "2026-10-05", "2026-10-09"],
        )

        # 本地交易日历缓存文件读取（支持 dict + YYYYMMDD + 毫秒时间戳）
        oct8_ms = int(datetime(2026, 10, 8, 0, 0, tzinfo=SH).timestamp() * 1000)
        with tempfile.TemporaryDirectory() as td:
            cal_path = Path(td) / "trading_calendar.json"
            cal_path.write_text(
                json.dumps({"trading_dates": ["20260930", oct8_ms, "2026-10-12"]}),
                encoding="utf-8",
            )
            self.assertEqual(
                kronos_forecast.next_trading_dates("2026-09-29", 3, calendar_path=cal_path),
                ["2026-09-30", "2026-10-08", "2026-10-12"],
            )

            # 超出本地日历最大日期后，无缝衔接周末+节假日表
            self.assertEqual(
                kronos_forecast.next_trading_dates("2026-09-29", 4, calendar_path=cal_path),
                ["2026-09-30", "2026-10-08", "2026-10-12", "2026-10-13"],
            )

        # 无日历数据且显式空 holidays 时，回退为仅跳过周末
        self.assertEqual(
            kronos_forecast.next_trading_dates("2026-12-25", 5, trading_calendar=[], holidays=[]),
            ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"],
        )

    def test_cache_key_includes_bar_content_hash_and_model_mtime(self) -> None:
        bars_1 = _make_bars(30, last_close=100.0, last_volume=100000.0)
        bars_2 = _make_bars(30, last_close=100.5, last_volume=100000.0)
        bars_3 = _make_bars(30, last_close=100.0, last_volume=120000.0)
        last_d = bars_1[-1]["date"]
        self.assertEqual(last_d, bars_2[-1]["date"])

        k1 = kronos_forecast._cache_key("600519.SH", last_d, 5, "Kronos-small", 5, bars=bars_1, model_mtime=100)
        k2 = kronos_forecast._cache_key("600519.SH", last_d, 5, "Kronos-small", 5, bars=bars_2, model_mtime=100)
        k3 = kronos_forecast._cache_key("600519.SH", last_d, 5, "Kronos-small", 5, bars=bars_1, model_mtime=200)
        k4 = kronos_forecast._cache_key("600519.SH", last_d, 5, "Kronos-small", 5, bars=bars_3, model_mtime=100)

        self.assertTrue(k1.startswith("v2__"))
        self.assertNotEqual(k1, k2)
        self.assertNotEqual(k1, k3)
        self.assertNotEqual(k1, k4)
        # 检查哈希段为 8 位十六进制
        hash_part = k1.split("__")[-2]
        self.assertEqual(len(hash_part), 8)
        int(hash_part, 16)

        # 缺失模型目录时 _model_version_tag 安全容错返回非空数字字符串
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(kronos_forecast, "KRONOS_REPO_DIR", Path(td) / "missing_repo"),
                mock.patch.object(kronos_forecast, "KRONOS_WORKER_PATH", Path(td) / "missing_worker.py"),
                mock.patch.dict(os.environ, {"HF_HOME": str(Path(td) / "missing_hf")}, clear=False),
                mock.patch.object(Path, "home", return_value=Path(td) / "missing_home"),
            ):
                self.assertEqual(kronos_forecast._model_version_tag("Kronos-small"), "0")

        # 同 last_date 但修改末根收盘价时，forecast_stock 不得误命中旧缓存
        fut = kronos_forecast.next_trading_dates(last_d, 5)
        fake_resp = {
            "ok": True,
            "device": "cpu",
            "elapsed_ms": 50,
            "up_prob_pct": 60.0,
            "forecast": _make_5day_forecast(last_d, [101.0, 102.0, 103.0, 104.0, 105.0]),
        }
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(kronos_forecast, "CACHE_DIR", Path(td)),
                mock.patch.object(kronos_forecast, "kronos_status", return_value={"ready": True}),
                mock.patch.object(kronos_forecast, "_invoke_worker", return_value=fake_resp) as m_worker,
            ):
                r1 = kronos_forecast.forecast_stock("600519.SH", bars_1, pred_len=5, samples=5)
                r1_hit = kronos_forecast.forecast_stock("600519.SH", bars_1, pred_len=5, samples=5)
                r2 = kronos_forecast.forecast_stock("600519.SH", bars_2, pred_len=5, samples=5)
                self.assertEqual(m_worker.call_count, 2)
                self.assertFalse(r1["cached"])
                self.assertTrue(r1_hit["cached"])
                self.assertFalse(r2["cached"])
                self.assertIsNotNone(r1["momentum_5d_pct"])
                self.assertEqual(len(r1["forecast"]), len(fut))


class TestKronosEvalMultiHorizonAndBenchmarks(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ledger_path = Path(self._tmp.name) / "kronos_eval_ledger.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_multi_horizon_settlement_and_legacy_ledger_compat(self) -> None:
        # 5 日预测路径：T+1=2026-12-28, T+3=2026-12-30, T+5=2027-01-04（自动跳过元旦）
        fc = _make_5day_forecast("2026-12-25", [102.0, 103.0, 105.0, 104.0, 108.0])
        snap = {
            "ran_at": "2026-12-25 15:10:00 +0800",
            "engine": "kronos",
            "model": "Kronos-small",
            "items": {
                "600519.SH": {
                    "thscode": "600519.SH",
                    "name": "贵州茅台",
                    "engine": "kronos",
                    "model": "Kronos-small",
                    "last_date": "2026-12-25",
                    "last_close": 100.0,
                    "momentum_5d_pct": 5.0,
                    "forecast": fc,
                }
            },
        }
        self.assertEqual(kronos_eval.record_batch_snapshot(snap, path=self.ledger_path), 1)
        # 再次归档完全一致快照，幂等返回 0
        self.assertEqual(kronos_eval.record_batch_snapshot(snap, path=self.ledger_path), 0)

        # 同时注入一条不含 horizons 和 momentum_5d_pct 的旧账本记录
        raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        raw["records"]["2026-12-24|000001.SZ|holdings"] = {
            "target_date": "2026-12-24",
            "pred_date": "2026-12-23",
            "thscode": "000001.SZ",
            "name": "平安银行",
            "scope": "holdings",
            "model": "Kronos-small",
            "engine": "kronos",
            "base_close": 10.0,
            "pred_close": 10.2,
            "pred_return_pct": 2.0,
            "actual_close": 10.1,
            "actual_return_pct": 1.0,
            "return_diff_pct": -1.0,
            "abs_error_pct": 1.0,
            "direction_hit": True,
            "in_band": True,
            "status": "settled",
            "price_source": "history",
            "recorded_at": "2026-12-23 15:10:00 +0800",
            "settled_at": "2026-12-24 15:30:00 +0800",
        }
        self.ledger_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        hist_prices = {
            ("600519.SH", "2026-12-28"): 101.0,  # T+1: actual=+1%, pred=+2%, err=1%
            ("600519.SH", "2026-12-30"): 104.0,  # T+3: actual=+4%, pred=+5%, err=1%
            ("600519.SH", "2027-01-04"): 98.0,   # T+5: actual=-2%, pred=+8%, err=10%
        }

        # 阶段 1：仅 T+1 到期
        r1 = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=lambda code, d: hist_prices.get((code, d)),
            now=datetime(2026, 12, 28, 15, 30, tzinfo=SH),
            path=self.ledger_path,
        )
        self.assertEqual(r1["by_horizon"]["T+1"]["settled_count"], 2)  # 含旧账本记录
        self.assertEqual(r1["by_horizon"]["T+3"]["settled_count"], 0)
        self.assertEqual(r1["by_horizon"]["T+5"]["settled_count"], 0)

        # 阶段 2：T+3 到期（即使 T+1 已 settled，仍独立推进 T+3）
        r2 = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=lambda code, d: hist_prices.get((code, d)),
            now=datetime(2026, 12, 30, 15, 30, tzinfo=SH),
            path=self.ledger_path,
        )
        self.assertEqual(r2["by_horizon"]["T+1"]["settled_count"], 2)
        self.assertEqual(r2["by_horizon"]["T+3"]["settled_count"], 1)
        self.assertAlmostEqual(r2["by_horizon"]["T+3"]["mae_return_pct"], 1.0, places=4)
        self.assertEqual(r2["by_horizon"]["T+5"]["settled_count"], 0)

        # 阶段 3：T+5 到期（2027-01-04）
        r3 = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=lambda code, d: hist_prices.get((code, d)),
            now=datetime(2027, 1, 4, 15, 30, tzinfo=SH),
            path=self.ledger_path,
        )
        t5 = r3["by_horizon"]["T+5"]
        self.assertEqual(t5["settled_count"], 1)
        self.assertAlmostEqual(t5["mae_return_pct"], 10.0, places=4)
        self.assertAlmostEqual(t5["benchmark_mae"], 2.0, places=4)
        self.assertAlmostEqual(t5["direction_hit_rate_pct"], 0.0, places=2)
        self.assertAlmostEqual(t5["excess_hit_rate"], -50.0, places=2)

        # T+5 动量基准：mom5=+5% * (5/5) = +5%，actual=-2%，MAE=7%，方向未命中
        self.assertEqual(t5["momentum_benchmark"]["sample_count"], 1)
        self.assertAlmostEqual(t5["momentum_benchmark"]["mae_return_pct"], 7.0, places=4)
        self.assertAlmostEqual(t5["momentum_benchmark"]["hit_rate_pct"], 0.0, places=2)

    def test_eval_report_benchmark_exact_math(self) -> None:
        # 构造 4 只已结算标的，精确手算随机游走（0收益）与 5日动量基准（T+1: mom5 * 1/5）
        # A: base=100, pred=+4%, actual=+2%, mom5=+5% (mom_pred=+1%)
        #    model_err=2, model_hit=T; rw_err=2; mom_err=1, mom_hit=T
        # B: base=100, pred=+2%, actual=-4%, mom5=-10% (mom_pred=-2%)
        #    model_err=6, model_hit=F; rw_err=4; mom_err=2, mom_hit=T
        # C: base=100, pred=-2%, actual=-6%, mom5=+5% (mom_pred=+1%)
        #    model_err=4, model_hit=T; rw_err=6; mom_err=7, mom_hit=F
        # D: base=100, pred=+2%, actual=+4%, mom5=None
        #    model_err=2, model_hit=T; rw_err=4; 无动量样本
        items = {}
        specs = [
            ("A.SH", 104.0, 5.0),
            ("B.SH", 102.0, -10.0),
            ("C.SH", 98.0, 5.0),
            ("D.SH", 102.0, None),
        ]
        for code, p_close, mom5 in specs:
            entry = {
                "thscode": code,
                "engine": "kronos",
                "model": "Kronos-small",
                "last_date": "2026-12-25",
                "last_close": 100.0,
                "forecast": _make_5day_forecast("2026-12-25", [p_close, p_close, p_close, p_close, p_close]),
            }
            if mom5 is not None:
                entry["momentum_5d_pct"] = mom5
            items[code] = entry

        kronos_eval.record_batch_snapshot(
            {"ran_at": "2026-12-25 15:10:00 +0800", "engine": "kronos", "model": "Kronos-small", "items": items},
            path=self.ledger_path,
        )
        actuals = {"A.SH": 102.0, "B.SH": 96.0, "C.SH": 94.0, "D.SH": 104.0}
        rep = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=lambda code, d: actuals[code],
            now=datetime(2026, 12, 28, 15, 30, tzinfo=SH),
            path=self.ledger_path,
        )

        # 模型整体：MAE = (2+6+4+2)/4 = 3.5, hit = 3/4 = 75.0%
        self.assertAlmostEqual(rep["summary"]["mae_return_pct"], 3.5, places=4)
        self.assertAlmostEqual(rep["summary"]["direction_hit_rate_pct"], 75.0, places=2)

        # 随机游走基准：MAE = (2+4+6+4)/4 = 4.0, hit = 50.0%, excess_hit_rate = +25.0, mae_improvement = +0.5
        self.assertAlmostEqual(rep["benchmark_mae"], 4.0, places=4)
        self.assertAlmostEqual(rep["benchmark_hit_rate"], 50.0, places=2)
        self.assertAlmostEqual(rep["excess_hit_rate"], 25.0, places=2)
        self.assertAlmostEqual(rep["summary"]["mae_improvement_pct"], 0.5, places=4)
        self.assertEqual(rep["benchmarks"]["random_walk"]["zero_sign_hit_rate_pct"], 0.0)

        # 5 日动量基准（仅 A, B, C 3 只样本）：
        # mom_mae = (1+2+7)/3 = 3.3333, mom_hit = 2/3 = 66.67%
        # model 同子集：model_mae = (2+6+4)/3 = 4.0, model_hit = 2/3 = 66.67%
        mom = rep["momentum_benchmark"]
        self.assertEqual(mom["sample_count"], 3)
        self.assertAlmostEqual(mom["mae_return_pct"], 10.0 / 3.0, places=4)
        self.assertAlmostEqual(mom["hit_rate_pct"], 66.67, places=2)
        self.assertAlmostEqual(mom["model_mae_return_pct"], 4.0, places=4)
        self.assertAlmostEqual(mom["model_hit_rate_pct"], 66.67, places=2)
        self.assertAlmostEqual(mom["excess_hit_rate_pct"], 0.0, places=2)
        self.assertAlmostEqual(mom["mae_improvement_pct"], (10.0 / 3.0) - 4.0, places=4)

        # 旧账本（无 T+3/T+5、无 momentum_5d_pct）空值兼容验证
        legacy_path = Path(self._tmp.name) / "legacy.json"
        legacy_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "updated_at": "",
                    "records": {
                        "2026-12-24|600000.SH|holdings": {
                            "target_date": "2026-12-24",
                            "thscode": "600000.SH",
                            "scope": "holdings",
                            "base_close": 10.0,
                            "pred_close": 10.2,
                            "actual_close": 10.1,
                            "actual_return_pct": 1.0,
                            "abs_error_pct": 1.0,
                            "direction_hit": True,
                            "status": "settled",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        legacy_rep = kronos_eval.get_eval_report(path=legacy_path)
        self.assertEqual(legacy_rep["by_horizon"]["T+1"]["settled_count"], 1)
        self.assertEqual(legacy_rep["by_horizon"]["T+3"]["settled_count"], 0)
        self.assertIsNone(legacy_rep["by_horizon"]["T+3"]["mae_return_pct"])
        self.assertEqual(legacy_rep["by_horizon"]["T+5"]["settled_count"], 0)
        self.assertEqual(legacy_rep["momentum_benchmark"]["sample_count"], 0)
        self.assertIsNone(legacy_rep["momentum_benchmark"]["mae_return_pct"])
        self.assertAlmostEqual(legacy_rep["benchmark_mae"], 1.0, places=4)
        self.assertAlmostEqual(legacy_rep["excess_hit_rate"], 50.0, places=2)


if __name__ == "__main__":
    unittest.main()
