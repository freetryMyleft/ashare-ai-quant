#!/usr/bin/env python3
"""第一期持仓风控独立测试（C 组）。

仅使用 Python 标准库 unittest、模拟 CLI 与临时本地端口，不连接实盘、不读取凭据、不修改业务代码。
契约来源：读书笔记/risk-development.md
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

# 允许从 dashboard 目录直接导入 server
DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import server  # noqa: E402

FRESH_NOW_MS = 1797410000000


def _unwrap_eval_result(result: Any) -> list[dict[str, Any]]:
    """兼容 evaluate_positions 返回 list[dict] 或 {'items': list[dict]}。"""
    if isinstance(result, list):
        return result
    if isinstance(result, dict) and isinstance(result.get("items"), list):
        return result["items"]
    raise AssertionError(f"evaluate_positions 返回类型不符合约定: {type(result).__name__}")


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


class TestEvaluatePositionsPureFunction(unittest.TestCase):
    """纯函数 server.evaluate_positions(items, now_ms) 契约测试。"""

    def setUp(self) -> None:
        self.assertTrue(
            hasattr(server, "evaluate_positions"),
            "server.py 必须导出纯函数 evaluate_positions(items, now_ms)",
        )
        self.evaluate = server.evaluate_positions

    def test_basic_statuses_and_order_preserved(self) -> None:
        """覆盖 above / touch / below 算法、金额保留两位小数以及输出顺序一致。"""
        items = [
            {
                "thscode": "600519.SH",
                "shares": 1000,
                "last_price": 10,
                "defense": 9.6,
                "quote_ts": FRESH_NOW_MS - 10_000,
            },
            {
                "thscode": "002195.SZ",
                "shares": 500,
                "last_price": 9.6,
                "defense": 9.6,
                "quote_ts": FRESH_NOW_MS - 5_000,
            },
            {
                "thscode": "002685.SZ",
                "shares": 1000,
                "last_price": 9.2,
                "defense": 9.6,
                "quote_ts": FRESH_NOW_MS - 1_000,
            },
        ]
        res = _unwrap_eval_result(self.evaluate(items, FRESH_NOW_MS))
        self.assertEqual([x["thscode"] for x in res], ["600519.SH", "002195.SZ", "002685.SZ"])

        self.assertEqual(res[0]["status"], "above")
        self.assertEqual(res[0]["distance"], 0.4)
        self.assertEqual(res[0]["amount"], 400.0)

        self.assertEqual(res[1]["status"], "touch")
        self.assertEqual(res[1]["distance"], 0.0)
        self.assertEqual(res[1]["amount"], 0.0)

        self.assertEqual(res[2]["status"], "below")
        self.assertEqual(res[2]["distance"], -0.4)
        self.assertEqual(res[2]["amount"], -400.0)

    def test_decimal_precision_and_no_float_false_positive(self) -> None:
        """使用十进制计算，避免 IEEE-754 浮点误差导致的等价误报或尾数抖动。"""
        items = [
            # 10.3 - 10.1 在二进制浮点中为 0.1999999999999993
            {
                "thscode": "600001.SH",
                "shares": 100,
                "last_price": 10.3,
                "defense": 10.1,
                "quote_ts": FRESH_NOW_MS,
            },
            # 等价价格：9.6 vs 9.60
            {
                "thscode": "600002.SH",
                "shares": 300,
                "last_price": 9.6,
                "defense": 9.60,
                "quote_ts": FRESH_NOW_MS,
            },
            # ETF 三位小数差值：8.283 - 8.280 = 0.003 -> 600 股 = 1.80 元
            {
                "thscode": "518850.SH",
                "shares": 600,
                "last_price": 8.283,
                "defense": 8.28,
                "quote_ts": FRESH_NOW_MS,
            },
            # 多位小数金额四舍五入到两位：0.003 * 333 = 0.999 -> 1.00
            {
                "thscode": "518880.SH",
                "shares": 333,
                "last_price": 5.003,
                "defense": 5.0,
                "quote_ts": FRESH_NOW_MS,
            },
        ]
        res = _unwrap_eval_result(self.evaluate(items, FRESH_NOW_MS))

        self.assertEqual(res[0]["status"], "above")
        self.assertEqual(res[0]["distance"], 0.2)
        self.assertEqual(res[0]["amount"], 20.0)

        self.assertEqual(res[1]["status"], "touch")
        self.assertEqual(res[1]["distance"], 0.0)
        self.assertEqual(res[1]["amount"], 0.0)

        self.assertEqual(res[2]["status"], "above")
        self.assertEqual(res[2]["distance"], 0.003)
        self.assertEqual(res[2]["amount"], 1.8)

        self.assertEqual(res[3]["status"], "above")
        self.assertEqual(res[3]["amount"], 1.0)

    def test_status_priority_unset_over_unknown_over_stale(self) -> None:
        """严格按 unset -> unknown -> stale -> above/touch/below 先后顺序判断，前 3 种数值必须为 None。"""
        items = [
            # defense 为 None，同时缺现价、缺时间 -> 必须是 unset
            {
                "thscode": "600010.SH",
                "shares": 100,
                "last_price": None,
                "defense": None,
                "quote_ts": None,
            },
            # defense 为 None，且时间过期 -> 必须是 unset
            {
                "thscode": "600011.SH",
                "shares": 100,
                "last_price": 10.0,
                "defense": None,
                "quote_ts": FRESH_NOW_MS - 999_999,
            },
            # 有 defense，缺现价，且时间过期 -> 必须是 unknown（unknown 优先于 stale）
            {
                "thscode": "600012.SH",
                "shares": 100,
                "last_price": None,
                "defense": 9.5,
                "quote_ts": FRESH_NOW_MS - 999_999,
            },
            # 有 defense 和现价，缺时间 -> 必须是 unknown
            {
                "thscode": "600013.SH",
                "shares": 100,
                "last_price": 8.0,
                "defense": 9.5,
                "quote_ts": None,
            },
            # 有 defense、现价（已跌破）和过期时间 -> 必须是 stale，不能判为 below
            {
                "thscode": "600014.SH",
                "shares": 100,
                "last_price": 8.0,
                "defense": 9.5,
                "quote_ts": FRESH_NOW_MS - 300_001,
            },
        ]
        res = _unwrap_eval_result(self.evaluate(items, FRESH_NOW_MS))
        expected = ["unset", "unset", "unknown", "unknown", "stale"]
        for row, exp_status in zip(res, expected):
            self.assertEqual(row["status"], exp_status, f"标的 {row['thscode']} 状态不符")
            self.assertIsNone(row["distance"], f"标的 {row['thscode']} distance 应为 None")
            self.assertIsNone(row["amount"], f"标的 {row['thscode']} amount 应为 None")

    def test_off_market_session_allows_recent_close(self) -> None:
        """休市时段（after/closed/break/preopen）2小时前收盘价不应误判 stale；盘中仍严格判 stale。"""
        items = [
            {
                "thscode": "518850.SH",
                "shares": 600,
                "last_price": 7.56,
                "defense": 7.45,
                "quote_ts": FRESH_NOW_MS - 2 * 3_600_000,
            },
            {
                "thscode": "002685.SZ",
                "shares": 400,
                "last_price": 6.50,
                "defense": 7.00,
                "quote_ts": FRESH_NOW_MS - 2 * 3_600_000,
            },
        ]
        # 盘中严格过期
        res_open = _unwrap_eval_result(self.evaluate(items, FRESH_NOW_MS, session_state="open"))
        self.assertEqual([r["status"] for r in res_open], ["stale", "stale"])

        # 休市放宽至最近 4 天
        for sess in ("after", "break", "preopen", "closed"):
            res_off = _unwrap_eval_result(self.evaluate(items, FRESH_NOW_MS, session_state=sess))
            self.assertEqual([r["status"] for r in res_off], ["above", "below"], f"session={sess}")

        # 超过 4 天仍应判 stale
        ancient = [dict(items[0], quote_ts=FRESH_NOW_MS - 5 * 86_400_000)]
        res_old = _unwrap_eval_result(self.evaluate(ancient, FRESH_NOW_MS, session_state="after"))
        self.assertEqual(res_old[0]["status"], "stale")

    def test_stale_and_future_time_boundaries(self) -> None:
        """验证 300 秒过期与 60 秒未来的精确毫秒边界。"""
        items = [
            # 恰好 300 秒前 -> 未超过 300 秒，应有效
            {
                "thscode": "600021.SH",
                "shares": 100,
                "last_price": 10.0,
                "defense": 9.5,
                "quote_ts": FRESH_NOW_MS - 300_000,
            },
            # 超过 300 秒 1 毫秒 -> stale
            {
                "thscode": "600022.SH",
                "shares": 100,
                "last_price": 10.0,
                "defense": 9.5,
                "quote_ts": FRESH_NOW_MS - 300_001,
            },
            # 恰好未来 60 秒 -> 未超过 60 秒，应有效
            {
                "thscode": "600023.SH",
                "shares": 100,
                "last_price": 9.0,
                "defense": 9.5,
                "quote_ts": FRESH_NOW_MS + 60_000,
            },
            # 未来超过 60 秒 1 毫秒 -> stale
            {
                "thscode": "600024.SH",
                "shares": 100,
                "last_price": 9.0,
                "defense": 9.5,
                "quote_ts": FRESH_NOW_MS + 60_001,
            },
        ]
        res = _unwrap_eval_result(self.evaluate(items, FRESH_NOW_MS))

        self.assertEqual(res[0]["status"], "above")
        self.assertEqual(res[0]["distance"], 0.5)
        self.assertEqual(res[0]["amount"], 50.0)

        self.assertEqual(res[1]["status"], "stale")
        self.assertIsNone(res[1]["distance"])
        self.assertIsNone(res[1]["amount"])

        self.assertEqual(res[2]["status"], "below")
        self.assertEqual(res[2]["distance"], -0.5)
        self.assertEqual(res[2]["amount"], -50.0)

        self.assertEqual(res[3]["status"], "stale")
        self.assertIsNone(res[3]["distance"])
        self.assertIsNone(res[3]["amount"])

    def test_empty_items_list(self) -> None:
        res = _unwrap_eval_result(self.evaluate([], FRESH_NOW_MS))
        self.assertEqual(res, [])


class TestDashboardHttpRiskContracts(unittest.TestCase):
    """临时本地端口 HTTP 接口测试（模拟 CLI，不访问网络与真实凭据）。"""

    httpd: ThreadingHTTPServer
    server_thread: threading.Thread
    port: int

    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        cls.port = cls.httpd.server_address[1]
        cls.server_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.server_thread.join(timeout=5)

    def setUp(self) -> None:
        with server._CACHE_LOCK:
            server._CACHE.clear()

    def _post_risk(self, payload: Any, raw_body: bytes | None = None) -> tuple[int, str, Any]:
        body = raw_body if raw_body is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return _http_request(
            self.port,
            "POST",
            "/api/position-risk",
            body=body,
            headers={"Content-Type": "application/json"},
        )

    def test_watchlist_preserves_fields_and_per_batch_quote_ts(self) -> None:
        """GET /api/watchlist 为每条 item 追加原始批次 quote_ts，不同批次不互相借用时间，缺时间时为 None。"""
        # 构造 31 只股票（分为 30 + 1 两批）+ 2 只 ETF（各自独立请求，其中一只无 timestamp）
        stock_codes = [f"600{i:03d}.SH" for i in range(1, 32)]
        etf_fresh = "518850.SH"
        etf_no_ts = "159915.SZ"
        all_codes = stock_codes + [etf_fresh, etf_no_ts]

        ts_chunk1 = 1797410001000
        ts_chunk2 = 1797410009000
        ts_etf = 1797410005000

        def fake_run_cli(args: list[str], ttl: int = 0, refresh: bool = False) -> Any:
            if args[:2] == ["market", "snapshot"]:
                codes = args[args.index("--thscodes") + 1].split(",")
                batch_ts = ts_chunk1 if len(codes) == 30 else ts_chunk2
                return {
                    "timestamp": batch_ts,
                    "item": [
                        {
                            "thscode": c,
                            "last_price": 10.5,
                            "prev_price": 10.0,
                            "price_change_ratio_pct": 5.0,
                        }
                        for c in codes
                    ],
                }
            if args[:2] == ["valuation", "snapshot"]:
                codes = args[args.index("--thscodes") + 1].split(",")
                return {"item": [{"thscode": c, "name": f"股票{c[:6]}"} for c in codes]}
            if args[:2] == ["fund", "snapshot"]:
                code = args[args.index("--thscode") + 1]
                return {
                    "timestamp": ts_etf if code == etf_fresh else None,
                    "item": [{"thscode": code, "last_price": 8.283, "prev_price": 8.200}],
                }
            if args[:2] == ["symbol", "search"]:
                q = args[args.index("--q") + 1]
                return {"item": [{"thscode": f"{q}.SH" if q.startswith("5") else f"{q}.SZ", "name": f"ETF{q}"}]}
            raise AssertionError(f"未预期的 CLI 调用: {args}")

        with mock.patch.object(server, "run_cli", side_effect=fake_run_cli):
            status, _raw, body = _http_request(
                self.port,
                "GET",
                f"/api/watchlist?thscodes={','.join(all_codes)}&refresh=1",
            )

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIsNone(body["error"])
        self.assertTrue(body["fetched_at"])

        data = body["data"]
        # 顶层仍保留原字段
        self.assertEqual(data["timestamp"], ts_chunk2)
        self.assertIn("names", data)
        items_by_code = {x["thscode"]: x for x in data["item"]}
        self.assertEqual(len(items_by_code), len(all_codes))

        # 第一批 30 只股票必须保留 ts_chunk1，不能借用更新的 ts_chunk2
        self.assertIn("quote_ts", items_by_code[stock_codes[0]], "item 必须追加 quote_ts 字段")
        self.assertEqual(items_by_code[stock_codes[0]]["quote_ts"], ts_chunk1)
        self.assertEqual(items_by_code[stock_codes[29]]["quote_ts"], ts_chunk1)
        # 保留原有行情字段
        self.assertEqual(items_by_code[stock_codes[0]]["last_price"], 10.5)
        self.assertEqual(items_by_code[stock_codes[0]]["prev_price"], 10.0)

        # 第二批第 31 只股票为 ts_chunk2
        self.assertEqual(items_by_code[stock_codes[30]]["quote_ts"], ts_chunk2)

        # ETF 独立批次时间
        self.assertEqual(items_by_code[etf_fresh]["quote_ts"], ts_etf)

        # 缺失时间戳的 ETF 必须为 None，不能用其他批次或当前时间填充
        self.assertIn("quote_ts", items_by_code[etf_no_ts])
        self.assertIsNone(items_by_code[etf_no_ts]["quote_ts"])

    def test_post_position_risk_end_to_end_with_fresh_and_stale_quotes(self) -> None:
        """先通过模拟 /api/watchlist 取行情与 quote_ts，再调用 POST /api/position-risk 评估。"""
        now_ms = int(time.time() * 1000)
        fresh_ts = now_ms - 15_000
        stale_ts = now_ms - 400_000

        def fake_run_cli(args: list[str], ttl: int = 0, refresh: bool = False) -> Any:
            if args[:2] == ["market", "snapshot"]:
                return {
                    "timestamp": fresh_ts,
                    "item": [
                        {"thscode": "600519.SH", "last_price": 10.0, "prev_price": 9.8},
                        {"thscode": "002195.SZ", "last_price": 9.2, "prev_price": 9.5},
                    ],
                }
            if args[:2] == ["valuation", "snapshot"]:
                return {"item": [{"thscode": "600519.SH", "name": "贵州茅台"}]}
            if args[:2] == ["fund", "snapshot"]:
                return {
                    "timestamp": stale_ts,
                    "item": [{"thscode": "518850.SH", "last_price": 7.5, "prev_price": 8.0}],
                }
            if args[:2] == ["symbol", "search"]:
                return {"item": [{"thscode": "518850.SH", "name": "黄金ETF华夏"}]}
            raise AssertionError(f"未预期的 CLI 调用: {args}")

        with mock.patch.object(server, "run_cli", side_effect=fake_run_cli):
            w_status, _, w_body = _http_request(
                self.port,
                "GET",
                "/api/watchlist?thscodes=600519.SH,002195.SZ,518850.SH&refresh=1",
            )

        self.assertEqual(w_status, 200)
        snaps = {x["thscode"]: x for x in w_body["data"]["item"]}

        req_items = [
            {
                "thscode": "600519.SH",
                "shares": 1000,
                "last_price": snaps["600519.SH"]["last_price"],
                "defense": 9.6,
                "quote_ts": snaps["600519.SH"]["quote_ts"],
            },
            {
                "thscode": "002195.SZ",
                "shares": 1000,
                "last_price": snaps["002195.SZ"]["last_price"],
                "defense": 9.6,
                "quote_ts": snaps["002195.SZ"]["quote_ts"],
            },
            {
                "thscode": "518850.SH",
                "shares": 600,
                "last_price": snaps["518850.SH"]["last_price"],
                "defense": 8.0,
                "quote_ts": snaps["518850.SH"]["quote_ts"],
            },
            {
                "thscode": "000981.SZ",
                "shares": 400,
                "last_price": None,
                "defense": None,
                "quote_ts": None,
            },
        ]

        with mock.patch.object(server, "current_session", return_value="open"):
            status, _raw, body = self._post_risk({"items": req_items})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIsNone(body["error"])
        self.assertTrue(body["fetched_at"])

        out = body["data"]["items"]
        self.assertEqual([x["thscode"] for x in out], ["600519.SH", "002195.SZ", "518850.SH", "000981.SZ"])

        self.assertEqual(out[0], {"thscode": "600519.SH", "status": "above", "distance": 0.4, "amount": 400.0})
        self.assertEqual(out[1], {"thscode": "002195.SZ", "status": "below", "distance": -0.4, "amount": -400.0})
        self.assertEqual(out[2], {"thscode": "518850.SH", "status": "stale", "distance": None, "amount": None})
        self.assertEqual(out[3], {"thscode": "000981.SZ", "status": "unset", "distance": None, "amount": None})

    def test_post_position_risk_max_100_items_allowed_and_101_rejected(self) -> None:
        now_ms = int(time.time() * 1000)
        base_item = lambda i: {
            "thscode": f"600{i:03d}.SH",
            "shares": 100,
            "last_price": 10.0,
            "defense": 9.5,
            "quote_ts": now_ms,
        }

        status_100, _, body_100 = self._post_risk({"items": [base_item(i) for i in range(100)]})
        self.assertEqual(status_100, 200)
        self.assertTrue(body_100["ok"])
        self.assertEqual(len(body_100["data"]["items"]), 100)

        status_101, _, body_101 = self._post_risk({"items": [base_item(i) for i in range(101)]})
        self.assertEqual(status_101, 400)
        self.assertFalse(body_101["ok"])
        self.assertIsNone(body_101["data"])

    def test_post_position_risk_invalid_inputs_return_400_without_echo(self) -> None:
        """覆盖严格 JSON、类型、布尔、非正数、非有限数、非法代码、敏感字段与不回显原请求。"""
        now_ms = int(time.time() * 1000)
        sentinel = "DO_NOT_ECHO_SENTINEL_73915"

        invalid_raw_cases: list[tuple[str, bytes]] = [
            ("空正文", b""),
            ("非法 JSON", f'{{"broken": "{sentinel}"'.encode("utf-8")),
            ("JSON 含 NaN", b'{"items":[{"thscode":"600519.SH","shares":100,"last_price":NaN,"defense":9.6,"quote_ts":1797410000000}]}'),
            ("JSON 含 Infinity", b'{"items":[{"thscode":"600519.SH","shares":100,"last_price":Infinity,"defense":9.6,"quote_ts":1797410000000}]}'),
            ("JSON 含 -Infinity", b'{"items":[{"thscode":"600519.SH","shares":100,"last_price":10,"defense":-Infinity,"quote_ts":1797410000000}]}'),
            ("超长正文", (b'{"items":[],"pad":"' + b"A" * (300 * 1024) + b'"}')),
        ]
        for label, raw_body in invalid_raw_cases:
            with self.subTest(case=label):
                status, raw_resp, parsed = self._post_risk(None, raw_body=raw_body)
                self.assertEqual(status, 400, f"{label} 应返回 400，实际 {status}: {raw_resp[:200]}")
                self.assertIsInstance(parsed, dict)
                self.assertFalse(parsed.get("ok"))
                self.assertNotIn(sentinel, raw_resp, f"{label} 响应不得回显原请求内容")

        invalid_json_cases: list[tuple[str, Any]] = [
            ("顶层非对象", []),
            ("缺少 items", {}),
            ("items 非数组", {"items": "not-a-list"}),
            ("item 非对象", {"items": [sentinel]}),
            ("布尔 shares=True", {"items": [{"thscode": "600519.SH", "shares": True, "last_price": 10, "defense": 9.6, "quote_ts": now_ms}]}),
            ("布尔 last_price=True", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": True, "defense": 9.6, "quote_ts": now_ms}]}),
            ("布尔 defense=False", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": False, "quote_ts": now_ms}]}),
            ("布尔 quote_ts=True", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": True}]}),
            ("字符串 shares", {"items": [{"thscode": "600519.SH", "shares": "100", "last_price": 10, "defense": 9.6, "quote_ts": now_ms}]}),
            ("字符串 last_price", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": "10", "defense": 9.6, "quote_ts": now_ms}]}),
            ("字符串 defense", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": "9.6", "quote_ts": now_ms}]}),
            ("字符串 quote_ts", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": str(now_ms)}]}),
            ("浮点 quote_ts", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms + 0.5}]}),
            ("零份额", {"items": [{"thscode": "600519.SH", "shares": 0, "last_price": 10, "defense": 9.6, "quote_ts": now_ms}]}),
            ("负份额", {"items": [{"thscode": "600519.SH", "shares": -100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms}]}),
            ("零现价", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 0, "defense": 9.6, "quote_ts": now_ms}]}),
            ("负现价", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": -1.5, "defense": 9.6, "quote_ts": now_ms}]}),
            ("零防守位", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": 0, "quote_ts": now_ms}]}),
            ("负防守位", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": -9.6, "quote_ts": now_ms}]}),
            ("非法代码含空格与符号", {"items": [{"thscode": f"600519.SH {sentinel}", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms}]}),
            ("空代码", {"items": [{"thscode": "", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms}]}),
            ("非字符串代码", {"items": [{"thscode": 600519, "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms}]}),
            ("携带禁止字段 cost", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms, "cost": 8.8}]}),
            ("携带禁止字段 note", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms, "note": sentinel}]}),
            ("携带禁止字段 account", {"items": [{"thscode": "600519.SH", "shares": 100, "last_price": 10, "defense": 9.6, "quote_ts": now_ms, "account": sentinel}]}),
        ]
        for label, payload in invalid_json_cases:
            with self.subTest(case=label):
                status, raw_resp, parsed = self._post_risk(payload)
                self.assertEqual(status, 400, f"{label} 应返回 400，实际 {status}: {raw_resp[:200]}")
                self.assertIsInstance(parsed, dict)
                self.assertFalse(parsed.get("ok"))
                self.assertIsNone(parsed.get("data"))
                self.assertTrue(parsed.get("error"))
                self.assertNotIn(sentinel, raw_resp, f"{label} 响应不得回显原请求内容")

    def test_existing_routes_remain_compatible(self) -> None:
        """确认原有首页、搜索、空 watchlist 及 404 接口行为保持兼容。"""
        s_html, raw_html, _ = _http_request(self.port, "GET", "/")
        self.assertEqual(s_html, 200)
        self.assertIn("<!DOCTYPE html>", raw_html)

        s_empty_w, _, body_empty_w = _http_request(self.port, "GET", "/api/watchlist?thscodes=")
        self.assertEqual(s_empty_w, 200)
        self.assertTrue(body_empty_w["ok"])
        self.assertEqual(body_empty_w["data"], {"item": [], "timestamp": None, "names": {}})

        s_search, _, body_search = _http_request(self.port, "GET", "/api/search?q=")
        self.assertEqual(s_search, 200)
        self.assertTrue(body_search["ok"])
        self.assertEqual(body_search["data"], {"item": [], "timestamp": None})

        s_404, _, body_404 = _http_request(self.port, "GET", "/api/not-exists")
        self.assertEqual(s_404, 404)
        self.assertFalse(body_404["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
