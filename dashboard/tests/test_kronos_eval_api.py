"""Kronos 预测准度评估 HTTP API、自动归档与 LLM Harness 工具单元测试。"""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import kronos_eval
import kronos_forecast
import server

SH_TZ = timezone(timedelta(hours=8))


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


def _sample_holdings_snapshot(target_date: str = "2026-12-25", pred_date: str = "2026-12-24") -> dict[str, Any]:
    return {
        "ran_at": f"{pred_date}T15:10:00+08:00",
        "engine": "kronos",
        "model": "Kronos-small",
        "device": "mps",
        "items": {
            "600519.SH": {
                "thscode": "600519.SH",
                "name": "贵州茅台",
                "engine": "kronos",
                "model": "Kronos-small",
                "last_date": pred_date,
                "last_close": 1500.0,
                "forecast": [
                    {
                        "date": target_date,
                        "open": 1502.0,
                        "high": 1530.0,
                        "low": 1495.0,
                        "close": 1520.0,
                        "upper": 1540.0,
                        "lower": 1490.0,
                    }
                ],
            }
        },
    }


def _sample_market_snapshot(target_date: str = "2026-12-25", pred_date: str = "2026-12-24") -> dict[str, Any]:
    return {
        "ran_at": f"{pred_date}T15:10:00+08:00",
        "engine": "kronos",
        "model": "Kronos-small",
        "device": "mps",
        "indexes": [
            {
                "code": "000001.SH",
                "name": "上证指数",
                "forecast": {
                    "thscode": "000001.SH",
                    "engine": "kronos",
                    "model": "Kronos-small",
                    "last_date": pred_date,
                    "last_close": 3400.0,
                    "forecast": [
                        {
                            "date": target_date,
                            "open": 3402.0,
                            "high": 3430.0,
                            "low": 3390.0,
                            "close": 3420.0,
                            "upper": 3440.0,
                            "lower": 3380.0,
                        }
                    ],
                },
            }
        ],
    }


class TestKronosEvalApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.ledger_path = self.tmp_path / "kronos_eval_ledger.json"
        self._ledger_patch = mock.patch.object(kronos_eval, "DEFAULT_LEDGER_PATH", self.ledger_path)
        self._ledger_patch.start()

        self.holdings_snap = _sample_holdings_snapshot()
        self.market_snap = _sample_market_snapshot()
        self.holdings_snap_path = self.tmp_path / "kronos_latest.json"
        self.market_snap_path = self.tmp_path / "kronos_market_latest.json"
        self.holdings_snap_path.write_text(json.dumps(self.holdings_snap, ensure_ascii=False), encoding="utf-8")
        self.market_snap_path.write_text(json.dumps(self.market_snap, ensure_ascii=False), encoding="utf-8")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self._ledger_patch.stop()
        self._tmpdir.cleanup()

    def test_private_view_guard_returns_403(self) -> None:
        status_get, body_get = _http_request(self.port, "GET", "/api/kronos/eval")
        self.assertEqual(status_get, 403)
        self.assertFalse(body_get.get("ok"))

        status_post, body_post = _http_request(
            self.port,
            "POST",
            "/api/kronos/eval/reconcile",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status_post, 403)
        self.assertFalse(body_post.get("ok"))

    def test_get_eval_and_post_reconcile_with_private_header(self) -> None:
        kronos_eval.record_batch_snapshot(self.holdings_snap, path=self.ledger_path)
        kronos_eval.record_market_snapshot(self.market_snap, path=self.ledger_path)

        target_ms = int(datetime(2026, 12, 25, 15, 0, tzinfo=SH_TZ).timestamp() * 1000)

        def fake_stock(params: dict[str, list[str]], _refresh: bool) -> dict[str, Any]:
            code = params["thscode"][0]
            if code == "600519.SH":
                return {
                    "thscode": code,
                    "snapshot": {"thscode": code, "last_price": 1530.0},
                    "history": [{"date": "2026-12-25", "close_price": 1530.0}],
                }
            if code == "000001.SH":
                return {
                    "thscode": code,
                    "snapshot": {"thscode": code, "last_price": 3395.0},
                    "history": [{"date_ms": target_ms, "close": 3395.0}],
                }
            return {"thscode": code, "snapshot": None, "history": []}

        def fake_run_cli(args: list[str], ttl: int = 0, refresh: bool = False) -> dict[str, Any]:
            if args[:2] == ["index", "snapshot"]:
                return {"item": [{"thscode": "000001.SH", "name": "上证指数", "last_price": 3395.0}]}
            if args[:2] == ["index", "history"]:
                return {"item": [{"date_ms": target_ms, "close_price": 3395.0}]}
            return {}

        headers = {"X-Dashboard-View": "private"}
        with (
            mock.patch.object(kronos_eval, "seed_from_latest_snapshots", return_value=0),
            mock.patch.object(server, "_fetch_fast_quotes", return_value={"600519.SH": {"last_price": 1530.0}}),
            mock.patch.object(server, "handle_stock", side_effect=fake_stock),
            mock.patch.object(server, "run_cli", side_effect=fake_run_cli),
        ):
            status_get, res_get = _http_request(
                self.port,
                "GET",
                "/api/kronos/eval?scope=all&date=2026-12-25&refresh=0",
                headers=headers,
            )
            self.assertEqual(status_get, 200)
            self.assertTrue(res_get["ok"])
            self.assertIsNone(res_get["error"])
            self.assertIn("fetched_at", res_get)
            data = res_get["data"]
            for key in ("summary", "intraday_summary", "by_date", "by_scope", "calibration", "records", "available_dates", "updated_at"):
                self.assertIn(key, data)
            self.assertIn("calibrated_mae_return_pct", data["summary"])
            for cal_scope in ("all", "market", "holdings"):
                self.assertIn(cal_scope, data["calibration"])
                prof = data["calibration"][cal_scope]
                for pkey in ("active", "settled_count", "bias_correction_pct", "band_scale", "trust_score", "trust_level", "note"):
                    self.assertIn(pkey, prof)
            self.assertEqual(data["summary"]["total"], 2)

            status_post, res_post = _http_request(
                self.port,
                "POST",
                "/api/kronos/eval/reconcile",
                body=b"",
                headers=headers,
            )
            self.assertEqual(status_post, 200)
            self.assertTrue(res_post["ok"])
            self.assertEqual(res_post["data"]["summary"]["total"], 2)

            status_mkt, res_mkt = _http_request(
                self.port,
                "GET",
                "/api/kronos/eval?scope=market&date=2026-12-25&refresh=1",
                headers=headers,
            )
            self.assertEqual(status_mkt, 200)
            self.assertTrue(res_mkt["ok"])
            self.assertEqual(res_mkt["data"]["summary"]["total"], 1)
            self.assertEqual(res_mkt["data"]["records"][0]["thscode"], "000001.SH")

            status_bad, res_bad = _http_request(
                self.port,
                "GET",
                "/api/kronos/eval?scope=invalid",
                headers=headers,
            )
            self.assertEqual(status_bad, 400)
            self.assertFalse(res_bad["ok"])

    def test_index_fallback_to_market_overview_and_handle_stock(self) -> None:
        kronos_eval.record_market_snapshot(self.market_snap, path=self.ledger_path)

        with (
            mock.patch.object(kronos_eval, "seed_from_latest_snapshots", return_value=0),
            mock.patch.object(server, "_fetch_fast_quotes", return_value={}),
            mock.patch.object(server, "run_cli", side_effect=RuntimeError("cli unavailable")),
            mock.patch.object(
                server,
                "handle_market_overview",
                return_value={"indices": [{"name": "上证指数", "price": 3412.5, "pct": 0.37}], "extra_indices": []},
            ),
            mock.patch.object(server, "handle_stock", return_value={"thscode": "000001.SH", "history": []}),
        ):
            report = server._reconcile_kronos_eval(force=True, scope="market")
            self.assertEqual(report["summary"]["total"], 1)
            rec = report["records"][0]
            self.assertAlmostEqual(rec["actual_close"], 3412.5, places=2)

    def test_llm_harness_contains_readonly_get_kronos_eval(self) -> None:
        kronos_eval.record_batch_snapshot(self.holdings_snap, path=self.ledger_path)
        kronos_eval.record_market_snapshot(self.market_snap, path=self.ledger_path)

        tools, schemas = server._build_llm_harness_tools()
        self.assertIn("get_kronos_eval", tools)
        schema_names = [s["function"]["name"] for s in schemas]
        self.assertIn("get_kronos_eval", schema_names)
        self.assertGreaterEqual(len(schemas), 5)

        out_all = tools["get_kronos_eval"]({"scope": "all"})
        for key in ("summary", "intraday_summary", "by_scope", "calibration", "records"):
            self.assertIn(key, out_all)
        self.assertIn("calibrated_mae_return_pct", out_all["summary"])
        for cal_scope in ("all", "market", "holdings"):
            self.assertIn(cal_scope, out_all["calibration"])
        self.assertEqual(out_all["summary"]["total"], 2)
        self.assertLessEqual(len(out_all["records"]), 12)

        out_mkt = tools["get_kronos_eval"]({"scope": "market"})
        self.assertEqual(out_mkt["scope"], "market")
        self.assertEqual(out_mkt["summary"]["total"], 1)

    def test_save_latest_snapshot_skips_ledger_when_custom_path(self) -> None:
        custom_holdings = self.tmp_path / "custom_holdings.json"
        custom_market = self.tmp_path / "custom_market.json"

        with (
            mock.patch.object(kronos_eval, "record_batch_snapshot") as m_batch,
            mock.patch.object(kronos_eval, "record_market_snapshot") as m_mkt,
        ):
            kronos_forecast.save_latest_snapshot(self.holdings_snap, path=custom_holdings)
            kronos_forecast.save_latest_market_snapshot(self.market_snap, path=custom_market)
            m_batch.assert_not_called()
            m_mkt.assert_not_called()

            with (
                mock.patch.object(kronos_forecast, "LATEST_SNAPSHOT_PATH", self.tmp_path / "default_h.json"),
                mock.patch.object(kronos_forecast, "LATEST_MARKET_SNAPSHOT_PATH", self.tmp_path / "default_m.json"),
            ):
                kronos_forecast.save_latest_snapshot(self.holdings_snap)
                kronos_forecast.save_latest_market_snapshot(self.market_snap)
                m_batch.assert_called_once()
                m_mkt.assert_called_once()

    def test_scheduled_kronos_holdings_reconciles_first(self) -> None:
        order: list[str] = []

        def fake_reconcile(force: bool = False, scope: str = "all", target_date: str = "") -> dict[str, Any]:
            order.append(f"reconcile:{force}")
            return {"summary": {"total": 1, "settled_count": 1}}

        def fake_sources() -> dict[str, str]:
            order.append("collect")
            return {}

        with (
            mock.patch.object(server, "_reconcile_kronos_eval", side_effect=fake_reconcile),
            mock.patch.object(server, "_collect_holding_codes_with_sources", side_effect=fake_sources),
        ):
            res = server._run_scheduled_kronos_holdings()
            self.assertEqual(order, ["reconcile:True", "collect"])
            self.assertEqual(res["eval_summary"]["settled_count"], 1)

    def test_forecast_applies_online_calibration_without_mutating_cache(self) -> None:
        # 造 4 条连续高估 +3pp 的已结算持仓样本，激活负向纠偏
        for idx, (pred_d, tgt_d) in enumerate(
            [
                ("2026-12-18", "2026-12-21"),
                ("2026-12-21", "2026-12-22"),
                ("2026-12-22", "2026-12-23"),
                ("2026-12-23", "2026-12-24"),
            ]
        ):
            snap = _sample_holdings_snapshot(target_date=tgt_d, pred_date=pred_d)
            snap["items"]["600519.SH"]["last_close"] = 100.0
            snap["items"]["600519.SH"]["forecast"][0].update(
                {"open": 100.0, "high": 103.0, "low": 99.5, "close": 102.0, "upper": 103.5, "lower": 99.0}
            )
            kronos_eval.record_batch_snapshot(snap, path=self.ledger_path)
            kronos_eval.reconcile_predictions(
                quote_fetcher=lambda _codes: {},
                history_fetcher=lambda _code, _date: 99.0,
                now=datetime(2026, 12, 26, 16, 0, tzinfo=SH_TZ),
                path=self.ledger_path,
            )

        bars = []
        for i in range(30):
            d = datetime(2026, 11, 10, 15, 0, tzinfo=SH_TZ) + timedelta(days=i)
            bars.append(
                {
                    "date": d.strftime("%Y-%m-%d"),
                    "open_price": 100.0,
                    "high_price": 101.0,
                    "low_price": 99.0,
                    "close_price": 100.0,
                    "volume": 100000.0,
                }
            )
        kronos_forecast._MEM_CACHE.clear()
        with mock.patch.object(kronos_forecast, "kronos_status", return_value={"ready": False}):
            res_stock = kronos_forecast.forecast_stock(
                "600519.SH",
                bars,
                pred_len=5,
                eval_scope="holdings",
                ledger_path=self.ledger_path,
            )
            res_batch = kronos_forecast.forecast_batch(
                {"600519.SH": bars},
                pred_len=5,
                eval_scope="holdings",
                ledger_path=self.ledger_path,
            )
        self.assertTrue(res_stock["calibration"]["active"])
        self.assertLess(res_stock["calibration"]["bias_correction_pct"], 0.0)
        self.assertIn("raw_summary", res_stock)
        self.assertLess(res_stock["summary"]["pred_close"], res_stock["raw_summary"]["pred_close"])
        batch_item = res_batch["items"]["600519.SH"]
        self.assertTrue(batch_item["calibration"]["active"])
        self.assertLess(batch_item["summary"]["pred_close"], batch_item["raw_summary"]["pred_close"])


if __name__ == "__main__":
    unittest.main()
