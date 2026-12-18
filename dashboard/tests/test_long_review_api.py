import gzip
import json
import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
from dashboard import review_api as api, long_history as history, pick_feed as feed, auto_review


class LongReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        mock = patch.object(feed,"CACHE",self.root)
        mock.start()
        self.addCleanup(mock.stop)
        self.folder = self.root/"20261216"
        feed.write_json(self.folder/"symbols.json",{"000001.SZ":"测试"})
        feed.write_json(self.folder/"report.json",{"items":[]})

    def test_leap_and_warmup(self):
        self.assertEqual(history.window("20240229",3).date().isoformat(),"2021-02-28")
        end = datetime(2026,12,16,tzinfo=feed.SH)
        dates = [int((end-timedelta(days=i)).timestamp()*1000) for i in range(2000,-1,-1)]
        path = self.root/"bars.gz"
        with gzip.open(path,"wt") as f:
            json.dump({"code":[{"date_ms":d} for d in dates]},f)
        with patch("dashboard.signal_cache.collect",return_value={}):
            for years in (3,5):
                results,count,start = history.evaluate([path],{"code":"测试"},dates,years,"20261216",lambda msg:None)
                self.assertEqual(count,1)
                self.assertEqual(start,int(history.window("20261216",years).timestamp()*1000))
                self.assertEqual(results["all"]["summary"]["trades"],0)
            with self.assertRaises(ValueError):
                history.evaluate([path],{"code":"测试"},dates[-365:],5,"20261216",lambda msg:None)

    def test_strategy_separation(self):
        with self.assertRaises(ValueError):
            api.replay(1,"all")
        with self.assertRaises(ValueError):
            api.replay(3,"fake")
        for years in (3,5):
            results = {s:dict(summary=dict(trades=n),trades=[],annual=[])
                       for n,s in enumerate(("all","breakout","pullback"))}
            feed.write_json(api._output(self.folder,years),dict(results=results,years=years,message="区间"))
            for n,s in enumerate(results):
                result = api.replay(years,s)
                self.assertEqual(result["summary"]["trades"],n)
                self.assertEqual(result["years"],years)
                self.assertEqual(len(result["strategies"]),3)
        self.assertEqual(api._context()["years"],5)

    def test_ai_archive(self):
        account = self.root/"account.json"
        with patch.object(auto_review,"build",return_value={"status":"ready","summary":"仅测试"}) as build:
            api.overview(account)
            api.ai(account,wait=True)
            report = api.ai(account)
            self.assertEqual(report["summary"],"仅测试")
            self.assertEqual(build.call_count,1)
            api.ai(account,refresh=True,wait=True)
            self.assertEqual(len(api.ai(account)["history"]),1)
            self.assertEqual(build.call_count,2)

    def test_fallback_cache_expires_only_after_cooldown(self):
        import os
        import time
        account = self.root/"account.json"
        api.overview(account)
        with patch.dict(os.environ,RISK_NEON_CLI="1"), patch.object(auto_review,"build",side_effect=[
            {"status":"fallback","summary":"临时故障"},{"status":"ready","summary":"已恢复"}]) as build:
            api.ai(account,wait=True)
            self.assertEqual(api.ai(account,wait=True)["status"],"fallback")
            p = next((self.root/"reviews").glob("*.json"))
            old = time.time()-901
            os.utime(p,(old,old))
            self.assertEqual(api.ai(account,wait=True)["status"],"ready")
            self.assertEqual(build.call_count,2)

    def test_partial_batches_must_call_prepare(self):
        import time
        folder = self.root/"history"/self.folder.name
        feed.write_json(folder/"calendar.json",[1])
        (folder/"partial.json.gz").touch()
        with patch.object(history,"prepare",side_effect=ValueError("待补齐")) as prep:
            with patch("dashboard.qlib_factors.evaluate_long_history") as evaluate:
                data = api.qlib_lab(8,2,5)
                for _ in range(100):
                    if data["status"]!="running":
                        break
                    time.sleep(.01)
                    data = api.qlib_lab(8,2,5)
                self.assertEqual(data["status"],"error")
                prep.assert_called_once()
                evaluate.assert_not_called()
