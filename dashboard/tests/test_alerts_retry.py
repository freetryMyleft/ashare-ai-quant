from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import alerts


def _make_ok_response(payload: dict | None = None) -> mock.MagicMock:
    resp = mock.MagicMock()
    resp.status = 200
    resp.read.return_value = json.dumps(payload or {"code": 0, "msg": "success"}).encode("utf-8")
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = resp
    ctx.__exit__.return_value = False
    return ctx


class TestAlertsRetry(unittest.TestCase):
    def setUp(self) -> None:
        alerts.stop_retry_worker(timeout=2.0)
        alerts._LAST_DISPATCH.clear()
        alerts._IN_FLIGHT_KEYS.clear()
        alerts._IN_FLIGHT_ITEM_IDS.clear()

    def tearDown(self) -> None:
        alerts.stop_retry_worker(timeout=2.0)
        alerts._LAST_DISPATCH.clear()
        alerts._IN_FLIGHT_KEYS.clear()
        alerts._IN_FLIGHT_ITEM_IDS.clear()

    def _prepare_cfg(self, td: str, hook_token: str = "secret-hook-token-998877") -> tuple[Path, Path, str]:
        cfg_path = Path(td) / "alert_settings.json"
        queue_path = Path(td) / "alert_retry_queue.json"
        webhook = f"https://open.feishu.cn/open-apis/bot/v2/hook/{hook_token}"
        alerts.save_alert_config(
            {"cooldown_sec": 300, "feishu_webhook": webhook},
            config_path=cfg_path,
        )
        return cfg_path, queue_path, webhook

    def _sample_events(self, code: str = "688569.SH") -> list[dict]:
        return [
            {
                "scope": "sim",
                "code": code,
                "name": "铁科轨道",
                "kind": "risk",
                "message": "跌破防守线 20.00",
            }
        ]

    def _wait_until(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.03)
        return False

    def test_retry_then_succeed_and_cooldown_only_after_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path, queue_path, webhook = self._prepare_cfg(td)
            events = self._sample_events()
            calls = {"count": 0}

            def fake_urlopen(req, timeout=4.0):
                calls["count"] += 1
                if calls["count"] == 1:
                    raise urllib.error.URLError(f"timeout reaching {webhook}")
                return _make_ok_response()

            with mock.patch("alerts.urllib.request.urlopen", side_effect=fake_urlopen):
                r1 = alerts.dispatch_alert_events(
                    events,
                    config_path=cfg_path,
                    queue_path=queue_path,
                    max_retries=2,
                    backoff_base=0.08,
                    backoff_max=0.2,
                )
                self.assertEqual(r1["sent"], 1)
                self.assertFalse(r1["feishu_ok"])
                self.assertTrue(r1["queued"])
                # 首次失败不进入冷却
                self.assertEqual(len(alerts._LAST_DISPATCH), 0)
                # 队列已落盘且不保存明文 webhook
                self.assertTrue(queue_path.exists())
                raw_disk = queue_path.read_text(encoding="utf-8")
                self.assertNotIn("secret-hook-token-998877", raw_disk)

                # 在排队期间再次触发同类告警会被防重跳过
                r_dup = alerts.dispatch_alert_events(events, config_path=cfg_path, queue_path=queue_path)
                self.assertEqual(r_dup["sent"], 0)
                self.assertEqual(r_dup["skipped"], 1)

                # 启动后台重试并等待自动成功
                alerts.start_retry_worker(
                    config_path=cfg_path,
                    queue_path=queue_path,
                    poll_interval=0.05,
                    backoff_base=0.08,
                    backoff_max=0.2,
                    max_retries=2,
                )
                ok = self._wait_until(
                    lambda: alerts.delivery_status(config_path=cfg_path, queue_path=queue_path)["pending_count"] == 0
                )
                self.assertTrue(ok)
                self.assertEqual(calls["count"], 2)

                st = alerts.delivery_status(config_path=cfg_path, queue_path=queue_path)
                self.assertTrue(st["worker_running"])
                self.assertEqual(st["stats"]["total_retried"], 1)
                self.assertEqual(st["stats"]["total_succeeded"], 1)
                self.assertTrue(st["last_delivery"]["ok"])

                # 成功后才冷却：再次发送同类事件会被冷却跳过
                self.assertEqual(len(alerts._LAST_DISPATCH), 1)
                r_cool = alerts.dispatch_alert_events(events, config_path=cfg_path, queue_path=queue_path)
                self.assertEqual(r_cool["sent"], 0)
                self.assertEqual(r_cool["skipped"], 1)
                self.assertEqual(calls["count"], 2)

    def test_finite_retries_drop_and_no_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path, queue_path, _ = self._prepare_cfg(td)
            events = self._sample_events("300750.SZ")
            calls = {"count": 0}

            def always_fail(req, timeout=4.0):
                calls["count"] += 1
                raise TimeoutError("connection timed out")

            with mock.patch("alerts.urllib.request.urlopen", side_effect=always_fail):
                alerts.start_retry_worker(
                    config_path=cfg_path,
                    queue_path=queue_path,
                    poll_interval=0.05,
                    backoff_base=0.06,
                    backoff_max=0.1,
                    max_retries=2,
                )
                res = alerts.dispatch_alert_events(
                    events,
                    config_path=cfg_path,
                    queue_path=queue_path,
                    max_retries=2,
                    backoff_base=0.06,
                    backoff_max=0.1,
                )
                self.assertFalse(res["feishu_ok"])
                self.assertTrue(res["queued"])

                done = self._wait_until(
                    lambda: alerts.delivery_status(config_path=cfg_path, queue_path=queue_path)["stats"]["total_dropped"] == 1
                )
                self.assertTrue(done)
                # 1 次首次 + 2 次重试 = 3 次
                self.assertEqual(calls["count"], 3)

                st = alerts.delivery_status(config_path=cfg_path, queue_path=queue_path)
                self.assertEqual(st["pending_count"], 0)
                self.assertEqual(st["stats"]["total_retried"], 2)
                self.assertEqual(st["stats"]["total_dropped"], 1)
                self.assertEqual(len(st["recent_failures"]), 1)
                # 全程失败，从未写入冷却
                self.assertEqual(len(alerts._LAST_DISPATCH), 0)

    def test_singleton_retry_worker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path, queue_path, _ = self._prepare_cfg(td)
            t1 = alerts.start_retry_worker(config_path=cfg_path, queue_path=queue_path, poll_interval=0.2)
            t2 = alerts.start_retry_worker(config_path=cfg_path, queue_path=queue_path, poll_interval=0.2)
            self.assertIs(t1, t2)
            self.assertTrue(t1.is_alive())
            self.assertTrue(t1.daemon)

    def test_concurrent_dispatch_deduplication(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path, queue_path, _ = self._prepare_cfg(td)
            events = self._sample_events("600519.SH")
            calls = {"count": 0}
            calls_lock = threading.Lock()
            barrier = threading.Barrier(5)

            def slow_ok(req, timeout=4.0):
                with calls_lock:
                    calls["count"] += 1
                time.sleep(0.15)
                return _make_ok_response()

            results: list[dict] = []
            res_lock = threading.Lock()

            def worker():
                barrier.wait()
                r = alerts.dispatch_alert_events(events, config_path=cfg_path, queue_path=queue_path)
                with res_lock:
                    results.append(r)

            with mock.patch("alerts.urllib.request.urlopen", side_effect=slow_ok):
                threads = [threading.Thread(target=worker) for _ in range(5)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=3.0)

            self.assertEqual(calls["count"], 1)
            sent_list = [r["sent"] for r in results]
            self.assertEqual(sent_list.count(1), 1)
            self.assertEqual(sent_list.count(0), 4)

    def test_restart_recovery_from_persisted_queue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path, queue_path, _ = self._prepare_cfg(td)
            events = self._sample_events("000001.SZ")

            # 第一阶段：投递失败并持久化入队，不启动 worker
            with mock.patch("alerts.urllib.request.urlopen", side_effect=OSError("network down")):
                r1 = alerts.dispatch_alert_events(
                    events,
                    config_path=cfg_path,
                    queue_path=queue_path,
                    max_retries=2,
                    backoff_base=0.05,
                    backoff_max=0.1,
                )
                self.assertFalse(r1["feishu_ok"])
                self.assertTrue(r1["queued"])

            # 模拟进程重启：清空全部内存态
            alerts.stop_retry_worker(timeout=2.0)
            alerts._LAST_DISPATCH.clear()
            alerts._IN_FLIGHT_KEYS.clear()
            alerts._IN_FLIGHT_ITEM_IDS.clear()

            # 确认重启后 delivery_status 能直接读出持久化队列
            st_before = alerts.delivery_status(config_path=cfg_path, queue_path=queue_path)
            self.assertFalse(st_before["worker_running"])
            self.assertEqual(st_before["pending_count"], 1)

            # 第二阶段：重启后拉起 worker，自动恢复并重试成功
            calls = {"count": 0}

            def ok_after_restart(req, timeout=4.0):
                calls["count"] += 1
                return _make_ok_response()

            with mock.patch("alerts.urllib.request.urlopen", side_effect=ok_after_restart):
                alerts.start_retry_worker(
                    config_path=cfg_path,
                    queue_path=queue_path,
                    poll_interval=0.05,
                    backoff_base=0.05,
                    backoff_max=0.1,
                )
                recovered = self._wait_until(
                    lambda: alerts.delivery_status(config_path=cfg_path, queue_path=queue_path)["pending_count"] == 0
                )
                self.assertTrue(recovered)
                self.assertEqual(calls["count"], 1)
                self.assertEqual(len(alerts._LAST_DISPATCH), 1)

    def test_status_and_error_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            token = "super-secret-hook-987654321"
            cfg_path, queue_path, webhook = self._prepare_cfg(td, hook_token=token)
            events = self._sample_events("601318.SH")

            leaky_msg = (
                f"POST {webhook}?sign=abcSECRETsign&token=tok999 failed; "
                "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secretpayload"
            )

            with mock.patch("alerts.urllib.request.urlopen", side_effect=RuntimeError(leaky_msg)):
                r1 = alerts.dispatch_alert_events(
                    events,
                    config_path=cfg_path,
                    queue_path=queue_path,
                    max_retries=1,
                    backoff_base=60.0,
                )
                self.assertFalse(r1["feishu_ok"])
                err = r1["error"] or ""
                for secret in (token, "abcSECRETsign", "tok999", "eyJhbGciOiJIUzI1NiJ9"):
                    self.assertNotIn(secret, err)

                st = alerts.delivery_status(config_path=cfg_path, queue_path=queue_path)
                st_json = json.dumps(st, ensure_ascii=False)
                for secret in (token, "abcSECRETsign", "tok999", "eyJhbGciOiJIUzI1NiJ9", td):
                    self.assertNotIn(secret, st_json)
                self.assertIn("****", st_json)


if __name__ == "__main__":
    unittest.main()
