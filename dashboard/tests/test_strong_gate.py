import copy
import unittest

from dashboard.strong_gate import decide


def _make_item(
    code: str = "600519.SH",
    name: str = "测试龙头",
    strategy: str = "breakout",
    entry: float = 10.0,
    stop: float = 9.5,
    target: float = 11.2,
    ai_review: dict | None = None,
) -> dict:
    review = (
        {
            "mode": "neon",
            "ai_score": 88.0,
            "thesis": "放量突破平台且处于行业领涨位置",
            "risk": "若缩量回落跌破平台则突破失效",
            "confirm": "站稳触发价上方",
            "books": ["《笑傲牛熊》"],
        }
        if ai_review is None
        else ai_review
    )
    return {
        "code": code,
        "name": name,
        "strategy": strategy,
        "strategy_rank": 1,
        "entry": entry,
        "stop": stop,
        "target": target,
        "ai_review": review,
    }


def _make_report(
    items: list[dict] | None = None,
    *,
    status: str = "ready",
    missing: int = 0,
    qualified: int | None = None,
    coverage: dict | None = None,
    ai_selection: dict | None = None,
) -> dict:
    item_list = [_make_item()] if items is None else items
    q_count = len(item_list) if qualified is None else qualified
    return {
        "status": status,
        "missing": missing,
        "qualified": q_count,
        "coverage": (
            {"valuations": q_count, "mapped": 10, "expected": 10, "hot": True}
            if coverage is None
            else coverage
        ),
        "ai_selection": (
            {"mode": "neon", "used_model": True, "pool_size": max(len(item_list), 1)}
            if ai_selection is None
            else ai_selection
        ),
        "items": item_list,
    }


def _default_strategies(
    breakout_passed: bool = True,
    pullback_passed: bool = True,
) -> list[dict]:
    return [
        {
            "strategy": "breakout",
            "passed": breakout_passed,
            "reason": "突破策略通过" if breakout_passed else "突破胜率不足",
        },
        {
            "strategy": "pullback",
            "passed": pullback_passed,
            "reason": "回踩策略通过" if pullback_passed else "回踩回撤偏大",
        },
    ]


def _make_quote(
    *,
    open_p: float = 9.95,
    high: float = 10.15,
    low: float = 9.80,
    last: float = 10.05,
) -> dict:
    return {"open": open_p, "high": high, "low": low, "last": last}


class StrongGateTests(unittest.TestCase):
    def test_happy_path_preserves_order_and_caps_at_two(self):
        c1 = _make_item(code="000001.SZ", name="甲股", strategy="breakout", entry=10.0, stop=9.5, target=11.0)
        c2 = _make_item(code="000002.SZ", name="乙股", strategy="pullback", entry=20.0, stop=19.0, target=22.0)
        c3 = _make_item(code="000003.SZ", name="丙股", strategy="breakout", entry=30.0, stop=28.5, target=33.0)
        report = _make_report([c1, c2, c3])
        quotes = {
            "000001.SZ": _make_quote(open_p=10.0, high=10.2, low=9.6, last=10.0),
            "000002.SZ": _make_quote(open_p=19.8, high=20.5, low=19.1, last=20.2),
            "000003.SZ": _make_quote(open_p=29.9, high=30.5, low=29.0, last=30.1),
        }
        strategies = _default_strategies()
        report_before = copy.deepcopy(report)

        res = decide(report, strategies, quotes, True)

        self.assertEqual(report, report_before)
        self.assertEqual([x["code"] for x in res["items"]], ["000001.SZ", "000002.SZ"])
        self.assertEqual([x["code"] for x in res["watch"]], ["000003.SZ"])
        self.assertIn("最多 2 只", res["watch"][0]["reason"])
        self.assertEqual(
            set(res["items"][0].keys()),
            {"code", "name", "strategy", "entry", "stop", "target", "reason"},
        )
        self.assertIn("放量突破平台", res["items"][0]["reason"])
        self.assertIn("突破失效", res["items"][0]["reason"])
        self.assertEqual(set(res["watch"][0].keys()), {"code", "name", "reason"})
        self.assertIsInstance(res["message"], str)
        self.assertTrue(res["message"])

    def test_price_boundaries_exact_decimal_precision(self):
        # 19.0 * 1.01 在 IEEE 754 float 下为 19.189999999999998，但数学上正好为 19.19，应当通过
        c_pass = _make_item(code="A", name="边界通过", entry=19.0, stop=18.0, target=21.0)
        # 超过 1%（19.20 > 19.19）应当拒绝
        c_chase = _make_item(code="B", name="超涨拒绝", entry=19.0, stop=18.0, target=21.0)
        # 最低价等于止损价（非严格高于）应当拒绝
        c_stop = _make_item(code="C", name="触及止损", entry=10.0, stop=9.5, target=11.0)
        # 开盘高于触发价应当拒绝
        c_open = _make_item(code="D", name="高开拒绝", entry=10.0, stop=9.5, target=11.0)
        # 现价低于触发价应当拒绝
        c_below = _make_item(code="E", name="未到触发", entry=10.0, stop=9.5, target=11.0)
        # 最高价触及目标价应当拒绝
        c_target = _make_item(code="F", name="触及目标", entry=10.0, stop=9.5, target=11.0)

        report = _make_report([c_pass, c_chase, c_stop, c_open, c_below, c_target])
        quotes = {
            "A": _make_quote(open_p=19.0, high=19.5, low=18.01, last=19.19),
            "B": _make_quote(open_p=19.0, high=19.5, low=18.5, last=19.20),
            "C": _make_quote(open_p=9.9, high=10.1, low=9.5, last=10.05),
            "D": _make_quote(open_p=10.01, high=10.1, low=9.8, last=10.05),
            "E": _make_quote(open_p=9.9, high=10.0, low=9.7, last=9.99),
            "F": _make_quote(open_p=9.9, high=11.0, low=9.8, last=10.05),
        }

        res = decide(report, _default_strategies(), quotes, True)
        self.assertEqual([x["code"] for x in res["items"]], ["A"])
        watch_map = {x["code"]: x["reason"] for x in res["watch"]}
        self.assertEqual(set(watch_map.keys()), {"B", "C", "D", "E", "F"})
        self.assertIn("1%", watch_map["B"])
        self.assertIn("止损", watch_map["C"])
        self.assertIn("开盘", watch_map["D"])
        self.assertIn("低于触发", watch_map["E"])
        self.assertIn("目标", watch_map["F"])

    def test_session_false_or_non_bool_blocks_all(self):
        report = _make_report()
        quotes = {"600519.SH": _make_quote()}
        for bad_session in (False, None, 1, "true"):
            res = decide(report, _default_strategies(), quotes, bad_session)
            self.assertEqual(res["items"], [])
            self.assertEqual(len(res["watch"]), 1)
            self.assertIn("交易时段", res["message"])

    def test_incomplete_or_invalid_report_blocks_conservatively(self):
        quotes = {"600519.SH": _make_quote()}
        strategies = _default_strategies()

        # 非 dict 或缺 items
        for bad_report in (None, [], {}, {"status": "ready"}):
            res = decide(bad_report, strategies, quotes, True)
            self.assertEqual(res["items"], [])
            self.assertEqual(res["watch"], [])

        # status 非 ready
        for status in ("partial", "error", "running", "closed", ""):
            res = decide(_make_report(status=status), strategies, quotes, True)
            self.assertEqual(res["items"], [])
            self.assertEqual(len(res["watch"]), 1)

        # missing > 0
        res = decide(_make_report(missing=1), strategies, quotes, True)
        self.assertEqual(res["items"], [])
        self.assertIn("missing", res["message"])

        # coverage 残缺
        res = decide(
            _make_report(coverage={"valuations": 1, "mapped": 8, "expected": 10}),
            strategies,
            quotes,
            True,
        )
        self.assertEqual(res["items"], [])
        self.assertIn("覆盖", res["message"])

        res = decide(
            _make_report(qualified=2, coverage={"valuations": 1, "mapped": 10, "expected": 10}),
            strategies,
            quotes,
            True,
        )
        self.assertEqual(res["items"], [])
        self.assertIn("估值", res["message"])

    def test_ai_review_and_ai_selection_must_be_neon_with_thesis_and_risk(self):
        quotes = {
            "A": _make_quote(),
            "B": _make_quote(),
            "C": _make_quote(),
            "D": _make_quote(),
        }
        # 报告级 ai_selection 非 neon
        res = decide(
            _make_report(ai_selection={"mode": "rules", "used_model": False}),
            _default_strategies(),
            {"600519.SH": _make_quote()},
            True,
        )
        self.assertEqual(res["items"], [])
        self.assertIn("neon", res["message"])

        # 逐项校验
        items = [
            _make_item(code="A", name="合规"),
            _make_item(code="B", name="无复审", ai_review={}),
            _make_item(
                code="C",
                name="非neon",
                ai_review={"mode": "rules", "thesis": "有论点", "risk": "有风险"},
            ),
            _make_item(
                code="D",
                name="缺风险",
                ai_review={"mode": "neon", "thesis": "有论点", "risk": "   "},
            ),
        ]
        res = decide(_make_report(items), _default_strategies(), quotes, True)
        self.assertEqual([x["code"] for x in res["items"]], ["A"])
        self.assertEqual([x["code"] for x in res["watch"]], ["B", "C", "D"])

    def test_strategy_gate_and_missing_strategy_conservatively_fail(self):
        c1 = _make_item(code="A", name="突破股", strategy="breakout")
        c2 = _make_item(code="B", name="回踩股", strategy="pullback")
        report = _make_report([c1, c2])
        quotes = {"A": _make_quote(), "B": _make_quote()}

        # breakout 未通过，pullback 通过
        res = decide(report, _default_strategies(breakout_passed=False, pullback_passed=True), quotes, True)
        self.assertEqual([x["code"] for x in res["items"]], ["B"])
        self.assertEqual([x["code"] for x in res["watch"]], ["A"])
        self.assertIn("突破胜率不足", res["watch"][0]["reason"])

        # 缺少 pullback 条目
        only_breakout = [{"strategy": "breakout", "passed": True, "reason": "ok"}]
        res = decide(report, only_breakout, quotes, True)
        self.assertEqual([x["code"] for x in res["items"]], ["A"])
        self.assertEqual([x["code"] for x in res["watch"]], ["B"])

        # strategies 缺失
        res = decide(report, [], quotes, True)
        self.assertEqual(res["items"], [])
        self.assertEqual(len(res["watch"]), 2)

    def test_missing_or_corrupt_quotes_and_levels_conservatively_fail(self):
        items = [
            _make_item(code="MISSING", name="无报价"),
            _make_item(code="PARTIAL", name="缺字段"),
            _make_item(code="NAN", name="非有限数"),
            _make_item(code="BAD_RANGE", name="高低倒挂"),
            _make_item(code="BAD_LEVEL", name="止损高于触发", entry=10.0, stop=10.5, target=11.0),
        ]
        quotes = {
            "PARTIAL": {"open": 9.9, "high": 10.1, "low": 9.8},
            "NAN": {"open": 9.9, "high": float("nan"), "low": 9.8, "last": 10.0},
            "BAD_RANGE": {"open": 9.9, "high": 9.8, "low": 10.1, "last": 10.0},
            "BAD_LEVEL": _make_quote(),
        }
        res = decide(_make_report(items), _default_strategies(), quotes, True)
        self.assertEqual(res["items"], [])
        self.assertEqual(len(res["watch"]), 5)


if __name__ == "__main__":
    unittest.main()
