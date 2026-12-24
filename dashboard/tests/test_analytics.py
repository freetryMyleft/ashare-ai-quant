from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import analytics

SH_TZ = timezone(timedelta(hours=8))


class TestAnalytics(unittest.TestCase):
    def test_record_summarize_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "usage.jsonl"
            now = int(datetime(2026, 12, 24, 14, 0, tzinfo=SH_TZ).timestamp())
            old = int(datetime(2026, 12, 10, 14, 0, tzinfo=SH_TZ).timestamp())

            r_old = analytics.record_events(
                [{"event": "tab_view", "target": "hot", "label": "热股榜"}],
                log_path=log,
                now_ts=old,
            )
            self.assertEqual(r_old["accepted"], 1)

            r_new = analytics.record_events(
                [
                    {"event": "tab_view", "target": "sim", "label": "AI 模拟仓"},
                    {"event": "tab_leave", "target": "sim", "label": "AI 模拟仓", "duration_ms": 45000},
                    {"event": "tab_view", "target": "intel", "label": "情报中心"},
                    {"event": "action", "target": "daily_brief", "label": "查看今日决策日报"},
                    {"event": "action", "target": "daily_brief", "label": "查看今日决策日报"},
                    {"event": "bad_event", "target": "x", "label": "ignored"},
                    {"event": "action", "target": "bad target!!", "label": "ignored"},
                ],
                log_path=log,
                now_ts=now,
            )
            self.assertEqual(r_new["accepted"], 5)

            s7 = analytics.summarize_usage(days=7, log_path=log, now_ts=now)
            self.assertEqual(s7["total_events"], 5)
            self.assertEqual(s7["active_days"], 1)
            self.assertEqual(s7["top_tabs"][0]["target"], "sim")
            self.assertEqual(s7["top_tabs"][0]["duration_sec"], 45.0)
            self.assertEqual(s7["top_actions"][0]["target"], "daily_brief")
            self.assertEqual(s7["top_actions"][0]["count"], 2)

            s_all = analytics.summarize_usage(days=0, log_path=log, now_ts=now)
            self.assertEqual(s_all["total_events"], 6)
            self.assertEqual(s_all["active_days"], 2)

            analytics.clear_usage(log_path=log)
            self.assertEqual(analytics.summarize_usage(days=0, log_path=log, now_ts=now)["total_events"], 0)


if __name__ == "__main__":
    unittest.main()
