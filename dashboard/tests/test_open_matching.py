#!/usr/bin/env python3
"""统一开盘撮合（禁止用日内高低价预判开盘成交）与非开盘检查保留的回归测试。"""

from __future__ import annotations

import gzip
import inspect
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import pick_strategy  # noqa: E402
import qlib_factors as qf  # noqa: E402
import replay_engine  # noqa: E402
import review_api  # noqa: E402
import rolling  # noqa: E402
import rolling_sim  # noqa: E402
import trade_guard as tg  # noqa: E402

SH_TZ = timezone(timedelta(hours=8))


def _make_dates(count: int, start_year: int = 2024, start_month: int = 1, start_day: int = 2) -> list[int]:
    dt = datetime(start_year, start_month, start_day, 15, 0, tzinfo=SH_TZ)
    out: list[int] = []
    while len(out) < count:
        if dt.weekday() < 5:
            out.append(int(dt.timestamp() * 1000))
        dt += timedelta(days=1)
    return out


def _make_bar(date_ms: int, o: float, c: float, h: float, l: float, v: float = 5_000_000.0) -> dict[str, float | int]:
    return {
        "date_ms": date_ms,
        "open_price": round(o, 4),
        "close_price": round(c, 4),
        "high_price": round(h, 4),
        "low_price": round(l, 4),
        "volume": v,
    }


def _make_flat_history(dates: list[int], price: float = 10.0) -> list[dict[str, float | int]]:
    return [_make_bar(d, price, price, price * 1.01, price * 0.99) for d in dates]


class TestTradeGuardOpenVsBar(unittest.TestCase):
    def test_check_open_execution_signature_excludes_intraday_high_low(self) -> None:
        params = set(inspect.signature(tg.check_open_execution).parameters.keys())
        self.assertNotIn("high_price", params)
        self.assertNotIn("low_price", params)
        self.assertTrue({"side", "open_price", "volume", "prev_close", "code", "name"}.issubset(params))

    def test_open_limit_blocks_even_when_intraday_reopens_but_bar_check_preserved(self) -> None:
        # 开盘涨停(11.0)，盘中炸板回落至 10.2：
        # 开盘撮合必须拦截买入；非开盘(bar)检查保留放行
        ok_open_buy, reason_open_buy = tg.check_open_execution(
            side="buy", open_price=11.0, volume=100_000, prev_close=10.0, code="600519.SH"
        )
        self.assertFalse(ok_open_buy)
        self.assertIn("涨停", reason_open_buy)

        ok_bar_buy, _ = tg.check_bar_execution(
            side="buy",
            open_price=11.0,
            high_price=11.0,
            low_price=10.2,
            volume=100_000,
            prev_close=10.0,
            code="600519.SH",
        )
        self.assertTrue(ok_bar_buy)

        # 开盘跌停(9.0)，盘中撬板反弹至 9.7：
        # 开盘撮合必须拦截卖出；非开盘(bar)检查保留放行
        ok_open_sell, reason_open_sell = tg.check_open_execution(
            side="sell", open_price=9.0, volume=100_000, prev_close=10.0, code="000001.SZ"
        )
        self.assertFalse(ok_open_sell)
        self.assertIn("跌停", reason_open_sell)

        ok_bar_sell, _ = tg.check_bar_execution(
            side="sell",
            open_price=9.0,
            high_price=9.7,
            low_price=9.0,
            volume=100_000,
            prev_close=10.0,
            code="000001.SZ",
        )
        self.assertTrue(ok_bar_sell)

    def test_open_execution_boards_st_opposite_side_and_suspension(self) -> None:
        # 创业板 20% 涨停 / ST 5% 跌停
        ok_cyb, _ = tg.check_open_execution(
            side="buy", open_price=12.0, volume=50_000, prev_close=10.0, code="300033.SZ"
        )
        self.assertFalse(ok_cyb)
        ok_st, _ = tg.check_open_execution(
            side="sell", open_price=9.5, volume=50_000, prev_close=10.0, code="600001.SH", name="*ST测试"
        )
        self.assertFalse(ok_st)

        # 开盘涨停允许卖出，开盘跌停允许买入
        self.assertTrue(
            tg.check_open_execution(side="sell", open_price=11.0, volume=50_000, prev_close=10.0, code="600519.SH")[0]
        )
        self.assertTrue(
            tg.check_open_execution(side="buy", open_price=9.0, volume=50_000, prev_close=10.0, code="000001.SZ")[0]
        )

        # 停牌无量拦截
        ok_susp, reason_susp = tg.check_open_execution(
            side="buy", open_price=10.0, volume=0.0, prev_close=10.0, code="000001.SZ"
        )
        self.assertFalse(ok_susp)
        self.assertIn("停牌", reason_susp)


class TestQlibFactorsOpenMatching(unittest.TestCase):
    def test_topk_dropout_blocks_open_limit_even_if_intraday_reopens(self) -> None:
        dates = _make_dates(30)
        # 信号日为最后 3 天的前一天：idx=26, 27, 28 -> 执行日 idx=27, 28, 29
        codes = ["000001.SZ", "000002.SZ", "000003.SZ"]
        names = {c: f"股票{i}" for i, c in enumerate(codes, 1)}
        histories = {c: _make_flat_history(dates, 10.0) for c in codes}

        # Day 27（首个执行日）：000001 开盘涨停 11.0 但盘中炸板到 10.2 -> 仍不可开盘买入
        histories["000001.SZ"][27] = _make_bar(dates[27], o=11.0, c=10.5, h=11.0, l=10.2)
        # Day 28（次日）：000002 跌出前 2 需要卖出，但开盘跌停 9.0 且盘中撬板到 9.6 -> 仍不可开盘卖出
        histories["000002.SZ"][28] = _make_bar(dates[28], o=9.0, c=9.5, h=9.6, l=9.0)
        # Day 29（第三日）：000002 恢复正常开盘 9.5 -> 顺延至今日卖出
        histories["000002.SZ"][29] = _make_bar(dates[29], o=9.5, c=9.6, h=9.7, l=9.4)

        # 通过 mock 精确控制每日得分排名
        day_scores = {
            26: {"000001.SZ": 95.0, "000002.SZ": 90.0, "000003.SZ": 80.0},
            27: {"000001.SZ": 95.0, "000003.SZ": 90.0, "000002.SZ": 10.0},
            28: {"000001.SZ": 95.0, "000003.SZ": 90.0, "000002.SZ": 10.0},
        }

        # 用精确价格编码区分 3 只股票（保证不触发涨跌停且不依赖调用顺序）
        code_tag = {10.01: "000001.SZ", 10.02: "000002.SZ", 10.03: "000003.SZ"}
        for tag_price, code in code_tag.items():
            histories[code] = _make_flat_history(dates, tag_price)
        # 在执行日覆盖测试 K 线（prev_close 约为 10.01 / 10.02）
        histories["000001.SZ"][27] = _make_bar(dates[27], o=11.01, c=10.5, h=11.01, l=10.2)
        histories["000002.SZ"][28] = _make_bar(dates[28], o=9.02, c=9.5, h=9.6, l=9.02)
        histories["000002.SZ"][29] = _make_bar(dates[29], o=9.5, c=9.6, h=9.7, l=9.4)

        # 记录每个截面日（第 26、27、28 天，对应 len(closes) 在 27/28/29）
        def scored_compute(opens, highs, lows, closes, vols, *, mode_norm):
            # 第 0 根 bar 的收盘价就是该股 tag_price（窗口 <= 30 且总长 30，closes[0] 恒为第 0 天）
            tag = round(float(closes[0]), 2)
            code = code_tag[tag]
            sig_idx = len(closes) - 1
            sc = day_scores.get(sig_idx, {}).get(code, 50.0)
            return {k: 0.0 for k in qf.FACTOR_KEYS} | {"alpha_score": sc}

        with mock.patch.object(qf, "_compute_factors_from_arrays", side_effect=scored_compute):
            res = qf.backtest_topk_dropout(
                histories,
                names,
                dates,
                topk=2,
                n_drop=1,
                sample_days=3,
                clean_filter=False,
                enable_risk_guard=False,
            )

        stats = res["execution_stats"]
        self.assertGreaterEqual(stats["blocked_limit_up"], 1)
        self.assertGreaterEqual(stats["blocked_limit_down"], 1)

        day27_ymd = qf._ms_to_ymd(dates[27])
        day28_ymd = qf._ms_to_ymd(dates[28])
        day29_ymd = qf._ms_to_ymd(dates[29])
        trades = res["trades"]

        # Day 27 不得买入 000001.SZ（开盘涨停虽盘中炸板）
        self.assertFalse(any(t["date"] == day27_ymd and t["code"] == "000001.SZ" and t["side"] == "buy" for t in trades))
        # Day 28 不得卖出 000002.SZ（开盘跌停虽盘中撬板），应顺延到 Day 29 卖出
        self.assertFalse(any(t["date"] == day28_ymd and t["code"] == "000002.SZ" and t["side"] == "sell" for t in trades))
        self.assertTrue(any(t["date"] == day29_ymd and t["code"] == "000002.SZ" and t["side"] == "sell" for t in trades))

    def test_evaluate_long_history_blocks_open_limit_even_if_intraday_reopens(self) -> None:
        # 构造 1 年周期最小数据集（约 60 个交易日，满足 MIN_BARS + 15 且 >= 5 个采样日）
        dates = _make_dates(70, start_year=2025, start_month=1, start_day=2)
        codes = ["000001.SZ", "000002.SZ", "000003.SZ"]
        names = {c: f"股票{i}" for i, c in enumerate(codes, 1)}
        code_tag = {10.01: "000001.SZ", 10.02: "000002.SZ", 10.03: "000003.SZ"}
        histories = {code: _make_flat_history(dates, tag_p) for tag_p, code in code_tag.items()}

        # evaluate_long_history(years=1) 的 step=5，首个 eligible 为 dates[24]，
        # sample_dates = [dates[24], dates[29], dates[34], ...]，对应执行日 idx = 25, 30, 35
        histories["000001.SZ"][25] = _make_bar(dates[25], o=11.01, c=10.5, h=11.01, l=10.2)
        histories["000002.SZ"][30] = _make_bar(dates[30], o=9.02, c=9.5, h=9.6, l=9.02)
        histories["000002.SZ"][35] = _make_bar(dates[35], o=9.5, c=9.6, h=9.7, l=9.4)

        def scored_compute(opens, highs, lows, closes, vols, *, mode_norm):
            # 识别股票：所有非覆盖 K 线的前期收盘价均为 tag_p
            tag = round(float(closes[0]), 2)
            code = code_tag.get(tag, "000003.SZ")
            # 首个截面 len==25 (ti==24): 001 > 002 > 003；后续截面: 001 > 003 > 002
            if len(closes) == 25:
                sc = {"000001.SZ": 95.0, "000002.SZ": 90.0, "000003.SZ": 80.0}[code]
            else:
                sc = {"000001.SZ": 95.0, "000003.SZ": 90.0, "000002.SZ": 10.0}[code]
            return {k: 0.0 for k in qf.FACTOR_KEYS} | {"alpha_score": sc}

        with tempfile.TemporaryDirectory() as tmpdir:
            gz_path = Path(tmpdir) / "batch_001.json.gz"
            with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
                json.dump(histories, fh)

            with mock.patch.object(qf, "_compute_factors_from_arrays", side_effect=scored_compute):
                _, topk_report = qf.evaluate_long_history(
                    [gz_path],
                    names,
                    dates,
                    years=1,
                    topk=2,
                    n_drop=1,
                    clean_filter=False,
                    enable_risk_guard=False,
                )

        stats = topk_report["execution_stats"]
        self.assertGreaterEqual(stats["blocked_limit_up"], 1)
        self.assertGreaterEqual(stats["blocked_limit_down"], 1)

        day25_ymd = qf._ms_to_ymd(dates[25])
        day30_ymd = qf._ms_to_ymd(dates[30])
        trades = topk_report["trades"]
        self.assertFalse(any(t["date"] == day25_ymd and t["code"] == "000001.SZ" and t["side"] == "buy" for t in trades))
        self.assertFalse(any(t["date"] == day30_ymd and t["code"] == "000002.SZ" and t["side"] == "sell" for t in trades))


class TestRollingSimOpenMatching(unittest.TestCase):
    def test_rolling_sim_blocks_open_limit_even_if_intraday_reopens(self) -> None:
        dates = _make_dates(5)
        names = {"000001.SZ": "甲股", "000002.SZ": "乙股", "000003.SZ": "丙股"}
        regimes = {d: {"state": "bull", "exposure": 1.0} for d in dates}
        rankings = {
            dates[0]: [(95.0, "000001.SZ", 0.02), (90.0, "000002.SZ", 0.02), (80.0, "000003.SZ", 0.02)],
            dates[1]: [(95.0, "000003.SZ", 0.02), (90.0, "000001.SZ", 0.02), (10.0, "000002.SZ", 0.02)],
            dates[2]: [(95.0, "000003.SZ", 0.02), (90.0, "000001.SZ", 0.02), (10.0, "000002.SZ", 0.02)],
        }
        # bar tuple: (open, close, high, low, volume, prev_close)
        bars = {
            dates[0]: {
                "000001.SZ": (10.0, 10.0, 10.1, 9.9, 1e6, 10.0),
                "000002.SZ": (10.0, 10.0, 10.1, 9.9, 1e6, 10.0),
                "000003.SZ": (10.0, 10.0, 10.1, 9.9, 1e6, 10.0),
            },
            # Day 1: 000001 开盘涨停 11.0 但盘中开板到 10.2 -> 仍拦截买入；000002 正常可买
            dates[1]: {
                "000001.SZ": (11.0, 10.5, 11.0, 10.2, 1e6, 10.0),
                "000002.SZ": (10.0, 10.0, 10.2, 9.9, 1e6, 10.0),
                "000003.SZ": (10.0, 10.0, 10.2, 9.9, 1e6, 10.0),
            },
            # Day 2: 000002 开盘跌停 9.0 但盘中撬板到 9.6 -> 仍拦截卖出
            dates[2]: {
                "000001.SZ": (10.5, 10.6, 10.8, 10.3, 1e6, 10.5),
                "000002.SZ": (9.0, 9.5, 9.6, 9.0, 1e6, 10.0),
                "000003.SZ": (10.0, 10.1, 10.2, 9.9, 1e6, 10.0),
            },
            # Day 3: 000002 恢复正常开盘 -> 顺延成交卖出
            dates[3]: {
                "000001.SZ": (10.6, 10.7, 10.8, 10.5, 1e6, 10.6),
                "000002.SZ": (9.5, 9.6, 9.7, 9.4, 1e6, 9.5),
                "000003.SZ": (10.1, 10.2, 10.3, 10.0, 1e6, 10.1),
            },
            dates[4]: {
                "000001.SZ": (10.7, 10.8, 10.9, 10.6, 1e6, 10.7),
                "000002.SZ": (9.6, 9.7, 9.8, 9.5, 1e6, 9.6),
                "000003.SZ": (10.2, 10.3, 10.4, 10.1, 1e6, 10.2),
            },
        }

        res = rolling_sim.simulate(
            dates,
            rankings,
            bars,
            names,
            regimes,
            offset=0,
            dynamic=False,
            topk=2,
            n_drop=1,
            rebalance_step=1,
        )
        stats = res["execution_stats"]
        self.assertGreaterEqual(stats["blocked_limit_up"], 1)
        self.assertGreaterEqual(stats["blocked_limit_down"], 1)

        trades = res["trades"]
        self.assertFalse(any(t["date_ms"] == dates[1] and t["code"] == "000001.SZ" and t["side"] == "buy" for t in trades))
        self.assertFalse(any(t["date_ms"] == dates[2] and t["code"] == "000002.SZ" and t["side"] == "sell" for t in trades))
        self.assertTrue(any(t["date_ms"] == dates[3] and t["code"] == "000002.SZ" and t["side"] == "sell" for t in trades))


class TestReplayEngineOpenMatchingAndIntradayPreserved(unittest.TestCase):
    def test_open_entry_and_gap_stop_do_not_use_intraday_reopen_while_intraday_checks_remain(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]

        # 1. 开盘涨停(11.0 == entry)但盘中炸板(low=10.3)：开盘撮合必须拦截，不得成交
        bars_open_limit_up = _make_flat_history(dates, 10.0)
        bars_open_limit_up[sig_idx + 1] = _make_bar(dates[sig_idx + 1], o=11.0, c=10.6, h=11.0, l=10.3)

        # 2. 正常买入后，次日开盘跌停(9.0 <= stop 9.5)但盘中撬板(high=9.4)：
        #    不得以开盘价 9.0 触发 gap_stop，应顺延至下一正常交易日退出
        bars_open_limit_down = _make_flat_history(dates, 10.0)
        bars_open_limit_down[sig_idx + 1] = _make_bar(dates[sig_idx + 1], o=9.9, c=10.0, h=10.2, l=9.8)
        bars_open_limit_down[sig_idx + 2] = _make_bar(dates[sig_idx + 2], o=9.0, c=9.2, h=9.4, l=9.0)
        bars_open_limit_down[sig_idx + 3] = _make_bar(dates[sig_idx + 3], o=9.1, c=9.2, h=9.3, l=9.0)

        # 3. 保留非开盘检查：盘中上涨触发买入(o=9.8 < entry=10.0 <= h=10.2)，次日盘中跌破止损(o=9.8 > stop=9.5 >= l=9.4)
        bars_intraday = _make_flat_history(dates, 10.0)
        bars_intraday[sig_idx + 1] = _make_bar(dates[sig_idx + 1], o=9.8, c=10.1, h=10.2, l=9.7)
        bars_intraday[sig_idx + 2] = _make_bar(dates[sig_idx + 2], o=9.8, c=9.6, h=9.9, l=9.4)

        histories = {
            "000001.SZ": bars_open_limit_up,
            "000002.SZ": bars_open_limit_down,
            "000003.SZ": bars_intraday,
        }
        names = {
            "000001.SZ": "开盘涨停股",
            "000002.SZ": "开盘跌停股",
            "000003.SZ": "盘中正常股",
        }

        def fake_eval(code: str, name: str, bars: list[dict[str, float | int]]) -> dict[str, object] | None:
            if int(bars[-1]["date_ms"]) != sig_ms:
                return None
            entry = 11.0 if code == "000001.SZ" else 10.0
            stop = 10.0 if code == "000001.SZ" else 9.5
            target = 12.5 if code == "000001.SZ" else 11.5
            return {
                "code": code,
                "name": name,
                "strategy": "breakout",
                "score": 88.0,
                "entry": entry,
                "stop": stop,
                "target": target,
                "reason": "测试信号",
            }

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest(histories, names, dates, slippage_bps=0.0)

        by_code = {t["code"]: t for t in res["trades"]}
        # 000001 开盘涨停虽盘中炸板，必须放弃买入
        self.assertNotIn("000001.SZ", by_code)

        # 000002 在 sig_idx+2 开盘跌停虽盘中撬板，不得在该日卖出，顺延至 sig_idx+3 开盘 9.1 卖出
        self.assertIn("000002.SZ", by_code)
        self.assertEqual(by_code["000002.SZ"]["exit_date"], replay_engine._ms_to_ymd(dates[sig_idx + 3]))
        self.assertEqual(by_code["000002.SZ"]["exit"], 9.1)
        self.assertEqual(by_code["000002.SZ"]["exit_reason"], "gap_stop")

        # 000003 非开盘买入 + 非开盘盘中止损仍正常工作
        self.assertIn("000003.SZ", by_code)
        self.assertEqual(by_code["000003.SZ"]["exit_date"], replay_engine._ms_to_ymd(dates[sig_idx + 2]))
        self.assertEqual(by_code["000003.SZ"]["exit"], 9.5)
        self.assertEqual(by_code["000003.SZ"]["exit_reason"], "stop_loss")


        # 开盘已越过目标价，盘中低价不能追溯改变成交。
        for low in (9.3, 10.0):
            bars_intraday[sig_idx+2] = _make_bar(dates[sig_idx+2], o=11.6, c=10.3, h=11.8, l=low)
            with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
                result = replay_engine.backtest(histories, names, dates, slippage_bps=0.0)
            trade = next(t for t in result["trades"] if t["code"] == "000003.SZ")
            self.assertEqual((trade["exit"], trade["exit_reason"]), (11.6, "take_profit"))


class TestCacheInvalidationCoverage(unittest.TestCase):
    def test_cache_keys_hash_matching_source_files(self) -> None:
        # 核实三类磁盘缓存键均包含本次改动的撮合与风控源码，改动后自动失效
        review_src = Path(review_api.__file__).read_text(encoding="utf-8")
        self.assertIn('"replay_engine.py"', review_src)
        self.assertIn('"trade_guard.py"', review_src)
        self.assertIn('"qlib_factors.py"', review_src)

        rolling_src = Path(rolling.__file__).read_text(encoding="utf-8")
        self.assertIn('"rolling_sim"', rolling_src)
        self.assertIn('"trade_guard"', rolling_src)
        self.assertIn('"qlib_factors"', rolling_src)

        # _LAB_VERSION 实时包含 trade_guard.py 与 qlib_factors.py 字节
        self.assertIn(b"def check_open_execution(", review_api._LAB_VERSION)


if __name__ == "__main__":
    unittest.main()
