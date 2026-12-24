"""Regression coverage for the archived, point-in-time rolling universe."""
import gzip
import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from dashboard import historical_pool, pit_compile


class TestHistoricalListing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = self.folder = Path(tmp.name)/"20261218"
        folder.mkdir()
        (folder/"symbols.json").write_text('{"600000.SH":"ST当前"}')
        dates = ["2026-12-15","2026-12-16","2026-12-17","2026-12-18"]
        self.days = [int(datetime.fromisoformat(d).replace(tzinfo=pit_compile.SH).timestamp()*1000)
                     for d in dates]
        self.calendar = dict(zip(dates,self.days))
        file = historical_pool.archive(folder)
        file.parent.mkdir(parents=True)
        raw = gzip.compress(b'{}')
        digest = hashlib.sha256(raw).hexdigest()
        self.data = file.with_name(digest+".json.gz")
        self.data.write_bytes(raw)
        panel = dict(as_of=folder.name, counts=dict.fromkeys(dates,1),
                     members={"600000.SH":["ST当前",dates[1],None],
                              "000001.SZ":["退市样本",dates[0],dates[3]]},
                     st={"600000.SH":[self.days[3]],"000001.SZ":[self.days[2]]},
                     renames={"000001.SZ":[[dates[1],"旧名","新名"]]},
                     transfers=[],exits=["000001.SZ"],bars=digest)
        file.write_text(json.dumps(panel))

    def test_listing_delisting_and_st_effective_dates(self):
        pool = historical_pool.Pool(self.folder,self.days)
        a,b,c,d = self.days
        self.assertIsNone(pool.at(a,"600000.SH"))
        self.assertNotIn("ST",pool.at(b,"600000.SH"))
        self.assertIn("ST",pool.at(d,"600000.SH"))
        self.assertEqual(pool.at(a,"000001.SZ"),"旧名")
        self.assertEqual(pool.at(b,"000001.SZ"),"新名")
        self.assertIn("ST",pool.at(c,"000001.SZ"))
        self.assertIsNone(pool.at(d,"000001.SZ"))
        self.assertEqual(pool.exits["000001.SZ"],c)
        self.assertEqual(pool.coverage(self.days),1)

    def test_changed_supplement_rejected(self):
        self.data.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError,"校验失败"):
            historical_pool.Pool(self.folder,self.days)

    def test_no_fake_suspension_or_post_exit_bar(self):
        row = dict(date="2026-12-16",tradestatus="1",volume="200",open="10",high="11",
                   low="9",close="10",isST="1")
        def parse(rows):
            return pit_compile.parse_bars(rows,self.calendar,"2026-12-15","2026-12-18")
        bars,flags = parse([row,dict(row,date="2026-12-17",tradestatus="0",volume="")])
        self.assertEqual(len(bars),1)
        self.assertEqual(flags,{"2026-12-16":1})
        with self.assertRaises(ValueError):
            parse([row,row])
        with self.assertRaises(ValueError):
            parse([dict(row,date="2026-12-18")])
