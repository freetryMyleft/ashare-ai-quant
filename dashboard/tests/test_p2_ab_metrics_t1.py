#!/usr/bin/env python3
"""Phase 2C 单元测试：T-P2-02 A/B 对照落盘追踪、T-P2-04 R/MAE 统计与复权核对、T-P2-06 T+1 日历化。"""

from __future__ import annotations

import gzip
import importlib.util
import json
import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import ai_book_advisor as advisor  # noqa: E402
import daily_picks as picks  # noqa: E402
import perf_metrics  # noqa: E402
import pick_feed as feed  # noqa: E402
import pick_tracking  # noqa: E402
import sim_portfolio as sim  # noqa: E402

SH_TZ = timezone(timedelta(hours=8))


def _load_adjust_script():
    script_path = REPO_ROOT / "scripts" / "check_adjust_consistency.py"
    spec = importlib.util.spec_from_file_location("check_adjust_consistency", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ms(day_str: str) -> int:
    return int(datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=SH_TZ).timestamp() * 1000)


def _bar(day_str: str, o: float, h: float, l: float, c: float, v: float = 1000.0) -> dict:
    return {
        "date_ms": _ms(day_str),
        "open_price": o,
        "high_price": h,
        "low_price": l,
        "close_price": c,
        "volume": v,
    }


def _pool_item(code: str, score: float, price: float = 10.0) -> dict:
    return {
        "code": code,
        "name": f"股票{code[:3]}",
        "strategy": "pullback",
        "sector_name": "半导体",
        "sector_score": 75.0,
        "tech_score": score - 2.0,
        "score": score,
        "price": price,
        "entry": round(price * 1.01, 2),
        "stop": round(price * 0.95, 2),
        "target": round(price * 1.12, 2),
        "reason": "回撤4.0%，均量的0.52倍",
        "timing": "次日站稳触发位",
        "invalidation": "跌破止损位",
        "graph": {
            "mode": "local",
            "books": 23,
            "evidence": [{"book": "《笑傲牛熊》", "locator": "L1", "point": "上升趋势缩量回踩"}],
        },
    }


class TestTP202AbControlAndTracking(unittest.TestCase):
    def test_build_ab_control_snapshot_preserves_quant_top5_and_eliminated(self) -> None:
        pool = [
            _pool_item("000001.SZ", 95.0, 10.0),
            _pool_item("000002.SZ", 93.0, 12.0),
            _pool_item("000003.SZ", 91.0, 15.0),
            _pool_item("000004.SZ", 89.0, 20.0),
            _pool_item("000005.SZ", 87.0, 8.0),
            _pool_item("000006.SZ", 85.0, 30.0),
        ]
        # 模拟 AI 保留 000001、000003、000006（淘汰量化 Top5 中的 000002、000004、000005）
        selected = [dict(pool[5], ai_review={"ai_score": 96.0}), dict(pool[0], ai_review={"ai_score": 92.0}), dict(pool[2], ai_review={"ai_score": 90.0})]
        snap = advisor.build_ab_control_snapshot(pool, selected, max_items=5)

        self.assertEqual(snap["pool_size"], 6)
        self.assertEqual(
            snap["quant_top5_codes"],
            ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ", "000005.SZ"],
        )
        self.assertEqual(snap["selected_codes"], ["000006.SZ", "000001.SZ", "000003.SZ"])
        self.assertEqual(snap["eliminated_codes"], ["000002.SZ", "000004.SZ", "000005.SZ"])
        self.assertEqual(snap["overlap_count"], 2)
        self.assertEqual(len(snap["quant_top5_control"]), 5)
        self.assertEqual(len(snap["eliminated_control"]), 3)
        self.assertEqual(snap["selected"][0]["ai_score"], 96.0)
        self.assertEqual(snap["quant_top5_control"][1]["price"], 12.0)
        self.assertTrue(snap["quant_top5_control"][1]["eliminated_by_ai"])
        self.assertFalse(snap["quant_top5_control"][0]["eliminated_by_ai"])

    def test_daily_picks_generate_persists_ab_control_sidecar(self) -> None:
        real_days = [(f"202610{i:02d}" if i <= 31 else f"202611{i-31:02d}", i) for i in range(1, 62)]
        codes = [f"60000{i}.SH" for i in range(1, 8)]
        real_bars = [_bar("2026-10-01", 10, 11, 9, 10) for _ in real_days]
        for idx, (_, ms_val) in enumerate(real_days):
            real_bars[idx] = dict(real_bars[idx], date_ms=ms_val)

        scores = {c: 96.0 - i * 2.0 for i, c in enumerate(codes)}
        ai_selected_codes = ["600001.SH", "600004.SH", "600007.SH"]

        def fake_ai_review(pool_items, max_items=5):
            chosen = [dict(x, ai_review={"ai_score": 90.0}) for x in pool_items if x["code"] in ai_selected_codes]
            return chosen, {"mode": "neon", "used_model": True, "pool_size": len(pool_items), "selected_count": len(chosen)}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(feed, "CACHE", Path(tmp)):
            with (
                mock.patch.object(feed, "universe", return_value={c: f"股{i}" for i, c in enumerate(codes)}),
                mock.patch.object(feed, "stream", return_value=[(codes, {c: real_bars for c in codes})]),
                mock.patch.object(
                    picks.pick_strategy,
                    "evaluate",
                    side_effect=lambda c, n, *_: dict(
                        code=c,
                        name=n,
                        strategy="pullback",
                        price=10.0,
                        entry=10.1,
                        stop=9.5,
                        target=11.2,
                        score=scores[c],
                        reason="回撤3.0%，均量的0.50倍",
                        timing="",
                        invalidation="",
                    ),
                ),
                mock.patch.object(
                    picks.pick_graph,
                    "query_graph",
                    return_value={"mode": "local", "books": 23, "evidence": []},
                ),
                mock.patch.object(
                    picks.pick_sectors,
                    "build_sector_snapshot",
                    return_value={"ranked_sectors": [], "stock_to_sector": {}, "mapped": 0, "expected": 0},
                ),
                mock.patch.object(
                    picks.pick_sectors,
                    "fetch_extra_signals",
                    return_value={},
                ),
                mock.patch.object(
                    picks.ai_book_advisor,
                    "review_and_select_picks",
                    side_effect=fake_ai_review,
                ),
            ):
                report = picks.generate(real_days, lambda **kw: None, force=True)
                self.assertEqual([i["code"] for i in report["items"]], ai_selected_codes)
                self.assertEqual(
                    [i["code"] for i in report["quant_top5_control"]],
                    codes[:5],
                )
                self.assertEqual(
                    report["ai_ab_control"]["eliminated_codes"],
                    ["600002.SH", "600003.SH", "600005.SH"],
                )
                # 验证确实写入 report.json
                saved = json.loads((Path(tmp) / real_days[-1][0] / "report.json").read_text(encoding="utf-8"))
                self.assertEqual(len(saved["quant_top5_control"]), 5)
                self.assertEqual(saved["ai_ab_control"]["overlap_count"], 2)

    def test_pick_tracking_ab_same_rules_and_legacy_report_safe(self) -> None:
        cal_days = [
            "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07",
            "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14",
            "2026-12-15",
        ]
        cal_ms = [_ms(d) for d in cal_days]
        # 2026-12-01 盘后发布；第 5 日=12-08，第 10 日=12-15（保证 high >= max(open, close)）
        bars_win = [
            _bar(d, 100.0, 112.0, 99.0, 110.0) if d == "2026-12-08"
            else (_bar(d, 100.0, 122.0, 99.0, 120.0) if d == "2026-12-15" else _bar(d, 100.0, 112.0, 99.0, 102.0))
            for d in cal_days[1:]
        ]
        bars_lose = [_bar(d, 100.0, 101.0, 90.0, 95.0 if d == "2026-12-08" else (90.0 if d == "2026-12-15" else 98.0)) for d in cal_days[1:]]
        histories = {"A.SH": bars_win, "B.SZ": bars_lose}

        sel_records = [
            {
                "id": "sel-1",
                "as_of": "2026-12-01",
                "created_at": "2026-12-01T16:30:00+08:00",
                "item": _pool_item("A.SH", 90.0, 100.0),
            }
        ]
        report = {
            "as_of": "2026-12-01 收盘",
            "as_of_date": "2026-12-01",
            "published_at": "2026-12-01T16:30:00+08:00",
            "quant_top5_control": [
                dict(_pool_item("A.SH", 95.0, 100.0), rank=1, eliminated_by_ai=False),
                dict(_pool_item("B.SZ", 93.0, 100.0), rank=2, eliminated_by_ai=True),
            ],
        }
        ab = pick_tracking.track_ab(sel_records, report, histories, cal_ms, round_trip_fee_pct=0.0)
        self.assertTrue(ab["available"])
        self.assertEqual(ab["selected_count"], 1)
        self.assertEqual(ab["control_count"], 2)
        self.assertEqual(ab["eliminated_count"], 1)
        # 验证入选组与对照组对同一标的 A.SH 的 5/10 日收益与状态完全一致
        sel_a = ab["selected_tracked"][0]
        ctrl_a = next(r for r in ab["control_tracked"] if r["item"]["code"] == "A.SH")
        self.assertEqual(sel_a["returns"], ctrl_a["returns"])
        self.assertEqual(sel_a["status"], ctrl_a["status"])
        self.assertEqual(sel_a["mfe"], ctrl_a["mfe"])
        self.assertEqual(sel_a["mae"], ctrl_a["mae"])

        by_h = {row["horizon"]: row for row in ab["comparison"]}
        self.assertEqual(by_h[5]["selected"]["avg_net_return_pct"], 10.0)
        self.assertEqual(by_h[5]["control"]["avg_net_return_pct"], 2.5)
        self.assertEqual(by_h[5]["eliminated"]["avg_net_return_pct"], -5.0)
        self.assertEqual(by_h[5]["avg_return_diff_pct"], 7.5)
        self.assertEqual(by_h[10]["selected"]["avg_net_return_pct"], 20.0)
        self.assertEqual(by_h[10]["control"]["avg_net_return_pct"], 5.0)
        self.assertEqual(by_h[10]["avg_return_diff_pct"], 15.0)

        # 兼容旧日报缺对照字段时安全为空
        legacy = {"as_of": "2026-12-01 收盘", "items": []}
        ab_legacy = pick_tracking.track_ab(sel_records, legacy, histories, cal_ms)
        self.assertFalse(ab_legacy["available"])
        self.assertEqual(ab_legacy["control_tracked"], [])
        self.assertEqual(ab_legacy["control_count"], 0)
        self.assertIsNone(ab_legacy["comparison"][0]["avg_return_diff_pct"])
        self.assertFalse(ab_legacy["comparison"][0]["available"])


class TestTP204RMultipleMaeAndAdjustScript(unittest.TestCase):
    def test_perf_metrics_r_multiple_and_mae_r_exact_and_missing_safe(self) -> None:
        trades = [
            # 盈利单 1：入 10，止损 9（risk=1），出 12 -> +2.0R；最低 9.5 -> MAE_R=0.5
            {"side": "sell", "code": "A.SH", "date": "2026-12-02", "entry_price": 10.0, "exit_price": 12.0, "stop_price": 9.0, "min_price": 9.5, "realized_pnl": 2000.0},
            # 盈利单 2：入 20，initial_risk=2，出 26 -> +3.0R；最低 19.6 -> MAE_R=0.2
            {"side": "sell", "code": "B.SZ", "date": "2026-12-03", "entry_price": 20.0, "exit_price": 26.0, "initial_risk": 2.0, "min_price": 19.6, "realized_pnl": 3000.0},
            # 盈利单 3（顺势无回撤）：入 10，stop=8（risk=2），出 12 -> +1.0R；最低 10.1 -> MAE_R=0.0
            {"side": "sell", "code": "C.SH", "date": "2026-12-04", "entry_price": 10.0, "exit_price": 12.0, "stop": 8.0, "min_price": 10.1, "realized_pnl": 1000.0},
            # 亏损单：入 10，stop=9（risk=1），出 8.5 -> -1.5R；最低 8.4 -> mae_r=1.6 但不计入盈利单 MAE 统计
            {"side": "sell", "code": "D.SZ", "date": "2026-12-05", "entry_price": 10.0, "exit_price": 8.5, "stop_price": 9.0, "min_price": 8.4, "realized_pnl": -1500.0},
            # 旧流水：缺 stop / initial_risk / min_price -> 安全跳过返回 None
            {"side": "sell", "code": "OLD.SH", "date": "2026-12-06", "realized_pnl": 500.0},
            # 买入流水：不计入已平仓 R/MAE
            {"side": "buy", "code": "A.SH", "date": "2026-12-01", "price": 10.0},
        ]
        nav = [
            {"date": "2026-12-01", "equity": 100000.0},
            {"date": "2026-12-03", "equity": 105000.0},
            {"date": "2026-12-06", "equity": 104500.0},
        ]
        rep = perf_metrics.compute_performance_report(nav, trades=trades)

        self.assertEqual(rep["r_sample_count"], 4)
        self.assertEqual(rep["win_r_count"], 3)
        self.assertEqual(rep["loss_r_count"], 1)
        # (2.0 + 3.0 + 1.0 - 1.5) / 4 = 1.125
        self.assertEqual(rep["avg_r"], 1.125)
        self.assertEqual(rep["win_r_quantiles"], {"p25": 1.5, "p50": 2.0, "p75": 2.5})
        self.assertEqual(rep["loss_r_quantiles"], {"p25": -1.5, "p50": -1.5, "p75": -1.5})
        # 盈利单 MAE_R 为 [0.0, 0.2, 0.5] -> median=0.2, p75=0.35, max=0.5
        self.assertEqual(rep["win_mae_r_count"], 3)
        self.assertEqual(rep["win_mae_r_median"], 0.2)
        self.assertEqual(rep["win_mae_r_p75"], 0.35)
        self.assertEqual(rep["win_mae_r_max"], 0.5)

        per_trade = {m["code"]: m for m in rep["trade_r_metrics"]}
        self.assertEqual(per_trade["A.SH"]["r_multiple"], 2.0)
        self.assertEqual(per_trade["A.SH"]["mae_r"], 0.5)
        self.assertEqual(per_trade["D.SZ"]["r_multiple"], -1.5)
        self.assertEqual(per_trade["D.SZ"]["mae_r"], 1.6)
        self.assertIsNone(per_trade["OLD.SH"]["r_multiple"])
        self.assertIsNone(per_trade["OLD.SH"]["mae_r"])
        self.assertIsNone(per_trade["OLD.SH"]["initial_risk"])

        for k in ("avg_r", "win_mae_r_median", "win_mae_r_max"):
            self.assertTrue(math.isfinite(rep[k]))

        # 全旧流水无 stop/min_price -> 全部返回 None，不报错
        legacy_rep = perf_metrics.compute_performance_report(
            nav, trades=[{"side": "sell", "realized_pnl": 100.0}]
        )
        self.assertEqual(legacy_rep["r_sample_count"], 0)
        self.assertIsNone(legacy_rep["avg_r"])
        self.assertIsNone(legacy_rep["win_mae_r_median"])
        self.assertIsNone(legacy_rep["win_mae_r_max"])

    def test_check_adjust_consistency_fixture_detects_mismatch_and_constant_scale(self) -> None:
        mod = _load_adjust_script()
        fixture = {
            "symbols": {
                # 基准日不同但比例恒定（1.25x）-> 收益率完全一致，应判 ok
                "600519.SH": {
                    "ths": {"2025-05-06": 100.0, "2025-05-07": 102.0, "2025-05-08": 104.04},
                    "baostock": {"2025-05-06": 125.0, "2025-05-07": 127.5, "2025-05-08": 130.05},
                },
                # 除权日漏复权导致收益率跳变 -> 应准确判 mismatch
                "000001.SZ": {
                    "ths": {"2025-05-06": 10.0, "2025-05-07": 10.0, "2025-05-08": 10.2},
                    "baostock": {"2025-05-06": 10.0, "2025-05-07": 5.0, "2025-05-08": 5.1},
                },
                # 仅单源 -> single_source
                "830001.BJ": {
                    "bj_factor": {"2025-05-06": 8.0, "2025-05-07": 8.2},
                },
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "fixture.json"
            fp.write_text(json.dumps(fixture), encoding="utf-8")
            report = mod.check_consistency_from_fixture(fp, threshold_pct=0.5)
            self.assertEqual(report["summary"]["total_symbols"], 3)
            self.assertEqual(report["summary"]["ok_count"], 1)
            self.assertEqual(report["summary"]["mismatch_count"], 1)
            self.assertEqual(report["summary"]["single_source_count"], 1)
            self.assertEqual(report["mismatches"][0]["code"], "000001.SZ")
            self.assertGreater(report["mismatches"][0]["max_daily_ret_diff_pct"], 40.0)
            self.assertGreater(report["mismatches"][0]["ratio_drift_pct"], 90.0)

            out_path = Path(tmp) / "report.json"
            rc = mod.main(["--fixture", str(fp), "--output", str(out_path)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_path.is_file())

    def test_check_adjust_consistency_bj_factor_and_local_dry_run(self) -> None:
        mod = _load_adjust_script()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 构造北交所 .factor + .sdaily
            (root / "830001.factor").write_text(
                'var factor={"data":[{"d":"2025-01-01","f":1.0},{"d":"2025-05-07","f":2.0}]};',
                encoding="utf-8",
            )
            (root / "830001.sdaily").write_text(
                json.dumps([
                    {"day": "2025-05-06", "close": 10.0},
                    {"day": "2025-05-07", "close": 20.0},
                ]),
                encoding="utf-8",
            )
            bj_series = mod.load_bj_factor_series(root, "830001.BJ")
            self.assertEqual(bj_series, {"2025-05-06": 10.0, "2025-05-07": 10.0})

            # 构造 THS .json.gz（与北交所完全一致）
            ths_dir = root / "ths"
            ths_dir.mkdir()
            with gzip.open(ths_dir / "batch.json.gz", "wt", encoding="utf-8") as fh:
                json.dump(
                    {
                        "830001.BJ": [
                            {"date_ms": _ms("2025-05-06"), "close_price": 10.0},
                            {"date_ms": _ms("2025-05-07"), "close_price": 10.0},
                        ]
                    },
                    fh,
                )
            out_path = root / "should_not_exist.json"
            rc = mod.main([
                "--ths-dir", str(ths_dir),
                "--bj-dir", str(root),
                "--symbols", "830001.BJ",
                "--with-akshare",
                "--dry-run",
                "--output", str(out_path),
            ])
            self.assertEqual(rc, 0)
            self.assertFalse(out_path.exists())


class TestTP206SimPortfolioT1Calendar(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.account_path = Path(self._tmp.name) / "account.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_weekend_t1_blocks_saturday_and_sunday_allows_monday(self) -> None:
        # 2026-12-18 周五买入
        fri = datetime(2026, 12, 18, 14, 0, tzinfo=SH_TZ)
        sat = datetime(2026, 12, 19, 10, 0, tzinfo=SH_TZ)
        sun = datetime(2026, 12, 20, 10, 0, tzinfo=SH_TZ)
        mon = datetime(2026, 12, 21, 9, 40, tzinfo=SH_TZ)

        sim.execute_trade(
            side="buy", thscode="600519.SH", name="贵州茅台", shares=100, price=100.0,
            account_path=self.account_path, now=fri,
        )
        acc = sim.load_account(self.account_path, now=sat)
        pos = acc["positions"]["600519.SH"]
        self.assertEqual(sim.available_shares(pos, "2026-12-18"), 0)
        self.assertEqual(sim.available_shares(pos, "2026-12-19"), 0)
        self.assertEqual(sim.available_shares(pos, "2026-12-20"), 0)
        self.assertEqual(sim.available_shares(pos, "2026-12-21"), 100)

        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="sell", thscode="600519.SH", shares=100, price=101.0,
                account_path=self.account_path, now=sat,
            )
        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="sell", thscode="600519.SH", shares=100, price=101.0,
                account_path=self.account_path, now=sun,
            )
        res = sim.execute_trade(
            side="sell", thscode="600519.SH", shares=100, price=102.0,
            account_path=self.account_path, now=mon,
        )
        self.assertNotIn("600519.SH", res["account"]["positions"])

    def test_spring_festival_and_national_day_holidays_t1(self) -> None:
        # 2026 春节：2026-02-15 ~ 2026-02-23 休市，2026-02-24（周二）开市
        pos_sf = {"shares": 300, "lots": [{"shares": 300, "buy_date": "2026-02-13"}]}
        self.assertEqual(sim.available_shares(pos_sf, "2026-02-16"), 0)
        self.assertEqual(sim.available_shares(pos_sf, "2026-02-20"), 0)
        self.assertEqual(sim.available_shares(pos_sf, "2026-02-23"), 0)
        self.assertEqual(sim.available_shares(pos_sf, "2026-02-24"), 300)

        # 2026 国庆：2026-10-01 ~ 2026-10-07 休市，2026-10-08（周四）开市
        pos_nd = {"shares": 200, "lots": [{"shares": 200, "buy_date": "2026-09-30"}]}
        self.assertEqual(sim.available_shares(pos_nd, "2026-10-01"), 0)
        self.assertEqual(sim.available_shares(pos_nd, "2026-10-05"), 0)
        self.assertEqual(sim.available_shares(pos_nd, "2026-10-07"), 0)
        self.assertEqual(sim.available_shares(pos_nd, "2026-10-08"), 200)

    def test_explicit_trading_calendar_and_empty_fallback(self) -> None:
        pos = {"shares": 200, "lots": [{"shares": 200, "buy_date": "2026-05-06"}]}
        # 显式日历将 2026-05-07 标为休市、2026-05-08 为交易日
        custom_cal = ["2026-05-06", "2026-05-08", "2026-05-11"]
        self.assertEqual(sim.available_shares(pos, "2026-05-07", trading_calendar=custom_cal), 0)
        self.assertEqual(sim.available_shares(pos, "2026-05-08", trading_calendar=custom_cal), 200)

        # 空日历安全回退自然日比较
        pos_wk = {"shares": 100, "lots": [{"shares": 100, "buy_date": "2026-12-18"}]}
        self.assertEqual(sim.available_shares(pos_wk, "2026-12-19", trading_calendar=[]), 100)

        # build_portfolio_view 透传 trading_calendar
        acc = {"initial_cash": 100000.0, "cash": 80000.0, "positions": {"600000.SH": {**pos, "thscode": "600000.SH", "name": "浦发", "avg_cost": 10.0}}, "trades": []}
        view_locked = sim.build_portfolio_view(acc, {}, "2026-05-07", trading_calendar=custom_cal)
        self.assertEqual(view_locked["positions"][0]["available_shares"], 0)
        self.assertEqual(view_locked["positions"][0]["locked_shares"], 200)
        view_open = sim.build_portfolio_view(acc, {}, "2026-05-08", trading_calendar=custom_cal)
        self.assertEqual(view_open["positions"][0]["available_shares"], 200)
        self.assertEqual(view_open["positions"][0]["locked_shares"], 0)


if __name__ == "__main__":
    unittest.main()
