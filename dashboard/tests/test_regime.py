"""dashboard.regime 单元测试。"""

from __future__ import annotations

import unittest

from dashboard.regime import classify


class TestRegimeClassify(unittest.TestCase):
    """验证牛熊震荡状态识别逻辑与无未来函数约束。"""

    def test_empty_dates(self) -> None:
        self.assertEqual(classify([], {}), {})

    def test_bull_requires_three_consecutive_days(self) -> None:
        dates = [1, 2, 3, 4]
        breadth = {1: 0.60, 2: 0.65, 3: 0.70, 4: 0.80}

        res = classify(dates, breadth)

        self.assertEqual(res[1], {"state": "neutral", "exposure": 0.65, "breadth": 0.6})
        self.assertEqual(res[2], {"state": "neutral", "exposure": 0.65, "breadth": 0.65})
        self.assertEqual(res[3], {"state": "bull", "exposure": 1.0, "breadth": 0.7})
        self.assertEqual(res[4], {"state": "bull", "exposure": 1.0, "breadth": 0.8})

    def test_bear_requires_three_consecutive_days(self) -> None:
        dates = [10, 20, 30, 40]
        breadth = {10: 0.40, 20: 0.35, 30: 0.20, 40: 0.10}

        res = classify(dates, breadth)

        self.assertEqual(res[10], {"state": "neutral", "exposure": 0.65, "breadth": 0.4})
        self.assertEqual(res[20], {"state": "neutral", "exposure": 0.65, "breadth": 0.35})
        self.assertEqual(res[30], {"state": "bear", "exposure": 0.3, "breadth": 0.2})
        self.assertEqual(res[40], {"state": "bear", "exposure": 0.3, "breadth": 0.1})

    def test_threshold_boundaries_and_middle_band(self) -> None:
        dates = [1, 2, 3, 4, 5, 6]
        breadth = {
            1: 0.5999,
            2: 0.6000,
            3: 0.6000,
            4: 0.6000,
            5: 0.4001,
            6: 0.4000,
        }

        res = classify(dates, breadth)

        self.assertEqual(res[1]["state"], "neutral")
        self.assertEqual(res[2]["state"], "neutral")
        self.assertEqual(res[3]["state"], "neutral")
        self.assertEqual(res[4]["state"], "bull")
        self.assertEqual(res[5]["state"], "neutral")
        self.assertEqual(res[6]["state"], "neutral")

    def test_interrupted_streak_resets(self) -> None:
        dates = [1, 2, 3, 4, 5, 6]
        breadth = {1: 0.7, 2: 0.7, 3: 0.5, 4: 0.7, 5: 0.7, 6: 0.7}

        res = classify(dates, breadth)

        states = [res[d]["state"] for d in dates]
        self.assertEqual(
            states,
            ["neutral", "neutral", "neutral", "neutral", "neutral", "bull"],
        )

    def test_bull_to_bear_transition_passes_through_neutral(self) -> None:
        dates = [1, 2, 3, 4, 5, 6, 7]
        breadth = {1: 0.65, 2: 0.7, 3: 0.75, 4: 0.35, 5: 0.3, 6: 0.25, 7: 0.5}

        res = classify(dates, breadth)

        states = [res[d]["state"] for d in dates]
        exposures = [res[d]["exposure"] for d in dates]
        self.assertEqual(
            states,
            ["neutral", "neutral", "bull", "neutral", "neutral", "bear", "neutral"],
        )
        self.assertEqual(
            exposures,
            [0.65, 0.65, 1.0, 0.65, 0.65, 0.3, 0.65],
        )

    def test_missing_and_none_values_reset_to_neutral(self) -> None:
        dates = [1, 2, 3, 4, 5, 6]
        breadth = {
            1: 0.7,
            2: 0.7,
            3: None,  # 显式 None 打断连续计数
            4: 0.7,
            # 5 缺失 key
            6: float("nan"),
        }

        res = classify(dates, breadth)

        self.assertEqual(res[3], {"state": "neutral", "exposure": 0.65, "breadth": None})
        self.assertEqual(res[4], {"state": "neutral", "exposure": 0.65, "breadth": 0.7})
        self.assertEqual(res[5], {"state": "neutral", "exposure": 0.65, "breadth": None})
        self.assertEqual(res[6], {"state": "neutral", "exposure": 0.65, "breadth": None})

    def test_no_lookahead_causal_invariance(self) -> None:
        prefix_dates = [100, 200, 300, 400, 500]
        prefix_breadth = {100: 0.62, 200: 0.68, 300: 0.71, 400: 0.55, 500: 0.38}

        res_prefix = classify(prefix_dates, prefix_breadth)

        future_bull_dates = prefix_dates + [600, 700, 800]
        future_bull_breadth = {**prefix_breadth, 600: 0.9, 700: 0.9, 800: 0.9}
        res_future_bull = classify(future_bull_dates, future_bull_breadth)

        future_bear_dates = prefix_dates + [600, 700, 800]
        future_bear_breadth = {**prefix_breadth, 600: 0.1, 700: 0.1, 800: 0.1}
        res_future_bear = classify(future_bear_dates, future_bear_breadth)

        for d in prefix_dates:
            self.assertEqual(res_prefix[d], res_future_bull[d])
            self.assertEqual(res_prefix[d], res_future_bear[d])


if __name__ == "__main__":
    unittest.main()
