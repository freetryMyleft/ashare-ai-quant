#!/usr/bin/env python3
"""AI 模拟仓核心逻辑与 HTTP 接口单元测试（离线模拟，不触碰真实账本或外网）。"""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import server  # noqa: E402
import sim_portfolio as sim  # noqa: E402

SH_TZ = timezone(timedelta(hours=8))


def _http_request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = dict(headers or {})
        if body is not None and "Content-Length" not in req_headers:
            req_headers["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        return resp.status, raw, parsed
    finally:
        conn.close()


class TestSimPortfolioCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.account_path = Path(self._tmp.name) / "account.json"
        self.day1 = datetime(2026, 12, 16, 10, 30, tzinfo=SH_TZ)
        self.day2 = datetime(2026, 12, 17, 10, 30, tzinfo=SH_TZ)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_init_and_buy_rules_and_fees(self) -> None:
        acc = sim.load_account(self.account_path, now=self.day1)
        self.assertEqual(acc["initial_cash"], 100000.0)
        self.assertEqual(acc["cash"], 100000.0)

        # 非整百股、布尔、非有限数均被拦截
        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="buy", thscode="600519.SH", name="贵州茅台", shares=150, price=10.0,
                account_path=self.account_path, now=self.day1,
            )
        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="buy", thscode="600519.SH", name="贵州茅台", shares=True, price=10.0,  # type: ignore[arg-type]
                account_path=self.account_path, now=self.day1,
            )
        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="buy", thscode="600519.SH", name="贵州茅台", shares=100, price=float("nan"),
                account_path=self.account_path, now=self.day1,
            )

        # 买入 1000 股 @ 10.00 -> 成交额 10000，佣金 5.00 + 过户费 0.10 = 5.10
        res1 = sim.execute_trade(
            side="buy", thscode="601727.SH", name="上海电气", shares=1000, price=10.0,
            stop_price=9.2, target_price=11.6, source="ai", strategy="pullback",
            account_path=self.account_path, now=self.day1,
        )
        self.assertEqual(res1["trade"]["commission"], 5.0)
        self.assertEqual(res1["trade"]["transfer_fee"], 0.1)
        self.assertEqual(res1["trade"]["stamp_tax"], 0.0)
        self.assertEqual(res1["account"]["cash"], 89994.9)

        # 再次买入 2000 股 @ 20.00 -> 成交额 40000，万 2.5 佣金 10.00 + 过户费 0.40 = 10.40
        res2 = sim.execute_trade(
            side="buy", thscode="601727.SH", name="上海电气", shares=2000, price=20.0,
            account_path=self.account_path, now=self.day2,
        )
        self.assertEqual(res2["trade"]["commission"], 10.0)
        self.assertEqual(res2["trade"]["transfer_fee"], 0.4)
        self.assertEqual(res2["account"]["cash"], 49984.5)
        pos = res2["account"]["positions"]["601727.SH"]
        self.assertEqual(pos["shares"], 3000)
        # 总投入 10005.1 + 40010.4 = 50015.5 / 3000 = 16.672
        self.assertEqual(pos["avg_cost"], 16.672)

        # 资金不足拦截
        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="buy", thscode="600519.SH", name="贵州茅台", shares=100, price=1500.0,
                account_path=self.account_path, now=self.day2,
            )

    def test_t_plus_1_and_fifo_sell_and_realized_pnl(self) -> None:
        sim.execute_trade(
            side="buy", thscode="002039.SZ", name="黔源电力", shares=1000, price=15.0,
            account_path=self.account_path, now=self.day1,
        )
        # 当日买入受 T+1 限制，不可卖出
        with self.assertRaises(ValueError) as ctx:
            sim.execute_trade(
                side="sell", thscode="002039.SZ", shares=100, price=16.0,
                account_path=self.account_path, now=self.day1,
            )
        self.assertIn("T+1", str(ctx.exception))

        # 次日再加仓 500 股（当日锁定），共 1500 股，可卖 1000 股
        sim.execute_trade(
            side="buy", thscode="002039.SZ", name="黔源电力", shares=500, price=16.0,
            account_path=self.account_path, now=self.day2,
        )
        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="sell", thscode="002039.SZ", shares=1100, price=16.5,
                account_path=self.account_path, now=self.day2,
            )

        # 部分卖出非整百股拦截
        with self.assertRaises(ValueError):
            sim.execute_trade(
                side="sell", thscode="002039.SZ", shares=150, price=16.5,
                account_path=self.account_path, now=self.day2,
            )

        # 次日卖出 1000 股 @ 18.00 -> 成交额 18000，佣金 5.00 + 过户费 0.18 + 印花税 9.00 = 14.18，净回笼 17985.82
        sell_res = sim.execute_trade(
            side="sell", thscode="002039.SZ", shares=1000, price=18.0,
            account_path=self.account_path, now=self.day2,
        )
        tr = sell_res["trade"]
        self.assertEqual(tr["commission"], 5.0)
        self.assertEqual(tr["transfer_fee"], 0.18)
        self.assertEqual(tr["stamp_tax"], 9.0)
        self.assertEqual(tr["total_fee"], 14.18)
        self.assertEqual(tr["net_amount"], 17985.82)
        pos = sell_res["account"]["positions"]["002039.SZ"]
        self.assertEqual(pos["shares"], 500)
        self.assertEqual(sim.available_shares(pos, "2026-12-17"), 0)

        # 第三天可全部清仓剩余 500 股
        day3 = self.day2 + timedelta(days=1)
        clear_res = sim.execute_trade(
            side="sell", thscode="002039.SZ", shares=500, price=19.0,
            account_path=self.account_path, now=day3,
        )
        self.assertNotIn("002039.SZ", clear_res["account"]["positions"])

    def test_plan_update_and_reset_validation(self) -> None:
        sim.execute_trade(
            side="buy", thscode="600930.SH", name="华电新能", shares=1000, price=7.5,
            account_path=self.account_path, now=self.day1,
        )
        updated = sim.update_position_plan(
            thscode="600930.SH", stop_price=7.1, target_price=8.5, note="测试计划",
            account_path=self.account_path, now=self.day2,
        )
        pos = updated["positions"]["600930.SH"]
        self.assertEqual(pos["stop_price"], 7.1)
        self.assertEqual(pos["target_price"], 8.5)
        self.assertEqual(pos["note"], "测试计划")

        with self.assertRaises(ValueError):
            sim.reset_account(initial_cash=500, account_path=self.account_path)

        reset = sim.reset_account(initial_cash=200000, account_path=self.account_path, now=self.day2)
        self.assertEqual(reset["initial_cash"], 200000.0)
        self.assertEqual(reset["cash"], 200000.0)
        self.assertEqual(reset["positions"], {})
        self.assertEqual(reset["trades"], [])

    def test_high_score_does_not_force_rotation(self):
        sim.execute_trade(side="buy", thscode="600754.SH", name="锦江酒店", shares=300,
                          price=20, stop_price=18, target_price=24,
                          account_path=self.account_path, now=self.day1)
        acc = sim.load_account(self.account_path, now=self.day2)
        quotes = {"600754.SH": {"price": 19.85}, "600499.SH": {"price": 13.17}}
        item = dict(code="600499.SH", name="科达制造", strategy="pullback",
                    price=13.17, entry=13.47, stop=12.89, score=100)
        for status in ("ready", "partial"):
            data = sim.generate_ai_proposals(acc, dict(status=status, items=[item]), quotes, "2026-12-17")
            self.assertEqual(data["buy_proposals"][0]["suggested_shares"], 0)
            self.assertEqual(data["sell_proposals"], [])
            self.assertEqual(data["rotate_proposals"], [])

    def test_generate_ai_proposals_sell_triggers_and_position_sizing(self) -> None:
        # 持有两只：A 触及止损（昨日买入可卖），B 达到止盈（今日买入 T+1 锁定）
        sim.execute_trade(
            side="buy", thscode="601727.SH", name="上海电气", shares=1000, price=10.0,
            stop_price=9.5, target_price=12.0, source="ai", strategy="pullback",
            account_path=self.account_path, now=self.day1,
        )
        sim.execute_trade(
            side="buy", thscode="600930.SH", name="华电新能", shares=1000, price=8.0,
            stop_price=7.5, target_price=9.0, source="ai", strategy="breakout",
            account_path=self.account_path, now=self.day2,
        )
        acc = sim.load_account(self.account_path, now=self.day2)

        picks_report = {
            "status": "partial",
            "as_of": "2026-12-16 收盘",
            "message": "模拟选股",
            "items": [
                # 已持仓的应过滤掉
                {
                    "code": "601727.SH", "name": "上海电气", "strategy": "pullback",
                    "price": 10.0, "entry": 10.05, "stop": 9.5, "score": 90.3,
                    "reason": "已持仓候选", "graph": {"mode": "local", "books": 23, "evidence": []},
                },
                # 正常候选股：每股风险 1.0 元，2% 总资产约 2000 元 -> 2000 股，同时受 30% 上限(约 30000 元 -> 1500 股)约束 -> 1500 股
                {
                    "code": "002039.SZ", "name": "黔源电力", "strategy": "breakout",
                    "price": 20.0, "entry": 20.1, "stop": 19.0, "score": 88.1,
                    "reason": "放量突破", "timing": "突破确认", "invalidation": "跌破19",
                    "model_note": "", "graph": {"mode": "local", "books": 23, "evidence": [{"book": "《笑傲牛熊》", "locator": "L10-L12", "point": "突破放量"}]},
                },
                # 高价股资金不足 1 手
                {
                    "code": "600519.SH", "name": "贵州茅台", "strategy": "pullback",
                    "price": 1500.0, "entry": 1505.0, "stop": 1450.0, "score": 85.0,
                    "reason": "高价测试", "graph": {"mode": "local", "books": 23, "evidence": []},
                },
            ],
        }
        quotes = {
            "601727.SH": {"price": 9.4, "prev_close": 10.0, "pct_change": -6.0, "name": "上海电气"},
            "600930.SH": {"price": 9.1, "prev_close": 8.5, "pct_change": 7.06, "name": "华电新能"},
            "002039.SZ": {"price": 20.0, "prev_close": 19.5, "pct_change": 2.56, "name": "黔源电力"},
            "600519.SH": {"price": 1500.0, "prev_close": 1490.0, "pct_change": 0.67, "name": "贵州茅台"},
        }
        props = sim.generate_ai_proposals(acc, picks_report, quotes, "2026-12-17")

        self.assertEqual(len(props["sell_proposals"]), 2)
        stop_sell = next(x for x in props["sell_proposals"] if x["thscode"] == "601727.SH")
        self.assertEqual(stop_sell["trigger"], "stop_loss")
        self.assertFalse(stop_sell["t1_locked"])
        self.assertEqual(stop_sell["suggested_shares"], 1000)

        tp_sell = next(x for x in props["sell_proposals"] if x["thscode"] == "600930.SH")
        self.assertEqual(tp_sell["trigger"], "take_profit")
        self.assertTrue(tp_sell["t1_locked"])
        self.assertEqual(tp_sell["suggested_shares"], 0)

        buy_codes = [b["thscode"] for b in props["buy_proposals"]]
        self.assertEqual(buy_codes, ["002039.SZ", "600519.SH"])
        qydl = props["buy_proposals"][0]
        self.assertFalse(qydl["affordable"])
        self.assertEqual(qydl["suggested_shares"], 0)
        self.assertEqual(qydl["target_price"], 22.3)
        self.assertEqual(props["rotate_proposals"], [])
        quotes["002039.SZ"]["price"] = 20.1
        partial = sim.generate_ai_proposals(acc, picks_report, quotes, "2026-12-17")
        self.assertEqual(partial["buy_proposals"][0]["suggested_shares"], 0)
        self.assertFalse(partial["buy_proposals"][0]["affordable"])
        picks_report["status"] = "ready"
        for price, allowed in [(18,False),(19,False),(20.1,True),(23,False),(None,False)]:
            quotes["002039.SZ"]["price"] = price
            proposal = sim.generate_ai_proposals(acc,picks_report,quotes,"2026-12-17")["buy_proposals"][0]
            self.assertEqual(proposal["affordable"],allowed)
        shares,_ = sim._compute_suggested_shares(price=Decimal(20),stop=Decimal(5),
            cash=Decimal(10000),total_equity=Decimal(10000))
        self.assertEqual(shares,0)
        mt = props["buy_proposals"][1]
        self.assertFalse(mt["affordable"])
        self.assertEqual(mt["suggested_shares"], 0)

    def test_market_red_gate_blocks_buys_but_keeps_sells(self) -> None:
        # 持仓触及止损（昨日买入可卖），同时有一个完全达标的买入候选
        sim.execute_trade(
            side="buy", thscode="601727.SH", name="上海电气", shares=1000, price=10.0,
            stop_price=9.5, target_price=12.0, source="ai", strategy="pullback",
            account_path=self.account_path, now=self.day1,
        )
        acc = sim.load_account(self.account_path, now=self.day2)
        picks_report = {
            "status": "ready",
            "as_of": "2026-12-16 收盘",
            "message": "ok",
            "items": [
                {
                    "code": "002039.SZ", "name": "黔源电力", "strategy": "breakout",
                    "price": 20.0, "entry": 20.0, "stop": 19.0, "target": 22.0, "score": 90.0,
                    "reason": "放量突破", "graph": {"mode": "local", "books": 23, "evidence": []},
                },
            ],
        }
        quotes = {
            "601727.SH": {"price": 9.4, "prev_close": 10.0, "pct_change": -6.0, "name": "上海电气"},
            "002039.SZ": {"price": 20.1, "prev_close": 19.5, "pct_change": 3.08, "name": "黔源电力"},
        }
        red_market = {
            "limit_up": 20,
            "limit_down": 35,
            "break_rate_pct": 42.0,
            "breadth": {"median_pct": -1.8, "up_pct": 25.0},
            "direction": "偏弱",
        }

        props = sim.generate_ai_proposals(
            acc, picks_report, quotes, "2026-12-17", market_overview=red_market
        )
        rg = props["risk_guard"]
        self.assertTrue(rg["market_blocked"])
        self.assertEqual(rg["risk_level"], "blocked")
        self.assertIn("跌停 35 > 涨停 20", rg["market_block_reason"])
        self.assertEqual(rg["min_order_amount"], 2500.0)
        self.assertTrue(any("大盘红灯保护" in w for w in rg["warnings"]))

        # 所有买入提案被拦截且金额归零
        self.assertEqual(len(props["buy_proposals"]), 1)
        bp = props["buy_proposals"][0]
        self.assertFalse(bp["affordable"])
        self.assertEqual(bp["suggested_shares"], 0)
        self.assertEqual(bp["estimated_gross"], 0.0)
        self.assertEqual(bp["estimated_fee"], 0.0)
        self.assertEqual(bp["estimated_total"], 0.0)
        self.assertEqual(bp["position_pct"], 0.0)
        self.assertIn("大盘门控红灯禁买", bp["sizing_note"])

        # 止损卖出提案不受影响，正常放行
        self.assertEqual(len(props["sell_proposals"]), 1)
        sp = props["sell_proposals"][0]
        self.assertEqual(sp["trigger"], "stop_loss")
        self.assertEqual(sp["suggested_shares"], 1000)

    def test_min_order_amount_blocks_small_orders(self) -> None:
        # 总资产 10000 元，10 元股止损 9 元，2% 风险预算=200 元 -> 建议 200 股 = 2000 元 < 2500 元
        sim.reset_account(initial_cash=10000.0, account_path=self.account_path, now=self.day1)
        acc = sim.load_account(self.account_path, now=self.day1)
        picks_report = {
            "status": "ready",
            "as_of": "2026-12-16 收盘",
            "message": "ok",
            "items": [
                {
                    "code": "000001.SZ", "name": "平安银行", "strategy": "pullback",
                    "price": 10.0, "entry": 10.0, "stop": 9.0, "target": 12.0, "score": 88.0,
                    "reason": "缩量回踩", "graph": {"mode": "local", "books": 23, "evidence": []},
                },
            ],
        }
        quotes = {
            "000001.SZ": {"price": 10.0, "prev_close": 9.8, "pct_change": 2.04, "name": "平安银行"},
        }
        green_market = {
            "limit_up": 65,
            "limit_down": 5,
            "break_rate_pct": 18.0,
            "breadth": {"median_pct": 0.8, "up_pct": 62.0},
            "direction": "偏强",
        }
        props = sim.generate_ai_proposals(
            acc, picks_report, quotes, "2026-12-16", market_overview=green_market
        )
        self.assertFalse(props["risk_guard"]["market_blocked"])
        bp = props["buy_proposals"][0]
        self.assertFalse(bp["affordable"])
        self.assertEqual(bp["suggested_shares"], 0)
        self.assertEqual(bp["estimated_gross"], 0.0)
        self.assertEqual(bp["estimated_fee"], 0.0)
        self.assertEqual(bp["estimated_total"], 0.0)
        self.assertEqual(bp["position_pct"], 0.0)
        self.assertIn("最低开仓额", bp["sizing_note"])
        self.assertIn("5 元最低佣金", bp["sizing_note"])

        # 显式放宽到 1500 元后，200 股（2000 元）允许放行
        props_relaxed = sim.generate_ai_proposals(
            acc, picks_report, quotes, "2026-12-16",
            market_overview=green_market, min_order_amount=1500,
        )
        bp2 = props_relaxed["buy_proposals"][0]
        self.assertTrue(bp2["affordable"])
        self.assertEqual(bp2["suggested_shares"], 200)
        self.assertEqual(bp2["estimated_gross"], 2000.0)


class TestSimPortfolioHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.account_path = Path(cls._tmp.name) / "account.json"
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    def setUp(self) -> None:
        if self.account_path.exists():
            self.account_path.unlink()

    def test_http_account_proposals_trade_plan_reset_and_security(self) -> None:
        now_ms = int(datetime.now(SH_TZ).timestamp() * 1000)
        fake_quotes = {
            "002039.SZ": {
                "price": 16.5,
                "prev_close": 16.0,
                "open": 16.1,
                "high": 16.6,
                "low": 16.0,
                "volume": 120000.0,
                "pct_change": 3.13,
                "name": "黔源电力",
                "quote_ts": now_ms,
                "source": "tencent",
            },
        }
        fake_picks = {
            "status": "ready",
            "as_of": "2026-12-16 收盘",
            "message": "ok",
            "items": [
                {
                    "code": "002039.SZ", "name": "黔源电力", "strategy": "pullback",
                    "price": 16.2, "entry": 16.3, "stop": 15.2, "score": 88.1,
                    "reason": "缩量回踩", "graph": {"mode": "local", "books": 23, "evidence": []},
                }
            ],
        }

        with (
            mock.patch.object(server, "SIM_ACCOUNT_PATH", self.account_path),
            mock.patch.object(server, "_fetch_sim_quotes", return_value=fake_quotes),
            mock.patch.object(server, "_load_latest_picks_report", return_value=fake_picks),
            mock.patch.object(server, "handle_market_overview", return_value=None),
            mock.patch.object(server, "_sim_today_str", return_value="2026-12-16"),
        ):
            # 1. GET account
            status, _, body = _http_request(self.port, "GET", "/api/sim/account")
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(body["data"]["summary"]["cash"], 100000.0)

            # 2. GET proposals
            status, _, body = _http_request(self.port, "GET", "/api/sim/proposals")
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["buy_proposals"][0]["thscode"], "002039.SZ")
            self.assertEqual(body["data"]["buy_proposals"][0]["price"], 16.5)

            # 3. POST trade (省略 price 自动取行情 16.5)
            trade_payload = json.dumps({
                "side": "buy",
                "thscode": "002039.SZ",
                "shares": 1000,
                "stop_price": 15.2,
                "target_price": 19.0,
                "source": "ai",
                "strategy": "pullback",
                "reason": "测试建仓",
            }).encode("utf-8")
            status, _, body = _http_request(
                self.port, "POST", "/api/sim/trade", body=trade_payload,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["trade"]["price"], 16.5)
            self.assertEqual(body["data"]["portfolio"]["positions"][0]["locked_shares"], 1000)

            # 4. POST plan
            plan_payload = json.dumps({
                "thscode": "002039.SZ",
                "stop_price": 15.5,
                "target_price": 20.0,
            }).encode("utf-8")
            status, _, body = _http_request(
                self.port, "POST", "/api/sim/plan", body=plan_payload,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["portfolio"]["positions"][0]["stop_price"], 15.5)

            # 5. POST reset
            reset_payload = json.dumps({"initial_cash": 150000}).encode("utf-8")
            status, _, body = _http_request(
                self.port, "POST", "/api/sim/reset", body=reset_payload,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["portfolio"]["summary"]["initial_cash"], 150000.0)

            # 6. 安全边界：跨站 403、无 Content-Type 400、超长 body 413
            status, _, _ = _http_request(
                self.port, "GET", "/api/sim/account",
                headers={"Origin": "https://evil.example"},
            )
            self.assertEqual(status, 403)

            status, _, _ = _http_request(
                self.port, "POST", "/api/sim/reset",
                body=reset_payload,
                headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
            )
            self.assertEqual(status, 403)

            status, _, _ = _http_request(
                self.port, "POST", "/api/sim/reset", body=reset_payload,
            )
            self.assertEqual(status, 400)

            oversize = b'{"initial_cash":' + (b"1" * (sim.MAX_SIM_BODY_BYTES + 100)) + b"}"
            status, _, _ = _http_request(
                self.port, "POST", "/api/sim/reset", body=oversize,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 413)

    def test_fetch_sim_quotes_parses_hithink_watchlist_fields(self) -> None:
        fake_watchlist = {
            "item": [
                {
                    "thscode": "601727.SH",
                    "last_price": 6.14,
                    "prev_price": 6.17,
                    "price_change_ratio_pct": -0.486224,
                }
            ],
            "names": {"601727.SH": "上海电气"},
        }
        with mock.patch.object(server, "handle_watchlist", return_value=fake_watchlist):
            quotes = server._fetch_sim_quotes(["601727.SH"], False)
        self.assertEqual(quotes["601727.SH"]["price"], 6.14)
        self.assertEqual(quotes["601727.SH"]["prev_close"], 6.17)
        self.assertAlmostEqual(quotes["601727.SH"]["pct_change"], -0.486224)
        self.assertEqual(quotes["601727.SH"]["name"], "上海电气")


if __name__ == "__main__":
    unittest.main()
