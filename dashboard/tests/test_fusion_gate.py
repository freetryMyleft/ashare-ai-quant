import copy
import math
import unittest
from unittest.mock import patch

from dashboard import book_lab
from dashboard.fusion_gate import WINDOWS, assess


def _make_row(
    full_ret=20.0,
    train_ret=12.0,
    oos_ret=10.0,
    stress_ret=6.0,
    oos_dd=15.0,
    oos_trades=40,
    open_counts=None,
):
    counts = {w: 0 for w in WINDOWS}
    if open_counts:
        counts.update(open_counts)
    return {
        'full': {'return_pct': full_ret, 'max_drawdown': oos_dd, 'trades': oos_trades * 2, 'open_count': counts['full']},
        'train': {'return_pct': train_ret, 'max_drawdown': oos_dd, 'trades': oos_trades, 'open_count': counts['train']},
        'oos': {'return_pct': oos_ret, 'max_drawdown': oos_dd, 'trades': oos_trades, 'open_count': counts['oos']},
        'stress': {'return_pct': stress_ret, 'max_drawdown': oos_dd, 'trades': oos_trades, 'open_count': counts['stress']},
    }


class FusionGateTests(unittest.TestCase):
    def test_pass_and_purity_and_reuses_book_lab_evaluate(self):
        enhanced = _make_row(full_ret=25.0, train_ret=15.0, oos_ret=12.0, stress_ret=8.0, oos_dd=14.0, oos_trades=30)
        baseline = _make_row(full_ret=18.0, train_ret=10.0, oos_ret=11.0, stress_ret=8.0, oos_dd=14.0, oos_trades=30)
        snap_e, snap_b = copy.deepcopy(enhanced), copy.deepcopy(baseline)

        with patch.object(book_lab, 'evaluate', wraps=book_lab.evaluate) as spy:
            ok, reason = assess(enhanced, baseline)
            spy.assert_called_once_with(enhanced)

        self.assertTrue(ok)
        self.assertIsInstance(reason, str)
        self.assertTrue(reason)
        self.assertEqual(enhanced, snap_e)
        self.assertEqual(baseline, snap_b)

    def test_control_excluded(self):
        enhanced = _make_row(oos_ret=15.0, stress_ret=10.0, oos_dd=10.0)
        baseline = _make_row(oos_ret=5.0, stress_ret=3.0, oos_dd=15.0)
        ok, reason = assess(enhanced, baseline, control=True)
        self.assertFalse(ok)
        self.assertIn('对照', reason)

    def test_book_lab_evaluate_failures_block_pass(self):
        baseline = _make_row(oos_ret=2.0, stress_ret=1.0, oos_dd=26.0)
        cases = [
            ('trades_below_30', _make_row(oos_ret=10.0, stress_ret=6.0, oos_dd=15.0, oos_trades=29)),
            ('oos_non_positive', _make_row(oos_ret=0.0, stress_ret=6.0, oos_dd=15.0)),
            ('stress_non_positive', _make_row(oos_ret=10.0, stress_ret=0.0, oos_dd=15.0)),
            ('dd_over_25', _make_row(oos_ret=10.0, stress_ret=6.0, oos_dd=25.01)),
            ('enhanced_open_pos', _make_row(oos_ret=10.0, stress_ret=6.0, oos_dd=15.0, open_counts={'train': 1})),
        ]
        for name, enhanced in cases:
            with self.subTest(case=name):
                ok, reason = assess(enhanced, baseline)
                self.assertFalse(ok)
                self.assertTrue(reason)

    def test_boundary_conditions(self):
        baseline = _make_row(oos_ret=10.0, stress_ret=6.0, oos_dd=25.0)

        # 精确边界：dd 相等 (25.0 <= 25.0)、stress 相等 (6.0 >= 6.0)、trades == 30、oos 严格更高 -> 通过
        exact_pass = _make_row(full_ret=0.01, train_ret=0.01, oos_ret=10.01, stress_ret=6.0, oos_dd=25.0, oos_trades=30)
        ok, _ = assess(exact_pass, baseline)
        self.assertTrue(ok)

        # 边界不通过项
        fail_cases = [
            ('full_zero', _make_row(full_ret=0.0, oos_ret=11.0, stress_ret=6.0, oos_dd=15.0), baseline),
            ('full_negative', _make_row(full_ret=-0.1, oos_ret=11.0, stress_ret=6.0, oos_dd=15.0), baseline),
            ('train_zero', _make_row(train_ret=0.0, oos_ret=11.0, stress_ret=6.0, oos_dd=15.0), baseline),
            ('train_negative', _make_row(train_ret=-1.0, oos_ret=11.0, stress_ret=6.0, oos_dd=15.0), baseline),
            ('oos_equal_baseline', _make_row(oos_ret=10.0, stress_ret=7.0, oos_dd=15.0), baseline),
            ('oos_below_baseline', _make_row(oos_ret=9.99, stress_ret=7.0, oos_dd=15.0), baseline),
            ('dd_higher_than_baseline', _make_row(oos_ret=12.0, stress_ret=7.0, oos_dd=15.01), _make_row(oos_ret=10.0, stress_ret=6.0, oos_dd=15.0)),
            ('stress_below_baseline', _make_row(oos_ret=12.0, stress_ret=5.99, oos_dd=15.0), baseline),
        ]
        for name, enhanced, base in fail_cases:
            with self.subTest(case=name):
                ok, reason = assess(enhanced, base)
                self.assertFalse(ok)
                self.assertTrue(reason)

    def test_baseline_open_count_any_window_fails(self):
        enhanced = _make_row(oos_ret=15.0, stress_ret=10.0, oos_dd=10.0)
        for w in WINDOWS:
            with self.subTest(window=w):
                baseline = _make_row(oos_ret=5.0, stress_ret=3.0, oos_dd=15.0, open_counts={w: 1})
                ok, reason = assess(enhanced, baseline)
                self.assertFalse(ok)
                self.assertIn('基线存在未平仓', reason)

    def test_none_non_finite_and_invalid_types_fail_conservatively(self):
        good_e = _make_row(oos_ret=15.0, stress_ret=10.0, oos_dd=10.0)
        good_b = _make_row(oos_ret=5.0, stress_ret=3.0, oos_dd=15.0)

        bad_values = [None, float('nan'), float('inf'), float('-inf'), True, '10']
        for val in bad_values:
            for target_side, window, field in [
                ('enhanced', 'full', 'return_pct'),
                ('enhanced', 'train', 'return_pct'),
                ('enhanced', 'oos', 'return_pct'),
                ('enhanced', 'oos', 'max_drawdown'),
                ('enhanced', 'oos', 'trades'),
                ('enhanced', 'stress', 'return_pct'),
                ('enhanced', 'full', 'open_count'),
                ('baseline', 'oos', 'return_pct'),
                ('baseline', 'oos', 'max_drawdown'),
                ('baseline', 'stress', 'return_pct'),
                ('baseline', 'stress', 'open_count'),
            ]:
                with self.subTest(side=target_side, window=window, field=field, val=val):
                    e = copy.deepcopy(good_e)
                    b = copy.deepcopy(good_b)
                    (e if target_side == 'enhanced' else b)[window][field] = val
                    ok, reason = assess(e, b)
                    self.assertFalse(ok)
                    self.assertIsInstance(reason, str)
                    self.assertTrue(reason)

        # 顶层缺失或非 dict
        for e, b in [(None, good_b), (good_e, None), ({}, good_b), (good_e, {})]:
            ok, reason = assess(e, b)
            self.assertFalse(ok)
            self.assertTrue(reason)

        # 负 open_count 或负 trades
        for mutate in [
            lambda e, b: e['oos'].__setitem__('trades', -1),
            lambda e, b: e['full'].__setitem__('open_count', -1),
            lambda e, b: b['oos'].__setitem__('open_count', -1),
        ]:
            e, b = copy.deepcopy(good_e), copy.deepcopy(good_b)
            mutate(e, b)
            ok, reason = assess(e, b)
            self.assertFalse(ok)
            self.assertTrue(reason)


if __name__ == '__main__':
    unittest.main()
