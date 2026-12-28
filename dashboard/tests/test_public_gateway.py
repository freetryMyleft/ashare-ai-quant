"""`public_gateway` 与 `private_plugins` 单元测试（临时目录完全隔离）。"""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from dashboard import private_plugins, public_gateway


class TestPublicGatewayCodes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.codes_path = Path(self._tmp.name) / "demo_access_codes.json"
        public_gateway._ENV_USAGE.clear()
        public_gateway._RATE_BUCKETS.clear()

    def tearDown(self) -> None:
        public_gateway._ENV_USAGE.clear()
        public_gateway._RATE_BUCKETS.clear()
        self._tmp.cleanup()

    def test_demo_mode_flag(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PUBLIC_DEMO_SERVER", None)
            self.assertFalse(public_gateway.is_public_demo_mode())
        with patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "0"}):
            self.assertFalse(public_gateway.is_public_demo_mode())
        with patch.dict(os.environ, {"PUBLIC_DEMO_SERVER": "1"}):
            self.assertTrue(public_gateway.is_public_demo_mode())

    def test_issue_list_verify_consume_revoke_and_no_plaintext_leak(self) -> None:
        issued = public_gateway.issue_code(
            label="路演体验",
            hours=2,
            max_calls=2,
            allow_kronos=True,
            allow_llm=False,
            path=self.codes_path,
        )
        code = issued["code"]
        self.assertRegex(
            code, r"^AQ-[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}-[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}$"
        )
        self.assertNotIn("0", code[3:])
        self.assertNotIn("O", code[3:])
        self.assertNotIn("1", code[3:])
        self.assertNotIn("I", code[3:])

        # 账本文件本身不得存储明文授权码
        raw_ledger = self.codes_path.read_text(encoding="utf-8")
        self.assertNotIn(code, raw_ledger)

        # list_codes 严格脱敏
        items = public_gateway.list_codes(path=self.codes_path)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertNotIn("code", item)
        self.assertNotIn("code_hash", item)
        self.assertTrue(re.fullmatch(r"AQ-.\.\.\..{4}", item["code_masked"]))
        self.assertNotIn(code, json.dumps(items, ensure_ascii=False))
        self.assertEqual(item["label"], "路演体验")
        self.assertEqual(item["remaining_calls"], 2)

        # 校验支持大小写与首尾空白规范化，consume=False 不扣次
        ok, info, err = public_gateway.verify_code(
            f"  {code.lower()}  ", kind="kronos", consume=False, path=self.codes_path
        )
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertNotIn("code", info)
        self.assertEqual(info["used_calls"], 0)
        self.assertEqual(info["remaining_calls"], 2)
        self.assertTrue(info["allow_kronos"])
        self.assertFalse(info["allow_llm"])

        # 无 LLM 权限应被拒且不扣次
        ok, info, err = public_gateway.verify_code(
            code, kind="llm", consume=True, path=self.codes_path
        )
        self.assertFalse(ok)
        self.assertIsNone(info)
        self.assertIn("LLM", err.upper().replace("AI 助手", "LLM"))

        # 消费 2 次成功
        ok1, info1, _ = public_gateway.verify_code(
            code, kind="kronos", consume=True, path=self.codes_path
        )
        self.assertTrue(ok1)
        assert info1 is not None
        self.assertEqual(info1["used_calls"], 1)
        self.assertEqual(info1["remaining_calls"], 1)

        ok2, info2, _ = public_gateway.verify_code(
            code, kind="kronos", consume=True, path=self.codes_path
        )
        self.assertTrue(ok2)
        assert info2 is not None
        self.assertEqual(info2["used_calls"], 2)
        self.assertEqual(info2["remaining_calls"], 0)

        # 第 3 次超额返回 quota_exceeded / 次数已用完
        ok3, info3, err3 = public_gateway.verify_code(
            code, kind="kronos", consume=True, path=self.codes_path
        )
        self.assertFalse(ok3)
        self.assertIsNone(info3)
        self.assertIn("quota_exceeded", err3)
        self.assertIn("次数已用完", err3)

        # 禁用授权码
        self.assertTrue(
            public_gateway.revoke_code(f" {code.lower()} ", path=self.codes_path)
        )
        self.assertFalse(
            public_gateway.revoke_code("AQ-NOPE-NOPE", path=self.codes_path)
        )
        ok4, _, err4 = public_gateway.verify_code(
            code, kind="general", consume=False, path=self.codes_path
        )
        self.assertFalse(ok4)
        self.assertIn("禁用", err4)

    def test_expired_code_rejected(self) -> None:
        issued = public_gateway.issue_code(
            label="short",
            hours=1,
            max_calls=5,
            code="AQ-EXPI-TEST",
            path=self.codes_path,
        )
        # 人为把 expires_ts 调到过去
        ledger = json.loads(self.codes_path.read_text(encoding="utf-8"))
        ledger["codes"][0]["expires_ts"] = time.time() - 10
        self.codes_path.write_text(json.dumps(ledger), encoding="utf-8")

        ok, info, err = public_gateway.verify_code(
            issued["code"], path=self.codes_path
        )
        self.assertFalse(ok)
        self.assertIsNone(info)
        self.assertIn("过期", err)

    def test_duplicate_custom_code_and_invalid_args(self) -> None:
        public_gateway.issue_code(code="AQ-DUPP-2345", path=self.codes_path)
        with self.assertRaises(ValueError):
            public_gateway.issue_code(code="aq-dupp-2345", path=self.codes_path)
        with self.assertRaises(ValueError):
            public_gateway.issue_code(hours=0, path=self.codes_path)
        with self.assertRaises(ValueError):
            public_gateway.issue_code(max_calls=0, path=self.codes_path)

    def test_env_static_codes(self) -> None:
        with patch.dict(
            os.environ, {"PUBLIC_DEMO_CODES": "demo-alpha, AQ-BETA-9999"}
        ):
            ok, info, _ = public_gateway.verify_code(
                "DEMO-ALPHA", kind="llm", consume=False, path=self.codes_path
            )
            self.assertTrue(ok)
            assert info is not None
            self.assertEqual(info["max_calls"], 999)
            self.assertEqual(info["used_calls"], 0)
            self.assertNotIn("code", info)

            ok2, info2, _ = public_gateway.verify_code(
                "aq-beta-9999", kind="kronos", consume=True, path=self.codes_path
            )
            self.assertTrue(ok2)
            assert info2 is not None
            self.assertEqual(info2["used_calls"], 1)
            self.assertEqual(info2["remaining_calls"], 998)

            # 未知码仍然失败
            ok3, _, err3 = public_gateway.verify_code(
                "WRONG-CODE", path=self.codes_path
            )
            self.assertFalse(ok3)
            self.assertIn("无效", err3)

    def test_rate_limit_sliding_window(self) -> None:
        ok1, wait1 = public_gateway.check_rate_limit(
            "1.2.3.4", kind="llm", window_sec=60, max_requests=2
        )
        ok2, wait2 = public_gateway.check_rate_limit(
            "1.2.3.4", kind="llm", window_sec=60, max_requests=2
        )
        ok3, wait3 = public_gateway.check_rate_limit(
            "1.2.3.4", kind="llm", window_sec=60, max_requests=2
        )
        # 不同 IP 或不同 kind 互不影响
        ok_other_ip, _ = public_gateway.check_rate_limit(
            "5.6.7.8", kind="llm", window_sec=60, max_requests=2
        )
        ok_other_kind, _ = public_gateway.check_rate_limit(
            "1.2.3.4", kind="kronos", window_sec=60, max_requests=2
        )
        self.assertEqual((ok1, wait1), (True, 0))
        self.assertEqual((ok2, wait2), (True, 0))
        self.assertFalse(ok3)
        self.assertGreaterEqual(wait3, 1)
        self.assertTrue(ok_other_ip)
        self.assertTrue(ok_other_kind)

    def test_acquire_compute_slot_concurrency_cap(self) -> None:
        with public_gateway.acquire_compute_slot("kronos", timeout=0.1) as a1:
            self.assertTrue(a1)
            with public_gateway.acquire_compute_slot("kronos", timeout=0.1) as a2:
                self.assertTrue(a2)
                with public_gateway.acquire_compute_slot("kronos", timeout=0.05) as a3:
                    self.assertFalse(a3)
                # llm 独立槽位不受 kronos 占满影响
                with public_gateway.acquire_compute_slot("llm", timeout=0.1) as b1:
                    self.assertTrue(b1)
        # 退出后释放完成，可再次获取
        with public_gateway.acquire_compute_slot("kronos", timeout=0.1) as a4:
            self.assertTrue(a4)

    def test_is_allowed_origin(self) -> None:
        with patch.dict(os.environ, {"PUBLIC_DEMO_ALLOWED_ORIGINS": ""}):
            self.assertTrue(public_gateway.is_allowed_origin(""))
            self.assertTrue(
                public_gateway.is_allowed_origin("https://freetrymyleft.github.io")
            )
            self.assertTrue(public_gateway.is_allowed_origin("http://localhost:5173"))
            self.assertTrue(public_gateway.is_allowed_origin("http://127.0.0.1:8787"))
            self.assertTrue(public_gateway.is_allowed_origin("http://localhost"))
            # 默认禁止通配所有 trycloudflare 和邪恶后缀
            self.assertFalse(
                public_gateway.is_allowed_origin("https://evil.trycloudflare.com")
            )
            self.assertFalse(
                public_gateway.is_allowed_origin(
                    "https://freetrymyleft.github.io.evil.com"
                )
            )
            self.assertFalse(
                public_gateway.is_allowed_origin("http://localhost.evil.com:8080")
            )
            self.assertFalse(
                public_gateway.is_allowed_origin("https://evil.example.com")
            )
            self.assertFalse(
                public_gateway.is_allowed_origin(
                    "https://freetrymyleft.github.io/path"
                )
            )

        with patch.dict(
            os.environ,
            {
                "PUBLIC_DEMO_ALLOWED_ORIGINS": "https://demo.example.com, https://abc.trycloudflare.com/"
            },
        ):
            self.assertTrue(
                public_gateway.is_allowed_origin("https://demo.example.com")
            )
            self.assertTrue(
                public_gateway.is_allowed_origin("https://abc.trycloudflare.com")
            )
            self.assertFalse(
                public_gateway.is_allowed_origin("https://xyz.trycloudflare.com")
            )

    def test_is_public_route_allowed_strict_allowlist(self) -> None:
        self.assertEqual(
            public_gateway.is_public_route_allowed("OPTIONS", "/api/llm/chat"),
            (True, "preflight"),
        )
        self.assertEqual(
            public_gateway.is_public_route_allowed("GET", "/api/public/ping"),
            (True, "public"),
        )
        self.assertEqual(
            public_gateway.is_public_route_allowed("POST", "/api/public/verify"),
            (True, "verify"),
        )
        for path in (
            "/api/search",
            "/api/stock",
            "/api/quotes?symbols=600519.SH",
            "/api/market-overview",
            "/api/hot",
            "/api/limitup",
            "/api/ladder",
            "/api/dragontiger",
            "/api/daily-picks",
            "/api/strong-picks",
            "/api/pick-score",
            "/api/pick-score?thscode=600519.SH",
            "/api/intel/news",
            "/api/intel/sectors/hot",
            "/api/kronos/status",
        ):
            self.assertEqual(
                public_gateway.is_public_route_allowed("GET", path),
                (True, "read"),
                msg=path,
            )

        self.assertEqual(
            public_gateway.is_public_route_allowed("GET", "/api/kronos/forecast?symbol=600519.SH"),
            (True, "kronos"),
        )
        self.assertEqual(
            public_gateway.is_public_route_allowed("GET", "/api/kronos/market"),
            (True, "kronos"),
        )
        self.assertEqual(
            public_gateway.is_public_route_allowed("POST", "/api/kronos/batch"),
            (True, "kronos"),
        )
        self.assertEqual(
            public_gateway.is_public_route_allowed("POST", "/api/llm/chat"),
            (True, "llm"),
        )
        self.assertEqual(
            public_gateway.is_public_route_allowed("POST", "/api/llm/chat/stream"),
            (True, "llm"),
        )

        # 所有私人与写接口一律 blocked
        blocked_cases = [
            ("GET", "/api/local-holdings"),
            ("POST", "/api/local-holdings"),
            ("GET", "/api/llm/config"),
            ("POST", "/api/llm/config"),
            ("POST", "/api/llm/test"),
            ("POST", "/api/llm/parse-screenshot"),
            ("GET", "/api/alerts/settings"),
            ("POST", "/api/alerts/test"),
            ("GET", "/api/scheduler/config"),
            ("POST", "/api/scheduler/config"),
            ("GET", "/api/sim/account"),
            ("POST", "/api/sim/trade"),
            ("GET", "/api/warehouse/status"),
            ("POST", "/api/warehouse/query"),
            ("GET", "/api/review/history"),
            ("POST", "/api/review/run"),
            ("GET", "/api/analytics/summary"),
            ("GET", "/api/kronos/eval"),
            ("POST", "/api/kronos/eval/reconcile"),
            ("POST", "/api/daily-brief/push"),
            ("GET", "/api/intel/../local-holdings"),
            ("POST", "/api/stock"),
            ("GET", "/api/llm/chat"),
            ("GET", "/index.html"),
        ]
        for verb, path in blocked_cases:
            self.assertEqual(
                public_gateway.is_public_route_allowed(verb, path),
                (False, "blocked"),
                msg=f"{verb} {path}",
            )

    def test_cli_issue_list_revoke(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = public_gateway.main(
                [
                    "issue",
                    "--label",
                    "cli-demo",
                    "--hours",
                    "12",
                    "--max-calls",
                    "10",
                    "--no-llm",
                    "--path",
                    str(self.codes_path),
                ]
            )
        self.assertEqual(rc, 0)
        issued = json.loads(buf.getvalue())
        code = issued["code"]
        self.assertFalse(issued["allow_llm"])
        self.assertTrue(issued["allow_kronos"])

        buf_list = io.StringIO()
        with redirect_stdout(buf_list):
            rc_list = public_gateway.main(["list", "--path", str(self.codes_path)])
        self.assertEqual(rc_list, 0)
        list_text = buf_list.getvalue()
        self.assertNotIn(code, list_text)
        listed = json.loads(list_text)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["label"], "cli-demo")

        buf_rev = io.StringIO()
        with redirect_stdout(buf_rev):
            rc_rev = public_gateway.main(
                ["revoke", "--code", code, "--path", str(self.codes_path)]
            )
        self.assertEqual(rc_rev, 0)
        rev_data = json.loads(buf_rev.getvalue())
        self.assertTrue(rev_data["ok"])
        self.assertNotIn(code, buf_rev.getvalue())


class TestPrivatePlugins(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.overrides_path = Path(self._tmp.name) / "strategy_overrides.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_file_returns_deepcopy_defaults(self) -> None:
        defaults = {"max_weight": 0.2, "nested": {"stop_loss": -0.08}}
        loaded = private_plugins.load_private_overrides(
            "strong_gate", defaults, path=self.overrides_path
        )
        self.assertEqual(loaded, defaults)
        # 深拷贝隔离：修改返回结果不影响 defaults
        loaded["nested"]["stop_loss"] = -0.5
        self.assertEqual(defaults["nested"]["stop_loss"], -0.08)

        status = private_plugins.get_private_core_status(path=self.overrides_path)
        self.assertEqual(
            status,
            {"enabled": False, "sections": [], "private_dir": ".private-core"},
        )

    def test_corrupt_json_falls_back_cleanly(self) -> None:
        self.overrides_path.write_text("{not-json", encoding="utf-8")
        defaults = {"threshold": 60}
        loaded = private_plugins.load_private_overrides(
            "alpha", defaults, path=self.overrides_path
        )
        self.assertEqual(loaded, {"threshold": 60})
        status = private_plugins.get_private_core_status(path=self.overrides_path)
        self.assertFalse(status["enabled"])
        self.assertEqual(status["sections"], [])

    def test_overrides_merge_and_status_masks_values(self) -> None:
        secret_value = 987654.321
        self.overrides_path.write_text(
            json.dumps(
                {
                    "strong_gate": {
                        "min_score": 82,
                        "nested": {"take_profit": secret_value},
                    },
                    "risk_guard": {"max_drawdown": 0.12},
                    "non_mapping_key": "ignored",
                }
            ),
            encoding="utf-8",
        )
        defaults = {
            "min_score": 65,
            "keep_default": True,
            "nested": {"stop_loss": -0.08, "take_profit": 0.25},
        }
        loaded = private_plugins.load_private_overrides(
            "strong_gate", defaults, path=self.overrides_path
        )
        self.assertEqual(loaded["min_score"], 82)
        self.assertTrue(loaded["keep_default"])
        self.assertEqual(loaded["nested"]["stop_loss"], -0.08)
        self.assertEqual(loaded["nested"]["take_profit"], secret_value)

        # 状态接口仅暴露 section 名，绝不暴露具体数值
        status = private_plugins.get_private_core_status(path=self.overrides_path)
        self.assertTrue(status["enabled"])
        self.assertEqual(status["sections"], ["risk_guard", "strong_gate"])
        self.assertEqual(status["private_dir"], ".private-core")
        status_json = json.dumps(status)
        self.assertNotIn(str(secret_value), status_json)
        self.assertNotIn("82", status_json)
        self.assertNotIn("0.12", status_json)


class TestAuditLog(unittest.TestCase):
    def test_audit_log_masks_code_filters_and_aggregates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            audit_path = Path(tmpdir) / "demo_access_audit.jsonl"
            code_a = "AQ-ABCD-1234"
            code_b = "AQ-WXYZ-5678"
            public_gateway.record_audit_event(
                code=code_a, label="朋友A", method="GET", path="/api/stock",
                kind="read", status=200, client_ip="1.1.1.1", detail="thscode=600519.SH",
                elapsed_ms=25, audit_path=audit_path,
            )
            public_gateway.record_audit_event(
                code=code_a, label="朋友A", method="POST", path="/api/llm/chat/stream",
                kind="llm", status=200, client_ip="1.1.1.1", detail=f"q={code_a} 大盘怎么看",
                elapsed_ms=1200, audit_path=audit_path,
            )
            public_gateway.record_audit_event(
                code=code_b, label="朋友B", method="GET", path="/api/local-holdings",
                kind="blocked", status=403, client_ip="2.2.2.2", detail="route_not_allowed",
                elapsed_ms=1, audit_path=audit_path,
            )

            raw_text = audit_path.read_text(encoding="utf-8")
            self.assertNotIn(code_a, raw_text)
            self.assertNotIn(code_b, raw_text)
            self.assertIn(public_gateway.mask_code(code_a), raw_text)

            all_rep = public_gateway.get_audit_log(audit_path=audit_path)
            self.assertEqual(all_rep["total_matched"], 3)
            self.assertEqual(len(all_rep["by_code"]), 2)

            a_rep = public_gateway.get_audit_log(label="朋友A", audit_path=audit_path)
            self.assertEqual(a_rep["total_matched"], 2)
            self.assertEqual(a_rep["by_code"][0]["read_ops"], 1)
            self.assertEqual(a_rep["by_code"][0]["llm_ops"], 1)

            blocked_rep = public_gateway.get_audit_log(kind="blocked", audit_path=audit_path)
            self.assertEqual(blocked_rep["total_matched"], 1)
            self.assertEqual(blocked_rep["by_code"][0]["blocked_ops"], 1)

            # CLI logs 子命令
            import io
            from contextlib import redirect_stdout
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = public_gateway.main(["logs", "--label", "朋友A", "--audit-path", str(audit_path)])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["total_matched"], 2)


if __name__ == "__main__":
    unittest.main()
