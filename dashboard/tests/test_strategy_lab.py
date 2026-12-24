import unittest
from unittest.mock import patch
from datetime import datetime
from dashboard import strategy_lab as lab, server
from dashboard.tests.test_strong_gate import _make_report, _make_item


class StrategyLabTests(unittest.TestCase):
    def test_thresholds(self):
        base = dict(trades=30, return_pct=1, max_drawdown=25)
        self.assertTrue(lab.verdict(base, base)[0])
        for change in (dict(trades=29), dict(return_pct=0), dict(max_drawdown=25.01)):
            self.assertFalse(lab.verdict({**base, **change}, base)[0])
        self.assertFalse(lab.verdict(base, dict(return_pct=-1))[0])

    def test_matching_day_rank_and_fresh_quote(self):
        metrics = dict(trades=30, return_pct=1, max_drawdown=15)
        rows = [dict(strategy=s, oos=metrics, stress=metrics) for s in lab.STRATEGIES]
        report = _make_report()
        report["as_of"] = "2026-12-22 收盘"
        moment = datetime(2026, 12, 23, 10, tzinfo=server.SH_TZ)
        quote = dict(thscode="600519.SH", open_price=9.95, high_price=10.02,
                     low_price=9.9, last_price=10, quote_ts=int(moment.timestamp()*1000))
        with (patch.object(lab, "OUTPUT") as source,
              patch.object(server, "datetime") as clock,
              patch.object(server, "handle_daily_picks", return_value=report),
              patch.object(server, "run_cli", return_value={"item":[{"date":"20261222"}]}),
              patch.object(server, "current_session", return_value="open"),
              patch.object(server, "handle_watchlist", return_value={"item":[quote]}),
              patch.object(server.time, "time", return_value=moment.timestamp())):
            import json
            source.read_text.return_value = json.dumps(dict(version=lab.version(), as_of="2026-12-18", strategies=rows))
            clock.now.return_value = moment
            clock.strptime.side_effect = datetime.strptime
            self.assertEqual(len(server.handle_strong_picks({})["items"]), 1)
            report["items"][0]["strategy_rank"] = 6
            self.assertFalse(server.handle_strong_picks({})["items"])
            report["items"] = [_make_item()]
            quote["quote_ts"] -= 100000
            self.assertFalse(server.handle_strong_picks({})["items"])
            quote["quote_ts"] += 100000
            report["as_of"] = "2026-12-21 收盘"
            self.assertFalse(server.handle_strong_picks({})["items"])
