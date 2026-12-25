from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import llm_assistant
import server

_LLM_ENV_KEYS = (
    "AUTO_REVIEW_LOCAL_LLM_BASE_URL",
    "AUTO_REVIEW_LOCAL_LLM_MODEL",
    "AUTO_REVIEW_LOCAL_LLM_API_KEY",
    "LOCAL_LLM_VISION_MODEL",
)

_TINY_PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}


def _http_request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = dict(headers or {})
        req_headers.setdefault("Host", f"127.0.0.1:{port}")
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw
        return resp.status, payload
    finally:
        conn.close()


def _sample_stats_ctx() -> dict[str, Any]:
    return llm_assistant.build_site_stats_context(
        positions=[
            {"thscode": "600519", "name": "贵州茅台", "shares": 100, "cost": 1500.0},
            {"thscode": "002685.SZ", "name": "华东重机", "shares": 1000, "cost": 8.0},
            {"thscode": "518850", "name": "黄金ETF", "shares": 2000, "cost": 7.0},
            {"thscode": "830799", "name": "艾融软件", "shares": 100, "cost": 30.0},
        ],
        quote_map={
            "600519.SH": {
                "name": "贵州茅台",
                "last_price": 1550.0,
                "prev_price": 1520.0,
                "price_change_ratio_pct": 1.97,
            },
            "002685.SZ": {
                "name": "华东重机",
                "last_price": 7.5,
                "prev_price": 7.8,
                "price_change_ratio_pct": -3.85,
            },
            "518850.SH": {
                "name": "黄金ETF",
                "last_price": 7.5,
                "prev_price": 7.4,
                "price_change_ratio_pct": 1.35,
            },
            "830799.BJ": {
                "name": "艾融软件",
                "last_price": 25.0,
                "prev_price": 26.0,
                "price_change_ratio_pct": -3.85,
            },
        },
        risk_plans={
            "600519.SH": {"defense": 1480.0},
            "002685.SZ": 7.6,
            "830799.BJ": {"defense": 26.0},
        },
        watchlist=["600519.SH", "300033.SZ"],
        sim_view={
            "summary": {
                "initial_cash": 100000.0,
                "cash": 40000.0,
                "market_value": 62000.0,
                "total_equity": 102000.0,
                "position_ratio": 60.8,
                "total_pnl": 2000.0,
                "total_return_pct": 2.0,
                "day_pnl": 500.0,
                "realized_pnl": 800.0,
                "win_rate": 66.7,
                "closed_trades": 3,
            },
            "positions": [
                {
                    "thscode": "600519.SH",
                    "name": "贵州茅台",
                    "shares": 40,
                    "avg_cost": 1500.0,
                    "last_price": 1550.0,
                    "unrealized_pct": 3.33,
                    "stop_price": 1450.0,
                    "target_price": 1680.0,
                    "signal_status": "hold",
                }
            ],
        },
        sim_perf={
            "points_count": 20,
            "total_return_pct": 2.0,
            "benchmark_return_pct": 0.5,
            "excess_return_pct": 1.5,
            "sharpe": 1.25,
            "sortino": 1.8,
            "max_drawdown_pct": -3.2,
            "win_rate_pct": 60.0,
        },
        market_overview={
            "date": "2026-12-25",
            "session": "盘中",
            "direction": "震荡偏强",
            "heat": 68,
            "indices": [{"name": "上证指数", "price": 3400.5, "pct": 0.65}],
            "extra_indices": [{"name": "科创50", "price": 1020.2, "pct": 1.2}],
            "breadth": {"up": 3200, "down": 1800, "flat": 200, "median_pct": 0.45, "total_turnover_yi": 12800},
            "limit_up": 65,
            "limit_down": 6,
            "limit_break": 18,
            "break_rate_pct": 21.7,
        },
        hot_data={
            "flow_summary": {
                "matched_count": 30,
                "main_net_total": 5.2e8,
                "dark_net_total": -1.1e8,
                "both_in_count": 10,
                "dark_absorb_count": 4,
            },
            "item": [
                {
                    "rank": i,
                    "name": f"热股{i}",
                    "thscode": f"60000{i}.SH",
                    "heat": 100 - i,
                    "pct_change": float(i),
                    "main_net": 1e7 * i,
                    "dark_net": -5e6,
                    "flow_signal": "明拉暗出",
                }
                for i in range(1, 8)
            ],
        },
        kronos_market={
            "ran_at": "2026-12-25 10:00:00",
            "model": "Kronos-mini",
            "market_summary": {"stance": "谨慎偏多", "avg_return_pct": 1.35, "position_suggestion": "控制五成仓"},
        },
        kronos_holdings={
            "ran_at": "2026-12-25 10:05:00",
            "model": "Kronos-mini",
            "items": {
                "600519.SH": {
                    "summary": {"expected_return_pct": 2.4, "direction": "up"},
                    "plan": {
                        "action_label": "持有",
                        "defense_price": 1480.0,
                        "stop_loss_price": 1450.0,
                        "take_profit_price": 1650.0,
                    },
                }
            },
        },
        warehouse_status={"engine": "sqlite", "tables": {"daily_bars": 1200}},
        current_stock={"thscode": "600519.SH", "name": "贵州茅台", "last_price": 1550.0, "pct_change": 1.97},
    )


class TestValidateLocalBaseUrl(unittest.TestCase):
    def test_allows_local_and_private_urls(self) -> None:
        cases = [
            ("http://172.18.8.12:51120/v1", "http://172.18.8.12:51120/v1"),
            ("http://172.18.8.12:51120/v1/", "http://172.18.8.12:51120/v1"),
            ("http://localhost:11434/v1", "http://localhost:11434/v1"),
            ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1"),
            ("https://192.168.1.20:8443/v1", "https://192.168.1.20:8443/v1"),
            ("http://10.0.0.5:8080/v1", "http://10.0.0.5:8080/v1"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(llm_assistant.validate_local_base_url(raw), expected)

    def test_rejects_public_invalid_scheme_credentials_and_bad_port(self) -> None:
        bad_urls = [
            "",
            "   ",
            "https://api.openai.com/v1",
            "http://8.8.8.8/v1",
            "http://1.1.1.1:8080/v1",
            "file:///etc/passwd",
            "ftp://127.0.0.1:21/v1",
            "http://user:pass@127.0.0.1:8000/v1",
            "http://token@localhost:11434/v1",
            "http://127.0.0.1:511120/v1",
            "http://127.0.0.1:0/v1",
            "http:///v1",
        ]
        for raw in bad_urls:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    llm_assistant.validate_local_base_url(raw)


class TestConfigPersistence(unittest.TestCase):
    def test_save_mask_preserve_and_clear_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.dict(os.environ, _clean_env(), clear=True):
            cfg_path = Path(tmpdir) / "llm_settings.json"

            # 默认状态无密钥
            pub0 = llm_assistant.get_public_config(cfg_path)
            self.assertFalse(pub0["has_api_key"])
            self.assertEqual(pub0["api_key_masked"], "")
            self.assertNotIn("api_key", pub0)

            # 写入长密钥：脱敏且不返回明文
            secret = "sk-1234567890abcdef"
            saved = llm_assistant.save_config(
                {
                    "base_url": "http://172.18.8.12:51120/v1/",
                    "model": "Qwen4-35B-A3B",
                    "vision_model": "Qwen-VL",
                    "api_key": secret,
                    "timeout_sec": 300,  # 应被钳制到 MAX_TIMEOUT_SEC
                },
                cfg_path,
            )
            self.assertTrue(saved["has_api_key"])
            self.assertEqual(saved["api_key_masked"], "sk-1...cdef")
            self.assertNotIn("api_key", saved)
            self.assertNotIn(secret, json.dumps(saved, ensure_ascii=False))
            self.assertEqual(saved["base_url"], "http://172.18.8.12:51120/v1")
            self.assertEqual(saved["timeout_sec"], llm_assistant.MAX_TIMEOUT_SEC)

            # 留空 api_key 更新其他字段：保留原密钥
            updated = llm_assistant.save_config({"model": "New-Model", "api_key": ""}, cfg_path)
            self.assertEqual(updated["model"], "New-Model")
            self.assertTrue(updated["has_api_key"])
            self.assertEqual(updated["api_key_masked"], "sk-1...cdef")
            self.assertEqual(llm_assistant.load_config(cfg_path)["api_key"], secret)

            # 短密钥掩码不泄露明文
            short_pub = llm_assistant.save_config({"api_key": "abc123"}, cfg_path)
            self.assertEqual(short_pub["api_key_masked"], "******")
            self.assertNotIn("abc123", json.dumps(short_pub))

            # clear_api_key=True 清空密钥
            cleared = llm_assistant.save_config({"clear_api_key": True}, cfg_path)
            self.assertFalse(cleared["has_api_key"])
            self.assertEqual(cleared["api_key_masked"], "")
            self.assertEqual(llm_assistant.load_config(cfg_path)["api_key"], "")

    def test_save_config_rejects_invalid_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.dict(os.environ, _clean_env(), clear=True):
            cfg_path = Path(tmpdir) / "llm_settings.json"
            with self.assertRaises(ValueError):
                llm_assistant.save_config({"base_url": "https://api.openai.com/v1"}, cfg_path)
            with self.assertRaises(ValueError):
                llm_assistant.save_config({"model": "   "}, cfg_path)
            with self.assertRaises(ValueError):
                llm_assistant.save_config({"timeout_sec": "not-a-number"}, cfg_path)


class TestNormalizeAShareCode(unittest.TestCase):
    def test_valid_and_invalid_codes(self) -> None:
        valid = [
            ("600519", "600519.SH"),
            ("SH600519", "600519.SH"),
            ("600519.SH", "600519.SH"),
            ("sh600519", "600519.SH"),
            ("600519.sh", "600519.SH"),
            ("002685", "002685.SZ"),
            ("sz002685", "002685.SZ"),
            ("518850", "518850.SH"),
            ("830799", "830799.BJ"),
            ("920001", "920001.BJ"),
            ("BJ920001", "920001.BJ"),
            ("贵州茅台 600519", "600519.SH"),
        ]
        for raw, expected in valid:
            with self.subTest(raw=raw):
                self.assertEqual(llm_assistant.normalize_a_share_code(raw), expected)

        invalid = ["", "   ", None, "纯文字", "贵州茅台", "12345", "1234567"]
        for raw in invalid:
            with self.subTest(raw=raw):
                self.assertIsNone(llm_assistant.normalize_a_share_code(raw))


class TestBuildSiteStatsContext(unittest.TestCase):
    def test_aggregates_positions_and_modules(self) -> None:
        ctx = _sample_stats_ctx()
        pos = ctx["positions"]
        # 总成本 = 100*1500 + 1000*8 + 2000*7 + 100*30 = 175000
        # 总市值 = 100*1550 + 1000*7.5 + 2000*7.5 + 100*25 = 180000
        # 当日盈亏 = 100*(1550-1520) + 1000*(7.5-7.8) + 2000*(7.5-7.4) + 100*(25-26) = 3000 - 300 + 200 - 100 = 2800
        # 前三大市值 = 155000 + 15000 + 7500 = 177500 -> 177500/180000 = 98.6%
        self.assertEqual(pos["count"], 4)
        self.assertEqual(pos["priced_count"], 4)
        self.assertEqual(pos["total_cost"], 175000.0)
        self.assertEqual(pos["total_market_value"], 180000.0)
        self.assertEqual(pos["total_pnl"], 5000.0)
        self.assertEqual(pos["total_pnl_pct"], 2.86)
        self.assertEqual(pos["day_pnl"], 2800.0)
        self.assertEqual(pos["win_count"], 2)
        self.assertEqual(pos["loss_count"], 2)
        self.assertEqual(pos["defense_set_count"], 3)
        self.assertEqual(pos["defense_unset_count"], 1)
        self.assertEqual(pos["defense_below_count"], 2)
        self.assertEqual(pos["top3_concentration_pct"], 98.6)
        self.assertEqual(pos["items"][0]["thscode"], "600519.SH")
        self.assertEqual(pos["items"][0]["weight_pct"], 86.1)

        # sim_portfolio & sim_performance
        self.assertEqual(ctx["sim_portfolio"]["total_equity"], 102000.0)
        self.assertEqual(ctx["sim_portfolio"]["positions_count"], 1)
        self.assertEqual(ctx["sim_performance"]["sharpe"], 1.25)
        self.assertEqual(ctx["sim_performance"]["excess_return_pct"], 1.5)

        # market & hot_stocks & kronos
        self.assertEqual(ctx["market"]["date"], "2026-12-25")
        self.assertEqual(len(ctx["market"]["indices"]), 2)
        self.assertEqual(ctx["market"]["up"], 3200)
        self.assertEqual(ctx["market"]["limit_up"], 65)
        self.assertEqual(ctx["hot_stocks"]["flow_summary"]["both_in_count"], 10)
        self.assertEqual(len(ctx["hot_stocks"]["top5"]), 5)
        self.assertEqual(ctx["kronos"]["market"]["summary"]["stance"], "谨慎偏多")
        self.assertEqual(ctx["kronos"]["holdings"]["count"], 1)
        self.assertEqual(ctx["kronos"]["holdings"]["items"][0]["thscode"], "600519.SH")
        self.assertEqual(ctx["kronos"]["holdings"]["items"][0]["ret_5d_pct"], 2.4)
        self.assertEqual(ctx["watchlist_count"], 2)
        self.assertEqual(ctx["warehouse"]["engine"], "sqlite")
        self.assertEqual(ctx["current_stock"]["thscode"], "600519.SH")

    def test_partial_quotes_sets_total_pnl_none(self) -> None:
        ctx = llm_assistant.build_site_stats_context(
            positions=[
                {"thscode": "600519", "shares": 100, "cost": 1500.0},
                {"thscode": "002685", "shares": 1000, "cost": 8.0},
            ],
            quote_map={"600519.SH": {"last_price": 1550.0}},
        )
        self.assertEqual(ctx["positions"]["priced_count"], 1)
        self.assertIsNone(ctx["positions"]["total_pnl"])
        self.assertIsNone(ctx["positions"]["total_pnl_pct"])


class TestConnectionAndChat(unittest.TestCase):
    def test_test_connection_success_401_network_and_bad_url(self) -> None:
        captured: dict[str, Any] = {}

        def ok_transport(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> tuple[int, str]:
            captured["method"] = method
            captured["url"] = url
            captured["headers"] = headers
            return 200, json.dumps({"data": [{"id": "Qwen4-35B-A3B"}, {"id": "Qwen-VL"}]})

        cfg = {"base_url": "http://172.18.8.12:51120/v1", "api_key": "sk-test-key", "timeout_sec": 10.0}
        res_ok = llm_assistant.test_connection(cfg, transport=ok_transport)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["models"], ["Qwen4-35B-A3B", "Qwen-VL"])
        self.assertIsNone(res_ok["error"])
        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["url"], "http://172.18.8.12:51120/v1/models")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer sk-test-key")

        res_401 = llm_assistant.test_connection(cfg, transport=lambda *a: (401, "unauthorized"))
        self.assertFalse(res_401["ok"])
        self.assertIn("401", res_401["error"])

        def broken_transport(*_a: Any) -> tuple[int, str]:
            raise ConnectionError("refused")

        res_err = llm_assistant.test_connection(cfg, transport=broken_transport)
        self.assertFalse(res_err["ok"])
        self.assertIn("连接失败", res_err["error"])

        res_bad_url = llm_assistant.test_connection({"base_url": "https://api.openai.com/v1"}, transport=ok_transport)
        self.assertFalse(res_bad_url["ok"])
        self.assertIn("安全限制", res_bad_url["error"])

    def test_chat_with_stats_strips_think_and_returns_llm_mode(self) -> None:
        stats_ctx = _sample_stats_ctx()
        captured: dict[str, Any] = {}

        def ok_transport(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> tuple[int, str]:
            captured["url"] = url
            captured["body"] = body
            return 200, json.dumps(
                {
                    "model": "Qwen4-35B-A3B",
                    "choices": [
                        {
                            "message": {
                                "content": "<think>先核对总市值180000和浮盈5000</think>\n\n当前总市值 180,000.00 元，累计浮盈 5,000.00 元。仅供参考，不构成投资建议。"
                            }
                        }
                    ],
                },
                ensure_ascii=False,
            )

        cfg = {"base_url": "http://172.18.8.12:51120/v1", "model": "Qwen4-35B-A3B", "api_key": "sk-key"}
        res = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "汇总持仓"}],
            stats_ctx,
            cfg,
            transport=ok_transport,
        )
        self.assertEqual(res["mode"], "llm")
        self.assertEqual(res["model"], "Qwen4-35B-A3B")
        self.assertNotIn("<think>", res["reply"])
        self.assertIn("180,000.00", res["reply"])
        self.assertEqual(captured["url"], "http://172.18.8.12:51120/v1/chat/completions")
        self.assertIn("180000.0", captured["body"]["messages"][0]["content"])

    def test_chat_with_stats_fallbacks_on_no_key_401_and_network_error(self) -> None:
        stats_ctx = _sample_stats_ctx()

        # 无 api_key 且未注入 transport -> 确定性兜底
        res_no_key = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "看看持仓"}],
            stats_ctx,
            {"base_url": "http://172.18.8.12:51120/v1", "api_key": ""},
        )
        self.assertEqual(res_no_key["mode"], "fallback")
        self.assertEqual(res_no_key["model"], "local-deterministic-stats")
        self.assertIn("API Key", res_no_key["fallback_reason"])
        self.assertIn("180,000.00", res_no_key["reply"])
        self.assertIn("102,000.00", res_no_key["reply"])
        self.assertIn("谨慎偏多", res_no_key["reply"])

        cfg = {"base_url": "http://172.18.8.12:51120/v1", "api_key": "sk-bad"}
        res_401 = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "看看持仓"}],
            stats_ctx,
            cfg,
            transport=lambda *a: (401, "invalid key"),
        )
        self.assertEqual(res_401["mode"], "fallback")
        self.assertIn("401", res_401["fallback_reason"])

        def broken(*_a: Any) -> tuple[int, str]:
            raise TimeoutError("timed out")

        res_net = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "看看持仓"}],
            stats_ctx,
            cfg,
            transport=broken,
        )
        self.assertEqual(res_net["mode"], "fallback")
        self.assertIn("timed out", res_net["fallback_reason"])


class TestScreenshotParsing(unittest.TestCase):
    def test_sanitize_parsed_config_dedups_and_whitelists(self) -> None:
        raw = {
            "detected_type": "invalid-type",
            "positions": [
                {"code": "600519", "name": "贵州茅台", "shares": 100.0, "cost": 1500.5556, "defense": 1450},
                {"thscode": "SH600519", "name": "重复茅台", "shares": 200, "cost": 1400},
                {"code": "002685", "name": "无效股数", "shares": 0, "cost": 8.0},
                {"code": "bad", "name": "无效代码", "shares": 100, "cost": 10.0},
                {"code": "518850", "name": "黄金ETF", "shares": 500, "cost": 7.1, "defense": -1},
            ],
            "watchlist": ["600519", "SH600519", {"code": "830799"}, "920001", "纯文字"],
            "settings": {
                "initial_cash": 500,  # 低于 1000 应被置 None
                "auto_refresh_sec": 7,  # 非白名单应被置 None
                "theme": "Obsidian",  # 合法白名单（大小写无关）
                "defense_plans": {"600519": 1480.5, "bad": 10, "002685": 0},
            },
            "notes": "测试备注",
        }
        cleaned = llm_assistant.sanitize_parsed_config(raw)
        self.assertEqual(cleaned["detected_type"], "mixed")
        self.assertEqual(len(cleaned["positions"]), 2)
        self.assertEqual(cleaned["positions"][0]["thscode"], "600519.SH")
        self.assertEqual(cleaned["positions"][0]["shares"], 100)
        self.assertEqual(cleaned["positions"][0]["cost"], 1500.556)
        self.assertEqual(cleaned["positions"][1]["thscode"], "518850.SH")
        self.assertIsNone(cleaned["positions"][1]["defense"])
        self.assertEqual(cleaned["watchlist"], ["600519.SH", "830799.BJ", "920001.BJ"])
        self.assertIsNone(cleaned["settings"]["initial_cash"])
        self.assertIsNone(cleaned["settings"]["auto_refresh_sec"])
        self.assertEqual(cleaned["settings"]["theme"], "obsidian")
        self.assertEqual(cleaned["settings"]["defense_plans"], {"600519.SH": 1480.5})

        # 合法的 initial_cash / auto_refresh_sec / 非法 theme
        cleaned2 = llm_assistant.sanitize_parsed_config(
            {
                "detected_type": "settings",
                "settings": {"initial_cash": 200000.456, "auto_refresh_sec": 15, "theme": "neon-pink"},
            }
        )
        self.assertEqual(cleaned2["detected_type"], "settings")
        self.assertEqual(cleaned2["settings"]["initial_cash"], 200000.46)
        self.assertEqual(cleaned2["settings"]["auto_refresh_sec"], 15)
        self.assertIsNone(cleaned2["settings"]["theme"])

    def test_parse_screenshot_config_validation_and_fenced_json(self) -> None:
        cfg = {"base_url": "http://172.18.8.12:51120/v1", "model": "Base-M", "vision_model": "VL-M", "api_key": "sk-k"}
        with self.assertRaises(ValueError):
            llm_assistant.parse_screenshot_config("", cfg=cfg)
        with self.assertRaises(ValueError):
            llm_assistant.parse_screenshot_config("data:text/plain;base64,SGVsbG8=", cfg=cfg)
        with self.assertRaises(ValueError):
            llm_assistant.parse_screenshot_config("https://example.com/a.png", cfg=cfg)
        oversized = "data:image/png;base64," + ("A" * (llm_assistant.MAX_IMAGE_DATA_URL_BYTES + 10))
        with self.assertRaises(ValueError):
            llm_assistant.parse_screenshot_config(oversized, cfg=cfg)
        with self.assertRaises(ValueError):
            llm_assistant.parse_screenshot_config(
                _TINY_PNG_DATA_URL,
                cfg={"base_url": "http://172.18.8.12:51120/v1", "api_key": ""},
            )

        captured: dict[str, Any] = {}

        def fake_transport(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> tuple[int, str]:
            captured["model"] = body["model"]
            reply = (
                "<think>分析截图表格</think>\n"
                "```json\n"
                '{"detected_type":"positions",'
                '"positions":[{"code":"600519","name":"贵州茅台","shares":100,"cost":1500.0},'
                '{"code":"SH600519","name":"重复","shares":100,"cost":1500.0}],'
                '"watchlist":["002685","002685.SZ"],'
                '"settings":{"initial_cash":100000,"auto_refresh_sec":30,"theme":"lacquer","defense_plans":{"518850":7.2}}}\n'
                "```"
            )
            return 200, json.dumps({"model": "VL-M", "choices": [{"message": {"content": reply}}]}, ensure_ascii=False)

        res = llm_assistant.parse_screenshot_config(_TINY_PNG_DATA_URL, target="positions", cfg=cfg, transport=fake_transport)
        self.assertEqual(captured["model"], "VL-M")
        self.assertEqual(res["model"], "VL-M")
        self.assertEqual(res["detected_type"], "positions")
        self.assertEqual(len(res["positions"]), 1)
        self.assertEqual(res["positions"][0]["thscode"], "600519.SH")
        self.assertEqual(res["watchlist"], ["002685.SZ"])
        self.assertEqual(res["settings"]["theme"], "lacquer")
        self.assertEqual(res["settings"]["auto_refresh_sec"], 30)
        self.assertEqual(res["settings"]["initial_cash"], 100000.0)
        self.assertEqual(res["settings"]["defense_plans"], {"518850.SH": 7.2})


class TestServerPrivateViewAuth(unittest.TestCase):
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

    def _private_headers(self) -> dict[str, str]:
        return {
            "X-Dashboard-View": "private",
            "Content-Type": "application/json",
        }

    def test_llm_endpoints_require_private_view_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.dict(os.environ, _clean_env(), clear=True):
            cfg_path = Path(tmpdir) / "llm_settings.json"
            with mock.patch.object(server.llm_assistant, "DEFAULT_CONFIG_PATH", cfg_path):
                # 无 X-Dashboard-View: private 必须全部 403
                cases = [
                    ("GET", "/api/llm/config", None),
                    ("POST", "/api/llm/config", json.dumps({"model": "M"}).encode("utf-8")),
                    ("POST", "/api/llm/test", b"{}"),
                    ("POST", "/api/llm/chat", json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode("utf-8")),
                    ("POST", "/api/llm/parse-screenshot", json.dumps({"image": _TINY_PNG_DATA_URL}).encode("utf-8")),
                ]
                for method, path, body in cases:
                    with self.subTest(method=method, path=path):
                        status, payload = _http_request(
                            self.port,
                            method,
                            path,
                            body=body,
                            headers={"Content-Type": "application/json"},
                        )
                        self.assertEqual(status, 403)
                        self.assertFalse(payload["ok"])

                # 即使带 private 头但 Origin 跨站，也必须 403
                st_xs, _ = _http_request(
                    self.port,
                    "GET",
                    "/api/llm/config",
                    headers={"X-Dashboard-View": "private", "Origin": "https://evil.example"},
                )
                self.assertEqual(st_xs, 403)

    def test_llm_endpoints_succeed_with_private_view_and_temp_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.dict(os.environ, _clean_env(), clear=True):
            cfg_path = Path(tmpdir) / "llm_settings.json"
            stats_ctx = _sample_stats_ctx()

            def fake_transport(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> tuple[int, str]:
                if method == "GET" and url.endswith("/models"):
                    return 200, json.dumps({"data": [{"id": "Qwen4-35B-A3B"}]})
                if method == "POST" and url.endswith("/chat/completions"):
                    content = body["messages"][-1]["content"]
                    if isinstance(content, list):
                        text = '```json\n{"detected_type":"watchlist","watchlist":["600519"]}\n```'
                    else:
                        text = "<think>ok</think>测试回复：总市值 180,000.00 元"
                    return 200, json.dumps(
                        {"model": "Qwen4-35B-A3B", "choices": [{"message": {"content": text}}]},
                        ensure_ascii=False,
                    )
                raise AssertionError(f"unexpected request: {method} {url}")

            with (
                mock.patch.object(server.llm_assistant, "DEFAULT_CONFIG_PATH", cfg_path),
                mock.patch.object(server.llm_assistant, "_default_http_transport", side_effect=fake_transport),
                mock.patch.object(server, "_collect_site_stats_for_chat", return_value=stats_ctx),
            ):
                headers = self._private_headers()

                st, saved = _http_request(
                    self.port,
                    "POST",
                    "/api/llm/config",
                    body=json.dumps(
                        {
                            "base_url": "http://172.18.8.12:51120/v1",
                            "model": "Qwen4-35B-A3B",
                            "api_key": "sk-server-test-9999",
                        }
                    ).encode("utf-8"),
                    headers=headers,
                )
                self.assertEqual(st, 200)
                self.assertTrue(saved["ok"])
                self.assertTrue(saved["data"]["has_api_key"])
                self.assertNotIn("api_key", saved["data"])
                self.assertNotIn("sk-server-test-9999", json.dumps(saved))

                st, got = _http_request(self.port, "GET", "/api/llm/config", headers=headers)
                self.assertEqual(st, 200)
                self.assertTrue(got["ok"])
                self.assertEqual(got["data"]["api_key_masked"], saved["data"]["api_key_masked"])

                st, tested = _http_request(self.port, "POST", "/api/llm/test", body=b"{}", headers=headers)
                self.assertEqual(st, 200)
                self.assertTrue(tested["data"]["ok"])
                self.assertEqual(tested["data"]["models"], ["Qwen4-35B-A3B"])

                st, chatted = _http_request(
                    self.port,
                    "POST",
                    "/api/llm/chat",
                    body=json.dumps({"messages": [{"role": "user", "content": "汇总持仓"}]}).encode("utf-8"),
                    headers=headers,
                )
                self.assertEqual(st, 200)
                self.assertEqual(chatted["data"]["mode"], "llm")
                self.assertNotIn("<think>", chatted["data"]["reply"])
                self.assertIn("180,000.00", chatted["data"]["reply"])

                st, parsed = _http_request(
                    self.port,
                    "POST",
                    "/api/llm/parse-screenshot",
                    body=json.dumps({"image": _TINY_PNG_DATA_URL, "target": "watchlist"}).encode("utf-8"),
                    headers=headers,
                )
                self.assertEqual(st, 200)
                self.assertEqual(parsed["data"]["watchlist"], ["600519.SH"])

                # 确认真实配置目录未被写入
                self.assertTrue(cfg_path.exists())


def _http_get_with_headers(port: int, path: str) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, raw
    finally:
        conn.close()


class TestDistStaticServing(unittest.TestCase):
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

    def test_index_prefers_dist_and_falls_back_to_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            legacy_index = root / "index.html"
            dist_dir = root / "dist"
            dist_index = dist_dir / "index.html"
            legacy_index.write_text("<html>legacy</html>", encoding="utf-8")

            with (
                mock.patch.object(server, "DIST_DIR", dist_dir),
                mock.patch.object(server, "DIST_INDEX_PATH", dist_index),
                mock.patch.object(server, "INDEX_PATH", legacy_index),
            ):
                # dist/index.html 不存在 -> 回退到 legacy index.html
                st, hdrs, body = _http_get_with_headers(self.port, "/")
                self.assertEqual(st, 200)
                self.assertEqual(body, "<html>legacy</html>")
                self.assertIn("text/html", hdrs.get("content-type", ""))

                # dist/index.html 存在 -> 优先返回 dist/index.html
                dist_dir.mkdir(parents=True, exist_ok=True)
                dist_index.write_text("<html>dist</html>", encoding="utf-8")
                st, hdrs, body = _http_get_with_headers(self.port, "/")
                self.assertEqual(st, 200)
                self.assertEqual(body, "<html>dist</html>")
                self.assertIn("text/html", hdrs.get("content-type", ""))

                # 两者都不存在 -> 404
                dist_index.unlink()
                legacy_index.unlink()
                st, _hdrs, _body = _http_get_with_headers(self.port, "/")
                self.assertEqual(st, 404)

    def test_assets_serving_and_content_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dist_dir = Path(tmpdir) / "dist"
            assets_dir = dist_dir / "assets"
            assets_dir.mkdir(parents=True)
            (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
            (assets_dir / "style.css").write_text("body{color:#fff;}", encoding="utf-8")

            with (
                mock.patch.object(server, "DIST_DIR", dist_dir),
                mock.patch.object(server, "DIST_INDEX_PATH", dist_dir / "index.html"),
                mock.patch.object(server, "INDEX_PATH", Path(tmpdir) / "index.html"),
            ):
                st_js, hdrs_js, body_js = _http_get_with_headers(self.port, "/assets/app.js")
                self.assertEqual(st_js, 200)
                self.assertEqual(body_js, "console.log('ok');")
                self.assertEqual(hdrs_js.get("content-type"), "application/javascript; charset=utf-8")
                self.assertEqual(hdrs_js.get("cache-control"), "public, max-age=31536000, immutable")
                self.assertEqual(hdrs_js.get("content-length"), str(len(body_js.encode("utf-8"))))

                st_css, hdrs_css, body_css = _http_get_with_headers(self.port, "/assets/style.css")
                self.assertEqual(st_css, 200)
                self.assertEqual(body_css, "body{color:#fff;}")
                self.assertEqual(hdrs_css.get("content-type"), "text/css; charset=utf-8")
                self.assertEqual(hdrs_css.get("cache-control"), "public, max-age=31536000, immutable")
                self.assertEqual(hdrs_css.get("content-length"), str(len(body_css.encode("utf-8"))))

                st_missing, _hdrs, _body = _http_get_with_headers(self.port, "/assets/missing.js")
                self.assertEqual(st_missing, 404)

    def test_assets_blocks_path_traversal_and_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            dist_dir = root / "dist"
            assets_dir = dist_dir / "assets"
            assets_dir.mkdir(parents=True)
            secret_file = root / "server.py"
            secret_file.write_text("# secret", encoding="utf-8")
            (assets_dir / "escape.js").symlink_to(secret_file)

            with (
                mock.patch.object(server, "DIST_DIR", dist_dir),
                mock.patch.object(server, "DIST_INDEX_PATH", dist_dir / "index.html"),
                mock.patch.object(server, "INDEX_PATH", root / "index.html"),
            ):
                for bad_path in (
                    "/assets/../server.py",
                    "/assets/%2e%2e/server.py",
                    "/assets/escape.js",
                    "/assets/app.js%00.png",
                ):
                    with self.subTest(path=bad_path):
                        st, _hdrs, _body = _http_get_with_headers(self.port, bad_path)
                        self.assertEqual(st, 403)


class TestHarnessAndStream(unittest.TestCase):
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

    def test_reasoning_extraction_and_readonly_tool_loop(self) -> None:
        stats_ctx = _sample_stats_ctx()
        cfg = {"base_url": "http://172.18.8.12:51120/v1", "model": "Qwen4-35B-A3B", "api_key": "sk-k"}
        emitted: list[dict[str, Any]] = []
        calls = {"n": 0}
        tool_called: list[dict[str, Any]] = []

        def fake_tool(args: dict[str, Any]) -> dict[str, Any]:
            tool_called.append(args)
            return {"ok": True, "rows": [{"code": "600519.SH", "pnl": 5000}]}

        schemas = [
            {
                "type": "function",
                "function": {"name": "query_warehouse_sql", "description": "readonly sql", "parameters": {"type": "object"}},
            }
        ]

        def transport(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> tuple[int, str]:
            calls["n"] += 1
            if calls["n"] == 1:
                self.assertIn("tools", body)
                return 200, json.dumps(
                    {
                        "model": "Qwen4-35B-A3B",
                        "choices": [
                            {
                                "message": {
                                    "reasoning_content": "先查数仓核对明细",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "tc_1",
                                            "type": "function",
                                            "function": {
                                                "name": "query_warehouse_sql",
                                                "arguments": json.dumps({"sql": "SELECT 1"}),
                                            },
                                        }
                                    ],
                                }
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
            # 第二轮应收到 role=tool 的结果
            self.assertTrue(any(m.get("role") == "tool" for m in body["messages"]))
            return 200, json.dumps(
                {
                    "model": "Qwen4-35B-A3B",
                    "choices": [
                        {
                            "message": {
                                "content": "<think>结合工具结果输出最终结论</think>\n\n已完成核对，浮盈 5,000 元。"
                            }
                        }
                    ],
                },
                ensure_ascii=False,
            )

        res = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "查下数仓明细"}],
            stats_ctx,
            cfg,
            transport=transport,
            on_step=emitted.append,
            tools={"query_warehouse_sql": fake_tool},
            tool_schemas=schemas,
        )
        self.assertEqual(res["mode"], "llm")
        self.assertEqual(len(tool_called), 1)
        self.assertEqual(tool_called[0]["sql"], "SELECT 1")
        self.assertIn("先查数仓核对明细", res["reasoning"])
        self.assertIn("结合工具结果输出最终结论", res["reasoning"])
        self.assertNotIn("<think>", res["reasoning"])
        self.assertNotIn("</think>", res["reasoning"])
        self.assertNotIn("<think>", res["reply"])
        self.assertTrue(any(s["id"].startswith("tool_r1_") and s["status"] == "done" for s in res["trace"]))
        self.assertTrue(len(emitted) >= 3)

    def test_respects_user_timeout_sec_and_strips_think_tags(self) -> None:
        stats_ctx = _sample_stats_ctx()
        cfg = {
            "base_url": "http://172.18.8.12:51120/v1",
            "model": "Qwen4-35B-A3B",
            "api_key": "sk-k",
            "timeout_sec": 30,
        }
        seen_timeouts: list[float] = []

        def transport(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> tuple[int, str]:
            seen_timeouts.append(timeout)
            return 200, json.dumps(
                {
                    "model": "Qwen4-35B-A3B",
                    "choices": [{"message": {"content": "<think>纯文本思路</think>正文结论"}}],
                },
                ensure_ascii=False,
            )

        res = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "测试超时和思考标签"}],
            stats_ctx,
            cfg,
            transport=transport,
        )
        self.assertEqual(seen_timeouts, [30.0])
        self.assertEqual(res["mode"], "llm")
        self.assertEqual(res["reasoning"], "纯文本思路")
        self.assertNotIn("<think>", res["reasoning"])
        self.assertNotIn("</think>", res["reasoning"])
        self.assertEqual(res["reply"], "正文结论")

    def test_should_abort_stops_model_and_tool_calls(self) -> None:
        stats_ctx = _sample_stats_ctx()
        cfg = {"base_url": "http://172.18.8.12:51120/v1", "model": "Qwen4-35B-A3B", "api_key": "sk-k"}

        # 场景 1：第一轮前已断开，不应调用模型
        calls_before = {"n": 0}

        def never_transport(*_a: Any) -> tuple[int, str]:
            calls_before["n"] += 1
            raise AssertionError("should not call transport when aborted")

        res_pre = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "测试提前断开"}],
            stats_ctx,
            cfg,
            transport=never_transport,
            should_abort=lambda: True,
        )
        self.assertEqual(calls_before["n"], 0)
        self.assertEqual(res_pre["mode"], "aborted")

        # 场景 2：第一轮返回 tool_calls 后断开，不应执行工具也不发起第二轮
        aborted = {"flag": False}
        model_calls = {"n": 0}
        tool_calls = {"n": 0}

        def fake_tool(_a: dict[str, Any]) -> dict[str, Any]:
            tool_calls["n"] += 1
            return {"ok": True}

        def mid_transport(*_a: Any) -> tuple[int, str]:
            model_calls["n"] += 1
            aborted["flag"] = True
            return 200, json.dumps(
                {
                    "model": "Qwen4-35B-A3B",
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc_1",
                                        "type": "function",
                                        "function": {"name": "query_warehouse_sql", "arguments": "{}"},
                                    }
                                ],
                            }
                        }
                    ],
                },
                ensure_ascii=False,
            )

        res_mid = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "测试中途断开"}],
            stats_ctx,
            cfg,
            transport=mid_transport,
            tools={"query_warehouse_sql": fake_tool},
            tool_schemas=[{"type": "function", "function": {"name": "query_warehouse_sql"}}],
            should_abort=lambda: aborted["flag"],
        )
        self.assertEqual(model_calls["n"], 1)
        self.assertEqual(tool_calls["n"], 0)
        self.assertEqual(res_mid["mode"], "aborted")

    def test_harness_downgrades_when_tools_unsupported(self) -> None:
        stats_ctx = _sample_stats_ctx()
        cfg = {"base_url": "http://172.18.8.12:51120/v1", "model": "Qwen4-35B-A3B", "api_key": "sk-k"}
        seen_tools_flag: list[bool] = []
        tool_calls = {"n": 0}

        def fake_tool(_a: dict[str, Any]) -> dict[str, Any]:
            tool_calls["n"] += 1
            return {}

        def transport(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> tuple[int, str]:
            seen_tools_flag.append("tools" in body)
            if len(seen_tools_flag) == 1:
                return 400, '{"error":"tools not supported"}'
            return 200, json.dumps(
                {
                    "model": "Qwen4-35B-A3B",
                    "choices": [
                        {
                            "message": {
                                "content": "降级直答成功",
                                "tool_calls": [
                                    {"id": "tc_ignored", "function": {"name": "query_warehouse_sql", "arguments": "{}"}}
                                ],
                            }
                        }
                    ],
                },
                ensure_ascii=False,
            )

        res = llm_assistant.chat_with_stats(
            [{"role": "user", "content": "测试降级"}],
            stats_ctx,
            cfg,
            transport=transport,
            tools={"query_warehouse_sql": fake_tool},
            tool_schemas=[{"type": "function", "function": {"name": "query_warehouse_sql"}}],
        )
        self.assertEqual(seen_tools_flag, [True, False])
        self.assertEqual(tool_calls["n"], 0)
        self.assertEqual(res["mode"], "llm")
        self.assertEqual(res["reply"], "降级直答成功")
        self.assertTrue(any("不支持工具调用" in s["label"] for s in res["trace"]))

    def test_chat_stream_endpoint_auth_and_sse_events(self) -> None:
        body = json.dumps({"messages": [{"role": "user", "content": "汇总"}]}).encode("utf-8")
        # 无私有头必须 403
        st_deny, _ = _http_request(
            self.port,
            "POST",
            "/api/llm/chat/stream",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_deny, 403)

        # 带私有头返回 SSE stream（event: step + event: done）
        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.dict(os.environ, _clean_env(), clear=True):
            cfg_path = Path(tmpdir) / "llm_settings.json"
            with (
                mock.patch.object(server.llm_assistant, "DEFAULT_CONFIG_PATH", cfg_path),
                mock.patch.object(server, "_collect_site_stats_for_chat", side_effect=lambda payload, on_step=None, trace_out=None: (
                    server.llm_assistant._upsert_step(trace_out if trace_out is not None else [], on_step, "stats_holdings", "采集持仓", "done", "mock ok", 12),
                    _sample_stats_ctx(),
                )[1]),
            ):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                try:
                    conn.request(
                        "POST",
                        "/api/llm/chat/stream",
                        body=body,
                        headers={"Content-Type": "application/json", "X-Dashboard-View": "private"},
                    )
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/event-stream", resp.getheader("Content-Type") or "")
                    raw_sse = resp.read().decode("utf-8")
                finally:
                    conn.close()
                self.assertIn("event: step", raw_sse)
                self.assertIn("event: done", raw_sse)
                self.assertIn("采集持仓", raw_sse)
                self.assertIn("local-deterministic-stats", raw_sse)


if __name__ == "__main__":
    unittest.main()
