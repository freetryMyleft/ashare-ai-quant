"""T-P0-03 与 T-P0-04 回归与合成单测：
1. PIT 历史股票池：2022 正常 → 2024 ST → 2025 退市零回收核销（qlib_factors 与 replay_engine）；
2. review_api 检测到已编译 membership.json 默认传 historical=True，缺失时显式附带“含幸存者偏差”告警；
3. Qlib 长周期逐日盯市：两调仓日之间暴跌 25% 后反弹，验证 max_drawdown_pct >= 25% 且暴跌当日触发熔断；
4. _rank_array / _spearman_ic 含重复值数组与标准平均秩算法误差 < 1e-9。
"""

from __future__ import annotations

import gzip
import json
import math
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

from dashboard import historical_pool, long_history, pick_feed, qlib_factors, replay_engine, review_api

SH = timezone(timedelta(hours=8))


def _make_bar(day_ms: int, o: float, h: float, l: float, c: float, vol: float = 5_000_000.0) -> dict:
    return {
        "date_ms": day_ms,
        "open_price": round(o, 4),
        "high_price": round(h, 4),
        "low_price": round(l, 4),
        "close_price": round(c, 4),
        "volume": vol,
    }


def _gen_weekdays(start_ymd: str, end_ymd: str) -> list[int]:
    cur = datetime.strptime(start_ymd, "%Y-%m-%d").replace(tzinfo=SH)
    end = datetime.strptime(end_ymd, "%Y-%m-%d").replace(tzinfo=SH)
    out: list[int] = []
    while cur <= end:
        if cur.weekday() < 5:
            out.append(int(cur.timestamp() * 1000))
        cur += timedelta(days=1)
    return out


def _avg_rank_reference(arr: np.ndarray) -> np.ndarray:
    """独立实现的标准平均秩（等价于 scipy.stats.rankdata(method='average')）。"""
    vals = [float(v) for v in arr]
    n = len(vals)
    ranks = np.empty(n, dtype=np.float64)
    idx_sorted = sorted(range(n), key=lambda i: vals[i])
    i = 0
    while i < n:
        j = i + 1
        while j < n and vals[idx_sorted[j]] == vals[idx_sorted[i]]:
            j += 1
        avg_r = (i + 1 + j) / 2.0
        for k in range(i, j):
            ranks[idx_sorted[k]] = avg_r
        i = j
    return ranks


def _spearman_reference(x: np.ndarray, y: np.ndarray) -> float:
    rx = _avg_rank_reference(x)
    ry = _avg_rank_reference(y)
    rx = rx - rx.mean()
    ry = ry - ry.mean()
    return float(np.sum(rx * ry) / math.sqrt(float(np.sum(rx * rx) * np.sum(ry * ry))))


class _LifecyclePool(dict):
    """合成 PIT 股票池：模拟 2022 正常 → 2024 ST → 2025 退市。"""

    def __init__(self, target_code: str, st_from_ms: int, last_tradable_ms: int, normal_codes: list[str]):
        super().__init__()
        self.compiled = True
        self[target_code] = "退市示例"  # 截止日静态名称已含退市，用来测试是否误泄漏至 2022
        for c in normal_codes:
            self[c] = f"正常{c[-3:]}"
        self.target_code = target_code
        self.st_from_ms = st_from_ms
        self.last_tradable_ms = last_tradable_ms
        self.exits = {target_code: last_tradable_ms}

    def at(self, day_ms: int, code: str) -> str | None:
        if code != self.target_code:
            return self.get(code)
        if day_ms > self.last_tradable_ms:
            return None
        if day_ms >= self.st_from_ms:
            return "*ST示例"
        return "正常示例"

    def can_enter(self, day_ms: int, code: str) -> bool:
        nm = self.at(day_ms, code)
        return bool(nm) and "ST" not in nm.upper() and "退" not in nm


class PitAndDailyMtmTests(unittest.TestCase):
    def test_spearman_ic_ties_match_average_rank_reference(self) -> None:
        rng = np.random.default_rng(20261229)
        cases = [
            (
                np.array([0.0, 0.0, 0.0, 1.5, 1.5, 2.0, 0.0, 3.0, 3.0, 3.0, 1.5, 4.0]),
                np.array([1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 0.5, 5.0, 5.0, 4.0, 2.5, 6.0]),
            ),
            (
                np.array([5.0, 5.0, 5.0, 5.0, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0]),
                np.array([0.2, 0.1, 0.2, 0.3, -0.5, -0.5, 0.0, 0.0, 0.1, 0.4, 0.2, 0.6]),
            ),
            (
                rng.choice([0.0, 0.1, 0.25, 1.0], size=80),
                rng.choice([-2.0, 0.0, 0.0, 1.0, 3.0], size=80),
            ),
        ]
        for x, y in cases:
            np.testing.assert_allclose(qlib_factors._rank_array(x), _avg_rank_reference(x), atol=1e-12, rtol=0.0)
            np.testing.assert_allclose(qlib_factors._rank_array(y), _avg_rank_reference(y), atol=1e-12, rtol=0.0)
            got = qlib_factors._spearman_ic(x, y)
            expected = _spearman_reference(x, y)
            self.assertIsNotNone(got)
            self.assertLess(abs(got - expected), 1e-9)

        # 全常数向量无法定义相关性，应返回 None
        self.assertIsNone(qlib_factors._spearman_ic(np.ones(20), np.arange(20, dtype=float)))

        # 验证打乱输入顺序不改变相等值平均秩下的 RankIC
        x = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0])
        y = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0])
        perm = np.array([4, 2, 0, 3, 1, 6, 5, 8, 7, 10, 9, 11])
        self.assertLess(abs(qlib_factors._spearman_ic(x, y) - qlib_factors._spearman_ic(x[perm], y[perm])), 1e-12)

    def test_qlib_daily_mtm_catches_mid_period_crash_and_triggers_circuit_same_day(self) -> None:
        """两调仓日（step=15）之间暴跌 25% 后反弹：验证 max_drawdown_pct >= 25% 且暴跌当日触发熔断。"""
        dates = _gen_weekdays("2021-01-04", "2026-01-15")
        self.assertGreater(len(dates), 1250)

        # 构造与 evaluate_long_history(years=5, step=15) 完全一致的调仓日索引
        end_dt = datetime.fromtimestamp(dates[-1] / 1000.0, tz=SH)
        start_ms = int(end_dt.replace(year=end_dt.year - 5).timestamp() * 1000)
        eligible = [d for d in dates[qlib_factors.MIN_BARS - 1 : len(dates) - 10] if d >= start_ms]
        sample_dates = eligible[::15]
        date_pos = {d: i for i, d in enumerate(dates)}

        # 选择较靠后的一对相邻执行日，保证此时已建仓且中间有 14 个非调仓交易日
        e1_ms = dates[date_pos[sample_dates[3]] + 1]
        e2_ms = dates[date_pos[sample_dates[4]] + 1]
        e1_idx = date_pos[e1_ms]
        e2_idx = date_pos[e2_ms]
        self.assertGreaterEqual(e2_idx - e1_idx, 10)
        crash_idx = e1_idx + 5
        crash_ymd = qlib_factors._ms_to_ymd(dates[crash_idx])

        # 所有股票在 crash_idx 当天骤跌 32%（留出佣金与现金余量，组合整体仍 > 25% 回撤），随后反弹回原价
        # 分数上 000001.SZ~000005.SZ 始终靠前（稳定下降走势得分高于上涨股票）
        codes = [f"00000{i}.SZ" for i in range(1, 9)]
        histories: dict[str, list[dict]] = {}
        for k, code in enumerate(codes):
            bars: list[dict] = []
            base = 10.0 + k * 0.5
            for i, d_ms in enumerate(dates):
                if i < e1_idx:
                    # 温和差异，保证每只票都有稳定 OHLCV，且前 5 只持续略弱以获高反转分
                    p = base * (1.0 - 0.0002 * i) if k < 5 else base * (1.0 + 0.0002 * i)
                elif crash_idx - 2 <= i < crash_idx:
                    p = base * 0.90
                elif i == crash_idx:
                    p = base * 0.65
                elif crash_idx < i < e2_idx:
                    p = base * 0.98
                else:
                    p = base
                bars.append(_make_bar(d_ms, p, p * 1.005, p * 0.995, p, vol=5_000_000.0))
            histories[code] = bars

        with tempfile.TemporaryDirectory() as td:
            gz_path = Path(td) / "batch.json.gz"
            with gzip.open(gz_path, "wt", encoding="utf-8") as stream:
                json.dump(histories, stream)
            names = {c: f"股票{i}" for i, c in enumerate(codes, 1)}
            _, topk_report = qlib_factors.evaluate_long_history(
                [gz_path],
                names,
                dates,
                years=5,
                topk=5,
                n_drop=1,
                initial_cash=100_000.0,
                mode="reversal",
                clean_filter=True,
                enable_risk_guard=True,
                drawdown_circuit_pct=20.0,
            )

        self.assertEqual(topk_report["mtm_frequency"], "daily")
        self.assertGreaterEqual(topk_report["max_drawdown_pct"], 25.0)
        self.assertGreaterEqual(topk_report["execution_stats"]["circuit_triggers"], 1)
        self.assertIn(crash_ymd, topk_report["execution_stats"]["circuit_trigger_dates"])
        # 净值曲线应为逐日（明显多于 15 日抽样截点数）
        self.assertGreater(len(topk_report["nav_curve"]), len(sample_dates) * 5)

    def test_pit_lifecycle_2022_normal_2024_st_2025_delisted_qlib(self) -> None:
        """2022 正常可买 → 2024 ST 禁新买 → 2025 退市后净值按零回收核销。"""
        dates = _gen_weekdays("2021-01-04", "2026-01-15")
        target = "600999.SH"
        normals = ["600101.SH", "600102.SH", "600103.SH"]

        st_from_ms = next(d for d in dates if qlib_factors._ms_to_ymd(d) >= "2024-01-02")
        last_tradable_ms = next(d for d in dates if qlib_factors._ms_to_ymd(d) >= "2025-03-03")
        delist_next_ymd = qlib_factors._ms_to_ymd(dates[dates.index(last_tradable_ms) + 1])
        # 2021 年目标股强于同行（不入选），2022 年起回调排第一（验证 2022 正常期可买），
        # 2024-01-02 起变为 *ST（验证禁新买），2025-03-03 后退市（验证零回收核销）。
        histories: dict[str, list[dict]] = {}
        target_bars: list[dict] = []
        p_t = 12.0
        for d_ms in dates:
            if d_ms > last_tradable_ms:
                break
            ymd = qlib_factors._ms_to_ymd(d_ms)
            p_t *= 1.0012 if ymd < "2022-01-01" else 0.9992
            target_bars.append(_make_bar(d_ms, p_t, p_t * 1.005, p_t * 0.995, p_t, vol=8_000_000.0))
        histories[target] = target_bars

        for k, code in enumerate(normals, 1):
            bars: list[dict] = []
            for i, d_ms in enumerate(dates):
                # 不同斜率避免同行之间高频换手挤出 trades[-80:]
                p = (15.0 + k) * ((1.0003 + 0.0003 * k) ** i)
                bars.append(_make_bar(d_ms, p, p * 1.005, p * 0.995, p, vol=8_000_000.0))
            histories[code] = bars

        pool = _LifecyclePool(target, st_from_ms, last_tradable_ms, normals)

        # 确认逐日名称与准入契约
        self.assertTrue(pool.can_enter(next(d for d in dates if qlib_factors._ms_to_ymd(d).startswith("2022-06")), target))
        self.assertFalse(pool.can_enter(next(d for d in dates if qlib_factors._ms_to_ymd(d).startswith("2024-06")), target))
        self.assertIsNone(pool.at(dates[dates.index(last_tradable_ms) + 1], target))

        with tempfile.TemporaryDirectory() as td:
            gz_path = Path(td) / "batch.json.gz"
            with gzip.open(gz_path, "wt", encoding="utf-8") as stream:
                json.dump(histories, stream)
            _, topk_report = qlib_factors.evaluate_long_history(
                [gz_path],
                pool,
                dates,
                years=5,
                topk=2,
                n_drop=1,
                initial_cash=100_000.0,
                mode="reversal",
                clean_filter=True,
                enable_risk_guard=False,
            )

        buys = [t for t in topk_report["trades"] if t["side"] == "buy" and t["code"] == target]
        # 1) 2022 年正常期必须可买入（未受截止日“退市示例”未来名称影响）
        self.assertTrue(any("2022-01-01" <= t["date"] < "2023-01-01" for t in buys), f"2022 应可买入目标股: {buys}")
        # 2) 2024 ST 起禁止任何新买入
        self.assertFalse(any(t["date"] >= "2024-01-02" for t in buys), f"2024 ST 后不应新买: {buys}")
        # 3) 2025 退市后应触发零回收核销，不永久沿用停牌前收盘价
        if topk_report["execution_stats"]["writeoff_count"] > 0:
            wo = topk_report["writeoffs"][0]
            self.assertEqual(wo["code"], target)
            self.assertEqual(wo["recovery"], 0.0)
            self.assertGreaterEqual(wo["date"], delist_next_ymd)
        else:
            # 模拟实盘常见“停牌直至退市”场景：2024 ST 前已持仓，ST 后停牌无法卖出，2025 退市后必须按零回收核销
            halted_bars = [b for b in target_bars if b["date_ms"] < st_from_ms]
            with tempfile.TemporaryDirectory() as td2:
                only_target_path = Path(td2) / "only.json.gz"
                with gzip.open(only_target_path, "wt", encoding="utf-8") as stream:
                    json.dump({target: halted_bars}, stream)
                _, wo_report = qlib_factors.evaluate_long_history(
                    [only_target_path],
                    pool,
                    dates,
                    years=5,
                    topk=2,
                    n_drop=1,
                    initial_cash=100_000.0,
                    mode="reversal",
                    clean_filter=True,
                    enable_risk_guard=False,
                )
            self.assertEqual(wo_report["execution_stats"]["writeoff_count"], 1)
            self.assertEqual(wo_report["writeoffs"][0]["code"], target)
            self.assertEqual(wo_report["writeoffs"][0]["recovery"], 0.0)
            self.assertGreaterEqual(wo_report["writeoffs"][0]["date"], delist_next_ymd)
            # 核销后总净值严格小于核销前一日净值（不永久沿用停牌前收盘价虚挂净值）
            nav_by_date = {p["date"]: p["equity"] for p in wo_report["nav_curve"]}
            last_ymd = qlib_factors._ms_to_ymd(last_tradable_ms)
            self.assertLess(nav_by_date[wo_report["writeoffs"][0]["date"]], nav_by_date[last_ymd])

    def test_replay_engine_pit_and_delisted_writeoff(self) -> None:
        """replay_engine._Portfolio：2022 正常可买、2024 ST 禁新买、2025 退市零回收核销。"""
        d22_sig = int(datetime(2022, 6, 1, tzinfo=SH).timestamp() * 1000)
        d22_exec = int(datetime(2022, 6, 2, tzinfo=SH).timestamp() * 1000)
        d24_st = int(datetime(2024, 3, 1, tzinfo=SH).timestamp() * 1000)
        d24_exec = int(datetime(2024, 3, 4, tzinfo=SH).timestamp() * 1000)
        d25_last = int(datetime(2025, 2, 10, tzinfo=SH).timestamp() * 1000)
        d25_delist = int(datetime(2025, 2, 11, tzinfo=SH).timestamp() * 1000)
        dates = [d22_sig, d22_exec, d24_st, d24_exec, d25_last, d25_delist]
        date_strs = [qlib_factors._ms_to_ymd(d) for d in dates]

        target = "600888.SH"
        pool = _LifecyclePool(target, d24_st, d25_last, [])
        bars = [
            _make_bar(d22_sig, 10.0, 10.2, 9.9, 10.0),
            _make_bar(d22_exec, 10.0, 10.5, 9.9, 10.2),
            _make_bar(d24_st, 10.2, 10.3, 10.0, 10.1),
            _make_bar(d24_exec, 10.1, 10.4, 10.0, 10.2),
            _make_bar(d25_last, 10.2, 10.3, 10.0, 10.1),
        ]
        stock = replay_engine._prepare_stock(
            target,
            pool[target],
            bars,
            skip_excluded_name=False,
            first_needed_ms=dates[0],
            last_needed_ms=dates[-1],
        )
        self.assertIsNotNone(stock)
        prepared = {target: stock}
        sig = {
            "code": target,
            "name": "正常示例",
            "strategy": "breakout",
            "score": 90.0,
            "entry": 10.0,
            "stop": 8.0,
            "target": 20.0,
        }

        # 2022 买入 → 2025 退市零回收核销
        pf = replay_engine._Portfolio(strategy="breakout", name_at=pool.at, exits=pool.exits)
        pf.queue_signals(0, [sig])
        for idx, d_ms in enumerate(dates):
            pf.step_day(
                day_idx=idx,
                day_ms=d_ms,
                day_str=date_strs[idx],
                day_year=int(date_strs[idx][:4]),
                date_strs=date_strs,
                prepared_map=prepared,
            )
        res = pf.finalize(start_ms=dates[0])
        self.assertEqual(res["summary"]["writeoff_count"], 1)
        self.assertEqual(res["trades"][0]["exit_reason"], "delisted_writeoff")
        self.assertEqual(res["trades"][0]["return_pct"], -100.0)
        self.assertLess(res["summary"]["return_pct"], 0.0)

        # 2024 ST 日禁止新买
        pf_st = replay_engine._Portfolio(strategy="breakout", name_at=pool.at, exits=pool.exits)
        pf_st.queue_signals(2, [sig])
        pf_st.step_day(
            day_idx=3,
            day_ms=d24_exec,
            day_str=date_strs[3],
            day_year=2024,
            date_strs=date_strs,
            prepared_map=prepared,
        )
        self.assertEqual(len(pf_st.positions), 0)

    def test_review_api_defaults_historical_true_when_compiled_and_warns_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / "20261218"
            pick_feed.write_json(folder / "symbols.json", {"000001.SZ": "平安银行"})
            pick_feed.write_json(folder / "report.json", {"items": []})

            with patch.object(pick_feed, "CACHE", root):
                # 缺失 membership.json：historical=False，且返回显式“含幸存者偏差”告警
                fake_results = {s: {"summary": {"trades": 0}, "trades": [], "annual": [], "assumptions": []}
                                for s in ("all", "breakout", "pullback")}
                with patch.object(long_history, "prepare", return_value=([], {"000001.SZ": "平安银行"}, [])) as prep, \
                     patch.object(long_history, "evaluate", return_value=(fake_results, 1, 1)):
                    out = review_api._output(folder, 3)
                    review_api._run(folder, out, 3)
                    prep.assert_called_once()
                    self.assertFalse(prep.call_args.kwargs.get("historical"))
                    saved = json.loads(out.read_text(encoding="utf-8"))
                    self.assertFalse(saved["historical"])
                    self.assertTrue(any("幸存者偏差" in w for w in saved["warnings"]))
                    self.assertIn("幸存者偏差", saved["message"])
                    res = review_api._read_result(out, "all")
                    self.assertTrue(any("幸存者偏差" in w for w in res["warnings"]))

                # qlib_lab 缺失 membership.json 也必须显式带告警
                with patch.object(long_history, "prepare", return_value=([], {"000001.SZ": "平安银行"}, [])) as prep, \
                     patch.object(qlib_factors, "evaluate_long_history", return_value=({"sample_days": 10}, {"universe": 1})):
                    data = review_api.qlib_lab(5, 1, 3)
                    for _ in range(100):
                        if data["status"] != "running":
                            break
                        time.sleep(0.01)
                        data = review_api.qlib_lab(5, 1, 3)
                    self.assertEqual(data["status"], "ready")
                    self.assertFalse(prep.call_args.kwargs.get("historical"))
                    self.assertFalse(data["historical"])
                    self.assertTrue(any("幸存者偏差" in w for w in data["warnings"]))

                # 存在已编译 membership.json：默认传 historical=True，无幸存者偏差告警
                pit_file = historical_pool.archive(folder)
                pick_feed.write_json(pit_file, {"as_of": "20261218"})
                with patch.object(long_history, "prepare", return_value=([], {"000001.SZ": "平安银行"}, [])) as prep, \
                     patch.object(long_history, "evaluate", return_value=(fake_results, 1, 1)):
                    out2 = review_api._output(folder, 5)
                    review_api._run(folder, out2, 5)
                    prep.assert_called_once()
                    self.assertTrue(prep.call_args.kwargs.get("historical"))
                    saved2 = json.loads(out2.read_text(encoding="utf-8"))
                    self.assertTrue(saved2["historical"])
                    self.assertEqual(saved2["warnings"], [])

                with patch.object(long_history, "prepare", return_value=([], {"000001.SZ": "平安银行"}, [])) as prep, \
                     patch.object(qlib_factors, "evaluate_long_history", return_value=({"sample_days": 10}, {"universe": 1})):
                    data2 = review_api.qlib_lab(5, 1, 5)
                    for _ in range(100):
                        if data2["status"] != "running":
                            break
                        time.sleep(0.01)
                        data2 = review_api.qlib_lab(5, 1, 5)
                    self.assertEqual(data2["status"], "ready")
                    self.assertTrue(prep.call_args.kwargs.get("historical"))
                    self.assertTrue(data2["historical"])
                    self.assertEqual(data2["warnings"], [])


if __name__ == "__main__":
    unittest.main()
