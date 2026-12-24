import unittest
from unittest.mock import patch
from datetime import datetime, timedelta

from dashboard import market_overview as market


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,24,10,10,tzinfo=market.market_session.SH)
        self.ts = int(self.now.timestamp()*1000)
        self.indices = dict(timestamp=self.ts,item=[
            dict(thscode=k,last_price=2000,price_change_ratio_pct=p)
            for k,p in zip(market.INDEXES,(1,1,1,-1))])
        self.rows = dict(timestamp=self.ts,total=4,item=[
            dict(thscode=str(i),volume=v,price_change_ratio_pct=p)
            for i,(p,v) in enumerate([(1,100),(-1,100),(0,100),(0,0)])])
        self.pool = dict(timestamp=self.ts,trade_date='2026-12-24',pool_total=41)

    def overview(self, phase='open'):
        return market.summarize(self.now,phase,self.indices,self.rows,self.pool)

    def test_direction_and_coverage(self):
        d = self.overview()
        self.assertEqual(d['direction'],'偏强')
        self.assertEqual(d['heat'],'修复')
        self.assertEqual(d['breadth']['up_pct'],33.3)
        self.assertEqual(d['breadth']['excluded'],1)
        self.assertEqual(d['breadth']['flat'],1)
        self.indices['item'].pop()
        self.assertIsNone(self.overview()['direction'])

    def test_partial_and_duplicate(self):
        self.rows['total'] = 5
        self.assertIsNone(self.overview()['breadth'])
        self.rows['total'] = 4
        self.rows['item'][1]['thscode']='0'
        self.assertIsNone(self.overview()['breadth'])

    def test_stale_and_closed(self):
        for phase in ('preopen','closed','unknown'):
            self.assertFalse(self.overview(phase)['indices'])
            self.assertIsNone(self.overview(phase)['heat'])
        self.now += timedelta(minutes=6)
        self.assertIsNone(self.overview()['breadth'])
        self.assertIsNone(self.overview()['heat'])
        self.assertIsNone(self.overview()['direction'])

    def test_lunch_and_close(self):
        self.now = self.now.replace(hour=12)
        self.assertFalse(self.overview('break')['indices'])
        self.indices['timestamp'] = self.now.replace(hour=11,minute=30).timestamp()*1000
        self.assertTrue(self.overview('break')['indices'])
        self.now = self.now.replace(hour=16)
        self.assertFalse(self.overview('after')['indices'])
        self.indices['timestamp'] = self.now.replace(hour=15,minute=0).timestamp()*1000
        self.assertTrue(self.overview('after')['indices'])

    def test_only_current_aggregate_reaches_committee(self):
        quote = dict(snapshot=dict(quote_ts=self.ts,price_change_ratio_pct=2,name="private"))
        with patch.object(market, "datetime", wraps=datetime) as clock, \
             patch.object(market, "_latest", (market.time.monotonic(),self.overview())):
            clock.now.return_value = self.now
            result = market.recent_context(quote)
            self.assertEqual(result["vs_csi300_pp"],3)
            self.assertNotIn("private",str(result))
            quote["snapshot"]["quote_ts"] -= 600000
            self.assertNotIn("asset_pct",market.recent_context(quote))
            clock.now.return_value = self.now + timedelta(days=1)
            self.assertIsNone(market.recent_context(quote))

    def test_turnover_median_buckets_and_extra_indices(self):
        idx = dict(timestamp=self.ts, item=[
            dict(thscode=k, last_price=2000, price_change_ratio_pct=p)
            for k, p in zip((*market.INDEXES, *market.EXTRA_INDEXES), (1, 1, 1, -1, 2.5, -0.4))
        ])
        rows = dict(timestamp=self.ts, total=8, item=[
            dict(thscode="a", volume=100, turnover=2e8, price_change_ratio_pct=-8.5),
            dict(thscode="b", volume=100, turnover=3e8, price_change_ratio_pct=-4.0),
            dict(thscode="c", volume=100, turnover=1e8, price_change_ratio_pct=-1.0),
            dict(thscode="d", volume=100, turnover=1e8, price_change_ratio_pct=0.0),
            dict(thscode="e", volume=100, turnover=2e8, price_change_ratio_pct=2.0),
            dict(thscode="f", volume=100, turnover=3e8, price_change_ratio_pct=5.0),
            dict(thscode="g", volume=100, turnover=4e8, price_change_ratio_pct=9.9),
            dict(thscode="h", volume=0, turnover=0, price_change_ratio_pct=0.0),
        ])
        pool = dict(
            timestamp=self.ts,
            trade_date="2026-12-24",
            pool_total=30,
            item=[
                dict(name="甲股", continue_day_cnt=4, limit_up_reason="算力+光模块"),
                dict(name="乙股", continue_day_cnt=2, limit_up_reason="算力+机器人"),
                dict(name="丙股", continue_day_cnt=1, limit_up_reason="其他"),
            ],
        )
        ld = dict(timestamp=self.ts, pagination=dict(total=5))
        lb = dict(timestamp=self.ts, pagination=dict(total=10))

        d = market.summarize(self.now, "open", idx, rows, pool, ld, lb)
        self.assertEqual(d["direction"], "偏强")
        self.assertEqual([x["name"] for x in d["extra_indices"]], ["科创50", "中证1000"])
        self.assertEqual(d["breadth"]["total_turnover_yi"], 16.0)
        self.assertEqual(d["breadth"]["median_pct"], 0.0)
        self.assertEqual(sum(b["count"] for b in d["breadth"]["buckets"]), 7)
        self.assertEqual(d["limit_down"], 5)
        self.assertEqual(d["limit_break"], 10)
        self.assertEqual(d["break_rate_pct"], 25.0)
        self.assertEqual(d["max_board"], 4)
        self.assertEqual(d["hot_themes"][0]["theme"], "算力")
        self.assertEqual(d["hot_themes"][0]["count"], 2)
        self.assertEqual(d["hot_themes"][0]["leaders"], ["甲股", "乙股"])
        self.assertNotIn("其他", [t["theme"] for t in d["hot_themes"]])
