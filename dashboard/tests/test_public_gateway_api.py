"""公网授权码沙盒网关服务端集成测试（全临时目录隔离，不触碰真实账本或 8787 端口）。"""

from __future__ import annotations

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

from dashboard import public_gateway, server as srv


class PublicGatewayApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.codes_path = Path(self._tmpdir.name) / "demo_access_codes.json"
        self.audit_path = Path(self._tmpdir.name) / "demo_access_audit.jsonl"
        self.env_patch = mock.patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "1"}, clear=False)
        self.codes_patch = mock.patch.object(public_gateway, "DEFAULT_CODES_PATH", self.codes_path)
        self.audit_patch = mock.patch.object(public_gateway, "DEFAULT_AUDIT_PATH", self.audit_path)
        self.env_patch.start()
        self.codes_patch.start()
        self.audit_patch.start()

        # 隔离内存限流状态，避免测试间互相污染
        with public_gateway._RATE_LOCK:
            public_gateway._RATE_BUCKETS.clear()

        issued = public_gateway.issue_code(
            label="test-user",
            hours=1,
            max_calls=5,
            allow_kronos=True,
            allow_llm=True,
            path=self.codes_path,
        )
        self.valid_code = issued["code"]

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.DashboardHandler)
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.audit_patch.stop()
        self.codes_patch.stop()
        self.env_patch.stop()
        self._tmpdir.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: dict | None = None,
    ) -> tuple[int, dict[str, str], dict | str]:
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
                parsed = json.loads(raw) if raw else ""
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, parsed
        except HTTPError as exc:
            with exc:
                raw = exc.read().decode("utf-8")
                hdrs = {k.lower(): v for k, v in exc.headers.items()}
                code = exc.code
            try:
                parsed = json.loads(raw) if raw else ""
            except ValueError:
                parsed = raw
            return code, hdrs, parsed

    def test_options_cors_whitelist(self) -> None:
        status, headers, _ = self._request(
            "OPTIONS",
            "/api/public/verify",
            headers={"Origin": "https://freetrymyleft.github.io"},
        )
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("access-control-allow-origin"), "https://freetrymyleft.github.io")
        self.assertIn("X-Demo-Code", headers.get("access-control-allow-headers", ""))
        self.assertIn("POST", headers.get("access-control-allow-methods", ""))
        self.assertEqual(headers.get("vary"), "Origin")

        bad_status, bad_headers, _ = self._request(
            "OPTIONS",
            "/api/public/verify",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(bad_status, 403)
        self.assertIsNone(bad_headers.get("access-control-allow-origin"))

    def test_public_ping_no_code_required(self) -> None:
        status, headers, body = self._request(
            "GET",
            "/api/public/ping",
            headers={"Origin": "https://freetrymyleft.github.io"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "https://freetrymyleft.github.io")
        self.assertEqual(headers.get("vary"), "Origin")
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["mode"], "public-demo")
        self.assertTrue(body["data"]["requires_code"])
        self.assertIn("kronos_ready", body["data"])

    def test_private_and_write_routes_always_403_even_with_valid_code(self) -> None:
        headers = {"X-Demo-Code": self.valid_code, "X-Dashboard-View": "private"}
        cases = [
            ("GET", "/api/local-holdings", None),
            ("GET", "/api/llm/config", None),
            ("POST", "/api/sim/trade", {"thscode": "600519.SH", "side": "buy", "qty": 100}),
            ("POST", "/api/warehouse/query", {"sql": "SELECT 1"}),
            ("GET", "/api/kronos/eval", None),
            ("POST", "/api/llm/config", {"api_key": "x"}),
            ("POST", "/api/llm/test", {}),
            ("POST", "/api/llm/parse-screenshot", {"image": "abc"}),
        ]
        for method, path, payload in cases:
            with self.subTest(method=method, path=path):
                status, _, body = self._request(method, path, headers=headers, body=payload)
                self.assertEqual(status, 403)
                self.assertFalse(body["ok"])

    def test_verify_invalid_and_valid_code_without_consuming_or_echo(self) -> None:
        st_bad, _, body_bad = self._request("POST", "/api/public/verify", body={"code": "AQ-BAD0-BAD0"})
        self.assertEqual(st_bad, 401)
        self.assertFalse(body_bad["ok"])
        self.assertNotIn("AQ-BAD0-BAD0", json.dumps(body_bad, ensure_ascii=False))

        st_ok, _, body_ok = self._request(
            "POST",
            "/api/public/verify",
            headers={"X-Demo-Code": self.valid_code},
        )
        self.assertEqual(st_ok, 200)
        self.assertTrue(body_ok["ok"])
        self.assertTrue(body_ok["data"]["valid"])
        self.assertEqual(body_ok["data"]["remaining_calls"], 5)
        self.assertEqual(body_ok["data"]["used_calls"], 0)
        self.assertNotIn(self.valid_code, json.dumps(body_ok, ensure_ascii=False))

    def test_verify_quota_exhausted_returns_429(self) -> None:
        one_shot = public_gateway.issue_code(
            label="one-shot",
            hours=1,
            max_calls=1,
            path=self.codes_path,
        )["code"]
        ok, _, _ = public_gateway.verify_code(one_shot, kind="llm", consume=True, path=self.codes_path)
        self.assertTrue(ok)
        st, _, body = self._request("POST", "/api/public/verify", body={"code": one_shot})
        self.assertEqual(st, 429)
        self.assertFalse(body["ok"])
        self.assertNotIn(one_shot, json.dumps(body, ensure_ascii=False))

    def test_llm_chat_consumes_once_and_isolates_private_data(self) -> None:
        with (
            mock.patch.object(srv, "handle_holdings", side_effect=AssertionError("禁止读取真实持仓")) as m_holdings,
            mock.patch.object(srv, "handle_sim_account", side_effect=AssertionError("禁止读取模拟仓")) as m_sim,
            mock.patch.object(srv.local_warehouse, "get_warehouse_status", side_effect=AssertionError("禁止读取本地数仓")) as m_wh,
            mock.patch.object(srv.kronos_forecast, "load_latest_snapshot", side_effect=AssertionError("禁止读取 Kronos 持仓快照")),
            mock.patch.object(srv.kronos_forecast, "load_latest_market_snapshot", side_effect=AssertionError("禁止读取 Kronos 大盘快照")),
            mock.patch.object(srv, "handle_market_overview", return_value={"indices": []}),
            mock.patch.object(srv, "handle_hot", return_value={"item": []}),
            mock.patch.object(srv, "handle_intel_sectors", return_value={"gainers": []}),
            mock.patch.object(srv, "_fetch_fast_quotes", return_value={}),
            mock.patch.object(
                srv.llm_assistant,
                "chat_with_stats",
                return_value={"reply": "测试回复", "trace": []},
            ) as m_chat,
        ):
            status, headers, body = self._request(
                "POST",
                "/api/llm/chat",
                headers={
                    "X-Demo-Code": self.valid_code,
                    "Origin": "https://freetrymyleft.github.io",
                },
                body={
                    "messages": [{"role": "user", "content": "今日情绪如何"}],
                    "client_positions": [{"thscode": "600519.SH", "name": "贵州茅台", "shares": 100}],
                },
            )

        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "https://freetrymyleft.github.io")
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["reply"], "测试回复")
        m_holdings.assert_not_called()
        m_sim.assert_not_called()
        m_wh.assert_not_called()

        # 确认扣减 1 次
        _, info, _ = public_gateway.verify_code(self.valid_code, consume=False, path=self.codes_path)
        self.assertEqual(info["used_calls"], 1)
        self.assertEqual(info["remaining_calls"], 4)

        # 确认传递给 LLM 的工具箱剔除了私人工具
        called_kwargs = m_chat.call_args.kwargs
        tool_names = set((called_kwargs.get("tools") or {}).keys())
        schema_names = {(s.get("function") or {}).get("name") for s in (called_kwargs.get("tool_schemas") or [])}
        self.assertEqual(tool_names, {"get_stock_detail", "get_hot_stocks", "get_hot_sectors"})
        self.assertEqual(schema_names, {"get_stock_detail", "get_hot_stocks", "get_hot_sectors"})

        tools, schemas = srv._build_llm_harness_tools()
        self.assertNotIn("query_warehouse_sql", tools)
        self.assertNotIn("get_kronos_eval", tools)
        self.assertEqual(len(schemas), 3)

    def test_rate_limit_does_not_consume_code(self) -> None:
        with mock.patch.object(public_gateway, "check_rate_limit", return_value=(False, 30)):
            status, _, body = self._request(
                "POST",
                "/api/llm/chat",
                headers={"X-Demo-Code": self.valid_code},
                body={"messages": [{"role": "user", "content": "hi"}]},
            )
        self.assertEqual(status, 429)
        self.assertFalse(body["ok"])
        _, info, _ = public_gateway.verify_code(self.valid_code, consume=False, path=self.codes_path)
        self.assertEqual(info["used_calls"], 0)
        self.assertEqual(info["remaining_calls"], 5)

    def test_compute_slot_full_does_not_consume_code(self) -> None:
        sem = public_gateway._get_compute_semaphore("llm")
        self.assertTrue(sem.acquire(timeout=1))
        self.assertTrue(sem.acquire(timeout=1))
        try:
            status, _, body = self._request(
                "POST",
                "/api/llm/chat",
                headers={"X-Demo-Code": self.valid_code},
                body={"messages": [{"role": "user", "content": "hi"}]},
            )
        finally:
            sem.release()
            sem.release()
        self.assertEqual(status, 429)
        self.assertFalse(body["ok"])
        _, info, _ = public_gateway.verify_code(self.valid_code, consume=False, path=self.codes_path)
        self.assertEqual(info["used_calls"], 0)
        self.assertEqual(info["remaining_calls"], 5)

    def test_kronos_batch_and_market_do_not_write_snapshots_in_sandbox(self) -> None:
        fake_bars = [{"date": f"2026-01-{d:02d}", "close": 10.0} for d in range(1, 5)]
        with (
            mock.patch.object(srv, "handle_stock", return_value={"history": fake_bars}),
            mock.patch.object(
                srv.kronos_forecast,
                "forecast_batch",
                return_value={"items": {"600519.SH": {"summary": {"direction": "震荡", "expected_return_pct": 0.1}}}, "errors": {}},
            ),
            mock.patch.object(srv.kronos_forecast, "save_latest_snapshot", side_effect=AssertionError("禁止写 kronos_latest.json")) as m_save,
            mock.patch.object(srv.kronos_forecast, "save_latest_market_snapshot", side_effect=AssertionError("禁止写 kronos_market_latest.json")) as m_save_mkt,
        ):
            status, _, body = self._request(
                "POST",
                "/api/kronos/batch",
                headers={"X-Demo-Code": self.valid_code, "Origin": "https://freetrymyleft.github.io"},
                body={"codes": ["600519.SH"]},
            )
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            m_save.assert_not_called()

            with mock.patch.object(srv, "run_cli", return_value={"item": fake_bars}):
                st_m, _, body_m = self._request(
                    "GET",
                    "/api/kronos/market",
                    headers={"X-Demo-Code": self.valid_code, "Origin": "https://freetrymyleft.github.io"},
                )
            self.assertEqual(st_m, 200)
            self.assertTrue(body_m["ok"])
            m_save_mkt.assert_not_called()

    def test_local_mode_behavior_unchanged(self) -> None:
        with mock.patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "0"}, clear=False):
            st, hdrs, body = self._request(
                "GET",
                "/api/public/ping",
                headers={"Origin": "https://freetrymyleft.github.io"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(body["data"]["mode"], "local")
            self.assertFalse(body["data"]["requires_code"])
            self.assertIsNone(hdrs.get("access-control-allow-origin"))

            tools, _ = srv._build_llm_harness_tools()
            self.assertIn("query_warehouse_sql", tools)
            self.assertIn("get_kronos_eval", tools)

    def test_pick_score_read_allowed_without_consuming_quota(self) -> None:
        mock_payload = {
            "qualified": True,
            "code": "600519.SH",
            "name": "贵州茅台",
            "strategy": "pullback",
            "price": 1528.0,
            "live_price": 1528.0,
            "entry": 1532.0,
            "stop": 1460.0,
            "target": 1676.0,
            "score": 78.5,
            "as_of": "2026-12-28",
            "reasons": [],
            "reason": "趋势缩量回踩测试数据",
        }
        mock_handler = mock.Mock(return_value=mock_payload)
        with mock.patch.dict(srv.API_ROUTES, {"/api/pick-score": mock_handler}):
            st_no_code, _, body_no_code = self._request(
                "GET",
                "/api/pick-score?thscode=600519.SH",
                headers={"Origin": "https://freetrymyleft.github.io"},
            )
            self.assertEqual(st_no_code, 401)
            self.assertFalse(body_no_code["ok"])
            mock_handler.assert_not_called()

            st_ok, headers, body_ok = self._request(
                "GET",
                "/api/pick-score?thscode=600519.SH",
                headers={
                    "X-Demo-Code": self.valid_code,
                    "Origin": "https://freetrymyleft.github.io",
                },
            )

        self.assertEqual(st_ok, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "https://freetrymyleft.github.io")
        self.assertTrue(body_ok["ok"])
        self.assertEqual(body_ok["data"]["code"], "600519.SH")
        self.assertEqual(body_ok["data"]["score"], 78.5)
        mock_handler.assert_called_once()

        # 只读接口不得扣减算力配额
        _, info, _ = public_gateway.verify_code(self.valid_code, consume=False, path=self.codes_path)
        self.assertEqual(info["used_calls"], 0)
        self.assertEqual(info["remaining_calls"], 5)

    def test_audit_endpoint_records_and_enforces_private_view(self) -> None:
        audit_path = Path(self._tmpdir.name) / "demo_access_audit.jsonl"
        with mock.patch.object(srv.public_gateway, "DEFAULT_AUDIT_PATH", audit_path):
            # 沙盒模式产生两条操作（一条 verify、一条被拦截私人路由）
            st_v, _, _ = self._request(
                "POST",
                "/api/public/verify",
                headers={"X-Demo-Code": self.valid_code},
            )
            self.assertEqual(st_v, 200)
            st_b, _, _ = self._request(
                "GET",
                "/api/local-holdings",
                headers={"X-Demo-Code": self.valid_code},
            )
            self.assertEqual(st_b, 403)
            # 沙盒模式查询审计接口本身也必须 403
            st_sb, _, _ = self._request(
                "GET",
                "/api/public/audit",
                headers={"X-Demo-Code": self.valid_code, "X-Dashboard-View": "private"},
            )
            self.assertEqual(st_sb, 403)

            # 切回本机模式：无私有头 403，带私有头 200 且绝不泄露明文授权码
            with mock.patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "0"}, clear=False):
                st_deny, _, _ = self._request("GET", "/api/public/audit")
                self.assertEqual(st_deny, 403)

                st_ok, _, body = self._request(
                    "GET",
                    "/api/public/audit?limit=20",
                    headers={"X-Dashboard-View": "private"},
                )
                self.assertEqual(st_ok, 200)
                self.assertTrue(body["ok"])
                raw_json = json.dumps(body, ensure_ascii=False)
                self.assertNotIn(self.valid_code, raw_json)
                self.assertGreaterEqual(body["data"]["audit"]["total_matched"], 2)
                self.assertTrue(any(e["path"] == "/api/local-holdings" and e["status"] == 403 for e in body["data"]["audit"]["events"]))


if __name__ == "__main__":
    unittest.main()
