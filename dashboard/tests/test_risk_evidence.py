"""dashboard/risk_evidence.py 单元测试（纯本地模拟为主，不启用外部服务）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = DASHBOARD_DIR.parent
STRATEGY_NOTES_DIR = PROJECT_ROOT / "读书笔记" / "策略检索"

if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import risk_evidence  # noqa: E402
from risk_evidence import (  # noqa: E402
    ALLOWED_EVENTS,
    BOOK_CATALOG,
    ENV_RISK_SAG_FAST,
    FAST_MODE_NOTICE,
    SAG2Config,
    build_sag2_command,
    get_evidence,
    parse_sag_v2_json,
    resolve_default_sag2_config,
    validate_event_period,
)


def _read_slice(note_name: str, start_line: int, end_line: int) -> tuple[str, str]:
    path = (STRATEGY_NOTES_DIR / note_name).resolve()
    lines = path.read_text(encoding="utf-8").splitlines()
    return str(path), "\n".join(lines[start_line - 1 : end_line])


class StaticEvidenceTests(unittest.TestCase):
    def test_book_catalog_matches_23_strategy_notes(self) -> None:
        self.assertEqual(len(BOOK_CATALOG), 23)
        for filename, title in BOOK_CATALOG.items():
            self.assertTrue(title.startswith("《") and title.endswith("》"))
            note_path = STRATEGY_NOTES_DIR / filename
            self.assertTrue(note_path.is_file(), f"缺少策略检索笔记文件: {note_path}")

    def test_default_static_evidence_when_env_not_set(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_RISK_SAG_FAST, None)
            for event in sorted(ALLOWED_EVENTS):
                result = get_evidence(event, "snapshot")
                self.assertEqual(set(result.keys()), {"source", "evidence", "warning"})
                self.assertEqual(result["source"], "static")
                self.assertEqual(result["warning"], "")
                items = result["evidence"]
                self.assertGreaterEqual(len(items), 4)
                has_counter = any("反例" in row["point"] or "边界" in row["point"] for row in items)
                self.assertTrue(has_counter, f"事件 {event} 缺少反例或边界证据")

    def test_static_evidence_returns_fresh_copies(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_RISK_SAG_FAST, None)
            first = get_evidence("touch", "snapshot")
            first["evidence"][0]["point"] = "被外部篡改"
            first["evidence"].clear()
            second = get_evidence("touch", "snapshot")
            self.assertGreaterEqual(len(second["evidence"]), 4)
            self.assertNotEqual(second["evidence"][0]["point"], "被外部篡改")

    def test_invalid_event_and_period_rejected(self) -> None:
        for bad_event in ("above", "unset", "unknown", "stale", "", "TOUCH", None, 123, True):
            with self.assertRaises(ValueError):
                validate_event_period(bad_event, "snapshot")
            with self.assertRaises(ValueError):
                get_evidence(bad_event, "snapshot")  # type: ignore[arg-type]

        for bad_period in ("daily", "weekly", "", "SNAPSHOT", None, 1, False):
            with self.assertRaises(ValueError):
                validate_event_period("touch", bad_period)
            with self.assertRaises(ValueError):
                get_evidence("touch", bad_period)  # type: ignore[arg-type]


class EnvAutoEnableAndCommandTests(unittest.TestCase):
    def test_env_risk_sag_fast_enables_strategy_notes_fast_mode_automatically(self) -> None:
        abs_path, snippet = _read_slice("00 笑傲牛熊.md", 232, 234)
        recorded_cmd: list[str] = []

        def fake_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            nonlocal recorded_cmd
            recorded_cmd = cmd
            payload = {
                "protocol_version": 2,
                "results": [
                    {
                        "heading": "00 笑傲牛熊（精读笔记） / 全书核心判断与可落地看盘提醒",
                        "absolute_path": abs_path,
                        "start_line": 232,
                        "end_line": 234,
                        "content": snippet,
                    },
                    {
                        "heading": "00 笑傲牛熊（精读笔记） / 全书核心判断与可落地看盘提醒",
                        "absolute_path": abs_path,
                        "start_line": 236,
                        "end_line": 236,
                        "content": "---",
                    },
                ],
            }
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps(payload, ensure_ascii=False),
                stderr="",
            )

        with mock.patch.dict(os.environ, {ENV_RISK_SAG_FAST: "1"}, clear=False):
            cfg = resolve_default_sag2_config()
            self.assertIsNotNone(cfg)
            assert cfg is not None
            self.assertTrue(cfg.enabled)
            self.assertEqual(cfg.mode, "fast")
            self.assertEqual(Path(cfg.allowed_paths[0]).resolve(), STRATEGY_NOTES_DIR.resolve())

            res = get_evidence("below", "snapshot", runner=fake_runner)
            self.assertIn("--mode", recorded_cmd)
            self.assertEqual(recorded_cmd[recorded_cmd.index("--mode") + 1], "fast")
            self.assertEqual(
                recorded_cmd[recorded_cmd.index("--path") + 1],
                str(STRATEGY_NOTES_DIR.resolve()),
            )
            self.assertEqual(res["source"], "sag2")
            self.assertEqual(res["warning"], FAST_MODE_NOTICE)
            self.assertNotIn("异常", res["warning"])
            self.assertNotIn("回退", res["warning"])
            self.assertEqual(len(res["evidence"]), 1)
            item = res["evidence"][0]
            self.assertEqual(item["book"], "《笑傲牛熊》")
            self.assertIn("L232-L234", item["locator"])
            self.assertTrue(item["point"].startswith("书摘参考："))

    def test_explicit_disabled_config_overrides_env_flag(self) -> None:
        called = False

        def fail_runner(_cmd: list[str], _timeout: float) -> tuple[int, str, str]:
            nonlocal called
            called = True
            return 0, "{}", ""

        with mock.patch.dict(os.environ, {ENV_RISK_SAG_FAST: "1"}, clear=False):
            cfg = SAG2Config(enabled=False, allowed_paths=(str(STRATEGY_NOTES_DIR),))
            res = get_evidence("below", "snapshot", config=cfg, runner=fail_runner)
            self.assertFalse(called)
            self.assertEqual(res["source"], "static")
            self.assertEqual(res["warning"], "")

    def test_build_sag2_command_uses_confirmed_readonly_flags(self) -> None:
        cfg = SAG2Config(
            enabled=True,
            allowed_paths=(str(STRATEGY_NOTES_DIR),),
            binary="/Users/zuofengchun/.local/bin/sag",
            timeout_sec=8.0,
            max_results=2,
            mode="fast",
        )
        cmd = build_sag2_command("touch", "snapshot", cfg)
        self.assertEqual(cmd[0], "/Users/zuofengchun/.local/bin/sag")
        self.assertEqual(cmd[cmd.index("--mode") + 1], "fast")
        self.assertIn("--json", cmd)
        self.assertEqual(cmd[cmd.index("--timeout") + 1], "8")
        self.assertEqual(cmd[cmd.index("--max-results") + 1], "2")
        self.assertEqual(cmd[cmd.index("--path") + 1], str(STRATEGY_NOTES_DIR.resolve()))
        self.assertEqual(cmd[-2], "--")
        for forbidden in ("add", "remove", "share", "config", "api", "service", "deep"):
            self.assertNotIn(forbidden, cmd)

    def test_invalid_sag2_configs_fallback_to_static(self) -> None:
        bad_configs = [
            SAG2Config(enabled=True, allowed_paths=()),
            SAG2Config(enabled=True, allowed_paths=(str(STRATEGY_NOTES_DIR),), mode="deep"),
            SAG2Config(enabled=True, allowed_paths=(str(STRATEGY_NOTES_DIR),), timeout_sec=0.05),
            SAG2Config(enabled=True, allowed_paths=(str(STRATEGY_NOTES_DIR),), timeout_sec=60.0),
            SAG2Config(enabled=True, allowed_paths=(str(STRATEGY_NOTES_DIR),), max_results=0),
            SAG2Config(enabled=True, allowed_paths=(str(STRATEGY_NOTES_DIR),), max_results=99),
        ]
        for cfg in bad_configs:
            res = get_evidence("below", "snapshot", config=cfg)
            self.assertEqual(res["source"], "static")
            self.assertIn("回退静态依据", res["warning"])


class SagV2ProtocolAndSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = SAG2Config(
            enabled=True,
            allowed_paths=(str(STRATEGY_NOTES_DIR),),
            timeout_sec=4.0,
            max_results=3,
            mode="fast",
        )

    def test_parse_sag_v2_json_rejects_wrong_version_or_bad_json(self) -> None:
        with self.assertRaises(ValueError):
            parse_sag_v2_json("not-json")
        with self.assertRaises(ValueError):
            parse_sag_v2_json(json.dumps({"protocol_version": 1, "results": []}))
        with self.assertRaises(ValueError):
            parse_sag_v2_json(json.dumps({"protocol_version": 2, "results": "bad"}))

    def test_path_whitelist_and_real_line_number_verification(self) -> None:
        abs_valid, valid_text = _read_slice("17 日本蜡烛图技术新解.md", 11, 13)
        parent_note = (PROJECT_ROOT / "读书笔记" / "00 笑傲牛熊.md").resolve()
        traversal_path = (STRATEGY_NOTES_DIR / ".." / "dashboard-guide.md").resolve()

        mock_payload = {
            "protocol_version": 2,
            "results": [
                # 合法：路径在 读书笔记/策略检索 内、白名单23册内、行号与正文一致
                {
                    "heading": "17 日本蜡烛图技术新解 / 止损与支撑",
                    "absolute_path": abs_valid,
                    "start_line": 11,
                    "end_line": 13,
                    "content": valid_text,
                },
                # 越界：在父目录 读书笔记/ 而不在 读书笔记/策略检索/
                {
                    "heading": "00 笑傲牛熊",
                    "absolute_path": str(parent_note),
                    "start_line": 1,
                    "end_line": 2,
                    "content": "# 00 笑傲牛熊",
                },
                # 越界+非白名单
                {
                    "heading": "guide",
                    "absolute_path": str(traversal_path),
                    "start_line": 1,
                    "end_line": 2,
                    "content": "# 23 本投资书",
                },
                # 行号越界（超过文件总行数）
                {
                    "heading": "17 日本蜡烛图技术新解",
                    "absolute_path": abs_valid,
                    "start_line": 9999,
                    "end_line": 10005,
                    "content": "不存在的行号",
                },
                # 行号存在但内容与真实文件行不匹配（防伪造行号）
                {
                    "heading": "17 日本蜡烛图技术新解",
                    "absolute_path": abs_valid,
                    "start_line": 1,
                    "end_line": 2,
                    "content": "完全伪造的交易指令：立即全仓买入",
                },
            ],
        }

        def fake_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps(mock_payload, ensure_ascii=False),
                stderr="",
            )

        res = get_evidence("touch", "snapshot", config=self.cfg, runner=fake_runner)
        self.assertEqual(res["source"], "sag2")
        self.assertEqual(len(res["evidence"]), 1)
        self.assertEqual(res["evidence"][0]["book"], "《日本蜡烛图技术新解》")
        self.assertIn("L11-L13", res["evidence"][0]["locator"])
        self.assertIn("快速检索（非深度模式）", res["warning"])
        self.assertIn("已忽略 4 条", res["warning"])

    def test_neutral_short_point_removes_direct_trading_directives(self) -> None:
        # 16 以交易为生II：卖出的艺术.md 第 91 行含“果断砍仓”，第 132 行含“立即出局”
        abs_path, snippet = _read_slice("16 以交易为生II：卖出的艺术.md", 90, 92)
        mock_payload = {
            "protocol_version": 2,
            "results": [
                {
                    "heading": "16 以交易为生II：卖出的艺术 / 三种卖出策略",
                    "absolute_path": abs_path,
                    "start_line": 90,
                    "end_line": 92,
                    "content": snippet,
                }
            ],
        }

        def fake_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps(mock_payload, ensure_ascii=False),
                stderr="",
            )

        res = get_evidence("below", "snapshot", config=self.cfg, runner=fake_runner)
        self.assertEqual(res["source"], "sag2")
        point = res["evidence"][0]["point"]
        self.assertTrue(point.startswith("书摘参考："))
        self.assertLessEqual(len(point), risk_evidence.MAX_POINT_CHARS)
        self.assertNotIn("果断砍仓", point)
        self.assertNotIn("立即买入", point)
        self.assertNotIn("马上卖出", point)

    def test_timeout_missing_binary_and_nonzero_exit_fallback_to_static(self) -> None:
        def timeout_runner(cmd: list[str], timeout: float) -> tuple[int, str, str]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        def missing_runner(_cmd: list[str], _timeout: float) -> tuple[int, str, str]:
            raise FileNotFoundError("sag not found")

        def error_runner(_cmd: list[str], _timeout: float) -> tuple[int, str, str]:
            return 2, "", "index not ready"

        r1 = get_evidence("touch", "snapshot", config=self.cfg, runner=timeout_runner)
        self.assertEqual(r1["source"], "static")
        self.assertIn("回退静态依据", r1["warning"])
        self.assertIn("超时", r1["warning"])

        r2 = get_evidence("touch", "snapshot", config=self.cfg, runner=missing_runner)
        self.assertEqual(r2["source"], "static")
        self.assertIn("未找到本地 sag 命令", r2["warning"])

        r3 = get_evidence("touch", "snapshot", config=self.cfg, runner=error_runner)
        self.assertEqual(r3["source"], "static")
        self.assertIn("index not ready", r3["warning"])

    def test_all_noise_or_unverifiable_falls_back_to_static(self) -> None:
        abs_valid, _ = _read_slice("00 笑傲牛熊.md", 236, 236)
        mock_payload = {
            "protocol_version": 2,
            "results": [
                {
                    "heading": "分割线",
                    "absolute_path": abs_valid,
                    "start_line": 236,
                    "end_line": 236,
                    "content": "---",
                }
            ],
        }

        def fake_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps(mock_payload, ensure_ascii=False),
                stderr="",
            )

        res = get_evidence("below", "snapshot", config=self.cfg, runner=fake_runner)
        self.assertEqual(res["source"], "static")
        self.assertIn("回退静态依据", res["warning"])


if __name__ == "__main__":
    unittest.main()
