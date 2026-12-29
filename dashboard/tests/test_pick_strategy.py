#!/usr/bin/env python3
"""dashboard/pick_strategy.py 离线单元测试（仅标准库 unittest，模拟前复权日线）。"""

from __future__ import annotations

import copy
import math
import sys
import unittest
from pathlib import Path
from typing import Any

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import pick_strategy  # noqa: E402

DAY_MS = 86_400_000
BASE_TS = 1767225600000
EXPECTED_KEYS = {
    "code",
    "name",
    "strategy",
    "price",
    "entry",
    "stop",
    "target",
    "score",
    "reason",
    "timing",
    "invalidation",
}


def _make_bar(
    idx: int,
    open_p: float,
    close_p: float,
    high_p: float,
    low_p: float,
    volume: float,
) -> dict[str, Any]:
    return {
        "date_ms": BASE_TS + idx * DAY_MS,
        "open_price": round(open_p, 2),
        "close_price": round(close_p, 2),
        "high_price": round(high_p, 2),
        "low_price": round(low_p, 2),
        "volume": float(volume),
    }


def _build_breakout_bars(total: int = 60) -> list[dict[str, Any]]:
    """构造温和上升趋势 -> 20日紧凑平台整理 -> 末日放量突破（不追高、无大跳空）。"""
    bars: list[dict[str, Any]] = []
    # 前 total - 21 根：从 9.0 缓步爬升至 10.6
    trend_len = total - 21
    for i in range(trend_len):
        c = 9.0 + (1.6 * i) / max(1, trend_len - 1)
        o = c - 0.05
        h = c + 0.14
        l = o - 0.12
        bars.append(_make_bar(i, o, c, h, l, 100_000))

    # 接下来 20 根：在 10.55 ~ 11.10 之间温和平台整理（MA20 持续抬升）
    for j in range(20):
        idx = trend_len + j
        c = 10.65 + 0.018 * j + (0.04 if j % 2 == 0 else -0.03)
        o = c - 0.03
        h = min(11.10, c + 0.12)
        l = o - 0.12
        bars.append(_make_bar(idx, o, c, h, l, 95_000 + (j % 3) * 4_000))

    # 最后 1 根：放量阳线站上平台高点 11.10，不大幅跳空、不追高
    bars.append(_make_bar(total - 1, 11.02, 11.34, 11.40, 10.98, 220_000))
    return bars


def _build_pullback_bars(total: int = 60) -> list[dict[str, Any]]:
    """构造明确上升趋势 -> 阶段新高 -> 温和缩量回踩 MA10/MA20 支撑。"""
    bars: list[dict[str, Any]] = []
    # 前 total - 5 根：稳步走高，最后拉升到阶段高点 ~12.40
    rally_len = total - 5
    for i in range(rally_len):
        if i < rally_len - 10:
            c = 9.2 + (1.6 * i) / max(1, rally_len - 11)
        else:
            step = i - (rally_len - 10)
            c = 10.85 + 0.15 * step
        o = c - 0.06
        h = c + 0.16
        l = o - 0.12
        vol = 110_000 if i < rally_len - 10 else 150_000
        bars.append(_make_bar(i, o, c, h, l, vol))

    # 最近 5 根：从 ~12.40 温和缩量回踩至 ~11.75（触及 MA10/MA20 支撑区，未破 MA20）
    pullback_seq = [
        (12.22, 12.08, 12.28, 12.00, 110_000),
        (12.05, 11.92, 12.12, 11.86, 95_000),
        (11.90, 11.80, 11.96, 11.74, 82_000),
        (11.80, 11.72, 11.88, 11.66, 75_000),
        # 末日缩量小阳止跌
        (11.70, 11.76, 11.84, 11.62, 65_000),
    ]
    for offset, (o, c, h, l, v) in enumerate(pullback_seq):
        bars.append(_make_bar(rally_len + offset, o, c, h, l, v))
    return bars


class TestPickStrategy(unittest.TestCase):
    """覆盖 breakout / pullback 策略、排雷过滤、风控边界与无未来函数校验。"""

    def _assert_valid_result_contract(self, res: dict[str, Any] | None, expected_strategy: str) -> None:
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(set(res.keys()), EXPECTED_KEYS)
        self.assertEqual(res["strategy"], expected_strategy)

        for num_field in ("price", "entry", "stop", "target", "score"):
            self.assertIsInstance(res[num_field], float, f"{num_field} 必须为 float")
            self.assertTrue(math.isfinite(res[num_field]), f"{num_field} 必须为有限浮点数")

        self.assertGreater(res["stop"], 0.0)
        self.assertGreater(res["entry"], res["stop"])
        self.assertGreater(res["target"], res["entry"])
        self.assertGreaterEqual(res["score"], 0.0)
        self.assertLessEqual(res["score"], 100.0)

        for text_field in ("reason", "timing", "invalidation"):
            self.assertIsInstance(res[text_field], str)
            self.assertGreater(len(res[text_field].strip()), 10)
            # 严禁编造胜率
            self.assertNotRegex(res[text_field], r"胜率\s*\d+|高胜率|必涨|稳赚")

        self.assertIn("局限", res["reason"])
        self.assertIn("跳空", res["timing"])

    def test_breakout_signal_and_contract(self) -> None:
        bars = _build_breakout_bars(60)
        res = pick_strategy.evaluate("600519.SH", "模拟蓝筹", bars)
        self._assert_valid_result_contract(res, "breakout")
        assert res is not None
        self.assertEqual(res["code"], "600519.SH")
        self.assertEqual(res["name"], "模拟蓝筹")
        self.assertEqual(res["price"], 11.34)

    def test_pullback_signal_with_60_and_30_bars(self) -> None:
        for length in (60, 30):
            with self.subTest(length=length):
                bars = _build_pullback_bars(length)
                res = pick_strategy.evaluate("002195.SZ", "模拟成长", bars)
                self._assert_valid_result_contract(res, "pullback")
                assert res is not None
                self.assertEqual(res["price"], 11.76)
                self.assertIn("收阳/长下影止跌确认", res["reason"])

    def test_pullback_stop_fall_confirmation(self) -> None:
        # 1. 缩量阴线往下砸（无下影承接）必须返回 None，并在 score_stock 给出止跌确认诊断
        bear_drop = _build_pullback_bars(60)
        bear_drop[-1] = _make_bar(59, 11.74, 11.64, 11.76, 11.62, 65_000)
        self.assertIsNone(pick_strategy.evaluate("002195.SZ", "缩量阴砸", bear_drop))
        miss = pick_strategy.score_stock("002195.SZ", "缩量阴砸", bear_drop)
        self.assertFalse(miss["qualified"])
        self.assertLess(miss["score"], 60.0)
        self.assertTrue(
            any("止跌确认" in r for r in miss["reasons"]),
            f"未找到止跌确认诊断原因: {miss['reasons']}",
        )

        # 2. 缩量长下影探底回升（阴线但下影>=45%、收盘在上半区>=55%、跌幅>=-1%）正常命中 pullback
        hammer = _build_pullback_bars(60)
        hammer[-1] = _make_bar(59, 11.74, 11.70, 11.78, 11.50, 65_000)
        res = pick_strategy.evaluate("002195.SZ", "长下影止跌", hammer)
        self._assert_valid_result_contract(res, "pullback")
        assert res is not None
        self.assertEqual(res["price"], 11.70)
        self.assertIn("收阳/长下影止跌确认", res["reason"])

    def test_exclude_st_delisted_and_invalid_names(self) -> None:
        bars = _build_breakout_bars(60)
        for bad_name in ("ST测试", "*ST风险", "S*ST样本", "SST样本", "退市样本", "样本退", "PT样本", ""):
            with self.subTest(bad_name=bad_name):
                self.assertIsNone(pick_strategy.evaluate("600001.SH", bad_name, bars))

    def test_exclude_insufficient_bars_and_bad_data(self) -> None:
        base = _build_breakout_bars(60)
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", base[:29]))
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", []))

        # 日期乱序
        unsorted = copy.deepcopy(base)
        unsorted[-2]["date_ms"], unsorted[-1]["date_ms"] = unsorted[-1]["date_ms"], unsorted[-2]["date_ms"]
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", unsorted))

        # 重复日期
        dup_ts = copy.deepcopy(base)
        dup_ts[-1]["date_ms"] = dup_ts[-2]["date_ms"]
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", dup_ts))

        # 价格逻辑矛盾 high < close
        bad_hl = copy.deepcopy(base)
        bad_hl[-1]["high_price"] = bad_hl[-1]["close_price"] - 0.1
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", bad_hl))

        # NaN / Inf / 布尔 / 负价 / 末日零成交量 / 一字僵死
        bad_nan = copy.deepcopy(base)
        bad_nan[-1]["close_price"] = float("nan")
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", bad_nan))

        bad_bool = copy.deepcopy(base)
        bad_bool[-1]["volume"] = True
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", bad_bool))

        bad_zero_vol = copy.deepcopy(base)
        bad_zero_vol[-1]["volume"] = 0
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", bad_zero_vol))

        flat_bar = copy.deepcopy(base)
        flat_bar[-1]["open_price"] = flat_bar[-1]["close_price"] = flat_bar[-1]["high_price"] = flat_bar[-1]["low_price"] = 11.34
        self.assertIsNone(pick_strategy.evaluate("600001.SH", "正常股", flat_bar))

    def test_reject_gap_up_overheated_and_chasing(self) -> None:
        # 1. 突破日大幅向上跳空 -> 放弃
        gap_bars = _build_breakout_bars(60)
        gap_bars[-1] = _make_bar(59, 11.45, 11.55, 11.60, 11.40, 220_000)
        self.assertIsNone(pick_strategy.evaluate("600002.SH", "跳空股", gap_bars))

        # 2. 突破日缩量（无放量确认）-> 放弃
        low_vol_breakout = _build_breakout_bars(60)
        low_vol_breakout[-1]["volume"] = 90_000.0
        self.assertIsNone(pick_strategy.evaluate("600002.SH", "无量突破", low_vol_breakout))

        # 3. 短期连续大涨过热（近 5 日涨幅超 18%）-> 放弃
        overheated = _build_breakout_bars(60)
        for k, price in enumerate((11.2, 11.7, 12.3, 12.9, 13.5), start=55):
            overheated[k] = _make_bar(k, price - 0.1, price, price + 0.15, price - 0.15, 200_000)
        self.assertIsNone(pick_strategy.evaluate("600002.SH", "过热股", overheated))

        # 4. 回踩日放量杀跌 -> 放弃
        heavy_drop = _build_pullback_bars(60)
        heavy_drop[-1] = _make_bar(59, 11.75, 11.25, 11.78, 11.20, 260_000)
        self.assertIsNone(pick_strategy.evaluate("002195.SZ", "放量破位", heavy_drop))

    def test_no_future_data_and_input_immutability(self) -> None:
        """前缀结果绝对不受未来 K 线影响，且不修改传入 bars。"""
        base = _build_breakout_bars(60)
        snapshot_before = copy.deepcopy(base)
        res_base = pick_strategy.evaluate("600519.SH", "无未来测试", base)
        self.assertEqual(base, snapshot_before, "evaluate 不得就地修改输入 bars")
        self.assertIsNotNone(res_base)

        # 追加极端未来 K 线后，重新评估前 60 根必须与原结果完全一致
        with_future = copy.deepcopy(base)
        for extra in range(1, 6):
            with_future.append(_make_bar(59 + extra, 15.0, 16.0, 16.5, 14.5, 999_999))
        res_prefix = pick_strategy.evaluate("600519.SH", "无未来测试", with_future[:60])
        self.assertEqual(res_prefix, res_base)

    def test_score_stock_qualified_and_unqualified(self) -> None:
        bars = _build_breakout_bars(60)
        hit = pick_strategy.score_stock("600519.SH", "模拟蓝筹", bars)
        self.assertTrue(hit["qualified"])
        self.assertGreaterEqual(hit["score"], 60.0)
        self.assertGreater(hit["target"], hit["entry"])

        # 制造震荡偏弱序列：未命中选股但仍应给出 0~59 客观打分和原因
        weak = [_make_bar(i, 10.0, 9.9 - (i % 3) * 0.05, 10.1, 9.7, 100_000) for i in range(40)]
        miss = pick_strategy.score_stock("000001.SZ", "偏弱测试", weak)
        self.assertFalse(miss["qualified"])
        self.assertLess(miss["score"], 60.0)
        self.assertGreater(miss["score"], 0.0)
        self.assertTrue(miss["reasons"])
        self.assertGreater(miss["target"], miss["entry"])

        # 浅跌破 MA20 与深跌破位应有明显区分度，避免弱势股扎堆 33.0
        shallow = [_make_bar(i, 10.0, 9.95 - (0.01 if i >= 35 else 0.0), 10.05, 9.85, 100_000) for i in range(40)]
        deep = [_make_bar(i, 10.0 - max(0, i - 25) * 0.18, 9.9 - max(0, i - 25) * 0.18, 10.05 - max(0, i - 25) * 0.18, 9.7 - max(0, i - 25) * 0.18, 180_000 if i == 39 else 100_000) for i in range(40)]
        s_shallow = pick_strategy.score_stock("000002.SZ", "浅跌测试", shallow)
        s_deep = pick_strategy.score_stock("000003.SZ", "深跌测试", deep)
        self.assertFalse(s_shallow["qualified"])
        self.assertFalse(s_deep["qualified"])
        self.assertGreater(s_shallow["score"], s_deep["score"])
        self.assertEqual(len(s_shallow.get("breakdown") or []), 5)
        for item in s_shallow["breakdown"]:
            self.assertIn("score", item)
            self.assertIn("max", item)
            self.assertTrue(item.get("detail"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
