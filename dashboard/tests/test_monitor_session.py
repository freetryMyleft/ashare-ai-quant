import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from dashboard import alerts, market_session, alert_monitor, historical_pool

SH = market_session.SH
NOW = datetime(2026,12,18,10,15,tzinfo=SH)
CODE = "600000.SH"


class MonitorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "monitor.json"
        self.quotes = Mock(return_value=[dict(thscode=CODE,last_price=10,quote_ts=NOW.timestamp()*1000)])
        self.dispatch = Mock()
        self.monitor = alert_monitor.Monitor(lambda now:"open", self.quotes, lambda:{},
                                             self.dispatch, self.path)
        self.cfg = dict(enabled=True,items=[dict(code=CODE, defense=11,shares=99)])

    def test_fresh_only_and_closed(self):
        self.monitor.tick(NOW)
        self.quotes.assert_not_called()
        self.monitor.configure(self.cfg)
        self.assertNotIn("shares", self.path.read_text())
        self.monitor.tick(NOW)
        self.assertEqual(self.dispatch.call_args.args[0][0]["kind"],"risk")
        self.monitor.tick(NOW.replace(minute=18))
        self.assertEqual(self.monitor.status()["missing"],1)
        self.monitor.session = lambda now:"closed"
        self.monitor.tick(NOW)
        self.dispatch.assert_called_once()
        self.assertEqual(self.quotes.call_count,2)

    def test_old_tab_and_inflight(self):
        version = self.monitor.configure(self.cfg)["version"]
        self.monitor.configure(self.cfg)
        with self.assertRaises(ValueError):
            self.monitor.configure(dict(self.cfg,update_only=True,version=version))
        self.quotes.side_effect = lambda codes:(self.monitor.configure(dict(enabled=False)),self.quotes.return_value)[1]
        self.monitor.tick(NOW)
        self.dispatch.assert_not_called()
        with self.assertRaises(ValueError):
            self.monitor.configure(dict(self.cfg,update_only=True))
        self.assertNotIn(CODE,self.path.read_text())

    def test_recovery_and_sim(self):
        self.monitor.configure(dict(enabled=True,items=[]))
        m = alert_monitor.Monitor(lambda now:"open",self.quotes,lambda:{CODE:dict(target_price=10)},
                                  self.dispatch,self.path)
        m.tick(NOW)
        event = self.dispatch.call_args.args[0][0]
        self.assertEqual((event["scope"],event["kind"]),("sim","profit"))

    def test_changed_robot_cannot_receive_previous_messages(self):
        cfg = self.path
        queue = self.path.with_name("retry.json")
        base = "https://open.feishu.cn/open-apis/bot/v2/hook/"
        alerts.save_alert_config(dict(feishu_webhook=base+"old-hook"),config_path=cfg)
        with patch.object(alerts,"send_feishu_text",return_value=(False,"timeout")) as send:
            result = alerts.dispatch_alert_events([dict(code=CODE)],force=True,config_path=cfg,queue_path=queue)
            self.assertTrue(result["queued"])
            alerts.save_alert_config(dict(feishu_webhook=base+"new-hook"),config_path=cfg)
            data = json.loads(queue.read_text())
            data["items"][0]["next_retry_at"]=1
            queue.write_text(json.dumps(data))
            alerts._process_due_retries_once(config_path=cfg,queue_path=queue)
            send.assert_called_once()
            self.assertEqual(alerts.delivery_status(config_path=cfg,queue_path=queue)["pending_count"],0)

    def test_historical_pool(self):
        days = [NOW.replace(day=i,hour=0,minute=0) for i in (16,17,18)]
        for d, names in zip(days[1:], [{CODE:"ST旧名","000001.SZ":"已退出"},{CODE:"新名"}]):
            folder = self.path.parent/d.strftime("%Y%m%d")
            folder.mkdir()
            (folder/"symbols.json").write_text(json.dumps(names))
        ms = [int(d.timestamp()*1000) for d in days]
        pool = historical_pool.Pool(folder, ms)
        self.assertEqual(pool.coverage(ms),2)
        self.assertEqual(pool.at(ms[1],CODE),"ST旧名")
        self.assertEqual(pool.extra,["000001.SZ"])
        self.assertIsNone(pool.at(ms[2],"000001.SZ"))

    def test_calendar_and_total(self):
        cal = lambda: {"item":[{"date":"20261218"}]}
        for hour,state in [(8,"preopen"),(10,"open"),(12,"break"),(16,"after")]:
            self.assertEqual(market_session.session(NOW.replace(hour=hour),cal),state)
        self.assertEqual(market_session.session(NOW.replace(day=19),cal),"closed")
        self.assertEqual(market_session.session(NOW,lambda:{"item":[]}),"unknown")
        pool = market_session.pool(dict(item=[{}]*200),200,NOW,"open")
        self.assertTrue(pool["pool_truncated"])
        self.assertIsNone(pool["pool_total"])
        pool = market_session.pool(dict(item=[{}]*200,pagination={"total":260}),200,NOW,"open")
        self.assertEqual(pool["pool_total"],260)
