"""复盘用独立目录，不修改实际模拟仓。"""
import http.client
import json
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from dashboard import server, review_api, review_store, sim_portfolio as sim, pick_feed as feed
from dashboard.pick_tracking import track, STATUS_NO_DATA


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.account = self.root/"account.json"
        for obj, key, value in [(feed,"CACHE",self.root),(server,"SIM_ACCOUNT_PATH",self.account)]:
            mock = patch.object(obj,key,value)
            mock.start()
            self.addCleanup(mock.stop)
        self.code = "000001.SZ"
        self.path = self.root/"20261215"/"report.json"
        self.report = dict(as_of="2026-12-15 收盘",published_at="2026-12-16T08:00:00+08:00",
                           items=[dict(code=self.code,name="测试",reason="初始依据",price=10,entry=10,stop=9,target=12)])
        feed.write_json(self.path,self.report)
        self.ref = review_store.records()[0]["id"]

    def test_versions_fifo_reset(self):
        self.assertEqual(len(review_store.records()),1)
        self.report["items"][0]["reason"] = "第二版"
        review_store.save_report(self.path,self.report)
        ref2 = self.report["items"][0]["review_id"]
        self.assertNotEqual(self.ref,ref2)
        self.assertEqual(len(review_store.records()),2)
        with self.assertRaises(ValueError):
            review_store.validate_ref(self.ref,"000002.SZ")
        for day,ref in [(16,self.ref),(17,ref2)]:
            sim.execute_trade(side="buy",thscode=self.code,price=10,shares=100,review_id=ref,
                              now=datetime(2026,12,day,10,tzinfo=feed.SH),account_path=self.account)
        sim.update_position_plan(thscode=self.code,stop_price=9,note="收紧",account_path=self.account)
        sim.execute_trade(side="sell",thscode=self.code,price=11,shares=100,
                          now=datetime(2026,12,17,11,tzinfo=feed.SH),account_path=self.account)
        events = sim.journal(sim.load_account(self.account))
        self.assertEqual(events[-1]["ref"],self.ref)
        self.assertEqual(events[-2]["reason"],"收紧")
        detail = events[-1]["details"]
        self.assertGreater(detail["total_fee"],0)
        self.assertEqual((detail["before"]["shares"],detail["after"]["shares"]),(200,100))
        review_api.note(self.account,dict(ref=events[-1]["id"],reason="复盘卖出"))
        account = sim.reset_account(account_path=self.account)
        self.assertFalse(account["positions"])
        self.assertEqual(account["journal"][-2]["reason"],"复盘卖出")
        self.assertEqual(account["journal"][0]["ref"],self.ref)

    def test_private_http_notes(self):
        httpd = ThreadingHTTPServer(("127.0.0.1",0),server.DashboardHandler)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever,daemon=True).start()
        self.addCleanup(httpd.shutdown)
        def request(body=None,private=True):
            conn = http.client.HTTPConnection(*httpd.server_address,timeout=3)
            headers = {"Content-Type":"application/json"}
            if private:
                headers["X-Dashboard-View"]="private"
            conn.request("POST" if body else "GET","/api/review"+("/note" if body else ""),
                         json.dumps(body) if body else None, headers)
            response = conn.getresponse()
            data = json.loads(response.read())
            conn.close()
            return response.status,data.get("data")
        body = dict(ref=self.ref,reason="不追高")
        self.assertEqual(request(private=False)[0],403)
        self.assertEqual(request(body,False)[0],403)
        self.assertEqual(request(dict(body,ref="不存在"))[0],400)
        self.assertEqual(request(body)[0],200)
        self.assertEqual(request()[1]["events"][0]["reason"],"不追高")

    def test_adjusted_prices_and_suspension(self):
        folder = self.root/"20261217"
        dates = [int(datetime(2026,12,d,tzinfo=feed.SH).timestamp()*1000) for d in (15,16,17)]
        bars = [dict(date_ms=t,open_price=5,high_price=5.5,low_price=5,close_price=c,volume=100)
                for t,c in zip(dates,[5,5.5,5])]
        feed.write_json(folder/"symbols.json",{self.code:"测试"})
        feed.write_json(folder/"report.json",dict(items=[]))
        feed.write_json(folder/"close.json",dict(dates=dates,tracked={self.code:bars}))
        row = review_api.overview(self.account)["tracking"][0]
        self.assertEqual(row["returns"][1],10)
        self.assertIsNone(row["returns"][3])
        bars[1]["volume"]=0
        row = track(review_store.records(),{self.code:bars},dates)[0]
        self.assertEqual(row["status"],STATUS_NO_DATA)
        self.assertIsNone(row["trigger_date"])
