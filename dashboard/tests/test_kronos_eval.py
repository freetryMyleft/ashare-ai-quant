"""Kronos 预测准确度跟踪与复盘模块单元测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from dashboard import kronos_eval

SH = timezone(timedelta(hours=8))


def _make_holdings_snapshot(
    items: dict,
    *,
    ran_at: str = "2026-12-28 09:29:14 +0800",
    model: str = "Kronos-small",
    engine: str = "kronos",
) -> dict:
    return {
        "ran_at": ran_at,
        "engine": engine,
        "model": model,
        "items": items,
    }


def _make_stock_entry(
    code: str,
    *,
    target_date: str = "2026-12-28",
    last_date: str = "2026-12-25",
    last_close: float = 10.0,
    pred_close: float = 10.5,
    pred_open: float = 10.1,
    pred_high: float = 10.8,
    pred_low: float = 9.9,
    pred_upper: float | None = 10.7,
    pred_lower: float | None = 10.2,
    model: str = "Kronos-base",
    name: str = "",
) -> dict:
    bar = {
        "date": target_date,
        "open": pred_open,
        "high": pred_high,
        "low": pred_low,
        "close": pred_close,
    }
    if pred_upper is not None:
        bar["upper"] = pred_upper
    if pred_lower is not None:
        bar["lower"] = pred_lower
    entry = {
        "thscode": code,
        "engine": "kronos",
        "model": model,
        "last_date": last_date,
        "last_close": last_close,
        "forecast": [bar],
    }
    if name:
        entry["name"] = name
    return entry


def _make_market_snapshot_list() -> dict:
    return {
        "ran_at": "2026-12-28 09:26:33 +0800",
        "engine": "kronos",
        "model": "Kronos-base",
        "indexes": [
            {
                "code": "000001.SH",
                "name": "上证指数",
                "forecast": _make_stock_entry(
                    "000001.SH",
                    target_date="2026-12-28",
                    last_date="2026-12-25",
                    last_close=3500.0,
                    pred_close=3570.0,
                    pred_upper=3600.0,
                    pred_lower=3520.0,
                ),
                "error": None,
            },
            {
                "code": "399001.SZ",
                "name": "深证成指",
                "forecast": None,
                "error": "拉取失败",
            },
        ],
    }


def _make_market_snapshot_dict() -> dict:
    return {
        "ran_at": "2026-12-28 09:26:33 +0800",
        "engine": "kronos",
        "model": "Kronos-base",
        "indexes": {
            "399006.SZ": {
                "name": "创业板指",
                "forecast": _make_stock_entry(
                    "399006.SZ",
                    target_date="2026-12-28",
                    last_date="2026-12-25",
                    last_close=2000.0,
                    pred_close=1960.0,
                    pred_upper=1990.0,
                    pred_lower=1930.0,
                ),
            }
        },
    }


class TestKronosEval(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ledger_path = self.tmp_dir / "kronos_eval_ledger.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_record_batch_and_settled_idempotency(self) -> None:
        snap = _make_holdings_snapshot(
            {
                "600000.SH": _make_stock_entry(
                    "600000.SH",
                    target_date="2026-12-28",
                    last_close=10.0,
                    pred_close=10.5,
                    name="浦发银行",
                )
            }
        )
        added = kronos_eval.record_batch_snapshot(snap, path=self.ledger_path)
        self.assertEqual(added, 1)

        # 重复归档完全一致的数据应返回 0
        self.assertEqual(kronos_eval.record_batch_snapshot(snap, path=self.ledger_path), 0)

        # 收盘后结算
        report = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=lambda code, d: 10.2,
            now=datetime(2026, 12, 28, 15, 30, tzinfo=SH),
            path=self.ledger_path,
        )
        self.assertEqual(report["summary"]["settled_count"], 1)
        rec = report["records"][0]
        self.assertEqual(rec["status"], "settled")
        self.assertEqual(rec["actual_close"], 10.2)
        self.assertEqual(rec["price_source"], "history")
        self.assertTrue(rec["settled_at"])

        # 再次归档同一 target_date 但不同 pred_close，不应覆盖已结算记录
        altered = _make_holdings_snapshot(
            {
                "600000.SH": _make_stock_entry(
                    "600000.SH",
                    target_date="2026-12-28",
                    last_close=10.0,
                    pred_close=12.0,
                    name="浦发银行",
                )
            }
        )
        self.assertEqual(kronos_eval.record_batch_snapshot(altered, path=self.ledger_path), 0)
        after = kronos_eval.get_eval_report(path=self.ledger_path)
        self.assertEqual(after["records"][0]["pred_close"], 10.5)
        self.assertEqual(after["records"][0]["actual_close"], 10.2)
        self.assertEqual(after["records"][0]["status"], "settled")

    def test_record_market_snapshot_list_and_dict_compat(self) -> None:
        self.assertEqual(
            kronos_eval.record_market_snapshot(_make_market_snapshot_list(), path=self.ledger_path),
            1,
        )
        self.assertEqual(
            kronos_eval.record_market_snapshot(_make_market_snapshot_dict(), path=self.ledger_path),
            1,
        )
        report = kronos_eval.get_eval_report(scope="market", path=self.ledger_path)
        self.assertEqual(report["summary"]["total"], 2)
        codes = {r["thscode"]: r["name"] for r in report["records"]}
        self.assertEqual(codes, {"000001.SH": "上证指数", "399006.SZ": "创业板指"})

    def test_seed_from_latest_snapshots_idempotent(self) -> None:
        h_path = self.tmp_dir / "kronos_latest.json"
        m_path = self.tmp_dir / "kronos_market_latest.json"
        h_path.write_text(
            json.dumps(
                _make_holdings_snapshot({"000002.SZ": _make_stock_entry("000002.SZ")}),
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        m_path.write_text(
            json.dumps(_make_market_snapshot_list(), ensure_ascii=False),
            encoding="utf-8",
        )
        self.assertEqual(
            kronos_eval.seed_from_latest_snapshots(h_path, m_path, path=self.ledger_path),
            2,
        )
        self.assertEqual(
            kronos_eval.seed_from_latest_snapshots(h_path, m_path, path=self.ledger_path),
            0,
        )

    def test_status_transitions_intraday_settled_pending(self) -> None:
        snap = _make_holdings_snapshot(
            {
                "000001.SZ": _make_stock_entry("000001.SZ", target_date="2026-12-28", last_close=10.0, pred_close=10.5),
                "000002.SZ": _make_stock_entry("000002.SZ", target_date="2026-12-29", last_close=10.0, pred_close=10.3),
            }
        )
        kronos_eval.record_batch_snapshot(snap, path=self.ledger_path)

        # 盘中 10:30：2026-12-28 为 intraday，2026-12-29 保持 pending
        mid_report = kronos_eval.reconcile_predictions(
            quote_fetcher=lambda codes: {"000001.SZ": {"last_price": 10.3}},
            history_fetcher=lambda code, d: 99.0,  # 盘中不应调用 history 结算
            now=datetime(2026, 12, 28, 10, 30, tzinfo=SH),
            path=self.ledger_path,
        )
        by_code = {r["thscode"]: r for r in mid_report["records"]}
        self.assertEqual(by_code["000001.SZ"]["status"], "intraday")
        self.assertEqual(by_code["000001.SZ"]["actual_close"], 10.3)
        self.assertEqual(by_code["000001.SZ"]["price_source"], "quote")
        self.assertEqual(by_code["000001.SZ"]["settled_at"], "")
        self.assertEqual(by_code["000002.SZ"]["status"], "pending")
        self.assertEqual(mid_report["summary"]["settled_count"], 0)
        self.assertEqual(mid_report["intraday_summary"]["intraday_count"], 1)
        self.assertAlmostEqual(mid_report["intraday_summary"]["mae_return_pct"], 2.0, places=4)
        self.assertAlmostEqual(mid_report["intraday_summary"]["bias_return_pct"], -2.0, places=4)

        # 重复归档同一预测不应把 intraday 冲回 pending
        self.assertEqual(kronos_eval.record_batch_snapshot(snap, path=self.ledger_path), 0)
        self.assertEqual(
            {r["thscode"]: r for r in kronos_eval.get_eval_report(path=self.ledger_path)["records"]}["000001.SZ"]["status"],
            "intraday",
        )

        # 收盘后 15:05：2026-12-28 升级为 settled，2026-12-29 仍 pending
        close_report = kronos_eval.reconcile_predictions(
            quote_fetcher=lambda codes: {"000001.SZ": {"last_price": 10.4}},
            history_fetcher=lambda code, d: 10.6 if (code, d) == ("000001.SZ", "2026-12-28") else None,
            now=datetime(2026, 12, 28, 15, 5, tzinfo=SH),
            path=self.ledger_path,
        )
        by_code = {r["thscode"]: r for r in close_report["records"]}
        self.assertEqual(by_code["000001.SZ"]["status"], "settled")
        self.assertEqual(by_code["000001.SZ"]["actual_close"], 10.6)
        self.assertEqual(by_code["000001.SZ"]["price_source"], "history")
        self.assertEqual(by_code["000002.SZ"]["status"], "pending")

    def test_history_priority_and_quote_fallback_and_force(self) -> None:
        snap = _make_holdings_snapshot(
            {
                "600001.SH": _make_stock_entry("600001.SH", target_date="2026-12-25", last_close=10.0, pred_close=10.5),
                "600002.SH": _make_stock_entry("600002.SH", target_date="2026-12-25", last_close=20.0, pred_close=19.0),
            }
        )
        kronos_eval.record_batch_snapshot(snap, path=self.ledger_path)

        called_quote_codes: list[list[str]] = []

        def fake_history(code: str, target_date: str) -> float | None:
            if code == "600001.SH":
                return 10.4
            return None

        def fake_quote(codes: list[str]) -> dict:
            called_quote_codes.append(list(codes))
            return {"600002.SH": {"last_price": 19.6}, "600001.SH": {"last_price": 11.9}}

        report = kronos_eval.reconcile_predictions(
            quote_fetcher=fake_quote,
            history_fetcher=fake_history,
            now=datetime(2026, 12, 28, 10, 0, tzinfo=SH),
            path=self.ledger_path,
        )
        self.assertEqual(called_quote_codes, [["600002.SH"]])
        by_code = {r["thscode"]: r for r in report["records"]}
        self.assertEqual(by_code["600001.SH"]["actual_close"], 10.4)
        self.assertEqual(by_code["600001.SH"]["price_source"], "history")
        self.assertEqual(by_code["600002.SH"]["actual_close"], 19.6)
        self.assertEqual(by_code["600002.SH"]["price_source"], "quote")

        # 默认不再重算已结算记录；force=True 时重新核对
        kronos_eval.reconcile_predictions(
            quote_fetcher=lambda codes: {},
            history_fetcher=lambda code, d: 10.8 if code == "600001.SH" else None,
            now=datetime(2026, 12, 28, 10, 5, tzinfo=SH),
            force=False,
            path=self.ledger_path,
        )
        self.assertEqual(
            {r["thscode"]: r for r in kronos_eval.get_eval_report(path=self.ledger_path)["records"]}["600001.SH"]["actual_close"],
            10.4,
        )
        kronos_eval.reconcile_predictions(
            quote_fetcher=lambda codes: {},
            history_fetcher=lambda code, d: 10.8 if code == "600001.SH" else None,
            now=datetime(2026, 12, 28, 10, 5, tzinfo=SH),
            force=True,
            path=self.ledger_path,
        )
        self.assertEqual(
            {r["thscode"]: r for r in kronos_eval.get_eval_report(path=self.ledger_path)["records"]}["600001.SH"]["actual_close"],
            10.8,
        )

    def test_math_accuracy_and_band_fallback(self) -> None:
        # 3 只标的：
        # A: base=100, pred=105 (+5%), actual=103 (+3%), upper/lower=[102,107]
        #    diff=-2%, abs=2%, dir=True, in_band=True
        # B: base=100, pred=104 (+4%), actual=98 (-2%), upper/lower=None, high/low=[99,106]
        #    diff=-6%, abs=6%, dir=False, in_band=False
        # C: base=100, pred=100 (0%), actual=100 (0%), upper/lower=[99,101]
        #    diff=0%, abs=0%, dir=True, in_band=True
        snap = _make_holdings_snapshot(
            {
                "A.SH": _make_stock_entry(
                    "A.SH",
                    target_date="2026-12-25",
                    last_close=100.0,
                    pred_close=105.0,
                    pred_upper=107.0,
                    pred_lower=102.0,
                ),
                "B.SH": _make_stock_entry(
                    "B.SH",
                    target_date="2026-12-25",
                    last_close=100.0,
                    pred_close=104.0,
                    pred_high=106.0,
                    pred_low=99.0,
                    pred_upper=None,
                    pred_lower=None,
                ),
                "C.SH": _make_stock_entry(
                    "C.SH",
                    target_date="2026-12-25",
                    last_close=100.0,
                    pred_close=100.0,
                    pred_upper=101.0,
                    pred_lower=99.0,
                ),
            }
        )
        kronos_eval.record_batch_snapshot(snap, path=self.ledger_path)
        actuals = {"A.SH": 103.0, "B.SH": 98.0, "C.SH": 100.0}
        report = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=lambda code, d: actuals[code],
            now=datetime(2026, 12, 28, 10, 0, tzinfo=SH),
            path=self.ledger_path,
        )

        # 排序：abs_error_pct 倒序 -> B (6), A (2), C (0)
        self.assertEqual([r["thscode"] for r in report["records"]], ["B.SH", "A.SH", "C.SH"])
        by_code = {r["thscode"]: r for r in report["records"]}

        self.assertAlmostEqual(by_code["A.SH"]["pred_return_pct"], 5.0, places=4)
        self.assertAlmostEqual(by_code["A.SH"]["actual_return_pct"], 3.0, places=4)
        self.assertAlmostEqual(by_code["A.SH"]["price_diff"], -2.0, places=4)
        self.assertAlmostEqual(by_code["A.SH"]["return_diff_pct"], -2.0, places=4)
        self.assertAlmostEqual(by_code["A.SH"]["abs_error_pct"], 2.0, places=4)
        self.assertTrue(by_code["A.SH"]["direction_hit"])
        self.assertTrue(by_code["A.SH"]["in_band"])

        self.assertFalse(by_code["B.SH"]["direction_hit"])
        self.assertFalse(by_code["B.SH"]["in_band"])

        self.assertTrue(by_code["C.SH"]["direction_hit"])
        self.assertTrue(by_code["C.SH"]["in_band"])

        summary = report["summary"]
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["settled_count"], 3)
        self.assertAlmostEqual(summary["direction_hit_rate_pct"], 66.67, places=2)
        self.assertAlmostEqual(summary["in_band_rate_pct"], 66.67, places=2)
        self.assertAlmostEqual(summary["mae_return_pct"], 8.0 / 3.0, places=4)
        self.assertAlmostEqual(summary["bias_return_pct"], -8.0 / 3.0, places=4)

        # 检查核心字段完备性
        expected_fields = {
            "target_date", "pred_date", "thscode", "name", "scope", "model", "engine",
            "base_close", "pred_close", "pred_open", "pred_high", "pred_low",
            "pred_upper", "pred_lower", "pred_return_pct", "actual_close",
            "actual_return_pct", "price_diff", "return_diff_pct", "abs_error_pct",
            "direction_hit", "in_band", "status", "price_source", "recorded_at", "settled_at",
        }
        self.assertTrue(expected_fields.issubset(set(by_code["A.SH"].keys())))

    def test_filters_by_scope_and_target_date(self) -> None:
        kronos_eval.record_batch_snapshot(
            _make_holdings_snapshot(
                {
                    "600000.SH": _make_stock_entry("600000.SH", target_date="2026-12-25"),
                    "600001.SH": _make_stock_entry("600001.SH", target_date="2026-12-28"),
                }
            ),
            path=self.ledger_path,
        )
        kronos_eval.record_market_snapshot(_make_market_snapshot_list(), path=self.ledger_path)

        full = kronos_eval.get_eval_report(path=self.ledger_path)
        self.assertEqual(full["available_dates"], ["2026-12-28", "2026-12-25"])
        self.assertEqual(full["summary"]["total"], 3)
        self.assertEqual(set(full["by_scope"].keys()), {"holdings", "market"})
        self.assertEqual(len(full["by_date"]), 2)

        market_only = kronos_eval.get_eval_report(scope="market", path=self.ledger_path)
        self.assertEqual(market_only["summary"]["total"], 1)
        self.assertEqual(market_only["records"][0]["scope"], "market")

        day_only = kronos_eval.get_eval_report(target_date="2026-12-25", path=self.ledger_path)
        self.assertEqual(day_only["summary"]["total"], 1)
        self.assertEqual(day_only["records"][0]["thscode"], "600000.SH")
        self.assertEqual(day_only["available_dates"], ["2026-12-28", "2026-12-25"])

        both = kronos_eval.get_eval_report(
            scope="holdings",
            target_date="2026-12-28",
            path=self.ledger_path,
        )
        self.assertEqual(both["summary"]["total"], 1)
        self.assertEqual(both["records"][0]["thscode"], "600001.SH")

    def test_empty_ledger_and_direct_import(self) -> None:
        empty = kronos_eval.get_eval_report(path=self.ledger_path)
        self.assertEqual(empty["summary"]["total"], 0)
        self.assertIsNone(empty["summary"]["mae_return_pct"])
        self.assertIsNone(empty["summary"]["bias_return_pct"])
        self.assertEqual(empty["records"], [])

        # 验证非包模式直接导入同样可用
        import kronos_eval as direct_mod

        self.assertTrue(callable(direct_mod.get_eval_report))
        self.assertEqual(direct_mod.DEFAULT_LEDGER_PATH, kronos_eval.DEFAULT_LEDGER_PATH)

    def test_calibration_cold_start_and_active_correction(self) -> None:
        # 仅 2 条已结算 -> cold_start，不改变预测价
        for i, day in enumerate(("2026-12-21", "2026-12-22")):
            kronos_eval.record_batch_snapshot(
                _make_holdings_snapshot(
                    {
                        "600000.SH": _make_stock_entry(
                            "600000.SH",
                            target_date=day,
                            last_date="2026-12-20",
                            last_close=100.0,
                            pred_close=102.0,
                            pred_upper=103.0,
                            pred_lower=101.0,
                        )
                    }
                ),
                path=self.ledger_path,
            )
            kronos_eval.reconcile_predictions(
                quote_fetcher=None,
                history_fetcher=lambda code, d: 99.0,
                now=datetime(2026, 12, 23, 10, 0, tzinfo=SH),
                path=self.ledger_path,
            )

        cold = kronos_eval.compute_calibration_profile(scope="holdings", path=self.ledger_path)
        self.assertFalse(cold["active"])
        self.assertEqual(cold["trust_level"], "cold_start")
        self.assertEqual(cold["settled_count"], 2)

        sample_forecast = {
            "thscode": "600000.SH",
            "last_date": "2026-12-25",
            "last_close": 100.0,
            "summary": {
                "pred_close": 102.0,
                "expected_return_pct": 2.0,
                "max_upside_pct": 3.0,
                "max_downside_pct": 1.0,
                "up_prob_pct": 80.0,
                "direction": "偏多",
            },
            "plan": {
                "defense_price": 98.0,
                "defense_pct": -2.0,
                "stop_loss_price": 95.0,
                "stop_loss_pct": -5.0,
                "take_profit_price": 105.0,
                "take_profit_pct": 5.0,
                "risk_reward_ratio": 1.0,
                "action_label": "持有待涨 / 上移防守",
            },
            "forecast": [
                {
                    "date": "2026-12-28",
                    "open": 100.5,
                    "high": 102.8,
                    "low": 100.2,
                    "close": 102.0,
                    "upper": 103.0,
                    "lower": 101.0,
                }
            ],
        }
        unchanged = kronos_eval.apply_calibration(sample_forecast, scope="holdings", path=self.ledger_path)
        self.assertEqual(unchanged["forecast"][0]["close"], 102.0)
        self.assertEqual(unchanged["raw_summary"]["pred_close"], 102.0)

        # 补足到连续 5 天模型高估 +3%（actual=-1%, pred=+2%）
        for day in ("2026-12-23", "2026-12-24", "2026-12-25"):
            kronos_eval.record_batch_snapshot(
                _make_holdings_snapshot(
                    {
                        "600000.SH": _make_stock_entry(
                            "600000.SH",
                            target_date=day,
                            last_date="2026-12-22",
                            last_close=100.0,
                            pred_close=102.0,
                            pred_upper=103.0,
                            pred_lower=101.0,
                        )
                    }
                ),
                path=self.ledger_path,
            )
            kronos_eval.reconcile_predictions(
                quote_fetcher=None,
                history_fetcher=lambda code, d: 99.0,
                now=datetime(2026, 12, 26, 10, 0, tzinfo=SH),
                path=self.ledger_path,
            )

        prof = kronos_eval.compute_calibration_profile(scope="holdings", path=self.ledger_path)
        self.assertTrue(prof["active"])
        self.assertEqual(prof["settled_count"], 5)
        self.assertEqual(prof["trust_level"], "low_confidence")
        self.assertLess(prof["bias_correction_pct"], -1.5)
        self.assertGreater(prof["band_scale"], 1.5)
        self.assertLess(prof["trust_score"], 30.0)

        calibrated = kronos_eval.apply_calibration(sample_forecast, scope="holdings", path=self.ledger_path)
        raw_err = abs(99.0 - sample_forecast["forecast"][0]["close"])
        cal_close = calibrated["forecast"][0]["close"]
        cal_err = abs(99.0 - cal_close)
        self.assertLess(cal_err, raw_err)

        bar = calibrated["forecast"][0]
        self.assertLessEqual(bar["low"], bar["close"])
        self.assertLessEqual(bar["close"], bar["high"])
        self.assertGreater(bar["upper"] - bar["lower"], 2.0)  # 原区间宽度 2.0，应明显放大
        self.assertTrue(calibrated["plan"]["action_label"].startswith("低置信降权 · "))
        self.assertEqual(calibrated["raw_summary"]["pred_close"], 102.0)

        # 幂等保护：重复调用 apply_calibration 不应二次叠加偏移
        calibrated_twice = kronos_eval.apply_calibration(calibrated, scope="holdings", path=self.ledger_path)
        self.assertEqual(calibrated_twice["forecast"][0]["close"], cal_close)

        # 归档纠偏后预测并在收盘后核对，应产出 calibrated_mae_return_pct 且显著小于原始误差
        cal_entry = dict(calibrated)
        cal_entry["forecast"] = [dict(bar, date="2026-12-28")]
        cal_entry["raw_forecast"] = [dict(sample_forecast["forecast"][0], date="2026-12-28")]
        kronos_eval.record_batch_snapshot(
            _make_holdings_snapshot({"600000.SH": cal_entry}),
            path=self.ledger_path,
        )
        rep = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=lambda code, d: 99.0 if d == "2026-12-28" else None,
            now=datetime(2026, 12, 28, 15, 30, tzinfo=SH),
            path=self.ledger_path,
        )
        self.assertIn("calibration", rep)
        self.assertEqual(set(rep["calibration"].keys()), {"all", "market", "holdings"})
        self.assertIsNotNone(rep["summary"]["calibrated_mae_return_pct"])
        self.assertLess(rep["summary"]["calibrated_mae_return_pct"], 3.0)

    def test_calibration_stock_scope_blend(self) -> None:
        # A 股连续 3 天高估 -4pp，B 股 3 天低估 +2pp -> 融合时 A 股 bias 应比 scope overall 更负
        for day in ("2026-12-21", "2026-12-22", "2026-12-23"):
            kronos_eval.record_batch_snapshot(
                _make_holdings_snapshot(
                    {
                        "A.SH": _make_stock_entry("A.SH", target_date=day, last_close=100.0, pred_close=102.0),
                        "B.SH": _make_stock_entry("B.SH", target_date=day, last_close=100.0, pred_close=100.0),
                    }
                ),
                path=self.ledger_path,
            )
            kronos_eval.reconcile_predictions(
                quote_fetcher=None,
                history_fetcher=lambda code, d: 98.0 if code == "A.SH" else 102.0,
                now=datetime(2026, 12, 24, 10, 0, tzinfo=SH),
                path=self.ledger_path,
            )
        p_scope = kronos_eval.compute_calibration_profile(scope="holdings", path=self.ledger_path)
        p_a = kronos_eval.compute_calibration_profile(scope="holdings", thscode="A.SH", path=self.ledger_path)
        p_b = kronos_eval.compute_calibration_profile(scope="holdings", thscode="B.SH", path=self.ledger_path)
        self.assertTrue(p_a["blended_stock"])
        self.assertTrue(p_b["blended_stock"])
        self.assertLess(p_a["bias_correction_pct"], p_scope["bias_correction_pct"])
        self.assertGreater(p_b["bias_correction_pct"], p_scope["bias_correction_pct"])


if __name__ == "__main__":
    unittest.main()
