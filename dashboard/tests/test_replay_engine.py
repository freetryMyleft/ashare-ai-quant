#!/usr/bin/env python3
"""dashboard/replay_engine.py 离线单元测试（仅标准库 unittest）。"""

from __future__ import annotations

import copy
import random
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import pick_strategy  # noqa: E402
import replay_engine  # noqa: E402

DAY_MS = 86_400_000
BASE_TS = 1767225600000  # 2026-01-01 08:00:00+08:00

EXPECTED_SUMMARY_KEYS = {"signals", "trades", "win_rate", "return_pct", "max_drawdown"}
EXPECTED_TRADE_KEYS = {
    "shares","fees","net_pnl",
    "code",
    "name",
    "strategy",
    "signal_date",
    "entry_date",
    "exit_date",
    "entry",
    "stop",
    "target",
    "exit",
    "exit_reason",
    "return_pct",
    "reason",
}


def _make_dates(count: int = 61) -> list[int]:
    return [BASE_TS + i * DAY_MS for i in range(count)]


def _make_bar(
    date_ms: int,
    open_p: float,
    close_p: float,
    high_p: float,
    low_p: float,
    volume: float = 100_000.0,
) -> dict[str, Any]:
    return {
        "date_ms": date_ms,
        "open_price": round(open_p, 2),
        "close_price": round(close_p, 2),
        "high_price": round(high_p, 2),
        "low_price": round(low_p, 2),
        "volume": float(volume),
    }


def _make_flat_history(dates: list[int], price: float = 10.0) -> list[dict[str, Any]]:
    return [
        _make_bar(ms, price, price, price + 0.1, price - 0.1, 100_000.0)
        for ms in dates
    ]


def _make_signal(
    code: str,
    name: str,
    *,
    entry: float = 10.0,
    stop: float = 9.5,
    target: float = 11.0,
    score: float = 80.0,
    strategy: str = "breakout",
    reason: str = "测试形态突破信号",
) -> dict[str, Any]:
    return {
        "code": code,
        "name": name,
        "strategy": strategy,
        "price": round(entry * 0.995, 2),
        "entry": float(entry),
        "stop": float(stop),
        "target": float(target),
        "score": float(score),
        "reason": reason,
        "timing": "次日条件触发",
        "invalidation": "跌破止损失效",
    }


def _build_real_breakout_series(dates: list[int], signal_idx: int) -> list[dict[str, Any]]:
    """构造在 signal_idx 日真实命中 pick_strategy.evaluate(breakout) 的 61 日序列。"""
    bars: list[dict[str, Any]] = []
    trend_len = signal_idx - 20
    assert trend_len >= 10

    for i in range(trend_len):
        c = 9.0 + (1.6 * i) / max(1, trend_len - 1)
        o = c - 0.05
        h = c + 0.14
        l = o - 0.12
        bars.append(_make_bar(dates[i], o, c, h, l, 100_000.0))

    for j in range(20):
        idx = trend_len + j
        c = 10.65 + 0.018 * j + (0.04 if j % 2 == 0 else -0.03)
        o = c - 0.03
        h = min(11.10, c + 0.12)
        l = o - 0.12
        bars.append(_make_bar(dates[idx], o, c, h, l, 95_000.0 + (j % 3) * 4_000.0))

    # signal_idx 当日放量突破平台高点 11.10
    bars.append(_make_bar(dates[signal_idx], 11.02, 11.34, 11.40, 10.98, 220_000.0))

    # 后续 10+ 天：次日触发入场后缓步上涨至止盈
    for k in range(signal_idx + 1, len(dates)):
        offset = k - signal_idx
        if offset == 1:
            # 触发价约 11.40，次日开盘低于触发价、盘中突破触发价
            bars.append(_make_bar(dates[k], 11.35, 11.55, 11.60, 11.30, 160_000.0))
        elif offset == 2:
            bars.append(_make_bar(dates[k], 11.58, 12.10, 12.15, 11.50, 170_000.0))
        elif offset == 3:
            bars.append(_make_bar(dates[k], 12.12, 12.90, 13.00, 12.05, 180_000.0))
        else:
            base = 12.80 + 0.02 * offset
            bars.append(_make_bar(dates[k], base, base + 0.05, base + 0.12, base - 0.10, 120_000.0))
    return bars


class TestReplayEngine(unittest.TestCase):
    """全面验证回放引擎的交易规则、无未来信息、风控指标、空数据与性能。"""

    def test_empty_and_insufficient_data_returns_nulls(self) -> None:
        for histories, names, dates in [
            ({}, {}, []),
            ({}, {}, _make_dates(61)),
            ({"000001.SZ": _make_flat_history(_make_dates(10))}, {"000001.SZ": "平安银行"}, _make_dates(10)),
        ]:
            res = replay_engine.backtest(histories, names, dates)
            self.assertEqual(set(res.keys()), {"summary", "trades", "annual", "assumptions"})
            self.assertEqual(set(res["summary"].keys()), EXPECTED_SUMMARY_KEYS)
            self.assertEqual(res["summary"]["signals"], 0)
            self.assertEqual(res["summary"]["trades"], 0)
            self.assertIsNone(res["summary"]["win_rate"])
            self.assertIsNone(res["summary"]["return_pct"])
            self.assertIsNone(res["summary"]["max_drawdown"])
            self.assertEqual(res["trades"], [])
            self.assertEqual(res["annual"], [])
            self.assertTrue(all(isinstance(a, str) and a.strip() for a in res["assumptions"]))

        # 无效 start_ms 或过晚 start_ms（无完整 10 日后续）也应返回空结果
        dates = _make_dates(61)
        hist = {"000001.SZ": _make_flat_history(dates)}
        nm = {"000001.SZ": "平安银行"}
        for bad_start in (-1, 0, dates[-10], dates[-1] + DAY_MS):
            res = replay_engine.backtest(hist, nm, dates, start_ms=bad_start)
            self.assertEqual(res["summary"]["signals"], 0)
            self.assertEqual(res["summary"]["trades"], 0)
            self.assertIsNone(res["summary"]["return_pct"])
            self.assertEqual(res["annual"], [])

        # 非法 strategy 应抛出 ValueError
        with self.assertRaises(ValueError):
            replay_engine.backtest(hist, nm, dates, strategy="invalid")

    def test_no_future_information_leakage_and_signal_window_20_days(self) -> None:
        dates = _make_dates(61)
        code = "600519.SH"
        bars_a = _make_flat_history(dates, 10.0)
        bars_b = copy.deepcopy(bars_a)
        # 在最后 10 天写入极端异常与坏数据，绝不能影响之前的信号日
        for idx in range(51, 61):
            bars_b[idx]["close_price"] = -999.0
            bars_b[idx]["high_price"] = 9999.0

        seen_signal_dates: list[int] = []

        def spy_evaluate(c: str, n: str, sliced_bars: list[dict[str, Any]]) -> dict[str, Any] | None:
            last_ms = int(sliced_bars[-1]["date_ms"])
            seen_signal_dates.append(last_ms)
            # 严格校验切片中没有未来日期
            self.assertTrue(all(int(b["date_ms"]) <= last_ms for b in sliced_bars))
            return None

        histories_copy = copy.deepcopy({code: bars_a})
        names = {code: "贵州茅台"}

        with mock.patch.object(pick_strategy, "evaluate", side_effect=spy_evaluate):
            res_a = replay_engine.backtest({code: bars_a}, names, dates)

        # 61 天 -> 最近 20 个有完整 10 日后续的信号日为索引 31..50
        self.assertEqual(seen_signal_dates, dates[31:51])
        self.assertEqual(len(seen_signal_dates), 20)
        self.assertEqual(res_a["summary"]["signals"], 0)
        self.assertIsNone(res_a["summary"]["win_rate"])
        # 纯函数不修改入参
        self.assertEqual({code: bars_a}, histories_copy)

        # 替换未来数据后，使用真实 evaluate 对信号日 40 的信号输出应完全不受第 45 天之后改坏的影响
        real_a = _build_real_breakout_series(dates, 40)
        real_b = copy.deepcopy(real_a)
        for idx in range(41, 61):
            real_b[idx] = _make_bar(dates[idx], 10.0, 10.0, 10.1, 9.9, 100_000.0)
        # 让 real_b 在第 55 天出现坏点，验证第 40 天的信号依然能被正常识别（无未来污染）
        real_b[55]["close_price"] = -1.0

        res_real_b = replay_engine.backtest({code: real_b}, names, dates)
        self.assertGreaterEqual(res_real_b["summary"]["signals"], 1)

    def test_daily_top5_ranking_by_score_and_code_tiebreaker(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]
        codes = [f"00000{i}.SZ" for i in range(1, 9)]
        histories = {c: _make_flat_history(dates, 10.0) for c in codes}
        names = {c: f"股票{i}" for i, c in enumerate(codes, 1)}

        # 次日让全部股票都不触发（open=10.0, high=10.1 < entry=10.5）以单独验证信号 Top5
        scores = {
            "000001.SZ": 70.0,
            "000002.SZ": 92.0,
            "000003.SZ": 88.0,
            "000004.SZ": 88.0,
            "000005.SZ": 95.0,
            "000006.SZ": 85.0,
            "000007.SZ": 85.0,
            "000008.SZ": 60.0,
        }
        # 前 5 应为: 000005(95), 000002(92), 000003(88), 000004(88), 000006(85)
        # 让全部股票在 sig_idx+1 可触发，从而通过成交列表验证 Top5 恰好是这 5 只
        for c in codes:
            histories[c][sig_idx + 1] = _make_bar(dates[sig_idx + 1], 10.0, 10.6, 10.7, 9.9, 150_000.0)
            histories[c][sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.6, 11.5, 11.6, 10.5, 150_000.0)

        def fake_eval(code: str, name: str, bars: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(bars[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.5, stop=9.8, target=11.4, score=scores[code])
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest(histories, names, dates)

        self.assertEqual(res["summary"]["signals"], 5)
        self.assertEqual(res["summary"]["trades"], 5)
        traded_codes = {t["code"] for t in res["trades"]}
        self.assertEqual(traded_codes, {"000005.SZ", "000002.SZ", "000003.SZ", "000004.SZ", "000006.SZ"})

    def test_next_day_only_and_gap_up_skip(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]

        # 股票 A：次日未触及 entry，后日才涨过 entry -> 不成交
        bars_a = _make_flat_history(dates, 10.0)
        bars_a[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 10.0, 10.2, 10.4, 9.9)
        bars_a[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.2, 10.8, 11.0, 10.1)

        # 股票 B：次日跳空高开超过 entry -> 跳空放弃不成交
        bars_b = _make_flat_history(dates, 10.0)
        bars_b[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 10.6, 10.9, 11.1, 10.55)

        histories = {"000001.SZ": bars_a, "000002.SZ": bars_b}
        names = {"000001.SZ": "未触发股", "000002.SZ": "跳空放弃股"}

        def fake_eval(code: str, name: str, bars: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(bars[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.5, stop=9.8, target=11.9, score=85.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest(histories, names, dates)

        self.assertEqual(res["summary"]["signals"], 2)
        self.assertEqual(res["summary"]["trades"], 0)
        self.assertIsNone(res["summary"]["win_rate"])
        self.assertIsNone(res["summary"]["return_pct"])
        self.assertIsNone(res["summary"]["max_drawdown"])

    def test_t_plus_1_gap_stop_dual_touch_take_profit_and_time_exit(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]

        # 1. T+1 + 跳空止损用开盘：买入当日跌破止损也不卖，次日跳空低开 9.0 (< stop 9.5) 用开盘价 9.0 卖出
        bars_gap_stop = _make_flat_history(dates, 10.0)
        bars_gap_stop[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 9.4, 10.2, 9.2)
        bars_gap_stop[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 9.0, 9.3, 9.6, 8.9)

        # 2. 同日双触先止损：d+2 盘中同时触及 stop(9.5) 与 target(11.0)，优先按 9.5 止损
        bars_dual = _make_flat_history(dates, 10.0)
        bars_dual[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.1, 10.2, 9.8)
        bars_dual[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.1, 10.9, 11.2, 9.4)

        # 3. 止盈：d+1 当日触及 target(11.0) 不卖（T+1），d+2 触及 target 按 11.0 卖出
        bars_tp = _make_flat_history(dates, 10.0)
        bars_tp[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.8, 11.2, 9.85)
        bars_tp[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.8, 11.1, 11.3, 10.6)

        # 4. 10 日到期退出：全程在 (9.5, 11.0) 内震荡，在 sig_idx + 10 日以收盘价 10.42 退出
        bars_time = _make_flat_history(dates, 10.0)
        bars_time[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.1, 10.2, 9.85)
        for k in range(sig_idx + 2, sig_idx + 10):
            bars_time[k] = _make_bar(dates[k], 10.1, 10.2, 10.5, 9.8)
        bars_time[sig_idx + 10] = _make_bar(dates[sig_idx + 10], 10.2, 10.42, 10.6, 9.9)

        histories = {
            "000001.SZ": bars_gap_stop,
            "000002.SZ": bars_dual,
            "000003.SZ": bars_tp,
            "000004.SZ": bars_time,
        }
        names = {
            "000001.SZ": "跳空止损股",
            "000002.SZ": "双触止损股",
            "000003.SZ": "止盈股",
            "000004.SZ": "到期退出股",
        }

        def fake_eval(code: str, name: str, bars: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(bars[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.0, stop=9.5, target=11.0, score=85.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest(histories, names, dates, slippage_bps=0.0)

        self.assertEqual(res["summary"]["trades"], 4)
        self.assertEqual(res["summary"]["win_rate"], 50.0)
        by_code = {t["code"]: t for t in res["trades"]}

        for trade in res["trades"]:
            self.assertEqual(set(trade.keys()), EXPECTED_TRADE_KEYS)
            self.assertRegex(trade["signal_date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertRegex(trade["entry_date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertRegex(trade["exit_date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertGreater(trade["exit_date"], trade["entry_date"])

        self.assertEqual(by_code["000001.SZ"]["exit"], 9.0)
        self.assertEqual(by_code["000001.SZ"]["exit_reason"], "gap_stop")
        self.assertEqual(by_code["000001.SZ"]["exit_date"], replay_engine._ms_to_ymd(dates[sig_idx + 2]))

        self.assertEqual(by_code["000002.SZ"]["exit"], 9.5)
        self.assertEqual(by_code["000002.SZ"]["exit_reason"], "stop_loss")

        self.assertEqual(by_code["000003.SZ"]["exit"], 11.0)
        self.assertEqual(by_code["000003.SZ"]["exit_reason"], "take_profit")
        self.assertEqual(by_code["000003.SZ"]["exit_date"], replay_engine._ms_to_ymd(dates[sig_idx + 2]))

        self.assertEqual(by_code["000004.SZ"]["exit"], 10.42)
        self.assertEqual(by_code["000004.SZ"]["exit_reason"], "time_exit")
        self.assertEqual(by_code["000004.SZ"]["exit_date"], replay_engine._ms_to_ymd(dates[sig_idx + 10]))

    def test_transaction_costs_and_mtm_max_drawdown(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]

        # 初始资金 100,000，单票上限 20% = 20,000。
        # entry = 10.0 -> 可买 1900 股（成交额 19,000，买入佣金 5.0 + 过户费 0.19 = 5.19，总成本 19,005.19）
        bars = _make_flat_history(dates, 10.0)
        # d+1 买入，收盘 10.0 -> 权益 100,000 - 19,005.19 + 19,000 = 99,994.81
        bars[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.0, 10.1, 9.85)
        # d+2 浮盈拉升至收盘 10.90（未到 target 11.0）-> 权益 80,994.81 + 1900*10.90 = 101,704.81 (peak)
        bars[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.1, 10.9, 10.95, 10.0)
        # d+3 回调至收盘 9.60（未破 stop 9.5）-> 权益 80,994.81 + 1900*9.60 = 99,234.81
        # 盯市回撤 = (101,704.81 - 99,234.81) / 101,704.81 * 100 = 2.42859... -> 2.43%
        bars[sig_idx + 3] = _make_bar(dates[sig_idx + 3], 10.8, 9.6, 10.8, 9.55)
        # d+4 反弹触及 target 11.0 止盈卖出（显式 slippage_bps=0.0 验证纯手续费模型）：
        # 卖出成交额 = 1900 * 11.0 = 20,900
        # 卖出佣金 = 5.23 + 印花税 10.45 + 过户费 0.21 = 15.89
        # 卖出净额 = 20,900 - 15.89 = 20,884.11
        # 单笔净收益% = (20,884.11 - 19,005.19) / 19,005.19 * 100 = 9.886... -> 9.89%
        # 最终权益 = 80,994.81 + 20,884.11 = 101,878.92 -> 组合收益% = 1.88%
        bars[sig_idx + 4] = _make_bar(dates[sig_idx + 4], 9.7, 11.1, 11.2, 9.65)

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == sig_ms:
                return _make_signal(code, name, entry=10.0, stop=9.5, target=11.0, score=90.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest({"000001.SZ": bars}, {"000001.SZ": "平安银行"}, dates, slippage_bps=0.0)

        self.assertEqual(res["summary"]["trades"], 1)
        self.assertEqual(res["summary"]["win_rate"], 100.0)
        self.assertEqual(res["summary"]["return_pct"], 1.88)
        self.assertEqual(res["summary"]["max_drawdown"], 2.43)
        self.assertEqual(res["trades"][0]["return_pct"], 9.89)

    def test_no_duplicate_position_and_cash_cap(self) -> None:
        dates = _make_dates(61)
        sig1 = 40
        sig2 = 41

        # 6 只股票：前 5 只在 sig1 发信号并全在 sig1+1 触发且一直持有到期；
        # sig2 时 000001.SZ 重复发信号（同票不重复）+ 000006.SZ 发新信号（现金不足被上限拦截）
        codes = [f"00000{i}.SZ" for i in range(1, 7)]
        histories = {}
        for c in codes:
            bars = _make_flat_history(dates, 10.0)
            # 触发价 10.0，每只买 1900 股花 19,005，5 只共花 95,025，剩 4,975
            # 第 6 只触发价 55.0，1 手需 5,505 > 4,975，触发不了现金上限
            if c == "000006.SZ":
                bars = _make_flat_history(dates, 55.0)
                bars[sig2 + 1] = _make_bar(dates[sig2 + 1], 54.5, 55.5, 56.0, 54.0)
            else:
                bars[sig1 + 1] = _make_bar(dates[sig1 + 1], 9.9, 10.1, 10.2, 9.8)
                bars[sig2 + 1] = _make_bar(dates[sig2 + 1], 9.9, 10.1, 10.2, 9.8)
            histories[c] = bars
        names = {c: f"样本{i}" for i, c in enumerate(codes, 1)}

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            ms = int(sliced[-1]["date_ms"])
            if ms == dates[sig1] and code != "000006.SZ":
                return _make_signal(code, name, entry=10.0, stop=9.0, target=12.0, score=85.0)
            if ms == dates[sig2] and code == "000001.SZ":
                return _make_signal(code, name, entry=10.0, stop=9.0, target=12.0, score=90.0)
            if ms == dates[sig2] and code == "000006.SZ":
                return _make_signal(code, name, entry=55.0, stop=50.0, target=65.0, score=88.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest(histories, names, dates)

        self.assertEqual(res["summary"]["signals"], 7)
        # 仅前 5 只成交，000001.SZ 未重复开仓，000006.SZ 因现金上限未成交
        self.assertEqual(res["summary"]["trades"], 5)
        self.assertEqual({t["code"] for t in res["trades"]}, set(codes[:5]))

    def test_prefilter_exact_equivalence_with_real_pick_strategy(self) -> None:
        dates = _make_dates(61)
        rng = random.Random(20261217)
        histories: dict[str, list[dict[str, Any]]] = {}
        names: dict[str, str] = {}

        # 放 3 只真实 breakout 股票 + 1 只 ST 股票 + 40 只随机游走股票
        histories["600519.SH"] = _build_real_breakout_series(dates, 40)
        names["600519.SH"] = "贵州茅台"
        histories["000858.SZ"] = _build_real_breakout_series(dates, 45)
        names["000858.SZ"] = "五粮液"
        histories["600000.SH"] = _build_real_breakout_series(dates, 40)
        names["600000.SH"] = "*ST示例"

        for i in range(40):
            code = f"300{i:03d}.SZ"
            names[code] = f"随机股{i}"
            px = 10.0 + rng.random() * 20.0
            bars = []
            for ms in dates:
                ret = rng.uniform(-0.04, 0.045)
                o = px
                c = max(1.0, px * (1.0 + ret))
                h = max(o, c) * (1.0 + rng.uniform(0.002, 0.025))
                l = min(o, c) * (1.0 - rng.uniform(0.002, 0.025))
                v = rng.uniform(40_000, 260_000)
                bars.append(_make_bar(ms, o, c, h, l, v))
                px = c
            histories[code] = bars

        fast_res = replay_engine.backtest(histories, names, dates)

        # 用薄包装绕过预筛，强制每只股票每个信号日都直接调用真实 pick_strategy.evaluate
        orig_eval = pick_strategy.evaluate
        with mock.patch.object(pick_strategy, "evaluate", side_effect=lambda c, n, b: orig_eval(c, n, b)):
            brute_res = replay_engine.backtest(histories, names, dates)

        self.assertGreaterEqual(fast_res["summary"]["trades"], 2)
        self.assertEqual(fast_res, brute_res)
        # ST 标的绝不出现
        self.assertNotIn("600000.SH", {t["code"] for t in fast_res["trades"]})

    def test_performance_5000_stocks_61_days(self) -> None:
        dates = _make_dates(61)
        rng = random.Random(42)
        histories: dict[str, list[dict[str, Any]]] = {}
        names: dict[str, str] = {}

        # 构造 5000 只股票 × 61 天（含若干真实突破股和大量常态震荡/趋势股）
        template_breakout = _build_real_breakout_series(dates, 42)
        base_templates: list[list[dict[str, Any]]] = []
        for t_idx in range(25):
            px = 8.0 + t_idx * 0.7
            series = []
            for ms in dates:
                ret = rng.uniform(-0.03, 0.032)
                o = px
                c = max(1.5, px * (1.0 + ret))
                h = max(o, c) * 1.012
                l = min(o, c) * 0.988
                v = 100_000.0 * rng.uniform(0.6, 1.8)
                series.append(_make_bar(ms, o, c, h, l, v))
                px = c
            base_templates.append(series)

        for i in range(5000):
            code = f"{i:06d}.SZ"
            names[code] = f"样本股{i}"
            histories[code] = template_breakout if i < 10 else base_templates[i % len(base_templates)]

        t0 = time.perf_counter()
        res = replay_engine.backtest(histories, names, dates)
        elapsed = time.perf_counter() - t0

        self.assertGreaterEqual(res["summary"]["trades"], 1)
        self.assertLess(elapsed, 5.0, f"5000 股回放耗时过长: {elapsed:.2f}s")

    def test_start_ms_with_warmup_and_non_trading_day_alignment(self) -> None:
        # 120 天序列：前 60 天作为预热，第 60 天为真实突破信号日
        dates = _make_dates(120)
        code = "600519.SH"
        bars = _build_real_breakout_series(dates, 60)
        names = {code: "贵州茅台"}

        # 精确传入第 60 天作为 start_ms：利用前 60 天预热数据，首日即可触发真实突破信号
        res_exact = replay_engine.backtest({code: bars}, names, dates, start_ms=dates[60])
        self.assertGreaterEqual(res_exact["summary"]["signals"], 1)
        self.assertGreaterEqual(res_exact["summary"]["trades"], 1)
        self.assertEqual(res_exact["trades"][0]["signal_date"], replay_engine._ms_to_ymd(dates[60]))
        self.assertTrue(any("预热" in a for a in res_exact["assumptions"]))

        # 传入非交易日时间戳（位于 dates[59] 与 dates[60] 之间），应自动对齐到 dates[60]
        non_trading_ms = dates[59] + DAY_MS // 2
        res_aligned = replay_engine.backtest({code: bars}, names, dates, start_ms=non_trading_ms)
        self.assertEqual(res_aligned["summary"], res_exact["summary"])
        self.assertEqual(res_aligned["trades"], res_exact["trades"])
        self.assertEqual(res_aligned["annual"], res_exact["annual"])

        # 验证扫描范围恰好为 dates[60 : 120 - 10]（共 50 个信号日）
        seen_dates: list[int] = []

        def spy_eval(c: str, n: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            seen_dates.append(int(sliced[-1]["date_ms"]))
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=spy_eval):
            replay_engine.backtest({code: bars}, names, dates, start_ms=dates[60])
        self.assertEqual(seen_dates, dates[60:110])

    def test_window_truncation_60_bars_and_long_history_equivalence(self) -> None:
        # 240 天长序列，验证每次 evaluate 仅传最多 60 根日线，且与传全量前缀结果完全一致
        dates = _make_dates(240)
        rng = random.Random(20260601)
        histories: dict[str, list[dict[str, Any]]] = {
            "600519.SH": _build_real_breakout_series(dates, 90),
            "000858.SZ": _build_real_breakout_series(dates, 180),
        }
        names: dict[str, str] = {"600519.SH": "贵州茅台", "000858.SZ": "五粮液"}
        for i in range(15):
            code = f"300{i:03d}.SZ"
            names[code] = f"长测股{i}"
            px = 12.0 + i * 0.5
            bars = []
            for ms in dates:
                ret = rng.uniform(-0.035, 0.038)
                o = px
                c = max(1.5, px * (1.0 + ret))
                h = max(o, c) * (1.0 + rng.uniform(0.002, 0.02))
                l = min(o, c) * (1.0 - rng.uniform(0.002, 0.02))
                v = rng.uniform(50_000, 240_000)
                bars.append(_make_bar(ms, o, c, h, l, v))
                px = c
            histories[code] = bars

        max_slice_len = 0
        orig_eval = pick_strategy.evaluate

        def spy_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            nonlocal max_slice_len
            max_slice_len = max(max_slice_len, len(sliced))
            last_ms = int(sliced[-1]["date_ms"])
            self.assertLessEqual(len(sliced), replay_engine.EVAL_WINDOW_BARS)
            self.assertTrue(all(int(b["date_ms"]) <= last_ms for b in sliced))
            return orig_eval(code, name, sliced)

        fast_res = replay_engine.backtest(histories, names, dates, start_ms=dates[60])
        with mock.patch.object(pick_strategy, "evaluate", side_effect=spy_eval):
            spy_res = replay_engine.backtest(histories, names, dates, start_ms=dates[60])

        self.assertEqual(max_slice_len, replay_engine.EVAL_WINDOW_BARS)
        self.assertGreaterEqual(fast_res["summary"]["trades"], 2)
        self.assertEqual(fast_res, spy_res)

        # 验证截断 60 根与传全量前缀对同一真实 evaluate 的输出完全一致
        for code in ("600519.SH", "000858.SZ"):
            full_bars = histories[code]
            for idx in (90, 180):
                self.assertEqual(
                    orig_eval(code, names[code], full_bars[: idx + 1]),
                    orig_eval(code, names[code], full_bars[idx + 1 - 60 : idx + 1]),
                )

    def test_strategy_filtering_independent_top5_and_independent_capital(self) -> None:
        dates = _make_dates(61)
        sig_idx = 40
        sig_ms = dates[sig_idx]

        # 构造 6 只 breakout + 6 只 pullback
        breakout_codes = [f"60000{i}.SH" for i in range(1, 7)]
        pullback_codes = [f"00000{i}.SZ" for i in range(1, 7)]
        all_codes = breakout_codes + pullback_codes

        histories: dict[str, list[dict[str, Any]]] = {}
        names: dict[str, str] = {}
        for c in all_codes:
            bars = _make_flat_history(dates, 10.0)
            bars[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.2, 10.3, 9.85, 150_000.0)
            # breakout 全部止盈 (+10%)，pullback 全部止损 (-5%)，方便校验独立资金收益
            if c in breakout_codes:
                bars[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.3, 11.1, 11.2, 10.2, 150_000.0)
            else:
                bars[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 9.8, 9.4, 9.9, 9.3, 150_000.0)
            histories[c] = bars
            names[c] = f"标的{c}"

        scores = {
            "600001.SH": 96.0,
            "600002.SH": 92.0,
            "600003.SH": 88.0,
            "600004.SH": 84.0,
            "600005.SH": 80.0,
            "600006.SH": 76.0,
            "000001.SZ": 94.0,
            "000002.SZ": 90.0,
            "000003.SZ": 86.0,
            "000004.SZ": 82.0,
            "000005.SZ": 78.0,
            "000006.SZ": 74.0,
        }

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) != sig_ms:
                return None
            strat = "breakout" if code in breakout_codes else "pullback"
            return _make_signal(
                code,
                name,
                entry=10.0,
                stop=9.5,
                target=11.0,
                score=scores[code],
                strategy=strat,
            )

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res_all = replay_engine.backtest(histories, names, dates, strategy="all")
            res_bo = replay_engine.backtest(histories, names, dates, strategy="breakout")
            res_pb = replay_engine.backtest(histories, names, dates, strategy="pullback")

        # all 取全局前 5：600001(96), 000001(94), 600002(92), 000002(90), 600003(88)
        self.assertEqual(res_all["summary"]["signals"], 5)
        self.assertEqual(res_all["summary"]["trades"], 5)
        self.assertEqual(
            {t["code"] for t in res_all["trades"]},
            {"600001.SH", "000001.SZ", "600002.SH", "000002.SZ", "600003.SH"},
        )
        self.assertEqual(res_all["summary"]["win_rate"], 60.0)

        # breakout 独立过滤后取前 5：600001..600005，全胜且独立 10 万资金收益显著高于 all
        self.assertEqual(res_bo["summary"]["signals"], 5)
        self.assertEqual(res_bo["summary"]["trades"], 5)
        self.assertEqual({t["code"] for t in res_bo["trades"]}, set(breakout_codes[:5]))
        self.assertTrue(all(t["strategy"] == "breakout" for t in res_bo["trades"]))
        self.assertEqual(res_bo["summary"]["win_rate"], 100.0)
        self.assertGreater(res_bo["summary"]["return_pct"], res_all["summary"]["return_pct"])

        # pullback 独立过滤后取前 5：000001..000005，全亏且独立 10 万资金
        self.assertEqual(res_pb["summary"]["signals"], 5)
        self.assertEqual(res_pb["summary"]["trades"], 5)
        self.assertEqual({t["code"] for t in res_pb["trades"]}, set(pullback_codes[:5]))
        self.assertTrue(all(t["strategy"] == "pullback" for t in res_pb["trades"]))
        self.assertEqual(res_pb["summary"]["win_rate"], 0.0)
        self.assertLess(res_pb["summary"]["return_pct"], 0.0)

    def test_backtest_all_matches_single_and_shares_signal_computation(self) -> None:
        dates = _make_dates(90)
        sig1, sig2 = 45, 55
        histories = {
            "600001.SH": _make_flat_history(dates, 10.0),
            "000001.SZ": _make_flat_history(dates, 10.0),
        }
        names = {"600001.SH": "突破股", "000001.SZ": "回踩股"}
        histories["600001.SH"][sig1 + 1] = _make_bar(dates[sig1 + 1], 9.9, 10.2, 10.3, 9.85)
        histories["600001.SH"][sig1 + 2] = _make_bar(dates[sig1 + 2], 10.3, 11.1, 11.2, 10.2)
        histories["000001.SZ"][sig2 + 1] = _make_bar(dates[sig2 + 1], 9.9, 10.2, 10.3, 9.85)
        histories["000001.SZ"][sig2 + 2] = _make_bar(dates[sig2 + 2], 10.3, 11.1, 11.2, 10.2)

        eval_calls = 0

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            nonlocal eval_calls
            eval_calls += 1
            ms = int(sliced[-1]["date_ms"])
            if code == "600001.SH" and ms == dates[sig1]:
                return _make_signal(code, name, entry=10.0, stop=9.5, target=11.0, score=88.0, strategy="breakout")
            if code == "000001.SZ" and ms == dates[sig2]:
                return _make_signal(code, name, entry=10.0, stop=9.5, target=11.0, score=85.0, strategy="pullback")
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            combined = replay_engine.backtest_all(histories, names, dates, dates[40])
            calls_combined = eval_calls

            eval_calls = 0
            single_all = replay_engine.backtest(histories, names, dates, start_ms=dates[40], strategy="all")
            calls_single = eval_calls

            single_bo = replay_engine.backtest(histories, names, dates, start_ms=dates[40], strategy="breakout")
            single_pb = replay_engine.backtest(histories, names, dates, start_ms=dates[40], strategy="pullback")

        self.assertEqual(set(combined.keys()), {"all", "breakout", "pullback"})
        self.assertEqual(combined["all"], single_all)
        self.assertEqual(combined["breakout"], single_bo)
        self.assertEqual(combined["pullback"], single_pb)
        # backtest_all 共享信号扫描，调用次数与单次 backtest("all") 相同（非 3 倍）
        self.assertEqual(calls_combined, calls_single)

    def test_annual_year_end_mark_to_market_across_years(self) -> None:
        # 2024-12-20 起连续 45 天，横跨 2024 与 2025 两个日历年
        # 2024-12-20 08:00:00+08:00 = 1734652800000
        start_ts = 1734652800000
        dates = [start_ts + i * DAY_MS for i in range(45)]
        # 第 10 天 = 2024-12-30（信号日），第 11 天 = 2024-12-31（买入日 & 2024 年末盯市日）
        # 第 12 天 = 2025-01-01（在 2025 年止盈平仓）
        sig_idx = 10
        self.assertEqual(replay_engine._ms_to_ymd(dates[sig_idx]), "2024-12-30")
        self.assertEqual(replay_engine._ms_to_ymd(dates[sig_idx + 1]), "2024-12-31")
        self.assertEqual(replay_engine._ms_to_ymd(dates[sig_idx + 2]), "2025-01-01")

        bars = _make_flat_history(dates, 10.0)
        # 2024-12-31 买入 1900 股（成本 19,005，余现 80,995），当日收盘 10.50 -> 年末权益 80,995 + 19,950 = 100,945 (+0.95%)
        bars[sig_idx + 1] = _make_bar(dates[sig_idx + 1], 9.9, 10.5, 10.6, 9.85)
        # 2025-01-01 触及 target 11.0 止盈 -> 卖出净额 20,884.32，最终权益 101,879.32
        # 2025 年收益率 = (101,879.32 - 100,945.0) / 100,945.0 * 100 = 0.92557... -> 0.93%
        bars[sig_idx + 2] = _make_bar(dates[sig_idx + 2], 10.6, 11.1, 11.2, 10.5)

        def fake_eval(code: str, name: str, sliced: list[dict[str, Any]]) -> dict[str, Any] | None:
            if int(sliced[-1]["date_ms"]) == dates[sig_idx]:
                return _make_signal(code, name, entry=10.0, stop=9.5, target=11.0, score=90.0)
            return None

        with mock.patch.object(pick_strategy, "evaluate", side_effect=fake_eval):
            res = replay_engine.backtest(
                {"000001.SZ": bars},
                {"000001.SZ": "平安银行"},
                dates,
                start_ms=dates[5],
                slippage_bps=0.0,
            )

        self.assertEqual(res["summary"]["trades"], 1)
        self.assertEqual(res["summary"]["return_pct"], 1.88)
        self.assertEqual(
            res["annual"],
            [
                {"year": 2024, "return_pct": 0.94, "trades": 0},
                {"year": 2025, "return_pct": 0.93, "trades": 1},
            ],
        )
        self.assertEqual(sum(item["trades"] for item in res["annual"]), res["summary"]["trades"])

    def test_long_horizon_backtest_all_performance(self) -> None:
        # 300 只股票 × 500 天（横跨 2 年），验证 backtest_all 长测性能与年度结构
        dates = _make_dates(500)
        rng = random.Random(2026)
        histories: dict[str, list[dict[str, Any]]] = {}
        names: dict[str, str] = {}

        template_bo = _build_real_breakout_series(dates, 120)
        base_templates: list[list[dict[str, Any]]] = []
        for t_idx in range(15):
            px = 10.0 + t_idx * 0.6
            series = []
            for ms in dates:
                ret = rng.uniform(-0.03, 0.032)
                o = px
                c = max(1.5, px * (1.0 + ret))
                h = max(o, c) * 1.012
                l = min(o, c) * 0.988
                v = 100_000.0 * rng.uniform(0.6, 1.8)
                series.append(_make_bar(ms, o, c, h, l, v))
                px = c
            base_templates.append(series)

        for i in range(300):
            code = f"{i:06d}.SZ"
            names[code] = f"长测样本{i}"
            histories[code] = template_bo if i < 5 else base_templates[i % len(base_templates)]

        t0 = time.perf_counter()
        results = replay_engine.backtest_all(histories, names, dates, dates[60])
        elapsed = time.perf_counter() - t0

        self.assertEqual(set(results.keys()), {"all", "breakout", "pullback"})
        self.assertGreaterEqual(results["all"]["summary"]["trades"], 1)
        self.assertGreaterEqual(len(results["all"]["annual"]), 2)
        self.assertLess(elapsed, 5.0, f"300 股 × 500 天 backtest_all 耗时过长: {elapsed:.2f}s")


if __name__ == "__main__":
    unittest.main()
