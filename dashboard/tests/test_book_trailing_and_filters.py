"""T-P2-03 单测：中长线 ATR/均线追踪出场、SIG-04、120 日截面 RS 过滤与纯量价代理口径标注。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

import numpy as np

from dashboard import book_extra, book_lab, book_signals, regime, replay_engine as engine

SH_TZ = timezone(timedelta(hours=8))


def _make_dates(count: int, start: datetime = datetime(2025, 1, 2, tzinfo=SH_TZ)) -> tuple[list[int], dict[int, str]]:
    """生成连续工作日（跳过周末）的毫秒时间戳与 YYYY-MM-DD 映射。"""
    dates: list[int] = []
    day_keys: dict[int, str] = {}
    cur = start
    while len(dates) < count:
        if cur.weekday() < 5:
            ms = int(cur.timestamp() * 1000)
            dates.append(ms)
            day_keys[ms] = cur.strftime("%Y-%m-%d")
        cur += timedelta(days=1)
    return dates, day_keys


class _FakePool:
    def __init__(self, day_keys: dict[int, str], names: dict[str, str]):
        self.day_keys = day_keys
        self.names = names
        self.exits: dict[str, int] = {}

    def at(self, day_ms: int, code: str) -> str:
        return self.names.get(code, "")

    def can_enter(self, day_ms: int, code: str) -> bool:
        return code in self.names


def _make_bars_from_ohlc(dates: list[int], ohlc: list[tuple[float, float, float, float]], vol: float = 1_000_000.0) -> list[dict]:
    return [
        {
            "date_ms": ms,
            "open_price": o,
            "high_price": h,
            "low_price": l,
            "close_price": c,
            "volume": vol,
        }
        for ms, (o, h, l, c) in zip(dates, ohlc)
    ]


def _prepare_stock(code: str, name: str, bars: list[dict], dates: list[int]):
    return engine._prepare_stock(
        code,
        name,
        bars,
        skip_excluded_name=False,
        first_needed_ms=dates[0],
        last_needed_ms=dates[-1],
    )


class TestSig04DistributionAndFtd(unittest.TestCase):
    """验证 SIG-04 出货日/跟进日状态机与防未来泄漏。"""

    def test_classify_default_behavior_unchanged(self) -> None:
        dates = [1, 2, 3]
        breadth = {1: 0.65, 2: 0.65, 3: 0.65}
        res = regime.classify(dates, breadth)
        self.assertEqual(res[1], {"state": "neutral", "exposure": 0.65, "breadth": 0.65})
        self.assertEqual(res[3], {"state": "bull", "exposure": 1.0, "breadth": 0.65})

    def test_distribution_alert_and_ftd_recovery(self) -> None:
        # 构造：基线日 0 -> 连续 5 个出货日（收跌 >= 0.2% 且放量）-> 触底反弹 -> 第 4 日放量涨 >= 1.5% 解除警戒
        closes = [100.0]
        vols = [1000.0]
        # day 1..5: 5 个出货日
        for i in range(5):
            closes.append(round(closes[-1] * 0.995, 4))  # -0.5%
            vols.append(vols[-1] * 1.10)  # 放量
        # day 6..8: 反弹第 1..3 日，即便暴涨 2% 放量也不算 FTD
        for _ in range(3):
            closes.append(round(closes[-1] * 1.020, 4))
            vols.append(vols[-1] * 1.10)
        # day 9: 反弹第 4 日，放量上涨 1.6% -> 触发 FTD 解除警戒
        closes.append(round(closes[-1] * 1.016, 4))
        vols.append(vols[-1] * 1.15)
        # day 10: 恢复正常允许开仓
        closes.append(round(closes[-1] * 1.003, 4))
        vols.append(vols[-1] * 0.95)

        bars = [
            {"date_ms": 1000 + i, "date": f"2025-01-{i + 1:02d}", "close_price": c, "volume": v}
            for i, (c, v) in enumerate(zip(closes, vols))
        ]
        rows = regime.detect_distribution_and_ftd(bars)
        self.assertEqual(len(rows), len(bars))
        # 前 4 个出货日尚未触发警戒
        for i in range(1, 5):
            self.assertTrue(rows[i]["is_distribution_day"])
            self.assertEqual(rows[i]["state"], "normal")
            self.assertTrue(rows[i]["allow_entry"])
        # 第 5 个出货日（idx=5）触发警戒红灯
        self.assertEqual(rows[5]["distribution_count"], 5)
        self.assertEqual(rows[5]["state"], "alert")
        self.assertFalse(rows[5]["allow_entry"])
        self.assertEqual(rows[5]["reason"], "distribution_alert")
        # 反弹第 1..3 日仍保持警戒（FTD 窗口是第 4–10 日）
        for day in (6, 7, 8):
            self.assertFalse(rows[day]["is_ftd"])
            self.assertEqual(rows[day]["rally_day"], day - 5)
            self.assertEqual(rows[day]["state"], "alert")
            self.assertFalse(rows[day]["allow_entry"])
        # 反弹第 4 日（idx=9）放量收涨 >= 1.5% 触发 FTD
        self.assertTrue(rows[9]["is_ftd"])
        self.assertEqual(rows[9]["rally_day"], 4)
        self.assertEqual(rows[9]["state"], "normal")
        self.assertTrue(rows[9]["allow_entry"])
        self.assertEqual(rows[9]["reason"], "ftd_recovery")
        self.assertEqual(rows[9]["distribution_count"], 0)
        # idx=10 持续 normal
        self.assertEqual(rows[10]["state"], "normal")
        self.assertTrue(rows[10]["allow_entry"])

        # classify_sig04 查表接口
        table = regime.classify_sig04(bars)
        self.assertFalse(regime.is_sig04_entry_allowed(table, 1005))
        self.assertTrue(regime.is_sig04_entry_allowed(table, 1009))

    def test_distribution_requires_volume_increase_and_25d_window(self) -> None:
        # 跌幅够但缩量，不计出货日；旧出货日超 25 日滑出窗口
        bars = [{"date_ms": 1, "close_price": 100.0, "volume": 1000.0}]
        # idx 1: 缩量跌 1% -> 非出货日
        bars.append({"date_ms": 2, "close_price": 99.0, "volume": 900.0})
        # idx 2: 放量跌 0.19% -> 不足 0.2% 非出货日
        bars.append({"date_ms": 3, "close_price": 98.8119, "volume": 1000.0})
        # idx 3..6: 4 个出货日
        for i in range(4):
            bars.append({"date_ms": 4 + i, "close_price": bars[-1]["close_price"] * 0.99, "volume": bars[-1]["volume"] + 100.0})
        # 接下来 21 个平盘日（idx=7..27），使 idx=28 时仅 idx=3 滑出 25 日窗口（[4..28] 共 25 天）
        for i in range(21):
            bars.append({"date_ms": 8 + i, "close_price": bars[-1]["close_price"], "volume": 1000.0})
        # idx=28 再来 1 个出货日，窗口 [4..28] 内恰好有 idx=4,5,6,28 共 4 个，不应警戒
        bars.append({"date_ms": 29, "close_price": bars[-1]["close_price"] * 0.99, "volume": 1200.0})

        rows = regime.detect_distribution_and_ftd(bars)
        self.assertFalse(rows[1]["is_distribution_day"])
        self.assertFalse(rows[2]["is_distribution_day"])
        self.assertEqual(rows[6]["distribution_count"], 4)
        self.assertEqual(rows[28]["distribution_count"], 4)
        self.assertEqual(rows[28]["state"], "normal")

    def test_trough_reset_and_no_ftd_after_day10(self) -> None:
        # 触发警戒后创收盘新低 -> rally_day 重置为 0；超过第 10 日放量涨 >=1.5% 也不解除
        bars = [{"date_ms": 0, "close_price": 100.0, "volume": 1000.0}]
        for i in range(1, 6):
            bars.append({"date_ms": i, "close_price": bars[-1]["close_price"] * 0.99, "volume": bars[-1]["volume"] + 100.0})
        # idx 6: 创更低收盘价，重置反弹计数
        bars.append({"date_ms": 6, "close_price": bars[-1]["close_price"] * 0.995, "volume": 1000.0})
        # idx 7..17: 连续 11 天温和上涨
        for i in range(7, 18):
            bars.append({"date_ms": i, "close_price": bars[-1]["close_price"] * 1.001, "volume": 1000.0})
        # idx 18: 距 trough_idx=6 为 12 天（>10），放量涨 2% 不算 FTD
        bars.append({"date_ms": 18, "close_price": bars[-1]["close_price"] * 1.02, "volume": 2000.0})

        rows = regime.detect_distribution_and_ftd(bars)
        self.assertEqual(rows[6]["rally_day"], 0)
        self.assertEqual(rows[18]["rally_day"], 12)
        self.assertFalse(rows[18]["is_ftd"])
        self.assertEqual(rows[18]["state"], "alert")

    def test_sig04_no_lookahead_when_future_mutated(self) -> None:
        rng = np.random.default_rng(7)
        base_bars = []
        close = 3000.0
        vol = 1e8
        for i in range(60):
            ret = float(rng.normal(0.0, 0.012))
            close = max(100.0, close * (1.0 + ret))
            vol = max(1e6, vol * float(rng.uniform(0.7, 1.3)))
            base_bars.append({"date_ms": 10_000 + i, "close_price": close, "volume": vol})

        full = regime.detect_distribution_and_ftd(base_bars)
        mutated = [dict(b) for b in base_bars]
        for i in range(30, 60):
            mutated[i]["close_price"] *= 0.85 if i % 2 == 0 else 1.15
            mutated[i]["volume"] *= 3.0
        after_mutate = regime.detect_distribution_and_ftd(mutated)
        truncated = regime.detect_distribution_and_ftd(base_bars[:30])

        self.assertEqual(full[:30], truncated)
        self.assertEqual(full[:30], after_mutate[:30])


class TestRsPercentileAndFilter(unittest.TestCase):
    """验证 120 日截面 RS >= 80 计算、相等值平均秩与无未来泄漏。"""

    def test_rs_percentile_exact_values_and_ties(self) -> None:
        # 5 只股票，lookback=2：
        # idx=2 收益率：A=0.0, B=0.1, C=0.1, D=0.2, E=0.3
        # 排序秩(1-based 平均秩)：A=1, B=2.5, C=2.5, D=4, E=5
        # 百分位 = avg_rank / 5 * 100 -> [20, 50, 50, 80, 100]
        closes = np.array([
            [10.0, 10.0, 10.0, 10.0, 10.0],
            [10.0, 10.0, 10.0, 10.0, 10.0],
            [10.0, 11.0, 11.0, 12.0, 13.0],
        ])
        rs = book_signals.compute_rs_percentile(closes, lookback=2)
        self.assertTrue(np.isnan(rs[:2]).all())
        np.testing.assert_allclose(rs[2], [20.0, 50.0, 50.0, 80.0, 100.0])

        mask = np.array([True, True, True, True, True])
        filtered = book_signals.filter_by_rs(mask, rs[2], rs_min=80.0)
        np.testing.assert_array_equal(filtered, [False, False, False, True, True])

    def test_rs_percentile_no_lookahead_120d(self) -> None:
        rng = np.random.default_rng(123)
        t_len, n_cols = 180, 20
        mat = 10.0 * np.cumprod(1.0 + rng.normal(0.001, 0.02, size=(t_len, n_cols)), axis=0)

        rs_full = book_signals.compute_rs_percentile(mat, lookback=120)
        self.assertTrue(np.isnan(rs_full[:120]).all())
        self.assertTrue(np.isfinite(rs_full[120:]).all())

        cutoff = 150
        rs_trunc = book_signals.compute_rs_percentile(mat[:cutoff], lookback=120)
        mutated = mat.copy()
        mutated[cutoff:, :] *= 5.0
        rs_mutated = book_signals.compute_rs_percentile(mutated, lookback=120)

        np.testing.assert_allclose(rs_full[:cutoff], rs_trunc, equal_nan=True)
        np.testing.assert_allclose(rs_full[:cutoff], rs_mutated[:cutoff], equal_nan=True)

        # dict 形式输入兼容
        as_dict = {f"S{i:02d}": mat[:, i] for i in range(n_cols)}
        rs_dict = book_signals.compute_rs_percentile(as_dict, lookback=120)
        self.assertEqual(set(rs_dict.keys()), set(as_dict.keys()))
        np.testing.assert_allclose(rs_dict["S00"], rs_full[:, 0], equal_nan=True)

    def test_book_extra_apply_prefilters(self) -> None:
        masks = {"00c": np.array([True, True, True, False])}
        rs = np.array([90.0, 79.9, 85.0, 95.0])
        sig04_allow = np.array([True, True, False, True])
        out = book_extra.apply_prefilters(masks, rs_pct=rs, rs_min=80.0, sig04_allow=sig04_allow)
        np.testing.assert_array_equal(out["00c"], [True, False, False, False])

    def test_replay_filters_by_rs_min(self) -> None:
        # 端到端 replay 验证 rs_min 过滤
        dates, day_keys = _make_dates(70)
        ohlc = [(10.0, 10.2, 9.8, 10.0) for _ in range(70)]
        stock = _prepare_stock("600001.SH", "甲", _make_bars_from_ohlc(dates, ohlc), dates)
        pool2 = _FakePool(day_keys, {"600001.SH": "甲"})
        states = {day_keys[d]: "bull" for d in dates}
        queues = {(dates[55], "00a"): [(5.0, "600001.SH", 10.05, 0.01, -0.02, 11.5)]}
        s_block, l_block = book_lab.replay(
            "00a", dates, queues, pool2, {"600001.SH": stock}, states, 0.0,
            rs_scores={dates[55]: {"600001.SH": 75.0}}, rs_min=80.0,
        )
        self.assertEqual(s_block["trades"], 0)
        self.assertEqual(l_block["trades"], [])
        self.assertEqual(s_block["filters"]["rs_min"], 80.0)
        s_pass, _ = book_lab.replay(
            "00a", dates, queues, pool2, {"600001.SH": stock}, states, 0.0,
            rs_scores={dates[55]: {"600001.SH": 82.0}}, rs_min=80.0,
        )
        self.assertEqual(s_pass["trades"], 1)

    def test_orders_filters_by_rs_min(self) -> None:
        pool = _FakePool({1: "2025-01-02"}, {"600001.SH": "甲", "600002.SH": "乙", "600003.SH": "丙"})
        rows = [
            (2.0, "600001.SH", 9.99, 0.01, -0.02, 11.0),
            (3.0, "600002.SH", 9.99, 0.01, -0.02, 11.0),
            (4.0, "600003.SH", 9.99, 0.01, -0.02, 11.0),
        ]
        rs_scores = {1: {"600001.SH": 80.0, "600002.SH": 79.9, "600003.SH": float("nan")}}
        kept = book_lab.orders("00a", rows, pool, 1, rs_scores=rs_scores, rs_min=80.0)
        self.assertEqual([o["code"] for o in kept], ["600001.SH"])


class TestTrailingAtrMaAndFiltersInBookLab(unittest.TestCase):
    """验证 00a/00b/02a/19b 追踪出场对照档、基线零变化、SIG-04 过滤与代理口径标注。"""

    def _build_trend_scenario(self):
        # 55 根预热（稳定缓升，ATR 约 0.25）+ 信号日(idx=55) + 入场日(idx=56) + 持续上涨 20 天（累计涨幅 > +25%）+ 急跌触发离场
        n_total = 90
        dates, day_keys = _make_dates(n_total)
        ohlc: list[tuple[float, float, float, float]] = []
        price = 10.0
        for i in range(55):
            o = round(price, 2)
            c = round(price + 0.05, 2)
            h = round(c + 0.08, 2)
            l = round(o - 0.08, 2)
            ohlc.append((o, h, l, c))
            price = c
        # idx=55 信号日：high=12.83 -> entry=12.84
        sig_c = round(price + 0.05, 2)
        ohlc.append((round(price, 2), round(sig_c + 0.03, 2), round(price - 0.05, 2), sig_c))
        sig_high = ohlc[55][1]
        entry_px = round(round(sig_high, 2) + 0.01, 2)
        price = entry_px
        # idx=56 入场日：开盘略低于触发价，盘中突破触发价成交，温和收阳
        ohlc.append((round(entry_px - 0.05, 2), round(entry_px + 0.15, 2), round(entry_px - 0.08, 2), round(entry_px + 0.10, 2)))
        price = ohlc[-1][3]
        # idx=57..76 (20 天)：每日稳步上涨 ~1.5%，远超 +12% 止盈和 10 天期限，且不触发追踪止损
        for _ in range(20):
            o = round(price, 2)
            c = round(price * 1.015, 2)
            h = round(c + 0.05, 2)
            l = round(o - 0.04, 2)
            ohlc.append((o, h, l, c))
            price = c
        # idx=77..89：连续较大幅度回落，触发追踪止损（ATR 倍数固定 2.5，日振幅约 0.3，2.5*ATR 约 0.75~1.0）
        for _ in range(13):
            o = round(price - 0.25, 2)
            c = round(o - 0.45, 2)
            h = round(o + 0.05, 2)
            l = round(c - 0.05, 2)
            ohlc.append((o, h, l, c))
            price = c

        code = "600001.SH"
        bars = _make_bars_from_ohlc(dates, ohlc)
        stock = _prepare_stock(code, "趋势股", bars, dates)
        pool = _FakePool(day_keys, {code: "趋势股"})
        states = {day_keys[d]: "bull" for d in dates}
        queues = {
            (dates[55], key): [(5.0, code, sig_high, 0.01, -0.02, sig_high * 1.15)]
            for key in ("00a", "00b", "02a", "19b", "10a")
        }
        return dates, day_keys, pool, {code: stock}, states, queues

    def test_trailing_breaks_10d_and_12pct_cap_for_all_four_rules(self) -> None:
        dates, day_keys, pool, stocks, states, queues = self._build_trend_scenario()
        for key in ("00a", "00b", "02a", "19b"):
            base_summary, base_ledger = book_lab.replay(key, dates, queues, pool, stocks, states, 0.0)
            trail_summary, trail_ledger = book_lab.replay(
                key, dates, queues, pool, stocks, states, 0.0, exit_mode="trailing_atr_ma"
            )
            self.assertEqual(base_summary["exit_mode"], "fixed_10d")
            self.assertEqual(trail_summary["exit_mode"], "trailing_atr_ma")
            self.assertEqual(len(base_ledger["trades"]), 1)
            self.assertEqual(len(trail_ledger["trades"]), 1)

            bt = base_ledger["trades"][0]
            tt = trail_ledger["trades"][0]
            # 基线仍按原 10 日 / 12% 止盈离场
            self.assertIn(bt["exit_reason"], ("take_profit", "time_exit"))
            self.assertLess(bt["return_pct"], 13.0)
            # 追踪档突破 10 日期限且突破 12% 盈利封顶，并由追踪止损/均线跌破触发离场
            self.assertGreater(tt["return_pct"], 18.0)
            self.assertGreater(tt["exit_date"], day_keys[dates[66]])  # 持有超过 10 个交易日
            self.assertIn(tt["exit_reason"], ("trailing_stop", "gap_trailing_stop", "ma20_exit", "ma50_exit"))

    def test_ma20_exit_triggers_on_break_below_rising_ma20(self) -> None:
        # 构造宽振幅高 ATR（使 2.5*ATR 止损远低于 MA20），缓慢跌破上升 MA20 触发 ma20_exit
        n_total = 85
        dates, day_keys = _make_dates(n_total)
        ohlc: list[tuple[float, float, float, float]] = []
        base = 20.0
        for _ in range(55):
            # 宽上下影线抬高 ATR20 (~2.0 -> 2.5*ATR ≈ 5.0)，但收盘缓慢上行
            o = round(base, 2)
            c = round(base + 0.08, 2)
            h = round(c + 0.90, 2)
            l = round(o - 0.90, 2)
            ohlc.append((o, h, l, c))
            base = c
        sig_high = round(base + 0.10, 2)
        ohlc.append((round(base, 2), sig_high, round(base - 0.50, 2), round(base + 0.05, 2)))
        entry_px = round(sig_high + 0.01, 2)
        ohlc.append((round(entry_px - 0.05, 2), round(entry_px + 0.50, 2), round(entry_px - 0.20, 2), round(entry_px + 0.20, 2)))
        base = ohlc[-1][3]
        # 续涨 8 天抬升 MA20
        for _ in range(8):
            o = round(base, 2)
            c = round(base + 0.20, 2)
            ohlc.append((o, round(c + 0.80, 2), round(o - 0.80, 2), c))
            base = c
        # 单日回落 1.50（仍远高于 2.5*ATR 止损 ~5.0），收盘跌破仍上升的 MA20
        for _ in range(20):
            o = round(base - 0.10, 2)
            c = round(base - 0.55, 2)
            ohlc.append((o, round(o + 0.20, 2), round(c - 0.20, 2), c))
            base = c

        code = "600002.SH"
        bars = _make_bars_from_ohlc(dates, ohlc)
        stock = _prepare_stock(code, "均线股", bars, dates)
        pool = _FakePool(day_keys, {code: "均线股"})
        states = {day_keys[d]: "bull" for d in dates}
        queues = {(dates[55], "00a"): [(5.0, code, sig_high, 0.01, -0.02, sig_high * 1.15)]}

        _, ledger = book_lab.replay("00a", dates, queues, pool, {code: stock}, states, 0.0, exit_mode="trailing_atr_ma")
        self.assertEqual(len(ledger["trades"]), 1)
        self.assertEqual(ledger["trades"][0]["exit_reason"], "ma20_exit")

    def test_ma50_exit_helper_and_trailing_stop_monotone(self) -> None:
        # 构造 55 根缓升后单日跌破上升 MA50（但 MA20 已转下行不触发 ma20_exit 的情形）
        closes = [10.0 + i * 0.1 for i in range(52)]
        # 先小幅走平再跌至 12.0，跌破上升的 MA50 (~12.6)
        self.assertTrue(book_lab._breaks_rising_ma(12.0, closes + [12.0], 50))
        self.assertFalse(book_lab._breaks_rising_ma(16.0, closes + [16.0], 50))

        # 验证高盈利追踪止损只升不降，最终以盈利离场（锁住 >12% 收益）
        dates, day_keys, pool, stocks, states, queues = self._build_trend_scenario()
        _, ledger = book_lab.replay("02a", dates, queues, pool, stocks, states, 0.0, exit_mode="trailing_atr_ma")
        trade = ledger["trades"][0]
        self.assertGreater(trade["stop"], trade["entry"])
        self.assertGreater(trade["return_pct"], 18.0)

    def test_non_trailing_rule_stays_fixed_10d(self) -> None:
        dates, day_keys, pool, stocks, states, queues = self._build_trend_scenario()
        base_summary, base_ledger = book_lab.replay("10a", dates, queues, pool, stocks, states, 0.0)
        req_summary, req_ledger = book_lab.replay(
            "10a", dates, queues, pool, stocks, states, 0.0, exit_mode="trailing_atr_ma"
        )
        self.assertEqual(base_summary["exit_mode"], "fixed_10d")
        self.assertEqual(req_summary["exit_mode"], "fixed_10d")
        self.assertEqual(base_ledger["trades"], req_ledger["trades"])
        self.assertEqual(base_ledger["nav"], req_ledger["nav"])

    def test_sig04_blocks_entry_during_alert(self) -> None:
        dates, day_keys, pool, stocks, states, queues = self._build_trend_scenario()
        sig04_block = {dates[55]: {"state": "alert", "allow_entry": False}}
        summary, ledger = book_lab.replay(
            "00a", dates, queues, pool, stocks, states, 0.0, sig04_states=sig04_block
        )
        self.assertEqual(summary["trades"], 0)
        self.assertEqual(ledger["trades"], [])
        self.assertTrue(summary["filters"]["sig04_enabled"])

        sig04_allow = {dates[55]: {"state": "normal", "allow_entry": True}}
        summary_ok, ledger_ok = book_lab.replay(
            "00a", dates, queues, pool, stocks, states, 0.0, sig04_states=sig04_allow
        )
        self.assertEqual(summary_ok["trades"], 1)
        self.assertEqual(len(ledger_ok["trades"]), 1)

    def test_invalid_exit_mode_raises(self) -> None:
        dates, day_keys, pool, stocks, states, queues = self._build_trend_scenario()
        with self.assertRaises(ValueError):
            book_lab.replay("00a", dates, queues, pool, stocks, states, 0.0, exit_mode="grid_search")

    def test_proxy_note_annotations(self) -> None:
        expected = "纯量价代理版（缺 PIT 财务）"
        self.assertEqual(book_signals.PROXY_NOTE, expected)
        self.assertEqual(book_extra.PROXY_NOTE, expected)
        self.assertEqual(book_lab.PROXY_NOTE, expected)

        for key in ("00a", "00b", "01a", "01b"):
            meta = book_signals.get_rule_meta(key)
            self.assertTrue(meta["has_fundamental_gap"])
            self.assertEqual(meta["proxy_note"], expected)

        for key in ("00c", "01c"):
            meta = book_extra.get_rule_meta(key)
            self.assertTrue(meta["has_fundamental_gap"])
            self.assertEqual(meta["proxy_note"], expected)

        for key in ("00a", "00b", "00c", "01a", "01b", "01c"):
            lab_meta = book_lab.RULE_META[key]
            self.assertTrue(lab_meta["has_fundamental_gap"])
            self.assertEqual(lab_meta["proxy_note"], expected)

        for key in ("00a", "00b", "02a", "19b"):
            self.assertTrue(book_lab.RULE_META[key]["supports_trailing_exit"])
        self.assertFalse(book_lab.RULE_META["10a"]["supports_trailing_exit"])

        dates, day_keys, pool, stocks, states, queues = self._build_trend_scenario()
        summary, _ = book_lab.replay("00a", dates, queues, pool, stocks, states, 0.0)
        self.assertEqual(summary["proxy_note"], expected)
        self.assertTrue(summary["has_fundamental_gap"])


if __name__ == "__main__":
    unittest.main()
