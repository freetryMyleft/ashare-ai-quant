from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import brief_scheduler
import market_session
from brief_scheduler import BriefScheduler, load_config, save_config

SH = market_session.SH


def _make_calendar(dates: list[str]):
    return lambda: {"item": [{"date": d} for d in dates]}


class TestBriefSchedulerConfig(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "scheduler_settings.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_load_defaults_when_missing_or_corrupt(self) -> None:
        defaults = load_config(self.cfg_path)
        self.assertEqual(
            defaults,
            {
                "enabled": False,
                "auction_enabled": True,
                "auction_time": "09:26",
                "close_brief_enabled": True,
                "close_brief_time": "15:05",
                "kronos_holdings_enabled": True,
                "kronos_holdings_time": "15:10",
            },
        )
        self.cfg_path.write_text("{bad json", encoding="utf-8")
        self.assertEqual(load_config(self.cfg_path), defaults)

    def test_save_and_load_valid_patch(self) -> None:
        saved = save_config(
            {"enabled": True, "auction_time": "09:25", "close_brief_enabled": False},
            self.cfg_path,
        )
        self.assertTrue(saved["enabled"])
        self.assertEqual(saved["auction_time"], "09:25")
        self.assertFalse(saved["close_brief_enabled"])
        self.assertEqual(saved["close_brief_time"], "15:05")
        self.assertEqual(load_config(self.cfg_path), saved)

    def test_reject_invalid_hhmm_formats(self) -> None:
        bad_times = [
            "9:26",
            "09:26:00",
            "24:00",
            "23:60",
            "-1:00",
            "09:5",
            " 09:26",
            "09:26 ",
            "09:26\n",
            "ab:cd",
            "",
            926,
            None,
            True,
        ]
        for bad in bad_times:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    save_config({"auction_time": bad}, self.cfg_path)
                with self.assertRaises(ValueError):
                    save_config({"close_brief_time": bad}, self.cfg_path)

    def test_reject_non_bool_flags_and_non_mapping_patch(self) -> None:
        for bad_bool in ("true", 1, 0, None):
            with self.subTest(bad_bool=bad_bool):
                with self.assertRaises(ValueError):
                    save_config({"enabled": bad_bool}, self.cfg_path)
        with self.assertRaises(ValueError):
            save_config(["not", "a", "dict"], self.cfg_path)  # type: ignore[arg-type]

    def test_corrupt_persisted_fields_fallback_individually(self) -> None:
        self.cfg_path.write_text(
            json.dumps(
                {
                    "enabled": "yes",
                    "auction_time": "25:99",
                    "close_brief_time": "15:10",
                    "auction_enabled": False,
                }
            ),
            encoding="utf-8",
        )
        cfg = load_config(self.cfg_path)
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["auction_time"], "09:26")
        self.assertEqual(cfg["close_brief_time"], "15:10")
        self.assertFalse(cfg["auction_enabled"])


class TestBriefSchedulerExecution(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "scheduler_settings.json"
        save_config({"enabled": True}, self.cfg_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_disabled_scheduler_does_not_fire_or_call_session(self) -> None:
        save_config({"enabled": False}, self.cfg_path)
        calls: list[str] = []
        session_calls = 0

        def session_fn(now: datetime) -> str:
            nonlocal session_calls
            session_calls += 1
            return "preopen"

        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=session_fn,
            on_auction=lambda: calls.append("auction"),
        )
        res = sched.tick_once(datetime(2026, 12, 24, 9, 26, tzinfo=SH))
        self.assertEqual(res["skipped_reason"], "disabled")
        self.assertEqual(calls, [])
        self.assertEqual(session_calls, 0)

    def test_trading_day_gating_with_market_session(self) -> None:
        # 2026-12-24 为周四（交易日），2026-12-25 在日历区间内但不在交易日列表（休市），2026-12-26 周六
        cal = _make_calendar(["20261223", "20261224", "20261228"])
        calls: list[str] = []
        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: market_session.session(now, cal),
            on_auction=lambda: calls.append("auction"),
            on_close_brief=lambda: calls.append("close_brief"),
        )

        # 休市日（非周末假期）不触发
        r_holiday = sched.tick_once(datetime(2026, 12, 25, 9, 26, tzinfo=SH))
        self.assertEqual(r_holiday["session"], "closed")
        self.assertEqual(calls, [])

        # 周末不触发
        r_weekend = sched.tick_once(datetime(2026, 12, 26, 15, 5, tzinfo=SH))
        self.assertEqual(r_weekend["session"], "closed")
        self.assertEqual(calls, [])

        # 日历异常返回 unknown，不猜测不触发
        sched_unknown = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: (_ for _ in ()).throw(RuntimeError("boom")),
            on_auction=lambda: calls.append("bad"),
        )
        r_unknown = sched_unknown.tick_once(datetime(2026, 12, 24, 9, 26, tzinfo=SH))
        self.assertEqual(r_unknown["session"], "unknown")
        self.assertEqual(calls, [])

        # 真实交易日 09:26 触发竞价任务，15:05 触发收盘日报
        r_auction = sched.tick_once(datetime(2026, 12, 24, 9, 26, 10, tzinfo=SH))
        self.assertEqual(len(r_auction["ran"]), 1)
        self.assertEqual(r_auction["ran"][0]["job"], "auction")
        self.assertTrue(r_auction["ran"][0]["ok"])

        r_close = sched.tick_once(datetime(2026, 12, 24, 15, 5, 5, tzinfo=SH))
        self.assertEqual(len(r_close["ran"]), 1)
        self.assertEqual(r_close["ran"][0]["job"], "close_brief")
        self.assertEqual(calls, ["auction", "close_brief"])

    def test_utc_now_converted_to_shanghai_and_grace_window(self) -> None:
        calls: list[str] = []
        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: "preopen",
            on_auction=lambda: calls.append("auction"),
        )
        # 上海 09:25 对应 UTC 01:25，尚未到点
        sched.tick_once(datetime(2026, 12, 24, 1, 25, tzinfo=timezone.utc))
        self.assertEqual(calls, [])

        # 上海 09:40 对应 UTC 01:40，超出 5 分钟容错窗口，不补发过期竞价提醒
        sched.tick_once(datetime(2026, 12, 24, 1, 40, tzinfo=timezone.utc))
        self.assertEqual(calls, [])

        # 上海 09:28 对应 UTC 01:28，处于容错窗口内，正常触发一次
        sched.tick_once(datetime(2026, 12, 24, 1, 28, tzinfo=timezone.utc))
        self.assertEqual(calls, ["auction"])

    def test_once_per_day_dedup_and_next_day_resets(self) -> None:
        calls: list[str] = []
        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: "preopen",
            on_auction=lambda: calls.append("auction"),
        )
        day1_t1 = datetime(2026, 12, 24, 9, 26, 5, tzinfo=SH)
        day1_t2 = datetime(2026, 12, 24, 9, 26, 40, tzinfo=SH)
        day1_t3 = datetime(2026, 12, 24, 9, 28, 0, tzinfo=SH)
        day2_t1 = datetime(2026, 12, 25, 9, 26, 5, tzinfo=SH)

        sched.tick_once(day1_t1)
        sched.tick_once(day1_t2)
        sched.tick_once(day1_t3)
        self.assertEqual(len(calls), 1)

        sched.tick_once(day2_t1)
        self.assertEqual(len(calls), 2)

    def test_exception_is_caught_recorded_and_not_retried_same_day(self) -> None:
        attempts = 0

        def fail_auction() -> None:
            nonlocal attempts
            attempts += 1
            raise RuntimeError("feishu timeout")

        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: "preopen",
            on_auction=fail_auction,
        )
        r1 = sched.tick_once(datetime(2026, 12, 24, 9, 26, tzinfo=SH))
        r2 = sched.tick_once(datetime(2026, 12, 24, 9, 27, tzinfo=SH))
        self.assertEqual(attempts, 1)
        self.assertFalse(r1["ran"][0]["ok"])
        self.assertIn("feishu timeout", r1["ran"][0]["error"])
        self.assertEqual(r2["ran"], [])

        st = sched.status()
        self.assertIsNotNone(st["last_run"]["auction"])
        self.assertIn("feishu timeout", st["last_error"]["auction"])

    def test_manual_trigger_works_without_consuming_scheduled_slot(self) -> None:
        save_config({"enabled": True}, self.cfg_path)
        calls: list[str] = []
        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: "preopen",
            on_auction=lambda: (calls.append("auction"), {"sent": True})[1],
            on_close_brief=lambda: (_ for _ in ()).throw(ValueError("bad webhook")),
        )

        m_ok = sched.trigger_job("auction")
        self.assertTrue(m_ok["ok"])
        self.assertTrue(m_ok["manual"])
        self.assertEqual(m_ok["result"], {"sent": True})
        self.assertIsNone(sched.status()["last_error"]["auction"])

        # 手动触发后，当天定时任务仍会正常触发一次
        sched.tick_once(datetime(2026, 12, 24, 9, 26, tzinfo=SH))
        self.assertEqual(calls, ["auction", "auction"])

        m_err = sched.trigger_job("close_brief")
        self.assertFalse(m_err["ok"])
        self.assertIn("bad webhook", m_err["error"])
        self.assertIn("bad webhook", sched.status()["last_error"]["close_brief"])

        with self.assertRaises(ValueError):
            sched.trigger_job("invalid_job")

    def test_background_thread_start_and_stop(self) -> None:
        event = threading.Event()
        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: (event.set(), "closed")[1],
            poll_interval=0.05,
        )
        sched.start()
        self.assertTrue(sched.status()["running"])
        # 幂等再次 start
        sched.start()
        self.assertTrue(event.wait(timeout=1.0))
        sched.stop(timeout=1.0)
        self.assertFalse(sched.status()["running"])

    def test_default_config_path_under_sim_portfolio(self) -> None:
        self.assertEqual(
            brief_scheduler.DEFAULT_CONFIG_PATH.name, "scheduler_settings.json"
        )
        self.assertEqual(
            brief_scheduler.DEFAULT_CONFIG_PATH.parent.name, ".sim-portfolio"
        )

    def test_kronos_holdings_scheduled_and_manual_trigger(self) -> None:
        calls: list[str] = []
        brief_scheduler.save_config(
            {
                "enabled": True,
                "auction_enabled": False,
                "close_brief_enabled": False,
                "kronos_holdings_enabled": True,
                "kronos_holdings_time": "15:10",
            },
            path=self.cfg_path,
        )
        sched = BriefScheduler(
            config_path=self.cfg_path,
            session_fn=lambda now: "after",
            on_kronos_holdings=lambda: (calls.append("kronos"), {"count": 2})[1],
        )
        now = datetime(2026, 12, 24, 15, 10, tzinfo=brief_scheduler.SH)
        res = sched.tick_once(now)
        self.assertEqual(len(res["ran"]), 1)
        self.assertEqual(res["ran"][0]["job"], "kronos_holdings")
        self.assertTrue(res["ran"][0]["ok"])
        self.assertEqual(calls, ["kronos"])

        # 同日重复 tick 不再触发
        res_dup = sched.tick_once(now)
        self.assertEqual(res_dup["ran"], [])

        # 手动 trigger_job 可立即再次执行
        manual = sched.trigger_job("kronos_holdings")
        self.assertTrue(manual["ok"])
        self.assertTrue(manual["manual"])
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
