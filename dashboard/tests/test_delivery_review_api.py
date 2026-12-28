"""交割单导入、FIFO 周期与 AI 复盘服务端接口集成测试（临时目录全隔离，不触碰真实账本或 8787 端口）。"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dashboard import delivery_review, llm_assistant, public_gateway, server as srv

_TINY_PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class DeliveryReviewApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.slips_path = Path(self._tmpdir.name) / "delivery_slips.json"
        self.codes_path = Path(self._tmpdir.name) / "demo_access_codes.json"
        self.slips_patch = mock.patch.object(
            delivery_review, "DEFAULT_SLIPS_PATH", self.slips_path
        )
        self.codes_patch = mock.patch.object(
            public_gateway, "DEFAULT_CODES_PATH", self.codes_path
        )
        self.env_patch = mock.patch.dict(
            os.environ, {"PUBLIC_DEMO_SERVER": "0"}, clear=False
        )
        self.slips_patch.start()
        self.codes_patch.start()
        self.env_patch.start()

        with public_gateway._RATE_LOCK:
            public_gateway._RATE_BUCKETS.clear()

        self.valid_code = public_gateway.issue_code(
            label="sandbox-test",
            hours=1,
            max_calls=10,
            allow_kronos=True,
            allow_llm=True,
            path=self.codes_path,
        )["code"]

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.DashboardHandler)
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.env_patch.stop()
        self.codes_patch.stop()
        self.slips_patch.stop()
        self._tmpdir.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: dict | None = None,
    ) -> tuple[int, dict | str]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req_headers = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        req = Request(url, data=data, headers=req_headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else ""
        except HTTPError as exc:
            with exc:
                raw = exc.read().decode("utf-8")
                code = exc.code
            try:
                parsed = json.loads(raw) if raw else ""
            except ValueError:
                parsed = raw
            return code, parsed

    def test_delivery_routes_require_private_view_header(self) -> None:
        cases = [
            ("GET", "/api/delivery/slips", None),
            ("POST", "/api/delivery/import", {"csv_text": "成交日期,证券代码,买卖标志,成交数量,成交价格\n2026-12-01,600519,买入,100,1500\n"}),
            ("POST", "/api/delivery/delete", {"slip_id": "abc"}),
            ("POST", "/api/delivery/analyze", {"episode_id": "xyz"}),
        ]
        for method, path, payload in cases:
            with self.subTest(method=method, path=path):
                status, body = self._request(method, path, body=payload)
                self.assertEqual(status, 403)
                self.assertFalse(body["ok"])

    def test_sandbox_mode_blocks_delivery_even_with_valid_code(self) -> None:
        with mock.patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "1"}, clear=False):
            headers = {
                "X-Demo-Code": self.valid_code,
                "X-Dashboard-View": "private",
                "Origin": "https://freetrymyleft.github.io",
            }
            cases = [
                ("GET", "/api/delivery/slips", None),
                ("POST", "/api/delivery/import", {"csv_text": "a,b"}),
                ("POST", "/api/delivery/delete", {"slip_id": "abc"}),
                ("POST", "/api/delivery/analyze", {"episode_id": "xyz"}),
            ]
            for method, path, payload in cases:
                with self.subTest(method=method, path=path):
                    status, body = self._request(method, path, headers=headers, body=payload)
                    self.assertEqual(status, 403)
                    self.assertFalse(body["ok"])

    def test_private_import_gbk_utf8_records_list_analyze_delete_flow(self) -> None:
        priv = {"X-Dashboard-View": "private"}

        # 初始为空
        st0, b0 = self._request("GET", "/api/delivery/slips", headers=priv)
        self.assertEqual(st0, 200)
        self.assertTrue(b0["ok"])
        self.assertEqual(b0["data"]["slips"], [])
        self.assertEqual(b0["data"]["episodes"], [])
        self.assertEqual(b0["data"]["summary"]["total_episodes"], 0)

        # GBK CSV base64 导入
        gbk_csv = (
            "成交日期,证券代码,证券名称,买卖标志,成交数量,成交价格,手续费,印花税\n"
            "2026-12-01,600519,贵州茅台,证券买入,100,1500.00,5.00,0\n"
            "2026-12-05,600519,贵州茅台,证券卖出,100,1600.00,5.00,80.00\n"
            "2026-12-06,600519,贵州茅台,银证转账,0,0,0,0\n"
        )
        gbk_b64 = base64.b64encode(gbk_csv.encode("gbk")).decode("ascii")
        st_imp1, b_imp1 = self._request(
            "POST",
            "/api/delivery/import",
            headers=priv,
            body={"csv_base64": gbk_b64},
        )
        self.assertEqual(st_imp1, 200)
        self.assertEqual(b_imp1["data"]["import_result"]["added"], 2)
        self.assertEqual(len(b_imp1["data"]["slips"]), 2)
        self.assertEqual(len(b_imp1["data"]["episodes"]), 1)
        ep = b_imp1["data"]["episodes"][0]
        self.assertEqual(ep["status"], "closed")
        self.assertEqual(ep["thscode"], "600519.SH")

        # UTF-8 CSV 重复导入应幂等跳过，新增 1 条 open 持仓
        utf8_csv = (
            "成交日期,证券代码,证券名称,买卖标志,成交数量,成交价格,佣金\n"
            "2026-12-01,600519,贵州茅台,买入,100,1500.00,5.00\n"
            "2026-12-10,000001,平安银行,买入,200,11.20,5.00\n"
        )
        st_imp2, b_imp2 = self._request(
            "POST",
            "/api/delivery/import",
            headers=priv,
            body={"csv_text": utf8_csv},
        )
        self.assertEqual(st_imp2, 200)
        self.assertEqual(b_imp2["data"]["import_result"]["added"], 1)
        self.assertEqual(b_imp2["data"]["import_result"]["skipped"], 1)
        self.assertEqual(len(b_imp2["data"]["slips"]), 3)

        # records 模式导入
        st_imp3, b_imp3 = self._request(
            "POST",
            "/api/delivery/import",
            headers=priv,
            body={
                "records": [
                    {
                        "date": "2026-12-12",
                        "thscode": "300750",
                        "name": "宁德时代",
                        "side": "buy",
                        "shares": 100,
                        "price": 250.0,
                        "fees": 5.0,
                        "note": "手动测试",
                    }
                ]
            },
        )
        self.assertEqual(st_imp3, 200)
        self.assertEqual(b_imp3["data"]["import_result"]["added"], 1)
        self.assertEqual(len(b_imp3["data"]["slips"]), 4)

        # 非法 base64 / 缺字段
        st_bad1, _ = self._request(
            "POST",
            "/api/delivery/import",
            headers=priv,
            body={"csv_base64": "!!!not-base64!!!"},
        )
        self.assertEqual(st_bad1, 400)
        st_bad2, _ = self._request("POST", "/api/delivery/import", headers=priv, body={})
        self.assertEqual(st_bad2, 400)

        # AI 复盘全流程（mock K 线、个股消息、上证指数、AI 输出）
        fake_bars = [
            {"date": "2026-12-01", "open": 1495, "high": 1520, "low": 1490, "close": 1510, "volume": 10000},
            {"date": "2026-12-03", "open": 1515, "high": 1650, "low": 1510, "close": 1610, "volume": 15000},
            {"date": "2026-12-05", "open": 1605, "high": 1620, "low": 1590, "close": 1600, "volume": 12000},
            {"date": "2026-12-08", "open": 1600, "high": 1610, "low": 1570, "close": 1580, "volume": 11000},
        ]
        fake_intel = {
            "thscode": "600519.SH",
            "timeline": [
                {
                    "title": "贵州茅台发布渠道改革进展",
                    "source": "财联社",
                    "summary": "提振市场预期",
                    "publish_time": "2026-12-02 09:00:00",
                }
            ],
        }
        fake_bench = {
            "item": [
                {"date": "2026-12-01", "close": 3400.0},
                {"date": "2026-12-05", "close": 3434.0},
            ]
        }
        fake_ai = {
            "reply": "### 一、消息面催化回顾\n渠道改革利好。",
            "mode": "llm",
            "model": "mock-llm",
            "reasoning": "核对数据",
            "elapsed_ms": 120,
            "fallback_reason": "",
        }
        with (
            mock.patch.object(srv, "handle_stock", return_value={"history": fake_bars}) as m_stock,
            mock.patch.object(srv.market_intel, "fetch_stock_intel", return_value=fake_intel) as m_intel,
            mock.patch.object(srv, "run_cli", return_value=fake_bench) as m_cli,
            mock.patch.object(delivery_review, "analyze_episode_with_ai", return_value=fake_ai) as m_ai,
        ):
            st_an, b_an = self._request(
                "POST",
                "/api/delivery/analyze",
                headers=priv,
                body={"episode_id": ep["episode_id"]},
            )
        self.assertEqual(st_an, 200)
        self.assertTrue(b_an["ok"])
        self.assertEqual(b_an["data"]["episode"]["episode_id"], ep["episode_id"])
        self.assertEqual(b_an["data"]["analysis"]["reply"], fake_ai["reply"])
        self.assertTrue(b_an["data"]["context"]["matched_news"])
        m_stock.assert_called_once_with({"thscode": ["600519.SH"]}, False)
        m_intel.assert_called_once()
        m_cli.assert_called_once()
        m_ai.assert_called_once()

        # 单数据源报错容错：news 和指数失败仍能完成复盘
        with (
            mock.patch.object(srv, "handle_stock", return_value={"history": fake_bars}),
            mock.patch.object(srv.market_intel, "fetch_stock_intel", side_effect=RuntimeError("news down")),
            mock.patch.object(srv, "run_cli", side_effect=RuntimeError("bench down")),
            mock.patch.object(delivery_review, "analyze_episode_with_ai", return_value=fake_ai),
        ):
            st_fb, b_fb = self._request(
                "POST",
                "/api/delivery/analyze",
                headers=priv,
                body={"episode_id": ep["episode_id"]},
            )
        self.assertEqual(st_fb, 200)
        self.assertTrue(b_fb["ok"])

        # 不存在的 episode_id 返回 404
        st_404, b_404 = self._request(
            "POST",
            "/api/delivery/analyze",
            headers=priv,
            body={"episode_id": "non-existent-id"},
        )
        self.assertEqual(st_404, 404)
        self.assertFalse(b_404["ok"])

        # 删除单笔交割单
        target_slip_id = b_imp3["data"]["slips"][-1]["slip_id"]
        st_del, b_del = self._request(
            "POST",
            "/api/delivery/delete",
            headers=priv,
            body={"slip_id": target_slip_id},
        )
        self.assertEqual(st_del, 200)
        self.assertTrue(b_del["data"]["deleted"])
        self.assertEqual(len(b_del["data"]["slips"]), 3)

    def test_llm_harness_tool_visibility_local_vs_sandbox(self) -> None:
        delivery_review.import_slips(
            [
                {
                    "date": "2026-12-01",
                    "thscode": "600519.SH",
                    "name": "贵州茅台",
                    "side": "buy",
                    "shares": 100,
                    "price": 1500.0,
                    "fees": 5.0,
                }
            ]
        )

        # 本地私有模式包含第 6 个只读工具 get_delivery_episodes
        tools_local, schemas_local = srv._build_llm_harness_tools()
        self.assertIn("get_delivery_episodes", tools_local)
        self.assertEqual(len(tools_local), 6)
        self.assertEqual(len(schemas_local), 6)
        schema_names_local = {(s.get("function") or {}).get("name") for s in schemas_local}
        self.assertIn("get_delivery_episodes", schema_names_local)
        res = tools_local["get_delivery_episodes"]({})
        self.assertIn("summary", res)
        self.assertIn("episodes", res)
        self.assertEqual(res["summary"]["total_episodes"], 1)

        # 沙盒模式严禁包含 get_delivery_episodes
        with mock.patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "1"}, clear=False):
            tools_sb, schemas_sb = srv._build_llm_harness_tools()
        self.assertNotIn("get_delivery_episodes", tools_sb)
        self.assertEqual(set(tools_sb.keys()), {"get_stock_detail", "get_hot_stocks", "get_hot_sectors"})
        schema_names_sb = {(s.get("function") or {}).get("name") for s in schemas_sb}
        self.assertNotIn("get_delivery_episodes", schema_names_sb)

    def test_public_gateway_allows_limit_up_and_dragon_tiger(self) -> None:
        for route in ("/api/limit-up", "/api/limitup", "/api/dragon-tiger", "/api/dragontiger"):
            with self.subTest(route=route):
                allowed, kind = public_gateway.is_public_route_allowed("GET", route)
                self.assertTrue(allowed)
                self.assertEqual(kind, "read")

        with mock.patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "1"}, clear=False):
            headers = {
                "X-Demo-Code": self.valid_code,
                "Origin": "https://freetrymyleft.github.io",
            }
            with (
                mock.patch.dict(srv.API_ROUTES, {
                    "/api/limit-up": lambda _p, _r: {"item": [{"thscode": "000001.SZ"}]},
                    "/api/dragon-tiger": lambda _p, _r: {"stock_items": []},
                }),
            ):
                st_lu, b_lu = self._request("GET", "/api/limit-up", headers=headers)
                st_dt, b_dt = self._request("GET", "/api/dragon-tiger", headers=headers)
        self.assertEqual(st_lu, 200)
        self.assertTrue(b_lu["ok"])
        self.assertEqual(st_dt, 200)
        self.assertTrue(b_dt["ok"])

    def test_llm_screenshot_delivery_parsing_and_sanitize(self) -> None:
        cleaned = llm_assistant.sanitize_parsed_config(
            {
                "detected_type": "delivery",
                "delivery_slips": [
                    {
                        "date": "20261225",
                        "code": "600519",
                        "name": "贵州茅台",
                        "side": "证券买入",
                        "shares": 100.0,
                        "price": 1500.12345,
                        "fees": 5.5,
                        "note": "开仓",
                    },
                    {
                        "date": "2026-12-25",
                        "thscode": "SH600519",
                        "side": "buy",
                        "shares": 100,
                        "price": 1500.1235,
                        "fees": 5.5,
                    },
                    {
                        "date": "2026/12/26",
                        "code": "000001",
                        "side": "SELL",
                        "shares": 200,
                        "price": 11.5,
                        "fees": 0,
                    },
                    {
                        "date": "bad-date",
                        "code": "600519",
                        "side": "buy",
                        "shares": 100,
                        "price": 1500,
                    },
                    {
                        "date": "2026-12-26",
                        "code": "600519",
                        "side": "transfer",
                        "shares": 100,
                        "price": 1500,
                    },
                    {
                        "date": "2026-12-26",
                        "code": "600519",
                        "side": "buy",
                        "shares": 0,
                        "price": 1500,
                    },
                    {
                        "date": "2026-12-26",
                        "code": "600519",
                        "side": "buy",
                        "shares": 100,
                        "price": 1500,
                        "fees": -1,
                    },
                ],
            }
        )
        self.assertEqual(cleaned["detected_type"], "delivery")
        self.assertEqual(len(cleaned["delivery_slips"]), 2)
        first = cleaned["delivery_slips"][0]
        self.assertEqual(first["date"], "2026-12-25")
        self.assertEqual(first["thscode"], "600519.SH")
        self.assertEqual(first["side"], "buy")
        self.assertEqual(first["shares"], 100)
        self.assertEqual(first["price"], 1500.1235)
        self.assertEqual(first["fees"], 5.5)
        second = cleaned["delivery_slips"][1]
        self.assertEqual(second["date"], "2026-12-26")
        self.assertEqual(second["thscode"], "000001.SZ")
        self.assertEqual(second["side"], "sell")
        self.assertEqual(second["fees"], 0.0)

        captured_prompt: dict[str, str] = {}

        def fake_transport(
            _method: str, _url: str, _headers: dict[str, str], body: dict, _timeout: float
        ) -> tuple[int, str]:
            captured_prompt["text"] = body["messages"][0]["content"][0]["text"]
            reply = json.dumps(
                {
                    "detected_type": "delivery",
                    "delivery_slips": [
                        {
                            "date": "2026-12-25",
                            "thscode": "600519",
                            "name": "贵州茅台",
                            "side": "buy",
                            "shares": 100,
                            "price": 1500.0,
                            "fees": 5.0,
                        }
                    ],
                },
                ensure_ascii=False,
            )
            return 200, json.dumps({"model": "VL", "choices": [{"message": {"content": reply}}]})

        cfg = {"base_url": "http://172.18.8.12:51120/v1", "model": "M", "vision_model": "VL", "api_key": "sk-t"}
        parsed = llm_assistant.parse_screenshot_config(
            _TINY_PNG_DATA_URL, target="delivery", cfg=cfg, transport=fake_transport
        )
        self.assertIn("delivery_slips", captured_prompt["text"])
        self.assertIn("交割单", captured_prompt["text"])
        self.assertEqual(parsed["detected_type"], "delivery")
        self.assertEqual(len(parsed["delivery_slips"]), 1)
        self.assertEqual(parsed["delivery_slips"][0]["thscode"], "600519.SH")


if __name__ == "__main__":
    unittest.main()
