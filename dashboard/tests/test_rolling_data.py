import unittest
import numpy as np
from dashboard import rolling, rolling_data, rolling_sim, qlib_factors


class RollingTests(unittest.TestCase):
    def test_matches_original_factor_at_each_close(self):
        rng = np.random.default_rng(88)
        close = 20 + rng.random(90)
        a = np.column_stack((close-.1, close, close+.5, close-.3, 1e8*(1+rng.random(90))))
        scores, vol, breadth = rolling_data.features(a)
        fields = ("open_price","close_price","high_price","low_price","volume")
        rows = [dict(zip(fields,row),date_ms=i+1) for i,row in enumerate(a)]
        for i in range(24,len(a)):
            self.assertEqual(scores[i], qlib_factors.compute_alpha_factors(rows[:i+1])["alpha_score"])
        for full, cut in zip((scores,vol,breadth),rolling_data.features(a[:65])):
            np.testing.assert_allclose(full[:65],cut)

    def test_open_limit_never_uses_intraday_range(self):
        code = "600000.SH"
        for low in (11,10):
            result = rolling_sim.simulate([1,2],{1:[(90,code,.02)]},
                    {2:{code:(11,11,11,low,1000000,10)}},{code:"测试"},{})
            self.assertEqual(result["execution_stats"]["blocked_limit_up"],1)
            self.assertEqual(result["trade_count"],0)

    def test_holdout_disjoint_and_rolling(self):
        end = int(rolling.long_history.window("20261217",0).timestamp()*1000)
        days = [end-86400000*i for i in reversed(range(1900))]
        windows = rolling.periods(days,"20261217")
        self.assertEqual(windows[0][1],windows[1][1]+windows[2][1])
        self.assertLess(windows[1][1][-1], windows[2][1][0])
        self.assertEqual(len(windows[3:]),9)
        self.assertEqual(windows[-1][1][-1],end)
