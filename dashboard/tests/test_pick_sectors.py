#!/usr/bin/env python3
"""分板块多维评分与跨板块精选单元测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import pick_sectors  # noqa: E402


def _make_sector_bars(start_price: float, step: float, count: int = 25) -> list[dict]:
    base_ms = 1767225600000
    bars = []
    for i in range(count):
        close = round(start_price + step * i, 3)
        bars.append(
            {
                "date_ms": base_ms + i * 86_400_000,
                "close_price": close,
                "volume": 1_000_000 + (200_000 if i >= count - 3 and step > 0 else 0),
            }
        )
    return bars


class TestPickSectors(unittest.TestCase):
    def test_all_sectors_and_batch_limit(self):
        bars = _make_sector_bars(100, 1)
        codes = [f"8811{i:02d}.TI" for i in range(22)] + ["881201.TI"]
        def fetch(_, command, *args):
            if command == "catalog":
                return [{"thscode":c,"name":c} for c in codes]
            if command == "history-batch":
                batch = args[1].split(",")
                if len(batch) > 10:
                    raise ValueError("batch too large")
                return [{"thscode":c,"item":bars} for c in batch]
            return [{"thscode":args[1].replace(".TI",".SH")}]
        with tempfile.TemporaryDirectory() as tmp:
            result = pick_sectors.build_sector_snapshot(
                [("20261216",bars[-1]["date_ms"])],fetcher=fetch,cache_dir=Path(tmp))
        self.assertEqual(result["mapped"],23)
        self.assertEqual(len(result["stock_to_sector"]),23)

    def test_valuations_beyond_top_forty(self):
        codes = [f"{n:06d}.SZ" for n in range(65)]
        def fetch(domain, _, flag, value):
            if domain == "special":
                return [{"thscode":codes[0],"rank":1}]
            return [{"thscode":c,"pe_ttm":12} for c in value.split(",")]
        signals = pick_sectors.fetch_extra_signals(codes,fetcher=fetch)
        self.assertEqual(signals[codes[-1]]["pe_ttm"],12)
        self.assertTrue(signals[codes[-1]]["hot_checked"])
        self.assertNotIn("hot_rank",signals[codes[-1]])

    def test_same_sector_does_not_backfill(self):
        rows = [dict(code=c,score=90) for c in "ABC"]
        sec = dict(code="881101.TI",name="同一板块",score=60,trend_label="测试")
        data = {"stock_to_sector":dict.fromkeys("ABC",sec)}
        selected, _ = pick_sectors.enrich_and_select(rows,data,{})
        self.assertEqual(len(selected),1)
        unknown, _ = pick_sectors.enrich_and_select(rows,None,{})
        self.assertEqual(len(unknown),3)

    def test_score_sector_strong_vs_weak(self) -> None:
        strong = pick_sectors.score_sector("881121.TI", "半导体", _make_sector_bars(100.0, 1.2, 25))
        weak = pick_sectors.score_sector("881199.TI", "弱势行业", _make_sector_bars(100.0, -1.0, 25))
        self.assertIsNotNone(strong)
        self.assertIsNotNone(weak)
        assert strong is not None and weak is not None
        self.assertGreater(strong["score"], 72.0)
        self.assertEqual(strong["trend_label"], "强势主线")
        self.assertLess(weak["score"], 45.0)
        self.assertEqual(weak["trend_label"], "偏弱回避")

    def test_enrich_and_select_enforces_sector_diversification_and_bonuses(self) -> None:
        # 前三只同属电力，第四只属于半导体，第五只属于化学制品
        candidates = [
            {"code": "601727.SH", "name": "上海电气", "strategy": "pullback", "price": 6.17, "entry": 6.21, "stop": 5.92, "target": 6.79, "score": 90.0},
            {"code": "600930.SH", "name": "华电新能", "strategy": "pullback", "price": 4.13, "entry": 4.18, "stop": 4.01, "target": 4.52, "score": 89.0},
            {"code": "002039.SZ", "name": "黔源电力", "strategy": "pullback", "price": 19.96, "entry": 20.32, "stop": 19.43, "target": 22.10, "score": 88.0},
            {"code": "688981.SH", "name": "中芯国际", "strategy": "breakout", "price": 50.0, "entry": 50.5, "stop": 48.0, "target": 55.5, "score": 84.0},
            {"code": "600309.SH", "name": "万华化学", "strategy": "pullback", "price": 70.0, "entry": 71.0, "stop": 68.0, "target": 77.0, "score": 82.0},
        ]
        sector_data = {
            "ranked_sectors": [
                {"code": "881121.TI", "name": "半导体", "score": 80.0, "ret_5d": 5.5, "ret_20d": 12.0, "trend_label": "强势主线"},
                {"code": "881109.TI", "name": "化学制品", "score": 68.0, "ret_5d": 2.4, "ret_20d": 6.1, "trend_label": "温和走强"},
                {"code": "881145.TI", "name": "电力", "score": 61.0, "ret_5d": 1.1, "ret_20d": 3.0, "trend_label": "温和走强"},
            ],
            "stock_to_sector": {
                "601727.SH": {"code": "881145.TI", "name": "电力", "score": 61.0, "ret_5d": 1.1, "ret_20d": 3.0, "trend_label": "温和走强"},
                "600930.SH": {"code": "881145.TI", "name": "电力", "score": 61.0, "ret_5d": 1.1, "ret_20d": 3.0, "trend_label": "温和走强"},
                "002039.SZ": {"code": "881145.TI", "name": "电力", "score": 61.0, "ret_5d": 1.1, "ret_20d": 3.0, "trend_label": "温和走强"},
                "688981.SH": {"code": "881121.TI", "name": "半导体", "score": 80.0, "ret_5d": 5.5, "ret_20d": 12.0, "trend_label": "强势主线"},
                "600309.SH": {"code": "881109.TI", "name": "化学制品", "score": 68.0, "ret_5d": 2.4, "ret_20d": 6.1, "trend_label": "温和走强"},
            },
        }
        extra_signals = {
            "688981.SH": {"pe_ttm": 32.0, "pb_mrq": 3.1, "hot_rank": 5},
            "601727.SH": {"pe_ttm": -12.0, "pb_mrq": 1.7},
            "600309.SH": {"pe_ttm": 16.0, "pb_mrq": 2.8},
        }

        selected, top_sectors = pick_sectors.enrich_and_select(
            candidates, sector_data, extra_signals, max_items=5, max_per_sector=1
        )
        selected_codes = [s["code"] for s in selected]
        # 电力只能入选 1 只（上海电气虽然原分最高，但亏损扣 2 分；最终电力只保留华电或上海电气最高者），
        # 半导体(+6.2+2.5+2.0 -> 94.7) 与化学制品(+3.2+2.5 -> 87.7) 必须进入精选
        self.assertIn("688981.SH", selected_codes)
        self.assertIn("600309.SH", selected_codes)
        elec_count = sum(1 for s in selected if s["sector_code"] == "881145.TI")
        self.assertEqual(elec_count, 1)

        smic = next(s for s in selected if s["code"] == "688981.SH")
        self.assertEqual(smic["sector_name"], "半导体")
        self.assertEqual(smic["hot_rank"], 5)
        self.assertGreater(smic["score_breakdown"]["sector_bonus"], 0.0)
        self.assertEqual(smic["score_breakdown"]["valuation_bonus"], 2.5)
        self.assertEqual(smic["score_breakdown"]["heat_bonus"], 2.0)

        self.assertEqual(len(top_sectors), 3)
        self.assertEqual(top_sectors[0]["name"], "半导体")
        self.assertEqual(top_sectors[0]["qualified_count"], 1)

    def test_enrich_and_select_graceful_degradation_when_empty(self) -> None:
        candidates = [
            {"code": "600519.SH", "name": "贵州茅台", "strategy": "pullback", "price": 1500.0, "entry": 1510.0, "stop": 1450.0, "score": 80.0},
        ]
        selected, top_sectors = pick_sectors.enrich_and_select(candidates, None, None)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["score"], 80.0)
        self.assertEqual(selected[0]["sector_name"], "其他行业")
        self.assertEqual(top_sectors, [])


if __name__ == "__main__":
    unittest.main()
