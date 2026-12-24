import unittest
from types import SimpleNamespace

import numpy as np

from dashboard import book_extra, book_signals as signals, book_lab as lab


class TestBookLab(unittest.TestCase):
    def test_books_and_no_lookahead(self):
        self.assertEqual({k[:2] for k in lab.RULES}, {f'{i:02}' for i in range(23)})
        rng = np.random.default_rng(41)
        c = rng.uniform(8, 11, 400)
        o = rng.uniform(8, 11, 400)
        values = [o, np.maximum(o,c)+.2, np.minimum(o,c)-.2, c, rng.uniform(1,100,400)]
        full = signals.masks(*values)
        self.assertEqual(set(full),set(signals.RULES))
        extra = book_extra.masks(*values,full)
        self.assertEqual(set(extra),set(book_extra.RULES))
        full.update(extra)
        for end in (60,155,251,269,378):
            partial = signals.masks(*(a[:end] for a in values))
            partial.update(book_extra.masks(*(a[:end] for a in values),partial))
            for k in full:
                np.testing.assert_array_equal(full[k][:end],partial[k],err_msg=k)

    def test_warmup(self):
        c = np.arange(300.,0.,-1)
        masks = signals.masks(c,c,c,c,c)
        self.assertFalse(masks['14a'][:250].any())
        self.assertTrue(masks['14a'][250])
        self.assertFalse(masks['00a'][:154].any())

    def test_controls(self):
        pool = SimpleNamespace(at=lambda d,c:'测试')
        rows = [(10,'600000.SH',9.99,.02,-.08,9.7)]
        def orders(k):
            return lab.orders(k,rows,pool,1)
        for key in ('12a','13a','16a'):
            self.assertFalse(orders(key))
        self.assertEqual(orders('15a')[0]['stop'],9.7)
        self.assertEqual(orders('19a')[0]['target'],11.8)
        self.assertEqual(orders('10a')[0]['entry'],10)

    def test_fail_closed(self):
        row = {w:dict(trades=30,return_pct=1,max_drawdown=25,open_count=0)
               for w,_,_ in lab.WINDOWS}
        self.assertTrue(lab.evaluate(row)[0])
        row['stress']['return_pct'] = 0
        self.assertFalse(lab.evaluate(row)[0])
        row['stress']['return_pct'] = 2
        row['oos']['open_count'] = 1
        self.assertFalse(lab.evaluate(row)[0])
