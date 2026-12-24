#!/usr/bin/env python3
"""rolling_sim 退市零回收压力测试核销（names.exits）独立单元测试（纯离线、无网络）。"""

from __future__ import annotations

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
    vol: float = 1_000_000.0,
    prev_close: float | None = None,
) -> tuple[float, float, float, float, float, float | None]:
    cp = open_p if close_p is None else close_p
    hp = max(open_p, cp) * 1.01
    lp = min(open_p, cp) * 0.99
    pc = open_p if prev_close is None else prev_close
    return (open_p, cp, hp, lp, vol, pc)


class PoolWithExits(dict):
    """模拟带有 at() 与可选 exits 属性的股票目录对象。"""

    def __init__(
        self,
        current: dict[str, str],
        *,
        snapshots: dict[int, dict[str, str | None]] | None = None,
        exits: dict[str, int] | None = None,
    ) -> None:
        super().__init__(current)
        self.current = dict(current)
        self.snapshots = snapshots or {}
        if exits is not None:
            self.exits = exits

    def at(self, day: int, code: str) -> str | None:
        if day in self.snapshots:
            return self.snapshots[day].get(code, self.current.get(code))
        return self.current.get(code)


class TestRollingSimExits(unittest.TestCase):
    def _build_two_stock_scenario(self, n_days: int = 8):
        dates = _make_dates(n_days)
        codes = ["600001.SH", "600002.SH"]
        bars: dict[int, dict[str, tuple[float, float, float, float, float, float | None]]] = {}
        rankings: dict[int, list[tuple[float, str, float]]] = {}
        regimes = {d: {"state": "bull", "exposure": 1.0} for d in dates}

        for idx, d_ms in enumerate(dates):
            day_bars: dict[str, tuple[float, float, float, float, float, float | None]] = {
                codes[1]: _make_bar(10.0, 10.0, prev_close=10.0),
            }
            # 600001.SH 在第 0~3 天有行情（第 3 天收盘 8.0），第 4 天起无行情
            if idx <= 3:
                px = 10.0 if idx <= 2 else 8.0
                prev_px = 10.0
                day_bars[codes[0]] = _make_bar(px, px, prev_close=prev_px)
            bars[d_ms] = day_bars
            rankings[d_ms] = [(95.0, codes[0], 0.02), (90.0, codes[1], 0.02)]
        return dates, rankings, bars, regimes, codes

    def test_default_without_exits_keeps_legacy_behavior(self) -> None:
        dates, rankings, bars, regimes, codes = self._build_two_stock_scenario(n_days=8)
        plain_names = {codes[0]: "退市样例", codes[1]: "正常样例"}

        res = rs.simulate(
            dates,
            rankings,
            bars,
            plain_names,
            regimes,
            offset=0,
            dynamic=False,
            topk=2,
            n_drop=1,
            rebalance_step=15,
        )

        self.assertEqual(res["writeoffs"], [])
        self.assertEqual(res["execution_stats"]["writeoff_count"], 0)
        self.assertEqual(res["execution_stats"]["writeoff_amount"], 0.0)
        # 无 exits 时停牌无价沿用最后收盘价 8.0 冻结，后续净值不再变化
        self.assertEqual(res["nav"][3], res["nav"][4])
        self.assertEqual(res["nav"][4], res["nav"][-1])

    def test_delisted_holding_written_off_once_with_zero_recovery_and_no_fake_trade(self) -> None:
        dates, rankings, bars, regimes, codes = self._build_two_stock_scenario(n_days=8)
        delist_code, alive_code = codes
        last_tradable_ms = dates[3]

        # 模拟买入日和最后可交易日目录中均有该股名称，退市后当日目录中已无该股名称
        snapshots = {
            dates[1]: {delist_code: "退市样例"},
            last_tradable_ms: {delist_code: "退市样例"},
            dates[4]: {delist_code: None},
        }
        names = PoolWithExits(
            {alive_code: "正常样例"},
            snapshots=snapshots,
            exits={delist_code: last_tradable_ms},
        )
        # 无 exits 对照组
        plain_names = {delist_code: "退市样例", alive_code: "正常样例"}

        res_plain = rs.simulate(
            dates, rankings, bars, plain_names, regimes,
            offset=0, dynamic=False, topk=2, n_drop=1, rebalance_step=15,
        )
        res = rs.simulate(
            dates, rankings, bars, names, regimes,
            offset=0, dynamic=False, topk=2, n_drop=1, rebalance_step=15,
        )

        # 不伪造成交：交易流水、成交笔数、总手续费与对照组完全一致
        self.assertEqual(res["trades"], res_plain["trades"])
        self.assertEqual(res["trade_count"], res_plain["trade_count"])
        self.assertEqual(res["total_fees"], res_plain["total_fees"])
        self.assertFalse(any(t["side"] == "sell" and t["code"] == delist_code for t in res["trades"]))

        # 仅在首次超过最后可交易日（dates[4]）核销一次
        self.assertEqual(len(res["writeoffs"]), 1)
        wo = res["writeoffs"][0]
        buy_trade = next(t for t in res["trades"] if t["code"] == delist_code and t["side"] == "buy")
        expected_amount = round(buy_trade["shares"] * 8.0, 2)

        self.assertEqual(wo["code"], delist_code)
        self.assertEqual(wo["name"], "退市样例")
        self.assertEqual(wo["date"], qf._ms_to_ymd(dates[4]))
        self.assertEqual(wo["date_ms"], dates[4])
        self.assertEqual(wo["shares"], buy_trade["shares"])
        self.assertEqual(wo["last_price"], 8.0)
        self.assertEqual(wo["amount"], expected_amount)
        self.assertEqual(wo["recovery"], 0.0)
        self.assertEqual(wo["last_tradable_date_ms"], last_tradable_ms)
        self.assertIn("核销", wo["reason"])
        self.assertEqual(res["execution_stats"]["writeoff_count"], 1)
        self.assertEqual(res["execution_stats"]["writeoff_amount"], expected_amount)

        # 末日及之前（0..3）净值与对照组完全一致，绝无前视偏差
        self.assertEqual(res["nav"][:4], res_plain["nav"][:4])
        # 第 4 天起核销计入净值，净值正好比冻结市值少 expected_amount，且后续不再重复扣减
        for idx in range(4, len(dates)):
            self.assertAlmostEqual(res["nav"][idx], round(res_plain["nav"][idx] - expected_amount, 2), places=2)
        self.assertAlmostEqual(res["final_equity"], res["nav"][-1], places=2)
        self.assertGreater(res["max_drawdown"], res_plain["max_drawdown"])

    def test_no_lookahead_does_not_filter_or_presell_future_delisted_stock(self) -> None:
        dates, rankings, bars, regimes, codes = self._build_two_stock_scenario(n_days=6)
        delist_code, alive_code = codes
        # 第 3 天是最后可交易日，且第 3 天本身停牌无价；第 4 天才超过最后可交易日
        bars[dates[3]].pop(delist_code, None)

        names_with_exits = PoolWithExits(
            {delist_code: "退市样例", alive_code: "正常样例"},
            exits={delist_code: dates[3]},
        )
        names_plain = {delist_code: "退市样例", alive_code: "正常样例"}

        # 调仓步长=1，确保在 dates[2] 和 dates[3] 都有调仓机会，验证不会因未来退市提前卖出或过滤买入
        res_exits = rs.simulate(
            dates, rankings, bars, names_with_exits, regimes,
            offset=0, dynamic=False, topk=2, n_drop=1, rebalance_step=1,
        )
        res_plain = rs.simulate(
            dates, rankings, bars, names_plain, regimes,
            offset=0, dynamic=False, topk=2, n_drop=1, rebalance_step=1,
        )

        # 第 1 天仍然正常买入了未来会退市的股票
        self.assertTrue(any(t["code"] == delist_code and t["side"] == "buy" for t in res_exits["trades"]))
        # 第 3 天（d_ms == last_day_ms）即使无价也不核销，0..3 天净值与对照组完全一致
        self.assertEqual(res_exits["nav"][:4], res_plain["nav"][:4])
        # 第 4 天（首次 d_ms > last_day_ms 且无价）才触发核销
        self.assertEqual(len(res_exits["writeoffs"]), 1)
        self.assertEqual(res_exits["writeoffs"][0]["date_ms"], dates[4])

    def test_no_writeoff_if_sold_before_or_on_exit_day(self) -> None:
        dates, rankings, bars, regimes, codes = self._build_two_stock_scenario(n_days=8)
        delist_code, alive_code = codes
        extra_code = "600003.SH"
        for d_ms in dates:
            bars[d_ms][extra_code] = _make_bar(10.0, 10.0, prev_close=10.0)
            rankings[d_ms] = [(95.0, delist_code, 0.02), (90.0, alive_code, 0.02), (80.0, extra_code, 0.02)]

        # 第 3 天价格 9.5（正常波动非跌停），第 2 天收盘把 delist_code 排到榜尾 -> 第 3 天（最后可交易日当天）开盘正常卖出
        bars[dates[3]][delist_code] = _make_bar(9.5, 9.5, prev_close=10.0)
        rankings[dates[2]] = [(95.0, alive_code, 0.02), (90.0, extra_code, 0.02), (10.0, delist_code, 0.02)]

        names = PoolWithExits(
            {delist_code: "退市样例", alive_code: "正常样例", extra_code: "替补样例"},
            exits={delist_code: dates[3]},
        )
        res = rs.simulate(
            dates, rankings, bars, names, regimes,
            offset=0, dynamic=False, topk=2, n_drop=1, rebalance_step=2,
        )

        # 第 3 天已正常卖出，末日后不再持有 -> 不触发核销
        self.assertTrue(any(t["code"] == delist_code and t["side"] == "sell" and t["date_ms"] == dates[3] for t in res["trades"]))
        self.assertEqual(res["writeoffs"], [])
        self.assertEqual(res["execution_stats"]["writeoff_count"], 0)

    def test_writeoff_waits_until_price_is_actually_missing_after_exit_day(self) -> None:
        dates, rankings, bars, regimes, codes = self._build_two_stock_scenario(n_days=7)
        delist_code, alive_code = codes
        # 设定 exits 为 dates[2]，但 dates[3] 仍有真实价格，dates[4] 起才无价
        names = PoolWithExits(
            {delist_code: "退市样例", alive_code: "正常样例"},
            exits={delist_code: dates[2]},
        )
        res = rs.simulate(
            dates, rankings, bars, names, regimes,
            offset=0, dynamic=False, topk=2, n_drop=1, rebalance_step=15,
        )

        # dates[3] 有价，不应核销；dates[4] 首次无价才核销
        self.assertEqual(len(res["writeoffs"]), 1)
        self.assertEqual(res["writeoffs"][0]["date_ms"], dates[4])
        self.assertEqual(res["writeoffs"][0]["last_price"], 8.0)

    def test_writeoff_on_rebalance_day_frees_slot_and_avoids_fake_suspension_block(self) -> None:
        dates, rankings, bars, regimes, codes = self._build_two_stock_scenario(n_days=7)
        delist_code, alive_code = codes
        replacement_code = "600003.SH"
        for d_ms in dates:
            bars[d_ms][replacement_code] = _make_bar(10.0, 10.0, prev_close=10.0)
            rankings[d_ms] = [(95.0, delist_code, 0.02), (90.0, alive_code, 0.02), (85.0, replacement_code, 0.02)]
        # 初始留出充足现金（exposure=0.3，单票约15%仓位），核销后不触发20%熔断，验证释放槽位并正常买入替补标的
        regimes = {d: {"state": "neutral", "exposure": 0.3} for d in dates}
        # 第 3 天收盘（信号日）delist_code 排榜尾 -> 第 4 天（调仓执行日）正好是首次超过 last_day_ms 且无价
        rankings[dates[3]] = [(95.0, alive_code, 0.02), (90.0, replacement_code, 0.02), (10.0, delist_code, 0.02)]

        names = PoolWithExits(
            {delist_code: "退市样例", alive_code: "正常样例", replacement_code: "替补样例"},
            exits={delist_code: dates[3]},
        )
        res = rs.simulate(
            dates, rankings, bars, names, regimes,
            offset=0, dynamic=True, topk=2, n_drop=1, rebalance_step=3,
        )

        # 第 4 天先核销 delist_code，不会记为停牌阻塞卖出，且释放席位后可以正常买入 replacement_code
        self.assertEqual(len(res["writeoffs"]), 1)
        self.assertEqual(res["writeoffs"][0]["date_ms"], dates[4])
        self.assertEqual(res["execution_stats"]["blocked_suspension"], 0)
        self.assertFalse(any(t["code"] == delist_code and t["side"] == "sell" for t in res["trades"]))
        self.assertTrue(
            any(t["code"] == replacement_code and t["side"] == "buy" and t["date_ms"] == dates[4] for t in res["trades"])
        )


if __name__ == "__main__":
    unittest.main()
