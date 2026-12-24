import json
from pathlib import Path
import tempfile
import unittest

from dashboard.vibe_books import GROUPS, load_books

METRIC_KEYS = {'full', 'train', 'oos', 'stress', 'dd', 'trades', 'passed', 'reason'}
ROW_KEYS = {'key', 'title', 'group', 'ratio', 'volume'}


def _make_group(ret_base=1.0, dd=5.5, trades=12, passed=True, reason='通过'):
    return {
        'full': {'return_pct': ret_base + 3.0, 'max_drawdown': dd + 2.0, 'trades': trades + 10},
        'train': {'return_pct': ret_base + 1.0, 'max_drawdown': dd + 1.0, 'trades': trades + 5},
        'oos': {'return_pct': ret_base, 'max_drawdown': dd, 'trades': trades},
        'stress': {'return_pct': ret_base - 0.5, 'max_drawdown': dd + 0.5, 'trades': trades},
        'passed': passed,
        'reason': reason,
    }


def _make_report(ranking, asof='2026-12-18', revision='rev1', keys=('00a', '01a')):
    strategies = {}
    offset = 0.0 if ranking == 'ratio' else 10.0
    for idx, key in enumerate(keys):
        strategies[key] = {
            'title': f'规则定义-{key}',
            'base': None,
            'all': _make_group(offset + idx + 1.0, dd=8.0, trades=20, passed=True, reason='通过'),
            'bull': _make_group(offset + idx + 2.0, dd=6.0, trades=10, passed=True, reason='通过'),
            'bear': _make_group(offset + idx - 3.0, dd=15.0, trades=5, passed=False, reason='收益不足'),
            'neutral': _make_group(offset + idx + 0.5, dd=7.5, trades=8, passed=False, reason='存在未平仓'),
        }
    return {
        'ranking': ranking,
        'revision': revision,
        'states': {'2026-12-17': 'bull', asof: 'neutral'},
        'periods': {
            'full': ['2026-12-17', asof],
            'train': ['2026-12-17'],
            'oos': [asof],
            'stress': [asof],
        },
        'strategies': strategies,
    }


def _write_day(root: Path, day: str, ratio=None, volume=None):
    if ratio is not None:
        p = root / day / 'ratio' / 'latest.json'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(ratio, ensure_ascii=False), encoding='utf-8')
    if volume is not None:
        p = root / day / 'volume' / 'latest.json'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(volume, ensure_ascii=False), encoding='utf-8')


class VibeBooksTests(unittest.TestCase):
    def test_selects_latest_complete_same_day_and_flattens(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_day(root, '20261216', _make_report('ratio', '2026-12-16'), _make_report('volume', '2026-12-16'))
            _write_day(root, '20261217', _make_report('ratio', '2026-12-17'), _make_report('volume', '2026-12-17'))
            # 20261218 缺少 volume，应自动回退到最新同日完整的 20261217
            _write_day(root, '20261218', _make_report('ratio', '2026-12-18'), None)
            (root / 'not-a-day').mkdir()

            before = sorted(p.relative_to(root).as_posix() for p in root.rglob('*'))
            res = load_books(root)
            after = sorted(p.relative_to(root).as_posix() for p in root.rglob('*'))
            self.assertEqual(before, after)

            self.assertEqual(set(res), {'asof', 'rows'})
            self.assertEqual(res['asof'], '2026-12-17')
            self.assertEqual(len(res['rows']), 2 * len(GROUPS))

            first = res['rows'][0]
            self.assertEqual(set(first), ROW_KEYS)
            self.assertEqual(first['key'], '00a')
            self.assertEqual(first['title'], '规则定义-00a')
            self.assertEqual(first['group'], 'all')
            self.assertEqual(set(first['ratio']), METRIC_KEYS)
            self.assertEqual(set(first['volume']), METRIC_KEYS)
            self.assertEqual(first['ratio'], {
                'full': 4.0, 'train': 2.0, 'oos': 1.0, 'stress': 0.5,
                'dd': 8.0, 'trades': 20, 'passed': True, 'reason': '通过',
            })
            self.assertEqual(first['volume']['oos'], 11.0)

    def test_missing_root_or_no_complete_day_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                load_books(root / 'missing')
            with self.assertRaises(ValueError):
                load_books(root)
            _write_day(root, '20261218', _make_report('ratio'), None)
            with self.assertRaises(ValueError):
                load_books(root)

    def test_corrupted_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_day(root, '20261218', _make_report('ratio'), _make_report('volume'))
            (root / '20261218' / 'volume' / 'latest.json').write_text('{broken', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_books(root)

    def test_consistency_mismatches_raise(self):
        cases = [
            ('revision', lambda v: v.__setitem__('revision', 'rev2')),
            ('periods', lambda v: v['periods']['oos'].append('2026-12-19')),
            ('states', lambda v: v['states'].__setitem__('2026-12-18', 'bear')),
            ('strategies', lambda v: v['strategies'].pop('01a')),
            ('title', lambda v: v['strategies']['00a'].__setitem__('title', '不同定义')),
            ('ranking', lambda v: v.__setitem__('ranking', 'ratio')),
        ]
        for name, mutate in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                r = _make_report('ratio')
                v = _make_report('volume')
                mutate(v)
                _write_day(root, '20261218', r, v)
                with self.assertRaises(ValueError):
                    load_books(root)

    def test_invalid_metric_fields_raise(self):
        cases = [
            ('missing_group', lambda r: r['strategies']['00a'].pop('neutral')),
            ('missing_window', lambda r: r['strategies']['00a']['all'].pop('stress')),
            ('bool_return', lambda r: r['strategies']['00a']['all']['oos'].__setitem__('return_pct', True)),
            ('bool_trades', lambda r: r['strategies']['00a']['all']['oos'].__setitem__('trades', False)),
            ('neg_trades', lambda r: r['strategies']['00a']['all']['oos'].__setitem__('trades', -1)),
            ('non_bool_passed', lambda r: r['strategies']['00a']['all'].__setitem__('passed', 1)),
            ('non_str_reason', lambda r: r['strategies']['00a']['all'].__setitem__('reason', None)),
        ]
        for name, mutate in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                r = _make_report('ratio')
                v = _make_report('volume')
                mutate(r)
                _write_day(root, '20261218', r, v)
                with self.assertRaises(ValueError):
                    load_books(root)

    def test_real_book_lab_cache(self):
        real_root = Path(__file__).resolve().parents[1] / '.daily-picks' / 'book-lab'
        if not real_root.is_dir():
            self.skipTest('本地无 book-lab 缓存')
        res = load_books(real_root)
        self.assertEqual(res['asof'], '2026-12-18')
        self.assertEqual(len(res['rows']), 64 * 4)
        for row in res['rows']:
            self.assertEqual(set(row), ROW_KEYS)
            self.assertIn(row['group'], GROUPS)
            for side in ('ratio', 'volume'):
                self.assertEqual(set(row[side]), METRIC_KEYS)
                self.assertIsInstance(row[side]['passed'], bool)
                self.assertIsInstance(row[side]['reason'], str)
                self.assertIsInstance(row[side]['trades'], int)
                self.assertNotIsInstance(row[side]['trades'], bool)


if __name__ == '__main__':
    unittest.main()
