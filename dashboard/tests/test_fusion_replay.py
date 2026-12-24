import unittest

import numpy as np

from dashboard.fusion_replay import overlay
from dashboard.fusion_report import robust


class TestFusionReplay(unittest.TestCase):
    def test_overlay_only_removes_existing_candidates(self):
        queue = {(1, '02b'): [(3, 'a'), (2, 'b'), (1, 'c')]}
        scores = np.array([[.5, np.nan, .499, 1.]])
        filtered = overlay(queue, list('abcd'), [1], scores)
        self.assertEqual(filtered[1, '02b'], [(3, 'a')])
        self.assertEqual(len(queue[1, '02b']), 3)

    def test_dominant_winners_block_stability(self):
        metrics = dict(first_pct=4, second_pct=1, without_top5=-10)
        row = dict(passed=True, enhanced=dict(oos=metrics))
        self.assertFalse(robust(row))
        metrics['without_top5'] = 1
        self.assertTrue(robust(row))
        row['passed'] = False
        self.assertFalse(robust(row))
