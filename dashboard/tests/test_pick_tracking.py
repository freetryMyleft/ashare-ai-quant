import copy
import unittest
from datetime import datetime, timedelta, timezone

from dashboard.pick_tracking import (
    STATUS_GAP_ABANDONED,
    STATUS_NO_DATA,
    STATUS_PENDING,
    STATUS_STOPPED,
    STATUS_TARGET_HIT,
    STATUS_TRIGGERED,
    STATUS_UNTRIGGERED,
    track,
)

SH_TZ = timezone(timedelta(hours=8))


def _ms(date_str: str) -> int:
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=SH_TZ)
    return int(dt.timestamp() * 1000)


def _bar(date_str: str, o: float, h: float, l: float, c: float, v: float = 1000.0) -> dict:
    return {
        "date_ms": _ms(date_str),
        "open_price": o,
        "high_price": h,
        "low_price": l,
        "close_price": c,
        "volume": v,
    }


def _item(
    code: str = "600519.SH",
    price: float = 100.0,
    entry: float = 102.0,
    stop: float = 96.0,
    target: float = 114.0,
    **extra,
) -> dict:
    base = {
        "code": code,
        "name": "测试标的",
        "strategy": "breakout",
        "price": price,
        "entry": entry,
        "stop": stop,
        "target": target,
        "score": 88.5,
        "graph": {"mode": "local", "evidence": [{"book": "笑傲股市"}]},
    }
    base.update(extra)
    return base


def _rec(rec_id: str, as_of: str, created_at: str, item: dict) -> dict:
    return {
        "id": rec_id,
        "as_of": as_of,
        "created_at": created_at,
        "item": item,
    }


CALENDAR_12 = [
    "2026-12-01",
    "2026-12-02",
    "2026-12-03",
    "2026-12-04",
    "2026-12-07",
    "2026-12-08",
    "2026-12-09",
    "2026-12-10",
    "2026-12-11",
    "2026-12-14",
    "2026-12-15",
    "2026-12-16",
]
DATES_12 = [_ms(d) for d in CALENDAR_12]


class PickTrackingTests(unittest.TestCase):
    def test_open_0930_cutoff_and_timezone_formats(self):
        code = "000001.SZ"
        bars = [_bar(d, 100, 101, 99, 100) for d in CALENDAR_12]
        records = [
            _rec("r1", "2026-12-01", "2026-12-02T09:29:59+08:00", _item(code)),
            _rec("r2", "2026-12-01", "2026-12-02T09:29:59", _item(code)),
            _rec("r3", "2026-12-01", "2026-12-02T01:29:59Z", _item(code)),
            _rec("r4", "2026-12-01", "2026-12-02T09:30:00+08:00", _item(code)),
            _rec("r5", "2026-12-01", "2026-12-02 09:30:00", _item(code)),
            _rec("r6", "2026-12-01", "2026-12-02T01:30:00Z", _item(code)),
            _rec("r7", "2026-12-04", "2026-12-05T14:00:00+08:00", _item(code)),
        ]
        rows = track(records, {code: bars}, DATES_12)
        self.assertEqual([r["first_date"] for r in rows], [
            "2026-12-02",
            "2026-12-02",
            "2026-12-02",
            "2026-12-03",
            "2026-12-03",
            "2026-12-03",
            "2026-12-07",
        ])

    def test_pre_publication_trigger_and_extremes_excluded(self):
        """以实际发布为准：as_of 虽早，但延迟发布前已触发或出现的极值绝不计入。"""
        code = "600000.SH"
        bars = [
            _bar("2026-12-01", 99, 100, 98, 100),
            # 12-02 盘中触发且冲高到 130、跌到 80，但实际发布在 12-03 10:00（已开盘）
            _bar("2026-12-02", 100, 130, 80, 105),
            # 12-03 开盘跳空过 entry，但发布于 12-03 10:00，当日不是完整交易日
            _bar("2026-12-03", 108, 120, 90, 101),
            # 12-04 是发布后首个完整交易日：未触发
            _bar("2026-12-04", 100, 101.5, 98.5, 101),
            _bar("2026-12-07", 101, 101.8, 99.0, 100.5),
        ]
        rec = _rec("delay", "2026-12-01", "2026-12-03T10:00:00+08:00", _item(code, price=100, entry=102, stop=96, target=114))
        rows = track([rec], {code: bars}, DATES_12[:5])
        row = rows[0]
        self.assertEqual(row["first_date"], "2026-12-04")
        self.assertEqual(row["status"], STATUS_UNTRIGGERED)
        self.assertIsNone(row["trigger_date"])
        self.assertIsNone(row["exit_date"])
        self.assertEqual(row["mfe"], 1.8)
        self.assertEqual(row["mae"], -1.5)
        self.assertEqual(row["returns"], {1: 1.0, 3: None, 5: None, 10: None})

    def test_returns_horizons_mfe_mae_and_suspension_gap(self):
        code = "000002.SZ"
        # 从 12-02 开始共 11 个交易日，但在第 3 个交易日（12-04）停牌无行情
        bars = [
            _bar("2026-12-01", 99, 100, 98, 100),
            _bar("2026-12-02", 100, 101, 99, 100),      # 第1日: 0.0%
            _bar("2026-12-03", 100, 101.5, 97, 101),    # 第2日: low=-3.0%
            # 2026-12-04 缺行情（第3日 -> None，绝不填 0）
            _bar("2026-12-07", 101, 105, 100, 104),     # 第4日
            _bar("2026-12-08", 104, 108, 103, 105.5),   # 第5日: +5.5%
            _bar("2026-12-09", 105, 106, 102, 103),     # 第6日
            _bar("2026-12-10", 103, 112, 102, 110),     # 第7日: high=+12.0%
            _bar("2026-12-11", 110, 111, 108, 109),     # 第8日
            _bar("2026-12-14", 109, 110, 107, 108),     # 第9日
            _bar("2026-12-15", 108, 109, 106, 107.25),  # 第10日: +7.25%
            _bar("2026-12-16", 107, 108, 105, 106),     # 第11日
        ]
        rec = _rec("ret", "2026-12-01", "2026-12-01T16:30:00+08:00", _item(code, price=100, entry=120, stop=90, target=150))
        row = track([rec], {code: bars}, DATES_12)[0]
        self.assertEqual(row["first_date"], "2026-12-02")
        self.assertEqual(row["returns"], {1: 0.0, 3: None, 5: 5.5, 10: 7.25})
        self.assertEqual(row["mfe"], 12.0)
        self.assertEqual(row["mae"], -3.0)
        self.assertEqual(row["status"], STATUS_UNTRIGGERED)

    def test_gap_abandoned_on_first_day_and_later_day(self):
        code1, code2 = "300001.SZ", "300002.SZ"
        # code1 首日直接开盘跳空越过 entry=102，即使盘中回落到 100 也应跳空放弃
        bars1 = [
            _bar("2026-12-02", 102.5, 104, 100, 103),
            _bar("2026-12-03", 101, 103, 100, 102),
        ]
        # code2 首日未触发，以后不再检查买点
        bars2 = [
            _bar("2026-12-02", 100, 101.9, 99, 101),
            _bar("2026-12-03", 103.0, 105, 102.5, 104),
            _bar("2026-12-04", 101, 103, 100, 102),
        ]
        records = [
            _rec("g1", "2026-12-01", "2026-12-01T16:00:00+08:00", _item(code1, price=100, entry=102, stop=96, target=114)),
            _rec("g2", "2026-12-01", "2026-12-01T16:00:00+08:00", _item(code2, price=100, entry=102, stop=96, target=114)),
        ]
        rows = track(records, {code1: bars1, code2: bars2}, DATES_12[:4])
        self.assertEqual(rows[0]["status"], STATUS_GAP_ABANDONED)
        self.assertEqual(rows[1]["status"], STATUS_UNTRIGGERED)
        for row in rows:
            self.assertIsNone(row["trigger_date"])
            self.assertIsNone(row["exit_date"])

    def test_t_plus_1_prevents_same_day_exit(self):
        """触发当日同时跌破止损和冲过目标，受 T+1 限制当日不可卖出。"""
        code = "600036.SH"
        bars = [
            # 12-02 开盘 101 <= entry 102，盘中冲到 120 (>= target 114) 又跌到 90 (<= stop 96)
            _bar("2026-12-02", 101, 120, 90, 105),
            # 12-03 温和震荡，未触及 stop 96 或 target 114
            _bar("2026-12-03", 105, 108, 100, 106),
        ]
        rec = _rec("t1", "2026-12-01", "2026-12-01T17:00:00+08:00", _item(code, price=100, entry=102, stop=96, target=114))
        row = track([rec], {code: bars}, DATES_12[:3])[0]
        self.assertEqual(row["status"], STATUS_TRIGGERED)
        self.assertEqual(row["trigger_date"], "2026-12-02")
        self.assertIsNone(row["exit_date"])

    def test_dual_touch_conservative_chooses_stop(self):
        """触发后次日同时触及止损与目标，双触保守按止损计。"""
        code = "600519.SH"
        bars = [
            _bar("2026-12-02", 102.0, 103.0, 100.0, 102.5),  # open == entry -> 正常触发
            _bar("2026-12-03", 103.0, 116.0, 95.5, 110.0),   # 同日触及 stop 96 和 target 114
            _bar("2026-12-04", 110.0, 120.0, 109.0, 118.0),
        ]
        rec = _rec("dual", "2026-12-01", "2026-12-01T16:00:00+08:00", _item(code, price=100, entry=102, stop=96, target=114))
        row = track([rec], {code: bars}, DATES_12[:4])[0]
        self.assertEqual(row["status"], STATUS_STOPPED)
        self.assertEqual(row["trigger_date"], "2026-12-02")
        self.assertEqual(row["exit_date"], "2026-12-03")

    def test_target_hit_then_later_drop_keeps_target_exit(self):
        code = "000858.SZ"
        bars = [
            _bar("2026-12-02", 100.0, 101.0, 99.0, 100.5),   # 未触发
            _bar("2026-12-03", 101.0, 103.0, 100.5, 102.5),  # 触发
            _bar("2026-12-04", 103.0, 114.0, 102.0, 113.0),  # 触及目标 114.0
            _bar("2026-12-07", 100.0, 101.0, 90.0, 92.0),    # 后续大跌不改已达目标结果
        ]
        rec = _rec("tgt", "2026-12-02", "2026-12-02T16:00:00+08:00", _item(code, price=100, entry=102, stop=96, target=114))
        row = track([rec], {code: bars}, DATES_12[:5])[0]
        self.assertEqual(row["status"], STATUS_TARGET_HIT)
        self.assertEqual(row["trigger_date"], "2026-12-03")
        self.assertEqual(row["exit_date"], "2026-12-04")

    def test_pending_and_no_data_never_fill_zero(self):
        code_missing = "688001.SH"
        code_only_pre = "688002.SH"
        rec_pending = _rec("p1", "2026-12-16", "2026-12-16T16:00:00+08:00", _item(code_missing))
        rec_missing = _rec("m1", "2026-12-01", "2026-12-01T16:00:00+08:00", _item(code_missing))
        rec_pre_only = _rec("m2", "2026-12-01", "2026-12-01T16:00:00+08:00", _item(code_only_pre))

        histories = {
            code_only_pre: [_bar("2026-12-01", 100, 105, 95, 100)],
        }
        rows = track([rec_pending, rec_missing, rec_pre_only], histories, DATES_12)

        self.assertEqual(rows[0]["status"], STATUS_PENDING)
        self.assertIsNone(rows[0]["first_date"])
        self.assertEqual(rows[0]["returns"], {1: None, 3: None, 5: None, 10: None})
        self.assertIsNone(rows[0]["mfe"])
        self.assertIsNone(rows[0]["mae"])

        for row in rows[1:]:
            self.assertEqual(row["status"], STATUS_NO_DATA)
            self.assertEqual(row["first_date"], "2026-12-02")
            self.assertEqual(row["returns"], {1: None, 3: None, 5: None, 10: None})
            self.assertIsNone(row["mfe"])
            self.assertIsNone(row["mae"])
            self.assertIsNone(row["trigger_date"])
            self.assertIsNone(row["exit_date"])

    def test_snapshot_preserved_and_inputs_not_mutated(self):
        code = "002594.SZ"
        original_records = [
            _rec("s1", "2026-12-01", "2026-12-01T16:00:00+08:00", _item(code, note="原始快照")),
        ]
        original_histories = {
            code: [_bar("2026-12-02", 100, 103, 99, 102)],
        }
        original_dates = list(DATES_12[:2])

        records_before = copy.deepcopy(original_records)
        histories_before = copy.deepcopy(original_histories)
        dates_before = copy.deepcopy(original_dates)

        rows = track(original_records, original_histories, original_dates)

        self.assertEqual(original_records, records_before)
        self.assertEqual(original_histories, histories_before)
        self.assertEqual(original_dates, dates_before)

        expected_keys = {
            "id",
            "as_of",
            "created_at",
            "item",
            "status",
            "returns",
            "mfe",
            "mae",
            "first_date",
            "trigger_date",
            "exit_date",
        }
        self.assertEqual(set(rows[0].keys()), expected_keys)
        self.assertEqual(rows[0]["item"], records_before[0]["item"])

        # 修改返回值不应影响原始入参
        rows[0]["item"]["graph"]["evidence"].append({"book": "改动"})
        self.assertEqual(original_records, records_before)

    def test_empty_inputs_and_optional_target(self):
        self.assertEqual(track([], {}, []), [])

        code = "000333.SZ"
        bars = [
            _bar("2026-12-02", 100.0, 103.0, 99.0, 102.0),  # 触发
            _bar("2026-12-03", 102.0, 120.0, 101.0, 118.0), # 无 target，继续持有
            _bar("2026-12-04", 118.0, 119.0, 95.0, 95.5),   # 触及 stop 96
        ]
        item_no_target = _item(code, price=100, entry=102, stop=96)
        item_no_target.pop("target")
        rec = _rec("nt", "2026-12-01", "2026-12-01T16:00:00+08:00", item_no_target)

        row_no_dates = track([rec], {code: bars}, [])[0]
        self.assertEqual(row_no_dates["status"], STATUS_PENDING)
        self.assertIsNone(row_no_dates["first_date"])

        row = track([rec], {code: bars}, DATES_12[:4])[0]
        self.assertEqual(row["status"], STATUS_STOPPED)
        self.assertEqual(row["trigger_date"], "2026-12-02")
        self.assertEqual(row["exit_date"], "2026-12-04")

    def test_same_stock_multiple_records_and_bad_bar_skipped(self):
        code = "601318.SH"
        bars = [
            _bar("2026-12-02", 100.0, 103.0, 99.0, 102.5),
            # 坏 K 线（high < low）应被忽略，不导致崩溃也不填 0
            {"date_ms": _ms("2026-12-03"), "open_price": 102, "high_price": 90, "low_price": 105, "close_price": 100},
            _bar("2026-12-04", 103.0, 115.0, 102.0, 114.0),
        ]
        records = [
            _rec("first", "2026-12-01", "2026-12-01T16:00:00+08:00", _item(code, price=100, entry=102, stop=96, target=114)),
            _rec("second", "2026-12-03", "2026-12-03T16:00:00+08:00", _item(code, price=102, entry=105, stop=98, target=120)),
        ]
        rows = track(records, {code: bars}, DATES_12[:4])
        self.assertEqual([r["id"] for r in rows], ["first", "second"])
        self.assertEqual(rows[0]["status"], STATUS_TARGET_HIT)
        self.assertEqual(rows[0]["trigger_date"], "2026-12-02")
        self.assertEqual(rows[0]["exit_date"], "2026-12-04")
        self.assertEqual(rows[0]["returns"], {1: 2.5, 3: 14.0, 5: None, 10: None})

        self.assertEqual(rows[1]["first_date"], "2026-12-04")
        self.assertEqual(rows[1]["status"], STATUS_TRIGGERED)
        self.assertEqual(rows[1]["trigger_date"], "2026-12-04")
        self.assertIsNone(rows[1]["exit_date"])
        self.assertEqual(rows[1]["returns"], {1: 11.76, 3: None, 5: None, 10: None})


if __name__ == "__main__":
    unittest.main()
