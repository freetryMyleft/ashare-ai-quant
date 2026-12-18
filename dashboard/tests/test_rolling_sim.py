#!/usr/bin/env python3
"""rolling_sim 滚动调仓组合仿真单元测试（纯离线、无网络）。"""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import qlib_factors as qf  # noqa: E402
import rolling_sim as rs  # noqa: E402


BASE_MS = 1735689600000  # 2025-01-01 08:00 UTC+8
DAY_MS = 86_400_000


def _make_dates(count: int) -> list[int]:
    return [BASE_MS + i * DAY_MS for i in range(count)]


def _make_bar(
    open_p: float,
    close_p: float | None = None,
    *,
    high_p: float | None = None,
    low_p: float | None = None,
    vol: float = 1_000_000.0,
    prev_close: float | None = None,
) -> tuple[float, float, float, float, float, float | None]:
    cp = open_p if close_p is None else close_p
    hp = max(open_p, cp) * 1.01 if high_p is None else high_p
    lp = min(open_p, cp) * 0.99 if low_p is None else low_p
    pc = open_p if prev_close is None else prev_close
    return (open_p, cp, hp, lp, vol, pc)


class TestRollingSim(unittest.TestCase):
    def _build_basic_fixture(self, n_days: int = 40, n_stocks: int = 12):
        dates = _make_dates(n_days)
        codes = [f"600{i:03d}.SH" for i in range(n_stocks)]
        names = {c: f"样本{i}" for i, c in enumerate(codes)}
        bars: dict[int, dict[str, tuple[float, float, float, float, float, float | None]]] = {}
        rankings: dict[int, list[tuple[float, str, float]]] = {}
        regimes: dict[int, dict[str, object]] = {}

        for day_idx, d_ms in enumerate(dates):
            day_bar: dict[str, tuple[float, float, float, float, float, float | None]] = {}
            for s_idx, code in enumerate(codes):
                # 前 8 只稳步上涨，后 4 只平稳
                drift = 1.0 + 0.004 * day_idx if s_idx < 8 else 1.0
                px = round(10.0 * drift, 3)
                prev_px = round(10.0 * (1.0 + 0.004 * max(0, day_idx - 1) if s_idx < 8 else 1.0), 3)
                day_bar[code] = _make_bar(px, px, prev_close=prev_px)
            bars[d_ms] = day_bar
            rankings[d_ms] = [(100.0 - i, code, 0.02) for i, code in enumerate(codes)]
            regimes[d_ms] = {"state": "bull", "exposure": 1.0}
        return dates, rankings, bars, names, regimes, codes

    def test_static_equal_weight_top8_drop2_schedule_and_fees(self) -> None:
        dates, rankings, bars, names, regimes, codes = self._build_basic_fixture(n_days=35, n_stocks=12)
        # 在第 15 天（第二次信号日）把 000 和 001 打到榜尾，验证次日开盘 Drop2 换仓
        sig2_ms = dates[15]
        reordered = codes[2:] + codes[:2]
        rankings[sig2_ms] = [(100.0 - i, code, 0.02) for i, code in enumerate(reordered)]

        res = rs.simulate(dates, rankings, bars, names, regimes, offset=0, dynamic=False)

        # 输出结构与每日盯市长度校验
        for key in ("return_pct", "max_drawdown", "trade_count", "avg_exposure_pct", "nav", "trades"):
            self.assertIn(key, res)
        self.assertEqual(len(res["nav"]), len(dates))
        self.assertEqual(res["trade_count"], len(res["trades"]))
        self.assertGreater(res["return_pct"], 0.0)
        self.assertGreater(res["avg_exposure_pct"], 80.0)
        self.assertLessEqual(res["avg_exposure_pct"], 100.0)

        # 第 0 天收盘信号 -> 第 1 天开盘买入 Top8
        exec1_ymd = qf._ms_to_ymd(dates[1])
        first_day_buys = [t for t in res["trades"] if t["date"] == exec1_ymd and t["side"] == "buy"]
        self.assertEqual(len(first_day_buys), 8)
        self.assertEqual({t["code"] for t in first_day_buys}, set(codes[:8]))
        # 等额配置：每只股票买入股数应完全一致（价格相同）
        self.assertEqual(len({t["shares"] for t in first_day_buys}), 1)

        # 第 15 天收盘信号 -> 第 16 天开盘卖出最弱 2 只（codes[0], codes[1]），买入补足 2 只（codes[8], codes[9]）
        exec2_ymd = qf._ms_to_ymd(dates[16])
        second_sells = [t for t in res["trades"] if t["date"] == exec2_ymd and t["side"] == "sell"]
        second_buys = [t for t in res["trades"] if t["date"] == exec2_ymd and t["side"] == "buy"]
        self.assertEqual({t["code"] for t in second_sells}, {codes[0], codes[1]})
        self.assertEqual({t["code"] for t in second_buys}, {codes[8], codes[9]})

        # 费用、手数与理由检查
        for tr in res["trades"]:
            self.assertEqual(tr["shares"] % 100, 0)
            self.assertTrue(tr["reason"])
            gross = round(tr["price"] * tr["shares"], 2)
            expected_fee = qf._buy_fee(gross) if tr["side"] == "buy" else qf._sell_fee(gross)
            self.assertAlmostEqual(tr["fee"], expected_fee, places=2)

    def test_offset_shifts_execution_and_keeps_full_daily_nav(self) -> None:
        dates, rankings, bars, names, regimes, _ = self._build_basic_fixture(n_days=25, n_stocks=10)
        res = rs.simulate(dates, rankings, bars, names, regimes, offset=5, dynamic=False)

        self.assertEqual(len(res["nav"]), len(dates))
        # offset=5 时前 6 天（索引 0..5）均空仓持现金 10 万元，第 6 天（dates[6]）才开盘建仓
        for i in range(6):
            self.assertEqual(res["nav"][i], 100_000.0)
        first_trade_date = res["trades"][0]["date"]
        self.assertEqual(first_trade_date, qf._ms_to_ymd(dates[6]))

    def test_no_lookahead_ignores_exec_day_rankings_and_regimes(self) -> None:
        dates, rankings, bars, names, regimes, codes = self._build_basic_fixture(n_days=10, n_stocks=10)
        base_res = rs.simulate(dates, rankings, bars, names, regimes, offset=0, dynamic=True)

        # 篡改执行日（dates[1]）的排名和 regime，不应影响 dates[1] 开盘根据 dates[0] 信号做出的交易
        rankings_mut = copy.deepcopy(rankings)
        regimes_mut = copy.deepcopy(regimes)
        rankings_mut[dates[1]] = list(reversed(rankings_mut[dates[1]]))
        regimes_mut[dates[1]] = {"state": "bear", "exposure": 0.0}

        mut_res = rs.simulate(dates, rankings_mut, bars, names, regimes_mut, offset=0, dynamic=True)
        self.assertEqual(base_res["trades"], mut_res["trades"])
        self.assertEqual(base_res["nav"], mut_res["nav"])

    def test_dynamic_inverse_vol_and_exposure_cap_and_weak_market_trim(self) -> None:
        dates = _make_dates(35)
        codes = [f"000{i:03d}.SZ" for i in range(10)]
        names = {c: f"动态{i}" for i, c in enumerate(codes)}
        bars: dict[int, dict[str, tuple[float, float, float, float, float, float | None]]] = {}
        rankings: dict[int, list[tuple[float, str, float]]] = {}
        regimes: dict[int, dict[str, object]] = {}

        # 前 4 只低波动(0.01)，后 6 只高波动(0.04)，价格均为 10 元
        vols = [0.01 if i < 4 else 0.04 for i in range(len(codes))]
        for day_idx, d_ms in enumerate(dates):
            bars[d_ms] = {c: _make_bar(10.0, 10.0, prev_close=10.0) for c in codes}
            rankings[d_ms] = [(100.0 - i, codes[i], vols[i]) for i in range(len(codes))]
            if day_idx < 15:
                regimes[d_ms] = {"state": "bull", "exposure": 0.8}
            elif day_idx < 30:
                regimes[d_ms] = {"state": "bear", "exposure": 0.3}
            else:
                regimes[d_ms] = {"state": "bear", "exposure": 0.0}

        res = rs.simulate(dates, rankings, bars, names, regimes, offset=0, dynamic=True)

        # 第一次建仓（dates[1]）：总仓位不超过 80%，且低波动股票买入股数显著高于高波动股票
        exec1_ymd = qf._ms_to_ymd(dates[1])
        buys_1 = {t["code"]: t for t in res["trades"] if t["date"] == exec1_ymd and t["side"] == "buy"}
        self.assertEqual(len(buys_1), 8)
        low_vol_shares = buys_1[codes[0]]["shares"]
        high_vol_shares = buys_1[codes[4]]["shares"]
        self.assertGreater(low_vol_shares, high_vol_shares * 2)
        total_bought_val = sum(t["price"] * t["shares"] for t in buys_1.values())
        self.assertLessEqual(total_bought_val, 80_500.0)
        self.assertIn("波动率反比", buys_1[codes[0]]["reason"])

        # 第二次调仓（dates[16]）：bear exposure=0.3，应触发弱市主动减持
        exec2_ymd = qf._ms_to_ymd(dates[16])
        sells_2 = [t for t in res["trades"] if t["date"] == exec2_ymd and t["side"] == "sell"]
        self.assertGreater(len(sells_2), 0)
        self.assertTrue(any("主动减持" in t["reason"] for t in sells_2))
        self.assertGreater(res["execution_stats"]["active_trims"], 0)

        # 第三次调仓（dates[31]）：bear exposure=0.0，应主动清仓至 0 仓位
        exec3_ymd = qf._ms_to_ymd(dates[31])
        sells_3 = [t for t in res["trades"] if t["date"] == exec3_ymd and t["side"] == "sell"]
        self.assertGreater(len(sells_3), 0)
        self.assertTrue(any("主动清仓" in t["reason"] for t in sells_3))
        # 清仓后剩余交易日净值保持不变（全现金）
        self.assertEqual(res["nav"][31], res["nav"][-1])

    def test_trade_guard_limit_up_limit_down_and_t_plus_1(self) -> None:
        dates = _make_dates(5)
        codes = ["600001.SH", "600002.SH", "600003.SH"]
        names = {c: c for c in codes}
        bars: dict[int, dict[str, tuple[float, float, float, float, float, float | None]]] = {}
        rankings: dict[int, list[tuple[float, str, float]]] = {}
        regimes = {d: {"state": "bull", "exposure": 1.0} for d in dates}

        # Day 0: 信号日 -> 001 排第 1，002 排第 2
        rankings[dates[0]] = [(90.0, codes[0], 0.02), (80.0, codes[1], 0.02), (70.0, codes[2], 0.02)]
        # Day 1: 001 一字涨停封死无法买入，002 正常可买
        bars[dates[0]] = {c: _make_bar(10.0, 10.0, prev_close=10.0) for c in codes}
        bars[dates[1]] = {
            codes[0]: _make_bar(11.0, 11.0, high_p=11.0, low_p=11.0, vol=100_000.0, prev_close=10.0),
            codes[1]: _make_bar(10.0, 10.0, prev_close=10.0),
            codes[2]: _make_bar(10.0, 10.0, prev_close=10.0),
        }
        # Day 1 收盘信号把 002 排到榜尾 -> Day 2 开盘 002 一字跌停卖不出；Day 3 恢复正常后可卖出
        rankings[dates[1]] = [(90.0, codes[2], 0.02), (80.0, codes[0], 0.02), (10.0, codes[1], 0.02)]
        rankings[dates[2]] = [(90.0, codes[2], 0.02), (80.0, codes[0], 0.02), (10.0, codes[1], 0.02)]
        rankings[dates[3]] = [(90.0, codes[2], 0.02), (80.0, codes[0], 0.02), (10.0, codes[1], 0.02)]
        rankings[dates[4]] = [(90.0, codes[2], 0.02), (80.0, codes[0], 0.02), (10.0, codes[1], 0.02)]

        bars[dates[2]] = {
            codes[0]: _make_bar(11.0, 11.0, prev_close=11.0),
            codes[1]: _make_bar(9.0, 9.0, high_p=9.0, low_p=9.0, vol=50_000.0, prev_close=10.0),
            codes[2]: _make_bar(10.0, 10.0, prev_close=10.0),
        }
        bars[dates[3]] = {
            codes[0]: _make_bar(11.0, 11.0, prev_close=11.0),
            codes[1]: _make_bar(9.0, 9.0, prev_close=9.0),
            codes[2]: _make_bar(10.0, 10.0, prev_close=10.0),
        }
        bars[dates[4]] = {c: _make_bar(10.0, 10.0, prev_close=10.0) for c in codes}

        res = rs.simulate(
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

        self.assertGreaterEqual(res["execution_stats"]["blocked_limit_up"], 1)
        self.assertGreaterEqual(res["execution_stats"]["blocked_limit_down"], 1)
        # 确认不存在同一天买入并卖出同一只标的（T+1）
        buys_by_key = {(t["date"], t["code"]) for t in res["trades"] if t["side"] == "buy"}
        sells_by_key = {(t["date"], t["code"]) for t in res["trades"] if t["side"] == "sell"}
        self.assertFalse(buys_by_key & sells_by_key)

    def test_drawdown_circuit_breaker_and_probe_recovery(self) -> None:
        dates = _make_dates(20)
        codes = ["600001.SH", "600002.SH", "600003.SH"]
        names = {c: c for c in codes}
        bars: dict[int, dict[str, tuple[float, float, float, float, float, float | None]]] = {}
        rankings: dict[int, list[tuple[float, str, float]]] = {}
        regimes: dict[int, dict[str, object]] = {}

        # Day 0->1 买入 001/002；Day 2~4 暴跌 30% 触发 20% 熔断；
        # Day 5 bear exposure=0 主动清仓，空仓冷静 3 天后恢复 probe 半仓买入
        for idx, d_ms in enumerate(dates):
            if idx <= 1:
                px = 10.0
            elif idx == 2:
                px = 8.5
            elif idx == 3:
                px = 7.0
            else:
                px = 7.0
            prev_px = 10.0 if idx <= 2 else (8.5 if idx == 3 else 7.0)
            bars[d_ms] = {c: _make_bar(px, px, prev_close=prev_px) for c in codes}
            rankings[d_ms] = [(90.0 - i, c, 0.02) for i, c in enumerate(codes)]
            if 4 <= idx <= 9:
                regimes[d_ms] = {"state": "bear", "exposure": 0.0}
            else:
                regimes[d_ms] = {"state": "bull", "exposure": 1.0}

        res = rs.simulate(
            dates,
            rankings,
            bars,
            names,
            regimes,
            offset=0,
            dynamic=True,
            topk=2,
            n_drop=1,
            rebalance_step=2,
            drawdown_circuit_pct=20.0,
            circuit_cooldown_steps=3,
            circuit_probe_scale=0.5,
            circuit_probe_steps=2,
        )

        stats = res["execution_stats"]
        self.assertGreaterEqual(stats["circuit_triggers"], 1)
        self.assertGreaterEqual(stats["circuit_recoveries"], 1)
        self.assertGreaterEqual(stats["probe_buys"], 1)
        self.assertGreater(res["max_drawdown"], 20.0)

    def test_empty_dates_and_edge_cases(self) -> None:
        empty = rs.simulate([], {}, {}, {}, {}, offset=0, dynamic=False)
        self.assertEqual(empty["nav"], [])
        self.assertEqual(empty["trade_count"], 0)
        self.assertEqual(empty["return_pct"], 0.0)
        self.assertEqual(empty["max_drawdown"], 0.0)
        self.assertEqual(empty["avg_exposure_pct"], 0.0)

        # offset 超过日期长度：全程空仓不报错
        dates = _make_dates(5)
        res = rs.simulate(dates, {}, {}, {}, {}, offset=10, dynamic=True)
        self.assertEqual(res["nav"], [100_000.0] * 5)
        self.assertEqual(res["trade_count"], 0)

        # 负 offset 抛 ValueError
        with self.assertRaises(ValueError):
            rs.simulate(dates, {}, {}, {}, {}, offset=-1, dynamic=False)


if __name__ == "__main__":
    unittest.main()
