#!/usr/bin/env python3
"""后端安全与数据契约单测（覆盖 T-P0-01、T-P0-02 与 T-P1-02 后端）。"""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import daily_brief  # noqa: E402
import daily_picks  # noqa: E402
import pick_feed  # noqa: E402
import server  # noqa: E402
import sim_portfolio as sim  # noqa: E402
from scripts import build_demo  # noqa: E402

SH_TZ = timezone(timedelta(hours=8))


def _http_req(
    port: int,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
            req_headers["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw, headers=req_headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


def _fresh_quote(
    *,
    price: float = 10.2,
    prev_close: float = 10.0,
    open_p: float = 10.1,
    high_p: float = 10.3,
    low_p: float = 10.0,
    volume: float | None = 500_000.0,
    quote_ts: int | None = None,
    source: str = "tencent",
    name: str = "测试股",
) -> dict[str, Any]:
    return {
        "price": price,
        "prev_close": prev_close,
        "open": open_p,
        "high": high_p,
        "low": low_p,
        "volume": volume,
        "pct_change": round((price - prev_close) / prev_close * 100, 2),
        "name": name,
        "quote_ts": int(time.time() * 1000) if quote_ts is None else quote_ts,
        "source": source,
    }


def _red_market_overview() -> dict[str, Any]:
    return {
        "limit_up": 15,
        "limit_down": 40,
        "break_rate_pct": 45.0,
        "breadth": {"median_pct": -2.1, "up_pct": 20.0},
        "direction": "偏弱",
    }


class TestSimTradeGuardrails(unittest.TestCase):
    """T-P0-01：模拟仓下单硬/软护栏、quote_ts 新鲜度与审计日志。"""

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

    def test_fetch_sim_quotes_propagates_quote_ts_source_and_zero_volume(self) -> None:
        ts_ms = 1798512000000
        fake_wl = {
            "timestamp": ts_ms,
            "names": {"600001.SH": "甲股", "600002.SH": "乙股"},
            "item": [
                {
                    "thscode": "600001.SH",
                    "last_price": 10.5,
                    "prev_price": 10.0,
                    "open_price": 10.1,
                    "high_price": 10.6,
                    "low_price": 10.0,
                    "volume": 0,
                    "quote_ts": ts_ms + 1000,
                    "source": "tencent",
                },
                {
                    "thscode": "600002.SH",
                    "last_price": 20.0,
                    "prev_price": 19.5,
                    "open_price": 19.6,
                    "high_price": 20.1,
                    "low_price": 19.5,
                    "volume": 8000,
                },
            ],
        }
        with mock.patch.object(server, "handle_watchlist", return_value=fake_wl):
            quotes = server._fetch_sim_quotes(["600001.SH", "600002.SH"], True)
        self.assertEqual(quotes["600001.SH"]["quote_ts"], ts_ms + 1000)
        self.assertEqual(quotes["600001.SH"]["source"], "tencent")
        self.assertEqual(quotes["600001.SH"]["volume"], 0.0)
        # 缺 item.quote_ts / source 时回退到顶层 timestamp 与 cli
        self.assertEqual(quotes["600002.SH"]["quote_ts"], ts_ms)
        self.assertEqual(quotes["600002.SH"]["source"], "cli")

    def test_five_trade_blocks_including_manual_price_and_name(self) -> None:
        now_ms = int(time.time() * 1000)
        with (
            mock.patch.object(server, "SIM_ACCOUNT_PATH", self.account_path),
            mock.patch.object(server, "current_session", return_value="open"),
            mock.patch.object(server, "handle_market_overview", return_value=None),
        ):
            # 1. 手填 price+name 买一字涨停 -> 强制拉盘口并拦截（即使 force_override=true）
            lim_up = _fresh_quote(price=11.0, prev_close=10.0, open_p=11.0, high_p=11.0, low_p=11.0, quote_ts=now_ms)
            with mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": lim_up}) as m_fetch:
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.5, "shares": 1000, "source": "manual", "force_override": True},
                )
            self.assertEqual(status, 400)
            self.assertEqual(m_fetch.call_count, 1)
            self.assertIn("涨停", body["error"])

            # 2. 停牌（volume=0）-> 强制拦截
            suspended = _fresh_quote(volume=0.0, quote_ts=now_ms)
            with mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": suspended}):
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.2, "shares": 1000, "source": "manual"},
                )
            self.assertEqual(status, 400)
            self.assertIn("停牌", body["error"])

            # 3. 缺 volume -> 不再默认 1.0，必须拒单
            no_vol = _fresh_quote(volume=None, quote_ts=now_ms)
            with mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": no_vol}):
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.2, "shares": 1000, "source": "manual"},
                )
            self.assertEqual(status, 400)
            self.assertIn("成交量", body["error"])

            # 4. 盘中过期报价（> 5 分钟）-> 拒单
            stale = _fresh_quote(quote_ts=now_ms - 6 * 60 * 1000)
            with mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": stale}):
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.2, "shares": 1000, "source": "manual"},
                )
            self.assertEqual(status, 400)
            self.assertIn("过期", body["error"])

            # 5. 无 force_override 触发大盘红灯 -> manual 与 ai 均拦截
            normal = _fresh_quote(quote_ts=now_ms)
            with (
                mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": normal}),
                mock.patch.object(server, "handle_market_overview", return_value=_red_market_overview()),
            ):
                for src in ("manual", "ai"):
                    status, body = _http_req(
                        self.port, "POST", "/api/sim/trade",
                        {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.2, "shares": 1000, "source": src},
                    )
                    self.assertEqual(status, 400, f"source={src} should be blocked by red light")
                    self.assertIn("红灯", body["error"])

            # 额外：manual 也不得绕过单票 30% 硬上限，即使传 force_override=true
            with mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": normal}):
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.2, "shares": 4000, "source": "manual", "force_override": True},
                )
            self.assertEqual(status, 400)
            self.assertIn("上限", body["error"])

            # 额外：缺失 shares 报错（不默认 100）
            with mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": normal}):
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.2, "source": "manual"},
                )
            self.assertEqual(status, 400)
            self.assertIn("股数", body["error"])

            # 额外：新开仓低于 2500 元无 force_override 拦截
            with mock.patch.object(server, "_fetch_sim_quotes", return_value={"600519.SH": normal}):
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {"side": "buy", "thscode": "600519.SH", "name": "贵州茅台", "price": 10.2, "shares": 100, "source": "manual"},
                )
            self.assertEqual(status, 400)
            self.assertIn("2500", body["error"])

    def test_direct_evaluate_risk_missing_volume_never_defaults_to_one(self) -> None:
        acc = sim.load_account(self.account_path)
        quote_no_vol = {"price": 10.2, "prev_close": 10.0, "open": 10.1, "high": 10.3, "low": 10.0}
        res = sim.evaluate_sim_trade_risk(
            acc, side="buy", thscode="600519.SH", shares=1000, price=10.2, quote=quote_no_vol,
        )
        self.assertFalse(res["allowed"])
        self.assertTrue(res["limit_blocked"])
        self.assertIn("成交量", res["reasons"][0])

    def test_normal_trade_force_override_and_backfill_audit_log(self) -> None:
        now_ms = int(time.time() * 1000)
        normal = _fresh_quote(quote_ts=now_ms, name="正常股")
        yesterday = (datetime.now(SH_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")

        with (
            mock.patch.object(server, "SIM_ACCOUNT_PATH", self.account_path),
            mock.patch.object(server, "current_session", return_value="open"),
            mock.patch.object(server, "_fetch_sim_quotes", return_value={"600001.SH": normal, "600002.SH": normal}),
            mock.patch.object(server, "handle_market_overview", return_value=None),
        ):
            # 1. 正常成交：无审计记录，保留 quote_ts 与 quote_source
            status, body = _http_req(
                self.port, "POST", "/api/sim/trade",
                {"side": "buy", "thscode": "600001.SH", "shares": 1000, "source": "manual"},
            )
            self.assertEqual(status, 200)
            self.assertNotIn("audit", body["data"]["trade"])
            self.assertEqual(body["data"]["risk_check"]["quote_ts"], now_ms)
            self.assertEqual(body["data"]["risk_check"]["quote_source"], "tencent")

            # 2. 显式 force_override=true 放行大盘红灯并写入审计日志
            with mock.patch.object(server, "handle_market_overview", return_value=_red_market_overview()):
                with self.assertLogs("sim_portfolio.audit", level="WARNING") as cm:
                    status, body = _http_req(
                        self.port, "POST", "/api/sim/trade",
                        {"side": "buy", "thscode": "600002.SH", "shares": 1000, "source": "manual", "force_override": True},
                    )
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["trade"]["audit"]["kind"], "force_override")
            self.assertTrue(any("force_override" in msg for msg in cm.output))

            # 3. 历史补录 backfill=true + backfill_date：缺日期拦截，补齐后放行并记审计
            status, _ = _http_req(
                self.port, "POST", "/api/sim/trade",
                {"side": "buy", "thscode": "600003.SH", "name": "补录股", "price": 12.0, "shares": 500, "backfill": True},
            )
            self.assertEqual(status, 400)

            with self.assertLogs("sim_portfolio.audit", level="WARNING") as cm2:
                status, body = _http_req(
                    self.port, "POST", "/api/sim/trade",
                    {
                        "side": "buy", "thscode": "600003.SH", "name": "补录股",
                        "price": 12.0, "shares": 500, "backfill": True, "backfill_date": yesterday,
                    },
                )
            self.assertEqual(status, 200)
            self.assertEqual(body["data"]["trade"]["date"], yesterday)
            self.assertEqual(body["data"]["trade"]["audit"]["kind"], "backfill")
            self.assertTrue(any("backfill" in msg for msg in cm2.output))

            acc = sim.load_account(self.account_path)
            audit_events = [e for e in acc.get("journal", []) if e.get("kind") == "风控放行审计"]
            self.assertEqual(len(audit_events), 2)
            self.assertEqual({e["details"]["kind"] for e in audit_events}, {"force_override", "backfill"})


class TestMarketRadarSanitization(unittest.TestCase):
    """T-P0-02：市场雷达脱敏与 build_demo 敏感扫描全字段覆盖。"""

    def test_public_radar_strips_is_mine_preserves_order_and_passes_scan(self) -> None:
        def fake_cli(args, ttl=0, refresh=False):
            if args == ["special", "skyrocket"]:
                return {
                    "item": [
                        {"thscode": "600519.SH", "name": "贵州茅台", "rank": 2, "heat": 1000, "rank_change": 1, "rank_trend": "up"},
                        {"thscode": "300033.SZ", "name": "同花顺", "rank": 1, "heat": 2000, "rank_change": 3, "rank_trend": "up"},
                    ]
                }
            if args == ["special", "anomaly-list"]:
                return {
                    "item": [
                        {"thscode": "600519.SH", "stock_name": "贵州茅台", "analysis_content": "公开公告一"},
                        {"thscode": "300033.SZ", "stock_name": "同花顺", "analysis_content": "公开公告二"},
                    ]
                }
            return {}

        all_codes = {"600519.SH", "300033.SZ"}
        baseline = daily_brief.fetch_market_radar(fake_cli, owned_codes=(), public=False)
        sanitized = daily_brief.fetch_market_radar(fake_cli, owned_codes=all_codes, public=True)
        # 100% 命中虚构持仓时，公开模式仍无 is_mine 且排序与空持仓一致
        self.assertEqual(sanitized["mine_hits"], 0)
        self.assertNotIn('"is_mine"', json.dumps(sanitized, ensure_ascii=False))
        self.assertEqual([x["thscode"] for x in sanitized["skyrocket"]], [x["thscode"] for x in baseline["skyrocket"]])
        self.assertEqual([x["thscode"] for x in sanitized["anomalies"]], [x["thscode"] for x in baseline["anomalies"]])

        # build_demo.sanitize_market_radar 二次剥离 + scan_demo_data 全字段扫描
        dirty = daily_brief.fetch_market_radar(fake_cli, owned_codes={"600519.SH"}, public=False)
        _, _, leak = build_demo.scan_demo_data({"market_radar": dirty})
        self.assertTrue(leak)

        cleaned = build_demo.sanitize_market_radar(dirty)
        self.assertEqual(cleaned["mine_hits"], 0)
        self.assertNotIn('"is_mine"', json.dumps(cleaned, ensure_ascii=False))
        self.assertEqual([x["thscode"] for x in cleaned["skyrocket"]], ["300033.SZ", "600519.SH"])
        secrets, priv_hits, leak_after = build_demo.scan_demo_data({"market_radar": cleaned})
        self.assertEqual((secrets, priv_hits, leak_after), ([], [], False))

        # 敏感代码混入 market_radar 任意字段也必须被 scan_demo_data 拦截
        poisoned = {"market_radar": {"skyrocket": [], "anomalies": [{"thscode": "600000.SH", "summary": "提及 002195"}], "mine_hits": 0}}
        _, priv_hits_poison, _ = build_demo.scan_demo_data(poisoned)
        self.assertIn("002195", priv_hits_poison)

    def test_http_market_radar_public_query_strips_is_mine(self) -> None:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            def fake_cli(args, ttl=0, refresh=False):
                if args == ["special", "skyrocket"]:
                    return {"item": [{"thscode": "600519.SH", "name": "贵州茅台", "rank": 2}, {"thscode": "300033.SZ", "name": "同花顺", "rank": 1}]}
                return {"item": [{"thscode": "600519.SH", "stock_name": "贵州茅台", "analysis_content": "公告"}]}

            with (
                mock.patch.object(server, "run_cli", side_effect=fake_cli),
                mock.patch.object(server, "_collect_owned_codes", return_value={"600519.SH", "300033.SZ"}),
            ):
                status, priv_body = _http_req(port, "GET", "/api/market-radar")
                self.assertEqual(status, 200)
                self.assertEqual(priv_body["data"]["mine_hits"], 3)

                status, pub_body = _http_req(port, "GET", "/api/market-radar?public=1")
                self.assertEqual(status, 200)
                self.assertEqual(pub_body["data"]["mine_hits"], 0)
                self.assertNotIn('"is_mine"', json.dumps(pub_body["data"], ensure_ascii=False))
                self.assertEqual([x["thscode"] for x in pub_body["data"]["skyrocket"]], ["300033.SZ", "600519.SH"])
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestAsOfPassthrough(unittest.TestCase):
    """T-P1-02 后端：真实 as_of 与响应时间 fetched_at 分离透传。"""

    def test_daily_picks_returns_as_of_date_for_cached_and_empty(self) -> None:
        self.assertEqual(daily_picks.empty()["as_of_date"], "")
        days = [(f"202610{i:02d}" if i <= 31 else f"202611{i-31:02d}", i) for i in range(1, 62)]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pick_feed, "CACHE", Path(tmp)):
            day_dir = Path(tmp) / days[-1][0]
            day_dir.mkdir(parents=True)
            (day_dir / "report.json").write_text(
                json.dumps({"status": "ready", "as_of": "2026-11-30 收盘", "items": []}),
                encoding="utf-8",
            )
            cached = daily_picks.generate(days, lambda **kw: None, force=False)
            self.assertEqual(cached["as_of"], "2026-11-30 收盘")
            self.assertEqual(cached["as_of_date"], "2026-11-30")

    def test_http_envelope_separates_as_of_from_fetched_at(self) -> None:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            stale_picks = {"status": "ready", "as_of": "2026-12-20 收盘", "as_of_date": "2026-12-20", "items": []}
            with mock.patch.dict(server.API_ROUTES, {"/api/daily-picks": lambda _p, _r: stale_picks}):
                status, body = _http_req(port, "GET", "/api/daily-picks")
            self.assertEqual(status, 200)
            self.assertEqual(body["as_of"], "2026-12-20")
            self.assertEqual(body["data"]["as_of_date"], "2026-12-20")
            self.assertTrue(body["fetched_at"].startswith(datetime.now(SH_TZ).strftime("%Y-%m-%d")))
            self.assertNotEqual(body["as_of"], body["fetched_at"][:10]) if datetime.now(SH_TZ).strftime("%Y-%m-%d") != "2026-12-20" else None

            # 无日期字段时顶层 as_of 必须为 None，绝不回退为 fetched_at
            with mock.patch.dict(server.API_ROUTES, {"/api/market-radar": lambda _p, _r: {"skyrocket": [], "anomalies": []}}):
                status, body_none = _http_req(port, "GET", "/api/market-radar")
            self.assertEqual(status, 200)
            self.assertIsNone(body_none["as_of"])
            self.assertTrue(bool(body_none["fetched_at"]))

            # 支持从 timestamp / date / trade_date 提取真实日期
            self.assertEqual(server._extract_as_of({"trade_date": "20261218"}), "2026-12-18")
            self.assertEqual(server._extract_as_of({"date": "2026-12-17"}), "2026-12-17")
            self.assertEqual(server._extract_as_of({"snapshot_timestamp": int(datetime(2026, 12, 16, 14, 30, tzinfo=SH_TZ).timestamp() * 1000)}), "2026-12-16")
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestBuildDemoAssetsGuardrails(unittest.TestCase):
    """_build_demo_assets_from_dist() 产物生成与敏感内容拦截门禁单测。"""

    def _make_dist(self, root: Path, *, js_content: str, html_content: str | None = None) -> tuple[Path, Path]:
        dist_dir = root / "dist"
        docs_dir = root / "docs"
        (dist_dir / "assets").mkdir(parents=True)
        docs_dir.mkdir(parents=True)
        (dist_dir / "assets" / "app.js").write_text(js_content, encoding="utf-8")
        html = html_content if html_content is not None else (
            '<!doctype html><html><head><script type="module" src="./assets/app.js"></script></head>'
            '<body><a href="/?review=1">复盘</a>'
            '<label>飞书自定义机器人 Webhook</label>'
            '<input placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." />'
            '</body></html>'
        )
        (dist_dir / "index.html").write_text(html, encoding="utf-8")
        return dist_dir, docs_dir

    def test_build_demo_assets_from_dist_outputs_clean_html_and_js(self) -> None:
        js_src = 'const WATCHLIST_SEEDS=[];const DEFAULT_WATCHLIST=["600519.SH","518850.SH","300033.SZ"];const label="Webhook";'
        with tempfile.TemporaryDirectory() as tmp:
            dist_dir, docs_dir = self._make_dist(Path(tmp), js_content=js_src)
            with (
                mock.patch.object(build_demo, "DIST_DIR", dist_dir),
                mock.patch.object(build_demo, "DOCS_DIR", docs_dir),
            ):
                html_bytes, js_bytes = build_demo._build_demo_assets_from_dist()

            out_html = (docs_dir / "index.html").read_text(encoding="utf-8")
            out_js = (docs_dir / "assets" / "app.js").read_text(encoding="utf-8")
            self.assertGreater(html_bytes, 0)
            self.assertEqual(js_bytes, len(js_src.encode("utf-8")))
            self.assertEqual(out_js, js_src)
            self.assertIn('<script src="demo-shim.js"></script>', out_html)
            self.assertIn('href="?review=1"', out_html)
            self.assertIn("本地部署后可在此填入自定义机器人地址", out_html)
            self.assertIn("飞书自定义机器人提醒地址", out_html)
            for pat in build_demo.SECRET_PATTERNS:
                self.assertNotIn(pat, out_html.lower())
            for code in build_demo.PRIVATE_ONLY_CODES:
                self.assertNotIn(code, out_html)
                self.assertNotIn(code, out_js)

    def test_build_demo_assets_from_dist_rejects_private_codes_and_webhook_urls(self) -> None:
        cases = [
            ("private_code", 'const list=["600519.SH","002195.SZ"];'),
            ("feishu_url", 'const hook="https://open.feishu.cn/open-apis/bot/v2/hook/secret";'),
            ("generic_webhook_url", 'const hook="https://hooks.example.com/services/webhook/abc";'),
        ]
        for label, bad_js in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                dist_dir, docs_dir = self._make_dist(Path(tmp), js_content=bad_js)
                with (
                    mock.patch.object(build_demo, "DIST_DIR", dist_dir),
                    mock.patch.object(build_demo, "DOCS_DIR", docs_dir),
                ):
                    with self.assertRaises(RuntimeError):
                        build_demo._build_demo_assets_from_dist()


if __name__ == "__main__":
    unittest.main()
