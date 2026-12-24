"""dashboard/portfolio_opt.py 单元测试。"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import numpy as np

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import portfolio_opt  # noqa: E402
from portfolio_opt import optimize_codes_with_cli, optimize_hrp  # noqa: E402


def _assert_no_nan_or_inf(obj: object) -> None:
    if isinstance(obj, float):
        assert math.isfinite(obj), f"发现非有限浮点数: {obj}"
    elif isinstance(obj, dict):
        for v in obj.values():
            _assert_no_nan_or_inf(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_nan_or_inf(item)


class TestPortfolioOpt(unittest.TestCase):
    def test_low_vol_asset_gets_higher_weight_and_reduces_vol(self) -> None:
        rng = np.random.default_rng(42)
        n = 120
        returns_by_code = {
            "511010.SH": (rng.normal(0.0, 0.002, n)).tolist(),   # 低波动国债 ETF
            "600036.SH": (rng.normal(0.0, 0.012, n)).tolist(),   # 中波动银行
            "300750.SZ": (rng.normal(0.0, 0.032, n)).tolist(),   # 高波动成长
            "002594.SZ": (rng.normal(0.0, 0.028, n)).tolist(),   # 高波动新能源
        }
        prices = {
            "511010.SH": 110.0,
            "600036.SH": 35.0,
            "300750.SZ": 210.0,
            "002594.SZ": 250.0,
        }
        res = optimize_hrp(returns_by_code, prices=prices, total_budget=100000.0, max_weight=0.60)
        _assert_no_nan_or_inf(res)
        self.assertIn(res["engine"], ("skfolio", "numpy-hrp"))

        weights = {row["thscode"]: row["weight_pct"] for row in res["allocations"]}
        self.assertGreater(weights["511010.SH"], weights["600036.SH"])
        self.assertGreater(weights["600036.SH"], weights["300750.SZ"])
        self.assertAlmostEqual(sum(weights.values()), 100.0, delta=0.05)

        self.assertIsNotNone(res["portfolio_vol_pct"])
        self.assertIsNotNone(res["equal_weight_vol_pct"])
        self.assertLess(res["portfolio_vol_pct"], res["equal_weight_vol_pct"])
        self.assertGreater(res["vol_reduction_pct"], 0.0)

    def test_max_weight_cap_enforced_and_weights_sum_to_100(self) -> None:
        rng = np.random.default_rng(7)
        n = 90
        returns_by_code = {
            "AAA.SH": rng.normal(0.0, 0.001, n).tolist(),  # 极低波动，无上限时会拿走绝大部分仓位
            "BBB.SH": rng.normal(0.0, 0.025, n).tolist(),
            "CCC.SZ": rng.normal(0.0, 0.030, n).tolist(),
            "DDD.SZ": rng.normal(0.0, 0.035, n).tolist(),
            "EEE.SH": rng.normal(0.0, 0.040, n).tolist(),
        }
        res = optimize_hrp(returns_by_code, total_budget=50000.0, max_weight=0.25)
        _assert_no_nan_or_inf(res)
        self.assertAlmostEqual(res["max_weight"], 0.25, places=4)
        total_pct = sum(row["weight_pct"] for row in res["allocations"])
        self.assertAlmostEqual(total_pct, 100.0, delta=0.05)
        for row in res["allocations"]:
            self.assertLessEqual(row["weight_pct"], 25.0 + 1e-6)

    def test_infeasible_max_weight_relaxes_gracefully(self) -> None:
        rng = np.random.default_rng(1)
        returns_by_code = {
            "600519.SH": rng.normal(0.0, 0.015, 60).tolist(),
            "000001.SZ": rng.normal(0.0, 0.020, 60).tolist(),
            "300059.SZ": rng.normal(0.0, 0.030, 60).tolist(),
        }
        # 3 只标的无法同时满足 0.25 上限且权重和为 100%
        res = optimize_hrp(returns_by_code, total_budget=30000.0, max_weight=0.25)
        _assert_no_nan_or_inf(res)
        self.assertAlmostEqual(res["max_weight"], 1.0 / 3.0, delta=1e-3)
        total_pct = sum(row["weight_pct"] for row in res["allocations"])
        self.assertAlmostEqual(total_pct, 100.0, delta=0.05)
        self.assertIn("放宽", res["note"])

    def test_100_share_lot_rounding(self) -> None:
        returns_by_code = {
            "600000.SH": [0.01, -0.01, 0.01, -0.01, 0.01, -0.01] * 5,
            "600001.SH": [-0.01, 0.01, -0.01, 0.01, -0.01, 0.01] * 5,
            "600002.SH": [0.01, 0.01, -0.01, -0.01, 0.01, -0.01] * 5,
            "600003.SH": [-0.01, -0.01, 0.01, 0.01, -0.01, 0.01] * 5,
        }
        prices = {
            "600000.SH": 12.34,   # 预算 5000 -> 405.19 股 -> 向下取整 400 股 -> 4936.0
            "600001.SH": 60.00,   # 预算 5000 -> 83.33 股 -> 不足 1 手 -> 0 股 -> 0.0
            "600002.SH": 25.00,   # 预算 5000 -> 200 股 -> 5000.0
            "600003.SH": 0.0,     # 非法价格 -> 0 股 -> 0.0
        }
        res = optimize_hrp(returns_by_code, prices=prices, total_budget=20000.0, max_weight=0.25, lot_size=100)
        _assert_no_nan_or_inf(res)
        by_code = {row["thscode"]: row for row in res["allocations"]}
        for row in res["allocations"]:
            self.assertEqual(row["suggested_shares"] % 100, 0)
            self.assertLessEqual(row["est_cost"], row["target_amount"] + 1e-6)
        self.assertEqual(by_code["600000.SH"]["suggested_shares"], 400)
        self.assertAlmostEqual(by_code["600000.SH"]["est_cost"], 4936.0, places=2)
        self.assertEqual(by_code["600001.SH"]["suggested_shares"], 0)
        self.assertEqual(by_code["600001.SH"]["est_cost"], 0.0)
        self.assertEqual(by_code["600002.SH"]["suggested_shares"], 200)
        self.assertAlmostEqual(by_code["600002.SH"]["est_cost"], 5000.0, places=2)
        self.assertEqual(by_code["600003.SH"]["suggested_shares"], 0)

    def test_degenerate_inputs_never_raise_or_nan(self) -> None:
        # 1. 空输入
        res_empty = optimize_hrp({})
        _assert_no_nan_or_inf(res_empty)
        self.assertEqual(res_empty["allocations"], [])

        # 2. 单只标的
        res_one = optimize_hrp(
            {"600519.SH": [0.01, -0.02, 0.015, 0.0]},
            prices={"600519.SH": 1500.0},
            total_budget=20000.0,
            max_weight=0.25,
        )
        _assert_no_nan_or_inf(res_one)
        self.assertEqual(len(res_one["allocations"]), 1)
        self.assertAlmostEqual(res_one["allocations"][0]["weight_pct"], 100.0, places=2)
        self.assertIsNotNone(res_one["portfolio_vol_pct"])

        # 3. 含 NaN/Inf/None、零波动恒定序列、完全相关序列、极短与缺失序列
        res_messy = optimize_hrp(
            {
                "ZERO.SH": [0.0] * 30,
                "DUP1.SH": [0.01, -0.01] * 15,
                "DUP2.SH": [0.01, -0.01] * 15,
                "MISS.SZ": [float("nan"), float("inf"), None, "bad"],  # type: ignore[list-item]
            },
            prices={"ZERO.SH": 10.0, "DUP1.SH": 20.0},
            total_budget=float("nan"),
            max_weight=0.40,
        )
        _assert_no_nan_or_inf(res_messy)
        self.assertEqual(res_messy["total_budget"], 0.0)
        self.assertAlmostEqual(sum(r["weight_pct"] for r in res_messy["allocations"]), 100.0, delta=0.05)

        # 4. 所有序列均不足 2 个点 -> 等权兜底
        res_short = optimize_hrp({"A.SH": [0.01], "B.SZ": [], "C.SZ": [float("nan")]})
        _assert_no_nan_or_inf(res_short)
        for row in res_short["allocations"]:
            self.assertAlmostEqual(row["weight_pct"], 33.33, delta=0.02)
        self.assertIn("等权", res_short["note"])

    def test_quasi_diag_and_correlation_cluster_structure(self) -> None:
        # 两组强相关资产（组内 rho≈1，组间独立）应被聚到相邻位置，
        # 且单只独立高波动资产仍获得合理的分散化权重。
        rng = np.random.default_rng(123)
        n = 150
        f1 = rng.normal(0.0, 0.015, n)
        f2 = rng.normal(0.0, 0.015, n)
        returns_by_code = {
            "G1A.SH": (f1 + rng.normal(0.0, 0.001, n)).tolist(),
            "G2.SZ": f2.tolist(),
            "G1B.SH": (f1 + rng.normal(0.0, 0.001, n)).tolist(),
        }
        res = optimize_hrp(returns_by_code, max_weight=1.0)
        _assert_no_nan_or_inf(res)
        w = {row["thscode"]: row["weight_pct"] for row in res["allocations"]}
        # G2 单独成簇，应拿约 50% 权重；G1A 与 G1B 共享另一簇，各约 25%
        self.assertGreater(w["G2.SZ"], 40.0)
        self.assertAlmostEqual(w["G1A.SH"], w["G1B.SH"], delta=5.0)
        self.assertAlmostEqual(sum(w.values()), 100.0, delta=0.05)

    def test_skfolio_engine_used_when_installed(self) -> None:
        fake_skfolio = ModuleType("skfolio")
        fake_opt = ModuleType("skfolio.optimization")

        class FakeHRP:
            def __init__(self, max_weights=None):
                self.max_weights = max_weights
                self.weights_ = None

            def fit(self, x):
                n_assets = x.shape[1]
                self.weights_ = np.full(n_assets, 1.0 / n_assets)
                return self

        fake_opt.HierarchicalRiskParity = FakeHRP  # type: ignore[attr-defined]
        fake_skfolio.optimization = fake_opt  # type: ignore[attr-defined]

        returns_by_code = {
            "600000.SH": [0.01, -0.01, 0.02, -0.015, 0.005] * 4,
            "600036.SH": [0.005, -0.005, 0.01, -0.008, 0.004] * 4,
            "000001.SZ": [0.02, -0.02, 0.01, -0.03, 0.015] * 4,
        }
        with patch.dict(sys.modules, {"skfolio": fake_skfolio, "skfolio.optimization": fake_opt}):
            res = optimize_hrp(returns_by_code, max_weight=0.5)
        _assert_no_nan_or_inf(res)
        self.assertEqual(res["engine"], "skfolio")
        self.assertAlmostEqual(sum(r["weight_pct"] for r in res["allocations"]), 100.0, delta=0.05)

    def test_optimize_codes_with_cli_parallel_and_etf_routing(self) -> None:
        recorded_cmds: list[list[str]] = []

        def fake_cli(args, ttl=300):
            recorded_cmds.append(list(args))
            code = args[args.index("--thscode") + 1]
            if code == "510300.SH":
                # ETF：低波动
                closes = [4.0 * (1.002 if i % 2 == 0 else 0.999) for i in range(40)]
            elif code == "600519.SH":
                # 股票：中波动
                closes = [1500.0 * (1.015 if i % 2 == 0 else 0.99) for i in range(40)]
            elif code == "FAIL.SZ":
                raise RuntimeError("模拟 CLI 超时")
            else:
                # 股票：高波动
                closes = [20.0 * (1.04 if i % 2 == 0 else 0.97) for i in range(40)]
            items = [{"date_ms": (1700000000 + i * 86400) * 1000, "close": c} for i, c in enumerate(closes)]
            return {"item": items}

        res = optimize_codes_with_cli(
            ["510300.SH", "600519.SH", "300750.SZ", "FAIL.SZ", "510300.SH"],
            cli=fake_cli,
            names={"510300.SH": "沪深300ETF", "600519.SH": "贵州茅台"},
            total_budget=50000.0,
            max_weight=0.50,
        )
        _assert_no_nan_or_inf(res)

        # 验证去重及 ETF / 股票路由正确
        self.assertEqual(len(recorded_cmds), 4)
        by_target = {cmd[cmd.index("--thscode") + 1]: cmd for cmd in recorded_cmds}
        self.assertEqual(by_target["510300.SH"][:2], ["fund", "history"])
        self.assertEqual(by_target["600519.SH"][:2], ["market", "history"])
        self.assertIn("--adjust", by_target["600519.SH"])

        # 验证名称透传、权重合计、失败降级提示
        by_code = {row["thscode"]: row for row in res["allocations"]}
        self.assertEqual(by_code["510300.SH"]["name"], "沪深300ETF")
        self.assertEqual(by_code["600519.SH"]["name"], "贵州茅台")
        self.assertGreater(by_code["510300.SH"]["weight_pct"], by_code["300750.SZ"]["weight_pct"])
        self.assertAlmostEqual(sum(r["weight_pct"] for r in res["allocations"]), 100.0, delta=0.05)
        self.assertIn("拉取失败", res["note"])
        # 验证未传入 prices 时自动用最新收盘价换算股数
        self.assertGreater(by_code["510300.SH"]["suggested_shares"], 0)


if __name__ == "__main__":
    unittest.main()
