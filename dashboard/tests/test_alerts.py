from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import alerts


class TestAlerts(unittest.TestCase):
    def test_validate_and_mask_feishu_webhook(self) -> None:
        self.assertEqual(alerts.validate_feishu_webhook(""), "")
        valid = "https://open.feishu.cn/open-apis/bot/v2/hook/abc12345-6789-ef00-1122-334455667788"
        self.assertEqual(alerts.validate_feishu_webhook(valid), valid)
        self.assertIn("****", alerts.mask_webhook(valid))
        self.assertNotIn("6789-ef00", alerts.mask_webhook(valid))

        for bad in (
            "http://open.feishu.cn/open-apis/bot/v2/hook/abc",
            "https://127.0.0.1/open-apis/bot/v2/hook/abc",
            "https://evil.example.com/hook",
            "https://open.feishu.cn/other/path",
        ):
            with self.assertRaises(ValueError):
                alerts.validate_feishu_webhook(bad)

    def test_save_and_load_alert_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "alert_settings.json"
            saved = alerts.save_alert_config(
                {
                    "browser_notify": False,
                    "sound_enabled": True,
                    "cooldown_sec": 120,
                    "feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/token123456",
                },
                config_path=cfg_path,
            )
            self.assertFalse(saved["browser_notify"])
            self.assertEqual(saved["cooldown_sec"], 120)
            loaded = alerts.load_alert_config(cfg_path)
            self.assertEqual(loaded["cooldown_sec"], 120)
            pub = alerts.public_alert_config(loaded)
            self.assertTrue(pub["has_feishu_webhook"])
            self.assertNotIn("token123456", pub["feishu_webhook_masked"])

            with self.assertRaises(ValueError):
                alerts.save_alert_config({"cooldown_sec": 5}, config_path=cfg_path)

    def test_dispatch_cooldown_and_feishu_post(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "alert_settings.json"
            alerts.save_alert_config(
                {
                    "cooldown_sec": 300,
                    "feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/test-hook-9999",
                },
                config_path=cfg_path,
            )
            alerts._LAST_DISPATCH.clear()

            fake_resp = mock.MagicMock()
            fake_resp.status = 200
            fake_resp.read.return_value = json.dumps({"code": 0, "msg": "success"}).encode("utf-8")
            fake_ctx = mock.MagicMock()
            fake_ctx.__enter__.return_value = fake_resp
            fake_ctx.__exit__.return_value = False

            events = [
                {
                    "scope": "sim",
                    "code": "688569.SH",
                    "name": "铁科轨道",
                    "kind": "profit",
                    "message": "现价 21.48 临近止盈位 21.50",
                }
            ]
            with mock.patch("alerts.urllib.request.urlopen", return_value=fake_ctx) as mocked_post:
                r1 = alerts.dispatch_alert_events(events, config_path=cfg_path)
                self.assertEqual(r1["sent"], 1)
                self.assertEqual(r1["skipped"], 0)
                self.assertTrue(r1["feishu_ok"])
                self.assertEqual(mocked_post.call_count, 1)

                r2 = alerts.dispatch_alert_events(events, config_path=cfg_path)
                self.assertEqual(r2["sent"], 0)
                self.assertEqual(r2["skipped"], 1)
                self.assertEqual(mocked_post.call_count, 1)

                r3 = alerts.dispatch_alert_events(events, force=True, config_path=cfg_path)
                self.assertEqual(r3["sent"], 1)
                self.assertTrue(r3["feishu_ok"])
                self.assertEqual(mocked_post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
