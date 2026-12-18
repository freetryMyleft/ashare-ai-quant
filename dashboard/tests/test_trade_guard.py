#!/usr/bin/env python3
"""Phase 2（RQAlpha 拟真撮合边界 + vn.py 事前风控闸门 + 股票名称解析）单元测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import qlib_factors as qf  # noqa: E402
import server  # noqa: E402
import sim_portfolio as sim  # noqa: E402
import trade_guard as tg  # noqa: E402

SH_TZ = timezone(timedelta(hours=8))


class TestTradeGuardCore(unittest.TestCase):
    def test_limit_ratio_for_boards_and_st(self) -> None:
        self.assertEqual(tg.limit_ratio_for_code("600519.SH", "贵州茅台"), 0.10)
        self.assertEqual(tg.limit_ratio_for_code("300033.SZ", "同花顺"), 0.20)
        self.assertEqual(tg.limit_ratio_for_code("688981.SH", "中芯国际"), 0.20)
        self.assertEqual(tg.limit_ratio_for_code("830799.BJ", "艾融软件"), 0.30)
        self.assertEqual(tg.limit_ratio_for_code("600001.SH", "*ST示例"), 0.05)

    def test_check_bar_execution_limit_up_limit_down_and_suspension(self) -> None:
        # 一字涨停封板：买单拦截、卖单放行
        ok_buy, reason_buy = tg.check_bar_execution(
            side="buy", open_price=11.0, high_price=11.0, low_price=11.0, volume=100_000, prev_close=10.0, code="600519.SH"
        )
        self.assertFalse(ok_buy)
        self.assertIn("涨停", reason_buy)
        ok_sell_on_up, _ = tg.check_bar_execution(
            side="sell", open_price=11.0, high_price=11.0, low_price=11.0, volume=100_000, prev_close=10.0, code="600519.SH"
        )
        self.assertTrue(ok_sell_on_up)

        # 一字跌停封板：卖单拦截、买单放行
        ok_sell, reason_sell = tg.check_bar_execution(
            side="sell", open_price=9.0, high_price=9.0, low_price=9.0, volume=100_000, prev_close=10.0, code="000001.SZ"
        )
        self.assertFalse(ok_sell)
        self.assertIn("跌停", reason_sell)

        # 停牌无量：买卖均拦截
        ok_susp, reason_susp = tg.check_bar_execution(
            side="buy", open_price=10.0, high_price=10.0, low_price=10.0, volume=0.0, prev_close=10.0, code="000001.SZ"
        )
        self.assertFalse(ok_susp)
        self.assertIn("停牌", reason_susp)

        # 正常换手波动 K 线允许成交
        ok_norm, _ = tg.check_bar_execution(
            side="buy", open_price=10.2, high_price=10.8, low_price=10.1, volume=500_000, prev_close=10.0, code="000001.SZ"
        )
        self.assertTrue(ok_norm)

    def test_evaluate_pre_trade_risk_scale_circuit_and_caps(self) -> None:
        # 正常回撤 5% -> 放行、100% 仓位
        g_norm = tg.evaluate_pre_trade_risk(
            code="600519.SH", planned_amount=20_000.0, total_equity=95_000.0, peak_equity=100_000.0
        )
        self.assertTrue(g_norm["allowed"])
        self.assertEqual(g_norm["risk_level"], "normal")
        self.assertEqual(g_norm["scale_factor"], 1.0)

        # 回撤 15% (>= 12%) -> 半仓缩容（caution）
        g_scale = tg.evaluate_pre_trade_risk(
            code="600519.SH", planned_amount=20_000.0, total_equity=85_000.0, peak_equity=100_000.0
        )
        self.assertTrue(g_scale["allowed"])
        self.assertEqual(g_scale["risk_level"], "caution")
        self.assertEqual(g_scale["scale_factor"], 0.5)

        # 回撤 22% (>= 20%) -> 触发熔断拦截
        g_circuit = tg.evaluate_pre_trade_risk(
            code="600519.SH", planned_amount=10_000.0, total_equity=78_000.0, peak_equity=100_000.0
        )
        self.assertFalse(g_circuit["allowed"])
        self.assertEqual(g_circuit["risk_level"], "blocked")

        # 单日买入达到上限 / 同板块上限 / 单票集中度超限 -> 拦截
        g_daily = tg.evaluate_pre_trade_risk(
            code="600519.SH", planned_amount=10_000.0, total_equity=100_000.0, peak_equity=100_000.0, daily_buy_count=3
        )
        self.assertFalse(g_daily["allowed"])

        g_sector = tg.evaluate_pre_trade_risk(
            code="600519.SH",
            planned_amount=10_000.0,
            total_equity=100_000.0,
            peak_equity=100_000.0,
            sector="电子",
            held_sectors=["电子", "电子"],
        )
        self.assertFalse(g_sector["allowed"])

        g_single = tg.evaluate_pre_trade_risk(
            code="600519.SH",
            planned_amount=20_000.0,
            existing_position_value=20_000.0,
            total_equity=100_000.0,
            peak_equity=100_000.0,
        )
        self.assertFalse(g_single["allowed"])

    def test_resolve_thscode_supports_chinese_name_and_code(self) -> None:
        self.assertEqual(server.resolve_thscode("600519"), "600519.SH")
        self.assertEqual(server.resolve_thscode("300033.sz"), "300033.SZ")

        fake_search = {
            "item": [
                {"thscode": "603228.SH", "name": "景旺电子", "asset_type": "a-share"},
                {"thscode": "300001.SZ", "name": "景旺相关", "asset_type": "a-share"},
            ]
        }
        with mock.patch.object(server, "handle_search", return_value=fake_search):
            self.assertEqual(server.resolve_thscode("景旺电子"), "603228.SH")

        with mock.patch.object(server, "handle_search", return_value={"item": []}):
            with self.assertRaises(ValueError):
                server.resolve_thscode("不存在的公司名称")

    def test_backtest_topk_blocks_one_word_limit_up_and_records_stats(self) -> None:
        base_ms = 1767225600000
        dates = [base_ms + i * 86_400_000 for i in range(45)]
        histories = {}
        names = {}
        for idx_s in range(6):
            code = f"6000{idx_s:02d}.SH"
            names[code] = f"测试{idx_s}"
            bars = []
            for di, ms in enumerate(dates):
                step = -0.012 if idx_s == 0 else 0.004
                c = 12.0 * ((1.0 + step) ** di)
                o = round(c * 0.995, 2)
                c_r = round(c, 2)
                h = round(max(o, c_r) * 1.01, 2)
                l = round(min(o, c_r) * 0.99, 2)
                # 第 0 只在前序持续回调（反转评分稳居前排），恰好在第 33 个交易日（信号执行日）一字涨停封死 -> 应拦截买入
                if idx_s == 0 and di == 33:
                    prev_c = bars[-1]["close_price"]
                    lim = round(prev_c * 1.10, 2)
                    o = c_r = h = l = lim
                bars.append({"date_ms": ms, "open_price": o, "close_price": c_r, "high_price": h, "low_price": l, "volume": 5_000_000.0})
            histories[code] = bars

        res = qf.backtest_topk_dropout(histories, names, dates, topk=3, n_drop=1, sample_days=12, mode="reversal", clean_filter=True)
        self.assertGreater(res["execution_stats"]["blocked_limit_up"], 0)
        buy_dates_0 = [t["date"] for t in res["trades"] if t["side"] == "buy" and t["code"] == "600000.SH"]
        exec_day33 = qf._ms_to_ymd(dates[33])
        self.assertNotIn(exec_day33, buy_dates_0)

    def test_sim_trade_risk_blocks_limit_up_and_drawdown_circuit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            acc_path = Path(tmp) / "account.json"
            day1 = datetime(2026, 12, 16, 10, 0, tzinfo=SH_TZ)
            acc = sim.load_account(acc_path, now=day1)

            # 一字涨停行情 -> limit_blocked=True
            lim_quote = {"price": 11.0, "prev_close": 10.0, "open": 11.0, "high": 11.0, "low": 11.0, "volume": 10000, "name": "涨停股"}
            res_lim = sim.evaluate_sim_trade_risk(
                acc, side="buy", thscode="600519.SH", shares=100, price=11.0, quote=lim_quote, today_str="2026-12-16"
            )
            self.assertFalse(res_lim["allowed"])
            self.assertTrue(res_lim["limit_blocked"])

            # 账户净值回撤 >= 20% -> allowed=False
            acc_dd = dict(acc, cash=75000.0, initial_cash=100000.0)
            res_dd = sim.evaluate_sim_trade_risk(
                acc_dd, side="buy", thscode="600519.SH", shares=100, price=10.0, quote=None, today_str="2026-12-16", total_equity=75000.0
            )
            self.assertFalse(res_dd["allowed"])
            self.assertFalse(res_dd["limit_blocked"])

    def test_evaluate_pre_trade_risk_circuit_open_and_scale_cap(self) -> None:
        # 即使当前风控回撤为 0%，处于 circuit_open 冷静期也必须拦截开仓
        g_open = tg.evaluate_pre_trade_risk(
            code="600519.SH",
            planned_amount=10_000.0,
            total_equity=100_000.0,
            peak_equity=100_000.0,
            circuit_open=True,
        )
        self.assertFalse(g_open["allowed"])
        self.assertEqual(g_open["risk_level"], "blocked")

        # 半仓试探恢复期间 scale_cap=0.5 自动缩容为 50%
        g_probe = tg.evaluate_pre_trade_risk(
            code="600519.SH",
            planned_amount=20_000.0,
            total_equity=100_000.0,
            peak_equity=100_000.0,
            scale_cap=0.5,
        )
        self.assertTrue(g_probe["allowed"])
        self.assertEqual(g_probe["risk_level"], "caution")
        self.assertEqual(g_probe["scale_factor"], 0.5)

    def test_drawdown_circuit_guard_recovery_retrigger_and_baseline(self) -> None:
        guard = tg.DrawdownCircuitGuard(
            initial_equity=100_000.0,
            drawdown_circuit_pct=20.0,
            drawdown_scale_pct=12.0,
            enable_recovery=True,
            cooldown_steps=2,
            probe_scale_factor=0.5,
            probe_steps=2,
        )
        # 1. 首次触发熔断
        ev1 = guard.on_period_end(78_000.0, has_holdings=True)
        self.assertEqual(ev1["event"], "circuit_triggered")
        self.assertTrue(guard.is_circuit_open)
        self.assertEqual(guard.circuit_trigger_count, 1)

        # 2. 仍有持仓时不计入空仓冷静期
        guard.on_period_end(78_000.0, has_holdings=True)
        self.assertTrue(guard.is_circuit_open)
        self.assertEqual(guard.flat_cooldown_elapsed, 0)

        # 3. 空仓第 1 天仍在冷静期，第 2 天进入半仓试探并重置独立风控峰值
        guard.on_period_end(78_000.0, has_holdings=False)
        self.assertTrue(guard.is_circuit_open)
        self.assertEqual(guard.flat_cooldown_elapsed, 1)

        ev_rec = guard.on_period_end(78_000.0, has_holdings=False)
        self.assertEqual(ev_rec["event"], "probe_recovered")
        self.assertTrue(guard.is_probe)
        self.assertEqual(guard.position_scale_cap, 0.5)
        self.assertEqual(guard.risk_peak_equity, 78_000.0)
        self.assertEqual(guard.circuit_recovery_count, 1)
        guard.record_buy()
        self.assertEqual(guard.probe_buy_count, 1)

        # 4. 试探期相对独立风控峰值再跌 >= 20% -> 可再次熔断并累加次数
        ev2 = guard.on_period_end(62_000.0, has_holdings=True)
        self.assertEqual(ev2["event"], "circuit_retriggered")
        self.assertTrue(guard.is_circuit_open)
        self.assertEqual(guard.circuit_trigger_count, 2)

        # 5. 再次空仓冷静 2 周期恢复，随后健康持仓满 2 周期毕业回 normal
        guard.on_period_end(62_000.0, has_holdings=False)
        guard.on_period_end(62_000.0, has_holdings=False)
        self.assertTrue(guard.is_probe)
        self.assertEqual(guard.circuit_recovery_count, 2)
        self.assertEqual(guard.risk_peak_equity, 62_000.0)

        guard.on_period_end(64_000.0, has_holdings=True)
        self.assertTrue(guard.is_probe)
        ev_grad = guard.on_period_end(65_000.0, has_holdings=True)
        self.assertEqual(ev_grad["event"], "probe_graduated")
        self.assertEqual(guard.state, "normal")
        self.assertIsNone(guard.position_scale_cap)

        # 6. 禁用恢复作基线：空仓后保持永久锁死，不重置独立风控峰值
        baseline = tg.DrawdownCircuitGuard(
            initial_equity=100_000.0,
            drawdown_circuit_pct=20.0,
            enable_recovery=False,
            cooldown_steps=2,
        )
        baseline.on_period_end(75_000.0, has_holdings=False)
        for _ in range(5):
            baseline.on_period_end(75_000.0, has_holdings=False)
        self.assertTrue(baseline.is_circuit_open)
        self.assertEqual(baseline.circuit_trigger_count, 1)
        self.assertEqual(baseline.circuit_recovery_count, 0)
        self.assertEqual(baseline.risk_peak_equity, 100_000.0)


if __name__ == "__main__":
    unittest.main()
