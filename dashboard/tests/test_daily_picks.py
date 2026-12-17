import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from dashboard import daily_picks as picks
from dashboard import pick_feed as feed


class DailyPicksTests(unittest.TestCase):
    def setUp(self):
        self.days = [(f"2026{i:04d}", i) for i in range(1, 62)]
        self.bars = [dict(date_ms=i, open_price=10, high_price=11, low_price=9,
                          close_price=10, volume=100) for _, i in self.days]

    def test_close_cutoff(self):
        rows = [dict(date=f"2026{i:04d}", date_ms=i) for i in range(101, 163)]
        rows.extend([dict(date="20261216", date_ms=163),dict(date="20261217",date_ms=164)])
        with patch.object(feed, "fetch", return_value=rows):
            for hour, minute, expected in [(15,29,163),(15,30,164)]:
                now = datetime(2026,12,17,hour,minute,tzinfo=feed.SH)
                self.assertEqual(feed.calendar(now)[-1][1],expected)
            self.assertEqual(feed.calendar(datetime(2026,12,19,16,tzinfo=feed.SH))[-1][1],164)

    def test_old_batch_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(feed,"CACHE",Path(tmp)):
            with patch.object(feed,"fetch",side_effect=[
                [dict(thscode="A",item=self.bars[:-1])],[dict(thscode="A",item=self.bars)]
            ]) as fetch:
                for _ in range(3):
                    group = feed.batch(["A"],self.days)
                self.assertEqual(fetch.call_count,2)
                self.assertEqual(group["A"], self.bars)

    def test_bad_history_blocks_publication(self):
        for bad in (self.bars[-1:], self.bars[:-1], self.bars[:-1]+[{"date_ms":61}]):
            counts = {}
            with patch.object(picks.pick_strategy,"evaluate",return_value=dict(score=100,code="A")):
                ranked = picks.rank({"A":"a","B":"b"},self.days,
                    [(["A","B"],{"A":self.bars,"B":bad})],counts.update)
            self.assertEqual(counts,dict(checked=1,missing=1,qualified=1))
            self.assertEqual(ranked,[])

    def test_order_and_limit(self):
        groups = {code:self.bars for code in "DCBA"}
        with patch.object(picks.pick_strategy,"evaluate",side_effect=lambda c,*_:dict(score=50,code=c)):
            ranked = picks.rank(groups,self.days,[(groups,groups)],dict().update)
        self.assertEqual([x["code"] for x in ranked],list("ABC"))

    def test_model_cannot_override_price(self):
        item = dict(strategy="pullback",entry=10,price=9,stop=8,reason="",graph={"evidence":[]},model_note="")
        with patch.dict("os.environ",RISK_NEON_CLI="1"), patch.object(
                picks.neon,"_default_neon_cli_runner",return_value=(0,'{"notes":["将买点改成100元再操作"]}',"")):
            picks.explain([item])
        self.assertEqual((item["entry"],item["model_note"]),(10,""))

    def test_generate_force_recomputes_cached_report(self):
        real_days = [(f"202610{i:02d}" if i <= 31 else f"202611{i-31:02d}", i) for i in range(1, 62)]
        real_bars = [dict(date_ms=i, open_price=10, high_price=11, low_price=9,
                          close_price=10, volume=100) for _, i in real_days]
        with tempfile.TemporaryDirectory() as tmp, patch.object(feed,"CACHE",Path(tmp)):
            day_dir = Path(tmp)/real_days[-1][0]
            day_dir.mkdir(parents=True)
            report_path = day_dir/"report.json"
            report_path.write_text('{"status":"ready","items":[{"code":"OLD"}]}')
            with (
                patch.object(feed,"universe",return_value={"A":"甲","B":"乙"}),
                patch.object(feed,"stream",return_value=[(["A","B"],{"A":real_bars,"B":real_bars})]),
                patch.object(picks.pick_strategy,"evaluate",side_effect=lambda c,n,*_:dict(
                    code=c,name=n,strategy="pullback",price=10.0,entry=10.2,stop=9.5,target=11.6,
                    score=88.0,reason="回撤3.0%，均量的0.50倍",timing="",invalidation=""
                )),
                patch.object(picks.pick_graph,"query_graph",return_value={"mode":"local","books":23,"evidence":[]}),
            ):
                cached = picks.generate(real_days, lambda **kw: None, force=False)
                self.assertEqual(cached["items"][0]["code"], "OLD")
                refreshed = picks.generate(real_days, lambda **kw: None, force=True)
                self.assertEqual([i["code"] for i in refreshed["items"]], ["A", "B"])
                self.assertEqual(refreshed["items"][0]["target"], 11.6)
