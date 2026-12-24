"""skfolio 兼容的分层风险平价（HRP）组合优化模块。

当环境已安装 ``skfolio`` 时优先调用 ``skfolio.optimization.HierarchicalRiskParity``；
否则自动无缝降级到精确的纯 NumPy Marcos López de Prado HRP 实现：
1. 相关系数距离矩阵：d(i, j) = sqrt(0.5 * (1 - rho_{i,j}))
2. 单链接层次聚类（Single-Linkage Clustering）
3. 准对角化重排（Quasi-Diagonalization）
4. 递归二分逆方差配权（Recursive Bisection）
5. 单票权重上限投影（Capped Simplex Projection）

所有数值输出均保证不含 NaN / Inf，并支持 A 股 100 股整数手向下取整。
"""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

import numpy as np

SH_TZ = timezone(timedelta(hours=8))
TRADING_DAYS_PER_YEAR = 252
_EPS = 1e-12
_VAR_FLOOR = 1e-12
_PREFERRED_CORE_OBS = 10


def _to_finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _safe_round(val: float | None, ndigits: int = 2) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    rounded = round(num, ndigits)
    return 0.0 if rounded == 0.0 else rounded


def _is_etf_code(code: str) -> bool:
    """判断是否为上交所/深交所场内 ETF 或 LOF 代码（与 server.py 规则一致）。"""
    if "." not in code:
        return False
    digits, exch = code.split(".", 1)
    if exch == "SH" and digits.startswith("5"):
        return True
    if exch == "SZ" and digits.startswith(("15", "16", "18")):
        return True
    return False


def _clean_returns_list(raw: Any) -> list[float]:
    if raw is None or isinstance(raw, (str, bytes)):
        return []
    if not isinstance(raw, Sequence) and not isinstance(raw, np.ndarray):
        try:
            raw = list(raw)
        except TypeError:
            return []
    out: list[float] = []
    for item in raw:
        val = _to_finite_float(item)
        if val is not None:
            out.append(val)
    return out


def _single_linkage_matrix(dist: np.ndarray) -> np.ndarray:
    """纯 NumPy 实现精确单链接层次聚类，返回 (n-1, 4) linkage 矩阵。"""
    n = dist.shape[0]
    if n <= 1:
        return np.zeros((0, 4), dtype=np.float64)

    # 使用字典维护活跃簇之间的最小距离，保证与 scipy single-linkage 一致
    size: dict[int, int] = {i: 1 for i in range(n)}
    active: list[int] = list(range(n))
    cur_dist: dict[tuple[int, int], float] = {}
    for i in range(n):
        for j in range(i + 1, n):
            d = float(dist[i, j])
            cur_dist[(i, j)] = d if math.isfinite(d) and d >= 0.0 else 0.0

    link = np.zeros((n - 1, 4), dtype=np.float64)
    for step in range(n - 1):
        best_pair = (active[0], active[1])
        best_d = math.inf
        num_active = len(active)
        for ii in range(num_active):
            a = active[ii]
            for jj in range(ii + 1, num_active):
                b = active[jj]
                key = (a, b) if a < b else (b, a)
                d = cur_dist[key]
                if d < best_d:
                    best_d = d
                    best_pair = (a, b)

        a, b = best_pair
        new_id = n + step
        new_size = size[a] + size[b]
        link[step, 0] = a
        link[step, 1] = b
        link[step, 2] = 0.0 if not math.isfinite(best_d) else max(0.0, best_d)
        link[step, 3] = new_size
        size[new_id] = new_size

        remaining = [c for c in active if c != a and c != b]
        for c in remaining:
            ka = (a, c) if a < c else (c, a)
            kb = (b, c) if b < c else (c, b)
            d_min = min(cur_dist[ka], cur_dist[kb])
            cur_dist[(c, new_id) if c < new_id else (new_id, c)] = d_min

        active = remaining
        active.append(new_id)

    return link


def _quasi_diagonalize(link: np.ndarray, n: int) -> list[int]:
    """根据 linkage 矩阵进行迭代式准对角化叶节点重排。"""
    if n <= 1:
        return list(range(n))
    sort_ix = [int(link[-1, 0]), int(link[-1, 1])]
    while any(idx >= n for idx in sort_ix):
        expanded: list[int] = []
        for idx in sort_ix:
            if idx >= n:
                row = link[idx - n]
                expanded.append(int(row[0]))
                expanded.append(int(row[1]))
            else:
                expanded.append(idx)
        sort_ix = expanded
    return sort_ix


def _cluster_variance(cov: np.ndarray, indices: list[int]) -> float:
    """计算子簇按簇内逆方差加权后的组合方差。"""
    sub_cov = cov[np.ix_(indices, indices)]
    diag = np.maximum(np.diag(sub_cov), _VAR_FLOOR)
    inv_diag = 1.0 / diag
    inv_sum = float(np.sum(inv_diag))
    if not math.isfinite(inv_sum) or inv_sum <= _EPS:
        ivp = np.full(len(indices), 1.0 / len(indices), dtype=np.float64)
    else:
        ivp = inv_diag / inv_sum
    var = float(ivp @ sub_cov @ ivp)
    if not math.isfinite(var) or var < 0.0:
        return 0.0
    return var


def _recursive_bisection(cov: np.ndarray, sort_ix: list[int]) -> np.ndarray:
    """Marcos López de Prado 递归二分逆方差配权。"""
    n = cov.shape[0]
    weights = np.ones(n, dtype=np.float64)
    clusters: list[list[int]] = [list(sort_ix)]

    while clusters:
        next_clusters: list[list[int]] = []
        for cluster in clusters:
            if len(cluster) <= 1:
                continue
            split = len(cluster) // 2
            left = cluster[:split]
            right = cluster[split:]
            v_left = _cluster_variance(cov, left)
            v_right = _cluster_variance(cov, right)
            denom = v_left + v_right
            if denom <= _EPS or not math.isfinite(denom):
                alpha = 0.5
            else:
                alpha = 1.0 - (v_left / denom)
            alpha = float(np.clip(alpha, 0.0, 1.0))
            weights[left] *= alpha
            weights[right] *= (1.0 - alpha)
            if len(left) > 1:
                next_clusters.append(left)
            if len(right) > 1:
                next_clusters.append(right)
        clusters = next_clusters

    total = float(np.sum(weights))
    if not math.isfinite(total) or total <= _EPS:
        return np.full(n, 1.0 / n, dtype=np.float64)
    return weights / total


def _safe_cov_and_corr(returns_matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """根据 (n_obs, n_assets) 收益率矩阵计算无 NaN/Inf 的协方差与相关系数矩阵。"""
    n_obs, n_assets = returns_matrix.shape
    if n_assets == 1:
        var = float(np.var(returns_matrix[:, 0], ddof=1)) if n_obs >= 2 else 0.0
        var = 0.0 if not math.isfinite(var) or var < 0.0 else var
        return np.array([[var]], dtype=np.float64), np.array([[1.0]], dtype=np.float64)

    if n_obs < 2:
        return np.zeros((n_assets, n_assets), dtype=np.float64), np.eye(n_assets, dtype=np.float64)

    cov = np.cov(returns_matrix, rowvar=False, ddof=1)
    cov = np.atleast_2d(np.asarray(cov, dtype=np.float64))
    cov = np.where(np.isfinite(cov), cov, 0.0)
    cov = 0.5 * (cov + cov.T)
    diag_var = np.maximum(np.diag(cov), 0.0)
    np.fill_diagonal(cov, diag_var)

    stds = np.sqrt(diag_var)
    corr = np.eye(n_assets, dtype=np.float64)
    positive = stds > _EPS
    if np.any(positive):
        denom = np.outer(stds, stds)
        valid_mask = np.outer(positive, positive) & (denom > _EPS)
        corr_raw = np.zeros_like(cov)
        np.divide(cov, denom, out=corr_raw, where=valid_mask)
        corr = np.where(valid_mask, corr_raw, 0.0)
        corr = np.clip(corr, -1.0, 1.0)
        np.fill_diagonal(corr, 1.0)

    return cov, corr


def _hrp_weights_numpy(returns_matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """纯 NumPy HRP 核心入口，返回 (weights, cov)。"""
    cov, corr = _safe_cov_and_corr(returns_matrix)
    n_assets = returns_matrix.shape[1]
    if n_assets == 1:
        return np.array([1.0], dtype=np.float64), cov

    # 相关系数距离矩阵 d = sqrt(0.5 * (1 - rho))
    dist = np.sqrt(np.clip(0.5 * (1.0 - corr), 0.0, 1.0))
    np.fill_diagonal(dist, 0.0)
    dist = 0.5 * (dist + dist.T)

    link = _single_linkage_matrix(dist)
    sort_ix = _quasi_diagonalize(link, n_assets)
    weights = _recursive_bisection(cov, sort_ix)
    return weights, cov


def _try_skfolio_hrp(returns_matrix: np.ndarray, max_weight: float) -> np.ndarray | None:
    """若已安装 skfolio 则调用 HierarchicalRiskParity，否则返回 None。"""
    try:
        from skfolio.optimization import HierarchicalRiskParity  # type: ignore
    except Exception:
        return None

    try:
        try:
            model = HierarchicalRiskParity(max_weights=max_weight)
        except TypeError:
            model = HierarchicalRiskParity()
        model.fit(returns_matrix)
        weights = np.asarray(model.weights_, dtype=np.float64).reshape(-1)
        if weights.size != returns_matrix.shape[1]:
            return None
        if not np.all(np.isfinite(weights)):
            return None
        weights = np.maximum(weights, 0.0)
        total = float(np.sum(weights))
        if not math.isfinite(total) or total <= _EPS:
            return None
        return weights / total
    except Exception:
        return None


def _project_capped_simplex(weights: np.ndarray, max_weight: float) -> np.ndarray:
    """将非负权重向量按比例重新分配并投影到 {w >= 0, sum(w)=1, w_i <= max_weight}。"""
    n = weights.size
    if n == 0:
        return weights.copy()
    if n == 1:
        return np.array([1.0], dtype=np.float64)

    eff_cap = max(max_weight, 1.0 / n)
    w = np.where(np.isfinite(weights) & (weights > 0.0), weights, 0.0).astype(np.float64)
    total = float(np.sum(w))
    if not math.isfinite(total) or total <= _EPS:
        return np.full(n, 1.0 / n, dtype=np.float64)
    w = w / total

    if eff_cap >= 1.0 - _EPS:
        return w

    capped = np.zeros(n, dtype=bool)
    for _ in range(n + 2):
        over = (~capped) & (w > eff_cap + _EPS)
        if not np.any(over):
            break
        excess = float(np.sum(w[over] - eff_cap))
        w[over] = eff_cap
        capped[over] = True
        free = ~capped
        if not np.any(free):
            break
        free_sum = float(np.sum(w[free]))
        if free_sum > _EPS:
            w[free] += excess * (w[free] / free_sum)
        else:
            w[free] += excess / float(np.sum(free))

    w = np.clip(w, 0.0, eff_cap)
    residual = 1.0 - float(np.sum(w))
    if abs(residual) > _EPS:
        free_idx = np.where(w < eff_cap - _EPS)[0] if residual > 0 else np.where(w > _EPS)[0]
        if free_idx.size > 0:
            if residual > 0:
                room = eff_cap - w[free_idx]
                room_sum = float(np.sum(room))
                if room_sum > _EPS:
                    w[free_idx] += residual * (room / room_sum)
            else:
                w[free_idx] = np.maximum(0.0, w[free_idx] + residual * (w[free_idx] / float(np.sum(w[free_idx]))))
    # 最终兜底归一化并确保不越界
    total = float(np.sum(w))
    if total > _EPS and math.isfinite(total):
        w = w / total
    return w


def _portfolio_annual_vol_pct(weights: np.ndarray, cov: np.ndarray) -> float | None:
    if weights.size == 0 or cov.shape[0] != weights.size:
        return None
    var_daily = float(weights @ cov @ weights)
    if not math.isfinite(var_daily):
        return None
    var_daily = max(0.0, var_daily)
    return _safe_round(math.sqrt(var_daily * TRADING_DAYS_PER_YEAR) * 100.0, 2)


def _round_shares_and_cost(
    target_amount: float,
    price: float | None,
    lot_size: int,
) -> tuple[int, float]:
    if price is None or not math.isfinite(price) or price <= 0.0 or target_amount <= 0.0:
        return 0, 0.0
    if lot_size <= 0:
        return 0, 0.0
    if lot_size == 1:
        shares = int(math.floor(target_amount / price + 1e-12))
    else:
        lots = int(math.floor(target_amount / (price * lot_size) + 1e-12))
        shares = lots * lot_size
    shares = max(0, shares)
    est_cost = round(shares * price, 2)
    return shares, est_cost


def _normalize_prices(prices: Mapping[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not isinstance(prices, Mapping):
        return out
    for raw_code, raw_price in prices.items():
        if not isinstance(raw_code, str):
            continue
        code = raw_code.strip().upper()
        p = _to_finite_float(raw_price)
        if code and p is not None and p > 0.0:
            out[code] = p
    return out


def optimize_hrp(
    returns_by_code: Mapping[str, Sequence[Any]] | None,
    *,
    prices: Mapping[str, Any] | None = None,
    total_budget: float = 20000.0,
    max_weight: float = 0.25,
    lot_size: int = 100,
) -> dict[str, Any]:
    """执行分层风险平价（HRP）组合配权与手数换算。

    Args:
        returns_by_code: ``{thscode: [daily_return, ...]}`` 日收益率字典（小数形式，如 0.01 代表 +1%）。
        prices: 可选 ``{thscode: latest_price}`` 用于计算建议股数与预估金额。
        total_budget: 计划配置总资金（元），非法或 <=0 时按 0.0 处理。
        max_weight: 单标的权重上限（0~1）。当 ``n * max_weight < 1`` 时自动放宽为 ``1/n`` 并在 note 说明。
        lot_size: 交易手数（A 股/场内 ETF 默认 100 股）。
    """
    budget = _to_finite_float(total_budget)
    if budget is None or budget < 0.0:
        budget = 0.0
    budget = round(budget, 2)

    req_cap = _to_finite_float(max_weight)
    if req_cap is None or req_cap <= 0.0:
        req_cap = 0.25
    req_cap = min(1.0, req_cap)

    try:
        eff_lot = int(lot_size)
    except (TypeError, ValueError):
        eff_lot = 100
    if eff_lot < 0:
        eff_lot = 0

    price_map = _normalize_prices(prices)

    # 清洗代码与收益率序列，保持去重后的输入顺序
    cleaned: dict[str, list[float]] = {}
    if isinstance(returns_by_code, Mapping):
        for raw_code, raw_seq in returns_by_code.items():
            if not isinstance(raw_code, str):
                continue
            code = raw_code.strip().upper()
            if not code:
                continue
            cleaned[code] = _clean_returns_list(raw_seq)

    codes = list(cleaned.keys())
    n = len(codes)

    if n == 0:
        return {
            "engine": "numpy-hrp",
            "total_budget": budget,
            "max_weight": _safe_round(req_cap, 4),
            "portfolio_vol_pct": None,
            "equal_weight_vol_pct": None,
            "vol_reduction_pct": None,
            "allocations": [],
            "note": "未提供有效标的代码，无法执行 HRP 优化。",
        }

    eff_cap = max(req_cap, 1.0 / n)
    notes: list[str] = []
    if n == 1 and req_cap < 1.0 - _EPS:
        notes.append(f"仅 1 只标的，权重固定为 100%（无法满足单票上限 {req_cap * 100:.0f}%）。")
    elif req_cap * n < 1.0 - _EPS:
        notes.append(
            f"标的数量为 {n}，单票上限 {req_cap * 100:.0f}% 无法使权重合计 100%，已自动放宽至 {eff_cap * 100:.1f}%。"
        )

    # 计算每个标的独立的年化波动率（至少需要 2 个有效收益率）
    ann_vol_by_code: dict[str, float | None] = {}
    for code in codes:
        seq = cleaned[code]
        if len(seq) >= 2:
            s = float(np.std(np.asarray(seq, dtype=np.float64), ddof=1))
            if math.isfinite(s):
                ann_vol_by_code[code] = _safe_round(max(0.0, s) * math.sqrt(TRADING_DAYS_PER_YEAR) * 100.0, 2)
            else:
                ann_vol_by_code[code] = None
        else:
            ann_vol_by_code[code] = None

    engine = "numpy-hrp"
    portfolio_vol_pct: float | None = None
    equal_weight_vol_pct: float | None = None
    vol_reduction_pct: float | None = None

    if n == 1:
        only_code = codes[0]
        raw_weights = np.array([1.0], dtype=np.float64)
        portfolio_vol_pct = ann_vol_by_code[only_code]
        equal_weight_vol_pct = ann_vol_by_code[only_code]
        vol_reduction_pct = 0.0 if portfolio_vol_pct is not None else None
        if portfolio_vol_pct is None:
            notes.append("样本不足 2 个交易日，暂无法计算年化波动率。")
    else:
        # 优先选取至少有 10 个交易日的标的构建核心协方差矩阵，避免极短序列拖累全部历史
        long_codes = [c for c in codes if len(cleaned[c]) >= _PREFERRED_CORE_OBS]
        usable_codes = [c for c in codes if len(cleaned[c]) >= 2]
        core_codes = long_codes if len(long_codes) >= 2 else usable_codes

        if len(core_codes) >= 2:
            common_len = min(len(cleaned[c]) for c in core_codes)
            matrix = np.column_stack(
                [np.asarray(cleaned[c][-common_len:], dtype=np.float64) for c in core_codes]
            )
            missing_codes = [c for c in codes if c not in core_codes]

            sk_w = _try_skfolio_hrp(matrix, eff_cap)
            _, core_cov = _safe_cov_and_corr(matrix)
            if sk_w is not None:
                engine = "skfolio"
                core_w = sk_w
            else:
                engine = "numpy-hrp"
                core_w, core_cov = _hrp_weights_numpy(matrix)

            # 将核心 HRP 权重合并回全量标的（缺失/极短序列按等权兜底份额分配）
            weight_map: dict[str, float] = {}
            if missing_codes:
                missing_share = len(missing_codes) / n
                core_share = 1.0 - missing_share
                for c, w in zip(core_codes, core_w):
                    weight_map[c] = float(w) * core_share
                for c in missing_codes:
                    weight_map[c] = 1.0 / n
                notes.append(
                    f"{len(missing_codes)} 只标的历史收益率过短，已按等权份额兜底（核心 {len(core_codes)} 只对齐 {common_len} 个交易日）。"
                )
            else:
                for c, w in zip(core_codes, core_w):
                    weight_map[c] = float(w)
                notes.append(f"基于 {common_len} 个对齐交易日的日收益率完成 HRP 聚类配权。")

            raw_weights = np.asarray([weight_map[c] for c in codes], dtype=np.float64)
            raw_weights = _project_capped_simplex(raw_weights, eff_cap)

            # 计算组合波动率与等权基准波动率（基于核心协方差矩阵）
            if not missing_codes:
                ew_w = np.full(len(core_codes), 1.0 / len(core_codes), dtype=np.float64)
                portfolio_vol_pct = _portfolio_annual_vol_pct(raw_weights, core_cov)
                equal_weight_vol_pct = _portfolio_annual_vol_pct(ew_w, core_cov)
            else:
                core_final = np.asarray([raw_weights[codes.index(c)] for c in core_codes], dtype=np.float64)
                core_final_sum = float(np.sum(core_final))
                if core_final_sum > _EPS:
                    core_final_norm = core_final / core_final_sum
                    ew_w = np.full(len(core_codes), 1.0 / len(core_codes), dtype=np.float64)
                    portfolio_vol_pct = _portfolio_annual_vol_pct(core_final_norm, core_cov)
                    equal_weight_vol_pct = _portfolio_annual_vol_pct(ew_w, core_cov)

            if (
                portfolio_vol_pct is not None
                and equal_weight_vol_pct is not None
                and equal_weight_vol_pct > _EPS
            ):
                vol_reduction_pct = _safe_round(
                    (equal_weight_vol_pct - portfolio_vol_pct) / equal_weight_vol_pct * 100.0, 2
                )
            elif portfolio_vol_pct is not None and equal_weight_vol_pct is not None:
                vol_reduction_pct = 0.0
        else:
            # 全部标的均不足以构建协方差矩阵：降级为等权兜底
            raw_weights = np.full(n, 1.0 / n, dtype=np.float64)
            raw_weights = _project_capped_simplex(raw_weights, eff_cap)
            notes.append("有效历史收益率不足（少于 2 只标的具备 >=2 个交易日数据），已降级为等权分配。")

    # 构建分配明细，按权重降序、代码升序排列
    allocations: list[dict[str, Any]] = []
    for code, w in zip(codes, raw_weights):
        weight_f = float(w) if math.isfinite(w) else 0.0
        target_amount = round(budget * weight_f, 2)
        shares, est_cost = _round_shares_and_cost(target_amount, price_map.get(code), eff_lot)
        allocations.append(
            {
                "thscode": code,
                "weight_pct": _safe_round(weight_f * 100.0, 2) or 0.0,
                "target_amount": target_amount,
                "suggested_shares": shares,
                "est_cost": est_cost,
                "annualized_vol_pct": ann_vol_by_code[code],
            }
        )

    allocations.sort(key=lambda row: (-row["weight_pct"], row["thscode"]))

    # 将四舍五入后的 weight_pct 尾差尽量吸收（不越过上限）
    if n >= 1:
        cap_pct = round(eff_cap * 100.0, 2)
        total_pct = round(sum(row["weight_pct"] for row in allocations), 2)
        diff_pct = round(100.0 - total_pct, 2)
        if abs(diff_pct) > 0.0 and abs(diff_pct) <= 0.15:
            for row in allocations:
                candidate = round(row["weight_pct"] + diff_pct, 2)
                if 0.0 <= candidate <= cap_pct + 1e-9:
                    row["weight_pct"] = candidate
                    break

    return {
        "engine": engine,
        "total_budget": budget,
        "max_weight": _safe_round(eff_cap, 4),
        "portfolio_vol_pct": portfolio_vol_pct,
        "equal_weight_vol_pct": equal_weight_vol_pct,
        "vol_reduction_pct": vol_reduction_pct,
        "allocations": allocations,
        "note": " ".join(notes),
    }


def _call_cli(cli: Any, args: list[str], ttl: int = 300) -> Any:
    if cli is None:
        return None
    if callable(cli):
        try:
            return cli(args, ttl)
        except TypeError:
            return cli(args)
    if hasattr(cli, "run_json") and callable(cli.run_json):
        return cli.run_json(args)
    return None


def _parse_bar_date_key(row: Mapping[str, Any]) -> str | None:
    raw_date = row.get("date")
    if isinstance(raw_date, str) and len(raw_date.strip()) >= 10:
        cand = raw_date.strip().replace("/", "-")[:10]
        try:
            return date.fromisoformat(cand).isoformat()
        except ValueError:
            pass
    raw_ms = _to_finite_float(row.get("date_ms"))
    if raw_ms is not None and raw_ms > 0:
        try:
            sec = raw_ms / 1000.0 if raw_ms >= 1e11 else raw_ms
            return datetime.fromtimestamp(sec, tz=SH_TZ).date().isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    raw_time = row.get("time")
    if isinstance(raw_time, str) and len(raw_time.strip()) >= 10:
        cand = raw_time.strip().replace("/", "-")[:10]
        try:
            return date.fromisoformat(cand).isoformat()
        except ValueError:
            pass
    return None


def _extract_returns_and_last_close(data: Any, days: int) -> tuple[list[float], float | None]:
    rows: Any = None
    if isinstance(data, Mapping):
        if isinstance(data.get("item"), list):
            rows = data["item"]
        elif isinstance(data.get("items"), list):
            rows = data["items"]
    elif isinstance(data, list):
        rows = data
    if not isinstance(rows, list) or not rows:
        return [], None

    by_date: dict[str, float] = {}
    fallback_closes: list[float] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        close: float | None = None
        for key in ("close", "close_price", "nav"):
            if key in row:
                val = _to_finite_float(row.get(key))
                if val is not None and val > 0.0:
                    close = val
                    break
        if close is None:
            continue
        d_key = _parse_bar_date_key(row)
        if d_key is not None:
            by_date[d_key] = close
        else:
            fallback_closes.append(close)

    closes = [by_date[d] for d in sorted(by_date.keys())] if by_date else fallback_closes
    if not closes:
        return [], None

    # 最多保留 days + 1 根 K 线，以得到最多 days 个日收益率
    if days > 0 and len(closes) > days + 1:
        closes = closes[-(days + 1) :]

    last_close = closes[-1]
    returns: list[float] = []
    for prev_c, cur_c in zip(closes[:-1], closes[1:]):
        if prev_c > 0.0 and cur_c > 0.0:
            r = cur_c / prev_c - 1.0
            if math.isfinite(r):
                returns.append(r)
    return returns, last_close


def optimize_codes_with_cli(
    codes: Sequence[str] | None,
    *,
    cli: Any = None,
    names: Mapping[str, str] | None = None,
    prices: Mapping[str, Any] | None = None,
    total_budget: float = 20000.0,
    max_weight: float = 0.25,
    lot_size: int = 100,
    days: int = 90,
) -> dict[str, Any]:
    """并行通过 CLI 拉取近 ``days`` 个交易日历史 K 线并调用 ``optimize_hrp``。"""
    clean_codes: list[str] = []
    seen: set[str] = set()
    if codes and not isinstance(codes, (str, bytes)):
        for raw in codes:
            if not isinstance(raw, str):
                continue
            code = raw.strip().upper()
            if code and code not in seen:
                seen.add(code)
                clean_codes.append(code)

    if not clean_codes:
        return optimize_hrp(
            {},
            prices=prices,
            total_budget=total_budget,
            max_weight=max_weight,
            lot_size=lot_size,
        )

    safe_days = max(10, min(500, int(days))) if isinstance(days, (int, float)) else 90
    end_ms = ((int(time.time()) // 300) + 1) * 300 * 1000
    start_ms = end_ms - int((safe_days * 1.65 + 15) * 86400 * 1000)

    returns_by_code: dict[str, list[float]] = {c: [] for c in clean_codes}
    merged_prices = _normalize_prices(prices)
    fetch_errors: list[str] = []

    def _fetch_one(code: str) -> tuple[str, list[float], float | None, bool]:
        if cli is None:
            return code, [], None, False
        if _is_etf_code(code):
            args = [
                "fund",
                "history",
                "--thscode",
                code,
                "--start-ms",
                str(start_ms),
                "--end-ms",
                str(end_ms),
            ]
        else:
            args = [
                "market",
                "history",
                "--thscode",
                code,
                "--start-ms",
                str(start_ms),
                "--end-ms",
                str(end_ms),
                "--adjust",
                "forward",
            ]
        try:
            data = _call_cli(cli, args, 300)
        except Exception:
            return code, [], None, True
        rets, last_close = _extract_returns_and_last_close(data, safe_days)
        return code, rets, last_close, False

    if cli is not None:
        max_workers = min(8, max(1, len(clean_codes)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for code, rets, last_close, failed in pool.map(_fetch_one, clean_codes):
                returns_by_code[code] = rets
                if code not in merged_prices and last_close is not None and last_close > 0.0:
                    merged_prices[code] = last_close
                if failed:
                    fetch_errors.append(code)

    result = optimize_hrp(
        returns_by_code,
        prices=merged_prices,
        total_budget=total_budget,
        max_weight=max_weight,
        lot_size=lot_size,
    )

    if isinstance(names, Mapping):
        norm_names = {
            k.strip().upper(): str(v)
            for k, v in names.items()
            if isinstance(k, str) and v is not None
        }
        for row in result["allocations"]:
            if row["thscode"] in norm_names:
                row["name"] = norm_names[row["thscode"]]

    if fetch_errors:
        extra_note = f"{len(fetch_errors)} 只标的行情拉取失败，已安全降级。"
        result["note"] = f"{result['note']} {extra_note}".strip()

    return result
