"""Qlib 核心量化能力轻量集成模块（仅依赖标准库 + NumPy，无未来信息）。

包含三大能力：
1. 精选 Alpha158 经典量价因子计算与合成打分 (`compute_alpha_factors`)；
2. 因子体检仪：RankIC、ICIR、正 IC 胜率与 Q1~Q5 五分层收益验证 (`evaluate_factors`)；
3. TopK-Dropout 滚动换仓组合回测 (`backtest_topk_dropout`)。
"""

from __future__ import annotations

import gzip
import json
import math
from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

if __package__:
    from . import trade_guard
else:
    import trade_guard

SH_TZ = timezone(timedelta(hours=8))
MIN_BARS = 25
LOT_SIZE = 100
COMMISSION_RATE = trade_guard.COMMISSION_RATE
MIN_COMMISSION = trade_guard.MIN_COMMISSION
STAMP_TAX_RATE = trade_guard.STAMP_TAX_RATE_CURRENT
TRANSFER_FEE_RATE = trade_guard.TRANSFER_FEE_RATE
DEFAULT_SLIPPAGE_BPS = trade_guard.DEFAULT_SLIPPAGE_BPS

FACTOR_META: tuple[dict[str, Any], ...] = (
    {"key": "roc_5", "label": "5日动量 (ROC5)", "direction": 1, "desc": "近5日收盘涨跌幅(%)，衡量短期动量"},
    {"key": "roc_20", "label": "20日趋势 (ROC20)", "direction": 1, "desc": "近20日收盘涨跌幅(%)，衡量中期趋势"},
    {"key": "ma20_bias", "label": "MA20乖离率", "direction": -1, "desc": "相对20日均线偏离度(%)，越低越防追高"},
    {"key": "vol_ratio_5_20", "label": "5/20日量比", "direction": 1, "desc": "近5日均量相对20日均量比值"},
    {"key": "corr_pv_10", "label": "10日量价相关性", "direction": 1, "desc": "近10日收盘与成交量相关系数（量价齐升为正）"},
    {"key": "vstd_ratio", "label": "波动收缩比", "direction": -1, "desc": "近5日收益波动率/20日波动率，越小越紧凑"},
    {"key": "upper_shadow_5", "label": "5日上影抛压", "direction": -1, "desc": "近5日上影线占振幅均值，越小抛压越轻"},
    {"key": "close_pos_20", "label": "20日区间位置", "direction": 1, "desc": "现价处于近20日高低点位置(0~1)"},
    {"key": "alpha_score", "label": "Alpha合成评分", "direction": 1, "desc": "综合上述量价因子的0~100分位合成评分"},
)
FACTOR_KEYS: tuple[str, ...] = tuple(item["key"] for item in FACTOR_META)
ALPHA_MODES: tuple[str, ...] = ("reversal", "momentum")
DEFAULT_MIN_PRICE = 3.0
DEFAULT_MIN_AVG_TURNOVER = 20_000_000.0


def _validate_mode(mode: str) -> str:
    m = str(mode or "reversal").strip().lower()
    if m not in ALPHA_MODES:
        raise ValueError("策略模式仅支持 reversal（低乖离反转）或 momentum（追涨动量对照）")
    return m


def _passes_universe_filter(
    name: str,
    bars: Sequence[Mapping[str, Any]],
    idx: int,
    *,
    min_price: float = DEFAULT_MIN_PRICE,
    min_avg_turnover: float = DEFAULT_MIN_AVG_TURNOVER,
) -> bool:
    """RQAlpha 风格基础标的过滤：剔除 ST/退市、低价股和低流动性标的。"""
    nm = str(name or "").upper()
    if "ST" in nm or "退" in nm:
        return False
    c = _to_finite(bars[idx].get("close_price"))
    if c is None or c < min_price:
        return False
    win = bars[max(0, idx - 4) : idx + 1]
    turnovers: list[float] = []
    for b in win:
        amt = _to_finite(b.get("amount"))
        if amt is not None and amt > 0:
            turnovers.append(amt)
            continue
        cp = _to_finite(b.get("close_price"))
        vol = _to_finite(b.get("volume"))
        if cp is not None and vol is not None and cp > 0 and vol > 0:
            turnovers.append(cp * vol)
    if not turnovers or (sum(turnovers) / len(turnovers)) < min_avg_turnover:
        return False
    return True


def _alpha_meta_for_mode(mode: str) -> tuple[str, str]:
    if mode == "momentum":
        return "Alpha合成评分（追涨动量对照）", "传统动量与放量突破合成分(0~100)"
    return "Alpha合成评分（低乖离反转）", "平滑tanh低乖离均值回归与缩量回调合成分(0~100)"


def _to_finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _ms_to_ymd(date_ms: int) -> str:
    return datetime.fromtimestamp(date_ms / 1000.0, tz=SH_TZ).strftime("%Y-%m-%d")


def _buy_fee(gross: float, trade_date_ymd: str | None = None, code: str = "") -> float:
    return trade_guard.calc_ashare_total_fee("buy", gross, trade_date_ymd=trade_date_ymd, code=code)


def _sell_fee(gross: float, trade_date_ymd: str | None = None, code: str = "") -> float:
    return trade_guard.calc_ashare_total_fee("sell", gross, trade_date_ymd=trade_date_ymd, code=code)


def _extract_list_date(names: Any, code: str) -> str | None:
    """从 Pool.members[code][1] 提取可选上市日期（YYYY-MM-DD）。"""
    members = getattr(names, "members", None)
    if not isinstance(members, Mapping):
        return None
    rec = members.get(code)
    if isinstance(rec, Sequence) and not isinstance(rec, (str, bytes)) and len(rec) >= 2:
        val = rec[1]
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _rank_array(arr: np.ndarray) -> np.ndarray:
    """快速计算一维向量平均秩（用于 Spearman RankIC，处理相等值）。"""
    arr = np.asarray(arr)
    n = len(arr)
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty(n, dtype=np.float64)
    if n == 0:
        return ranks
    sorted_arr = arr[order]
    # 相同元素区间 [start, end) 统一赋平均秩，避免受原始顺序污染
    boundaries = np.concatenate(([0], np.flatnonzero(sorted_arr[1:] != sorted_arr[:-1]) + 1, [n]))
    starts = boundaries[:-1]
    ends = boundaries[1:]
    avg = (starts + 1 + ends) / 2.0  # 1 起始秩的区间均值 = (start+1 + end)/2
    ranks[order] = np.repeat(avg, ends - starts)
    return ranks


def _name_on(names: Mapping[str, str], day_ms: int, code: str) -> str | None:
    """返回 day_ms 当日有效简称。

    历史股票池 Pool 走逐日 at()（None 表示当日不在池内）；普通映射沿用静态名称。
    """
    at = getattr(names, "at", None)
    if callable(at):
        try:
            nm = at(day_ms, code)
        except KeyError:
            nm = None
        if nm is None and not getattr(names, "compiled", None):
            nm = names.get(code)
        return nm
    return names.get(code, "")


def _trade_name(names: Mapping[str, str], day_ms: int, code: str) -> str:
    nm = _name_on(names, day_ms, code)
    return nm or str(names.get(code, code) or code)


def _name_blocks_entry(name: str | None) -> bool:
    nm = str(name or "").upper()
    return name is None or "ST" in nm or "退" in nm


def _extract_exits(names: Any) -> dict[str, int]:
    """提取 Pool.exits {代码: 最后可交易日ms}，与 rolling_sim 口径一致。"""
    raw = getattr(names, "exits", None)
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, int] = {}
    for code, day in raw.items():
        val = _to_finite(day)
        if str(code).strip() and val is not None:
            out[str(code).strip()] = int(val)
    return out


def _spearman_ic(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 10:
        return None
    rx = _rank_array(x)
    ry = _rank_array(y)
    rx -= rx.mean()
    ry -= ry.mean()
    denom = float(np.sqrt(np.sum(rx * rx) * np.sum(ry * ry)))
    if denom <= 1e-12:
        return None
    val = float(np.sum(rx * ry) / denom)
    return val if math.isfinite(val) else None


def compute_alpha_factors(
    bars: Sequence[Mapping[str, Any]],
    *,
    mode: str = "reversal",
) -> dict[str, float] | None:
    """计算单只股票在截断历史末尾的 8 个精选 Alpha158 风格因子与合成评分。"""
    mode_norm = _validate_mode(mode)
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)) or len(bars) < MIN_BARS:
        return None

    tail = bars[-30:] if len(bars) > 30 else bars
    n = len(tail)
    if n < MIN_BARS:
        return None

    closes = np.empty(n, dtype=np.float64)
    highs = np.empty(n, dtype=np.float64)
    lows = np.empty(n, dtype=np.float64)
    opens = np.empty(n, dtype=np.float64)
    vols = np.empty(n, dtype=np.float64)
    prev_ms = 0.0

    for i, b in enumerate(tail):
        if not isinstance(b, Mapping):
            return None
        ms = _to_finite(b.get("date_ms"))
        o = _to_finite(b.get("open_price"))
        c = _to_finite(b.get("close_price"))
        h = _to_finite(b.get("high_price"))
        l = _to_finite(b.get("low_price"))
        v = _to_finite(b.get("volume"))
        if (
            ms is None or ms <= prev_ms
            or o is None or c is None or h is None or l is None or v is None
            or o <= 0 or c <= 0 or h <= 0 or l <= 0 or v < 0
        ):
            return None
        prev_ms = ms
        opens[i] = o
        closes[i] = c
        highs[i] = h
        lows[i] = l
        vols[i] = v

    return _compute_factors_from_arrays(opens, highs, lows, closes, vols, mode_norm=mode_norm)

def _extract_ohlcv_arrays(
    bars: Sequence[Mapping[str, Any]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """将单只股票的 K 线列表一次性抽成连续 NumPy OHLCV 向量，避免截面循环重复解析字典。"""
    n = len(bars)
    opens = np.full(n, np.nan, dtype=np.float64)
    highs = np.full(n, np.nan, dtype=np.float64)
    lows = np.full(n, np.nan, dtype=np.float64)
    closes = np.full(n, np.nan, dtype=np.float64)
    vols = np.full(n, np.nan, dtype=np.float64)
    for i, b in enumerate(bars):
        if not isinstance(b, Mapping):
            continue
        o = _to_finite(b.get("open_price"))
        c = _to_finite(b.get("close_price"))
        h = _to_finite(b.get("high_price"))
        l = _to_finite(b.get("low_price"))
        v = _to_finite(b.get("volume"))
        if (
            o is not None and c is not None and h is not None and l is not None and v is not None
            and o > 0 and c > 0 and h > 0 and l > 0 and v >= 0
        ):
            opens[i] = o
            highs[i] = h
            lows[i] = l
            closes[i] = c
            vols[i] = v
    return opens, highs, lows, closes, vols


def _compute_factors_from_arrays(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    vols: np.ndarray,
    *,
    mode_norm: str,
) -> dict[str, float] | None:
    """基于连续 NumPy 窗口数组计算 8 个精选 Alpha158 因子与合成评分。"""
    n = len(closes)
    if n < MIN_BARS or not (vols[-1] > 0):
        return None
    if not (
        np.all(np.isfinite(closes))
        and np.all(np.isfinite(opens))
        and np.all(np.isfinite(highs))
        and np.all(np.isfinite(lows))
        and np.all(np.isfinite(vols))
    ):
        return None

    c_now = closes[-1]
    roc_5 = (c_now / closes[-6] - 1.0) * 100.0
    roc_20 = (c_now / closes[-21] - 1.0) * 100.0
    ma20 = float(np.mean(closes[-20:]))
    ma20_bias = (c_now / ma20 - 1.0) * 100.0

    vol_20 = float(np.mean(vols[-20:]))
    vol_5 = float(np.mean(vols[-5:]))
    vol_ratio_5_20 = (vol_5 / vol_20) if vol_20 > 0 else 1.0

    c10 = closes[-10:]
    v10 = vols[-10:]
    c10_std = float(np.std(c10))
    v10_std = float(np.std(v10))
    if c10_std > 1e-9 and v10_std > 1e-9:
        corr_pv_10 = float(np.corrcoef(c10, v10)[0, 1])
        if not math.isfinite(corr_pv_10):
            corr_pv_10 = 0.0
    else:
        corr_pv_10 = 0.0

    rets = np.diff(closes[-21:]) / closes[-21:-1]
    std_20 = float(np.std(rets))
    std_5 = float(np.std(rets[-5:]))
    vstd_ratio = (std_5 / std_20) if std_20 > 1e-9 else 1.0

    ranges_5 = highs[-5:] - lows[-5:]
    bodies_top_5 = np.maximum(opens[-5:], closes[-5:])
    upper_5 = np.maximum(0.0, highs[-5:] - bodies_top_5)
    valid_rng = ranges_5 > 1e-9
    if np.any(valid_rng):
        upper_shadow_5 = float(np.mean(upper_5[valid_rng] / ranges_5[valid_rng]))
    else:
        upper_shadow_5 = 0.0

    hi20 = float(np.max(highs[-20:]))
    lo20 = float(np.min(lows[-20:]))
    close_pos_20 = ((c_now - lo20) / (hi20 - lo20)) if (hi20 - lo20) > 1e-9 else 0.5

    if mode_norm == "momentum":
        # 传统动量对照合成分（0~100）：兼顾中期趋势、温和放量/量价齐升、收缩低抛压与防追高
        raw_score = 52.0
        raw_score += max(-12.0, min(14.0, roc_20 * 0.7))
        raw_score += max(-8.0, min(10.0, roc_5 * 0.9))
        raw_score += max(-10.0, min(8.0, (4.0 - abs(ma20_bias - 2.0)) * 0.9))
        raw_score += max(-4.0, min(8.0, (vol_ratio_5_20 - 0.9) * 8.0))
        raw_score += max(-6.0, min(6.0, corr_pv_10 * 6.0))
        raw_score += max(-5.0, min(6.0, (1.1 - vstd_ratio) * 8.0))
        raw_score += max(-6.0, min(4.0, (0.35 - upper_shadow_5) * 12.0))
        raw_score += max(-4.0, min(6.0, (close_pos_20 - 0.45) * 12.0))
        alpha_score = round(max(0.0, min(100.0, raw_score)), 2)
    else:
        # 平滑 tanh 低乖离反转合成分，避免硬截断造成 100.0 满分并列扎堆
        z = (
            -0.30 * math.tanh(corr_pv_10 / 0.45)
            - 0.22 * math.tanh(roc_20 / 12.0)
            - 0.18 * math.tanh(ma20_bias / 8.0)
            - 0.12 * math.tanh(roc_5 / 6.0)
            - 0.10 * math.tanh((vol_ratio_5_20 - 1.0) / 0.5)
            - 0.05 * math.tanh((close_pos_20 - 0.5) / 0.35)
            - 0.03 * math.tanh((upper_shadow_5 - 0.25) / 0.20)
        )
        alpha_score = round(50.0 + 48.0 * math.tanh(z * 1.45), 3)

    out = {
        "roc_5": round(roc_5, 3),
        "roc_20": round(roc_20, 3),
        "ma20_bias": round(ma20_bias, 3),
        "vol_ratio_5_20": round(vol_ratio_5_20, 3),
        "corr_pv_10": round(corr_pv_10, 3),
        "vstd_ratio": round(vstd_ratio, 3),
        "upper_shadow_5": round(upper_shadow_5, 3),
        "close_pos_20": round(close_pos_20, 3),
        "alpha_score": alpha_score,
    }
    if not all(math.isfinite(v) for v in out.values()):
        return None
    return out


def _prepare_histories(
    histories: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, dict[str, Any]]:
    prepared: dict[str, dict[str, Any]] = {}
    for code, raw_bars in histories.items():
        if not isinstance(raw_bars, Sequence) or len(raw_bars) < MIN_BARS:
            continue
        date_to_idx: dict[int, int] = {}
        ok = True
        prev_ms = 0
        for idx, b in enumerate(raw_bars):
            ms = b.get("date_ms")
            if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms <= prev_ms:
                ok = False
                break
            ms_int = int(ms)
            prev_ms = ms_int
            date_to_idx[ms_int] = idx
        if ok:
            opens, highs, lows, closes, vols = _extract_ohlcv_arrays(raw_bars)
            prepared[str(code)] = {
                "bars": raw_bars,
                "date_to_idx": date_to_idx,
                "opens": opens,
                "highs": highs,
                "lows": lows,
                "closes": closes,
                "vols": vols,
            }
    return prepared


def evaluate_factors(
    histories: Mapping[str, Sequence[Mapping[str, Any]]],
    dates: Sequence[int],
    *,
    horizons: tuple[int, ...] = (5, 10),
    sample_days: int = 20,
    mode: str = "reversal",
) -> dict[str, Any]:
    """对历史截面做 RankIC / ICIR / 正 IC 比例与 Q1~Q5 五分层收益体检。"""
    mode_norm = _validate_mode(mode)
    sorted_dates = sorted({int(d) for d in dates if isinstance(d, (int, float)) and not isinstance(d, bool)})
    max_h = max(horizons)
    if len(sorted_dates) < MIN_BARS + max_h + 1:
        raise ValueError("历史交易日不足，无法开展因子 RankIC 与五分层体检")

    # 仅选择前方至少有 24 根日线、后方至少有 max_h 根日线的截面日
    eligible = sorted_dates[MIN_BARS - 1 : len(sorted_dates) - max_h]
    sample_dates = eligible[-sample_days:] if len(eligible) > sample_days else eligible
    date_pos = {d: i for i, d in enumerate(sorted_dates)}

    prepared = _prepare_histories(histories)
    ic_series: dict[str, dict[int, list[float]]] = {
        k: {h: [] for h in horizons} for k in FACTOR_KEYS
    }
    quantile_returns: dict[int, list[list[float]]] = {h: [[] for _ in range(5)] for h in horizons}
    total_cross_samples = 0

    for t_ms in sample_dates:
        t_pos = date_pos[t_ms]
        future_ms = {h: sorted_dates[t_pos + h] for h in horizons}

        rows_factors: list[list[float]] = []
        rows_fut: dict[int, list[float]] = {h: [] for h in horizons}

        for stk in prepared.values():
            idx = stk["date_to_idx"].get(t_ms)
            if idx is None or idx + 1 < MIN_BARS:
                continue
            bars = stk["bars"]
            c_t = _to_finite(bars[idx].get("close_price"))
            if c_t is None or c_t <= 0:
                continue

            fut_rets: dict[int, float] = {}
            valid_fut = True
            for h in horizons:
                f_idx = stk["date_to_idx"].get(future_ms[h])
                if f_idx is None:
                    valid_fut = False
                    break
                c_f = _to_finite(bars[f_idx].get("close_price"))
                if c_f is None or c_f <= 0:
                    valid_fut = False
                    break
                fut_rets[h] = (c_f / c_t - 1.0) * 100.0
            if not valid_fut:
                continue

            w_start = max(0, idx + 1 - 30)
            fac = _compute_factors_from_arrays(
                stk["opens"][w_start : idx + 1],
                stk["highs"][w_start : idx + 1],
                stk["lows"][w_start : idx + 1],
                stk["closes"][w_start : idx + 1],
                stk["vols"][w_start : idx + 1],
                mode_norm=mode_norm,
            )
            if fac is None:
                continue

            rows_factors.append([fac[k] for k in FACTOR_KEYS])
            for h in horizons:
                rows_fut[h].append(fut_rets[h])

        if len(rows_factors) < 15:
            continue

        total_cross_samples += len(rows_factors)
        mat = np.asarray(rows_factors, dtype=np.float64)
        fut_vecs = {h: np.asarray(rows_fut[h], dtype=np.float64) for h in horizons}

        for col_idx, key in enumerate(FACTOR_KEYS):
            col_vec = mat[:, col_idx]
            for h in horizons:
                ic = _spearman_ic(col_vec, fut_vecs[h])
                if ic is not None:
                    ic_series[key][h].append(ic)

        # 基于最后一个列（alpha_score）做 Q1~Q5 五分层收益
        alpha_vec = mat[:, -1]
        order = np.argsort(alpha_vec, kind="mergesort")
        chunks = np.array_split(order, 5)
        for q_idx, grp in enumerate(chunks):
            if len(grp) == 0:
                continue
            for h in horizons:
                quantile_returns[h][q_idx].append(float(np.mean(fut_vecs[h][grp])))

    alpha_label, alpha_desc = _alpha_meta_for_mode(mode_norm)
    factor_reports: list[dict[str, Any]] = []
    for meta in FACTOR_META:
        key = meta["key"]
        row_info: dict[str, Any] = {
            "key": key,
            "label": alpha_label if key == "alpha_score" else meta["label"],
            "direction": meta["direction"],
            "desc": alpha_desc if key == "alpha_score" else meta["desc"],
        }
        for h in horizons:
            vals = ic_series[key][h]
            if vals:
                arr = np.asarray(vals, dtype=np.float64)
                mean_ic = float(np.mean(arr))
                std_ic = float(np.std(arr))
                icir = (mean_ic / std_ic) if std_ic > 1e-9 else 0.0
                pos_rate = float(np.mean(arr > 0)) * 100.0
                row_info[f"ic_{h}d"] = round(mean_ic, 4)
                row_info[f"icir_{h}d"] = round(icir, 3)
                row_info[f"pos_rate_{h}d"] = round(pos_rate, 1)
                row_info[f"days_{h}d"] = len(vals)
            else:
                row_info[f"ic_{h}d"] = None
                row_info[f"icir_{h}d"] = None
                row_info[f"pos_rate_{h}d"] = None
                row_info[f"days_{h}d"] = 0

        ic_ref = row_info.get("ic_5d")
        icir_ref = row_info.get("icir_5d")
        if ic_ref is None:
            verdict = "样本不足"
        elif ic_ref >= 0.025 and (icir_ref or 0) >= 0.25:
            verdict = "正向显著"
        elif ic_ref <= -0.025 and (icir_ref or 0) <= -0.25:
            verdict = "反向有效"
        elif abs(ic_ref) >= 0.015:
            verdict = "弱信号参考"
        else:
            verdict = "区分度偏弱"
        row_info["verdict"] = verdict
        factor_reports.append(row_info)

    quantiles_out: list[dict[str, Any]] = []
    for q_idx in range(5):
        q_label = f"Q{q_idx + 1}" + (" (最低分)" if q_idx == 0 else " (最高分)" if q_idx == 4 else "")
        q_row: dict[str, Any] = {"quantile": f"Q{q_idx + 1}", "label": q_label}
        for h in horizons:
            q_vals = quantile_returns[h][q_idx]
            q_row[f"ret_{h}d"] = round(float(np.mean(q_vals)), 3) if q_vals else None
        quantiles_out.append(q_row)

    q_summary: dict[str, Any] = {}
    for h in horizons:
        r1 = quantiles_out[0].get(f"ret_{h}d")
        r5 = quantiles_out[4].get(f"ret_{h}d")
        q_summary[f"q5_minus_q1_{h}d"] = round(r5 - r1, 3) if (r1 is not None and r5 is not None) else None

    return {
        "mode": mode_norm,
        "sample_days": len(sample_dates),
        "avg_universe_per_day": round(total_cross_samples / max(1, len(sample_dates)), 1),
        "span": f"{_ms_to_ymd(sample_dates[0])} 至 {_ms_to_ymd(sample_dates[-1])}" if sample_dates else "",
        "factors": factor_reports,
        "quantiles": quantiles_out,
        "quantile_summary": q_summary,
    }


def backtest_topk_dropout(
    histories: Mapping[str, Sequence[Mapping[str, Any]]],
    names: Mapping[str, str],
    dates: Sequence[int],
    *,
    topk: int = 5,
    n_drop: int = 1,
    sample_days: int = 20,
    initial_cash: float = 100_000.0,
    mode: str = "reversal",
    clean_filter: bool = True,
    enable_risk_guard: bool = True,
    drawdown_circuit_pct: float = 20.0,
    max_daily_buys: int = 3,
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    enable_circuit_recovery: bool = True,
    circuit_cooldown_steps: int = 3,
    circuit_probe_scale: float = 0.5,
    circuit_probe_steps: int = 3,
) -> dict[str, Any]:
    """Qlib 经典 TopK-Dropout 滚动换仓策略回测（次日开盘价换仓、A股 T+1、100股一手 + 拟真涨跌停与事前风控）。"""
    mode_norm = _validate_mode(mode)
    if topk < 2 or topk > 20 or n_drop < 1 or n_drop >= topk:
        raise ValueError("TopK 与 Dropout 参数不合法")

    sorted_dates = sorted({int(d) for d in dates if isinstance(d, (int, float)) and not isinstance(d, bool)})
    if len(sorted_dates) < MIN_BARS + 3:
        raise ValueError("历史交易日不足，无法运行 TopK-Dropout 回测")

    eligible_signals = sorted_dates[MIN_BARS - 1 : len(sorted_dates) - 1]
    signal_dates = eligible_signals[-sample_days:] if len(eligible_signals) > sample_days else eligible_signals
    date_pos = {d: i for i, d in enumerate(sorted_dates)}
    prepared = _prepare_histories(histories)

    cash = float(initial_cash)
    holdings: dict[str, dict[str, Any]] = {}  # code -> {shares, cost, buy_date_ms}
    trades: list[dict[str, Any]] = []
    nav_curve: list[dict[str, Any]] = []
    peak_equity = cash
    max_drawdown = 0.0
    closed_trades = 0
    win_trades = 0
    dd_guard = trade_guard.DrawdownCircuitGuard(
        initial_equity=cash,
        drawdown_circuit_pct=drawdown_circuit_pct,
        drawdown_scale_pct=12.0,
        enable_recovery=enable_circuit_recovery,
        cooldown_steps=circuit_cooldown_steps,
        probe_scale_factor=circuit_probe_scale,
        probe_steps=circuit_probe_steps,
    )
    exec_stats = {
        "blocked_limit_up": 0,
        "blocked_limit_down": 0,
        "blocked_suspension": 0,
        "blocked_risk_gate": 0,
        "scaled_buys": 0,
        "slippage_bps": float(slippage_bps),
        "drawdown_circuit_pct": drawdown_circuit_pct if enable_risk_guard else None,
        "circuit_recovery_enabled": bool(enable_circuit_recovery) if enable_risk_guard else False,
        "circuit_cooldown_steps": dd_guard.cooldown_steps if (enable_risk_guard and enable_circuit_recovery) else None,
        "circuit_probe_scale": round(dd_guard.probe_scale_factor, 2) if (enable_risk_guard and enable_circuit_recovery) else None,
        "circuit_triggers": 0,
        "circuit_recoveries": 0,
        "probe_buys": 0,
        "final_risk_state": "normal" if enable_risk_guard else "disabled",
        "final_risk_peak_equity": round(cash, 2),
    }

    for sig_ms in signal_dates:
        exec_pos = date_pos[sig_ms] + 1
        if exec_pos >= len(sorted_dates):
            break
        exec_ms = sorted_dates[exec_pos]
        exec_ymd = _ms_to_ymd(exec_ms)

        # 1. 用 sig_ms 收盘历史给全市场打 Alpha 合成评分（可选 RQAlpha 标的清洗过滤）
        ranked: list[tuple[float, str]] = []
        for code, stk in prepared.items():
            idx = stk["date_to_idx"].get(sig_ms)
            if idx is None or idx + 1 < MIN_BARS:
                continue
            if clean_filter and not _passes_universe_filter(names.get(code, ""), stk["bars"], idx):
                continue
            w_start = max(0, idx + 1 - 30)
            fac = _compute_factors_from_arrays(
                stk["opens"][w_start : idx + 1],
                stk["highs"][w_start : idx + 1],
                stk["lows"][w_start : idx + 1],
                stk["closes"][w_start : idx + 1],
                stk["vols"][w_start : idx + 1],
                mode_norm=mode_norm,
            )
            if fac is not None:
                ranked.append((fac["alpha_score"], code))

        ranked.sort(key=lambda x: (-x[0], x[1]))
        rank_pos = {code: pos for pos, (_, code) in enumerate(ranked)}
        score_map = {code: sc for sc, code in ranked}

        # 2. 次日 (exec_ms) 开盘执行 Dropout：先卖跌出前 TopK 且满足 T+1 的最弱最多 n_drop 只
        sell_candidates: list[tuple[int, str]] = []
        for code, pos in holdings.items():
            if pos["buy_date_ms"] >= exec_ms:
                continue  # 受 T+1 限制当日不可卖出
            r_idx = rank_pos.get(code, 999999)
            if r_idx >= topk:
                sell_candidates.append((r_idx, code))
        sell_candidates.sort(key=lambda x: (-x[0], x[1]))

        for _, code in sell_candidates[:n_drop]:
            stk = prepared.get(code)
            if not stk:
                continue
            e_idx = stk["date_to_idx"].get(exec_ms)
            if e_idx is None:
                continue
            bar = stk["bars"][e_idx]
            prev_c = _to_finite(stk["bars"][e_idx - 1].get("close_price")) if e_idx > 0 else None
            can_sell, block_reason = trade_guard.check_open_execution(
                side="sell",
                open_price=bar.get("open_price"),
                volume=bar.get("volume"),
                prev_close=prev_c,
                code=code,
                name=names.get(code, code),
                list_date=_extract_list_date(names, code),
                trade_date=exec_ymd,
            )
            if not can_sell:
                if "跌停" in block_reason:
                    exec_stats["blocked_limit_down"] += 1
                else:
                    exec_stats["blocked_suspension"] += 1
                continue
            open_p = trade_guard.apply_slippage(float(_to_finite(bar.get("open_price")) or 0.0), "sell", slippage_bps)

            pos = holdings.pop(code)
            shares = int(pos["shares"])
            gross = round(open_p * shares, 2)
            fee = _sell_fee(gross, trade_date_ymd=exec_ymd, code=code)
            net_in = round(gross - fee, 2)
            pnl = round(net_in - pos["cost"] * shares, 2)
            cash = round(cash + net_in, 2)
            closed_trades += 1
            if pnl > 0:
                win_trades += 1
            trades.append(
                {
                    "date": exec_ymd,
                    "side": "sell",
                    "code": code,
                    "name": names.get(code, code),
                    "price": round(open_p, 2),
                    "shares": shares,
                    "fee": fee,
                    "pnl": pnl,
                    "reason": f"跌出前{topk}名（排名#{rank_pos.get(code, 0) + 1}）换弱卖出",
                }
            )

        # 3. 买入新晋前列标的补足 TopK 只
        slots = topk - len(holdings)
        day_buys = 0
        risk_limits = trade_guard.RiskLimits(
            max_single_position_pct=max(35.0, 100.0 / topk + 5.0),
            max_sector_positions=0,
            max_daily_buys=max_daily_buys,
            drawdown_scale_pct=12.0,
            drawdown_circuit_pct=drawdown_circuit_pct,
        )
        if slots > 0 and cash > 1000.0:
            buy_pool = [code for _, code in ranked[: topk * 2] if code not in holdings]
            for code in buy_pool:
                if slots <= 0:
                    break
                stk = prepared.get(code)
                if not stk:
                    continue
                e_idx = stk["date_to_idx"].get(exec_ms)
                if e_idx is None:
                    continue
                bar = stk["bars"][e_idx]
                prev_c = _to_finite(stk["bars"][e_idx - 1].get("close_price")) if e_idx > 0 else None
                can_buy, block_reason = trade_guard.check_open_execution(
                    side="buy",
                    open_price=bar.get("open_price"),
                    volume=bar.get("volume"),
                    prev_close=prev_c,
                    code=code,
                    name=names.get(code, code),
                    list_date=_extract_list_date(names, code),
                    trade_date=exec_ymd,
                )
                if not can_buy:
                    if "涨停" in block_reason:
                        exec_stats["blocked_limit_up"] += 1
                    else:
                        exec_stats["blocked_suspension"] += 1
                    continue
                open_p = trade_guard.apply_slippage(float(_to_finite(bar.get("open_price")) or 0.0), "buy", slippage_bps)

                total_eq_est = cash + sum(p["shares"] * p["last_price"] for p in holdings.values())
                budget = min(cash * 0.995, total_eq_est / topk)
                if enable_risk_guard:
                    dd_guard.check_pre_buy(total_eq_est)
                    gate = trade_guard.evaluate_pre_trade_risk(
                        code=code,
                        planned_amount=budget,
                        total_equity=total_eq_est,
                        peak_equity=dd_guard.risk_peak_equity,
                        daily_buy_count=day_buys,
                        limits=risk_limits,
                        circuit_open=dd_guard.is_circuit_open,
                        scale_cap=dd_guard.position_scale_cap,
                    )
                    if not gate["allowed"]:
                        exec_stats["blocked_risk_gate"] += 1
                        continue
                    if gate["scale_factor"] < 1.0:
                        budget *= gate["scale_factor"]
                        exec_stats["scaled_buys"] += 1
                lots = int(budget // (open_p * LOT_SIZE))
                shares = lots * LOT_SIZE
                if shares < LOT_SIZE:
                    continue
                gross = round(open_p * shares, 2)
                fee = _buy_fee(gross, trade_date_ymd=exec_ymd, code=code)
                if gross + fee > cash:
                    shares -= LOT_SIZE
                    if shares < LOT_SIZE:
                        continue
                    gross = round(open_p * shares, 2)
                    fee = _buy_fee(gross, trade_date_ymd=exec_ymd, code=code)
                cash = round(cash - gross - fee, 2)
                day_buys += 1
                if enable_risk_guard:
                    dd_guard.record_buy()
                holdings[code] = {
                    "shares": shares,
                    "cost": (gross + fee) / shares,
                    "last_price": open_p,
                    "buy_date_ms": exec_ms,
                }
                slots -= 1
                trades.append(
                    {
                        "date": exec_ymd,
                        "side": "buy",
                        "code": code,
                        "name": names.get(code, code),
                        "price": round(open_p, 2),
                        "shares": shares,
                        "fee": fee,
                        "pnl": None,
                        "reason": f"Alpha分 {score_map.get(code, 0):.1f} 进入前{topk}建仓",
                    }
                )

        # 4. 当日收盘盯市估值
        mv = 0.0
        for code, pos in holdings.items():
            stk = prepared.get(code)
            if stk:
                e_idx = stk["date_to_idx"].get(exec_ms)
                if e_idx is not None:
                    c_p = _to_finite(stk["bars"][e_idx].get("close_price"))
                    if c_p and c_p > 0:
                        pos["last_price"] = c_p
            mv += pos["shares"] * pos["last_price"]

        equity = round(cash + mv, 2)
        if equity > peak_equity:
            peak_equity = equity
        dd = ((peak_equity - equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0
        if dd > max_drawdown:
            max_drawdown = dd
        if enable_risk_guard:
            dd_guard.on_period_end(equity, has_holdings=bool(holdings))
        nav_curve.append({"date": exec_ymd, "equity": equity})

    if enable_risk_guard:
        exec_stats.update(dd_guard.snapshot())
    else:
        exec_stats["final_risk_peak_equity"] = round(peak_equity, 2)

    final_equity = nav_curve[-1]["equity"] if nav_curve else round(cash, 2)
    total_return_pct = round((final_equity / initial_cash - 1.0) * 100.0, 2)
    win_rate_pct = round(win_trades / closed_trades * 100.0, 1) if closed_trades > 0 else None

    return {
        "mode": mode_norm,
        "clean_filter": bool(clean_filter),
        "topk": topk,
        "n_drop": n_drop,
        "initial_cash": round(initial_cash, 2),
        "final_equity": final_equity,
        "total_return_pct": total_return_pct,
        "max_drawdown_pct": round(max_drawdown, 2),
        "trade_count": len(trades),
        "closed_trades": closed_trades,
        "win_rate_pct": win_rate_pct,
        "execution_stats": exec_stats,
        "nav_curve": nav_curve,
        "trades": trades[-80:][::-1],
    }


def evaluate_long_history(
    gz_paths: Sequence[Path | str],
    names: Mapping[str, str],
    calendar: Sequence[int],
    *,
    years: int = 1,
    topk: int = 5,
    n_drop: int = 1,
    initial_cash: float = 100_000.0,
    mode: str = "reversal",
    clean_filter: bool = True,
    enable_risk_guard: bool = True,
    drawdown_circuit_pct: float = 20.0,
    max_daily_buys: int = 3,
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    enable_circuit_recovery: bool = True,
    circuit_cooldown_steps: int = 2,
    circuit_probe_scale: float = 0.5,
    circuit_probe_steps: int = 2,
    progress: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """流式扫描 1/3/5 年本地 .json.gz 历史日线，低内存计算跨牛熊 RankIC、分年度表现与 TopK-Dropout 回测。"""
    mode_norm = _validate_mode(mode)
    if years not in (1, 3, 5):
        raise ValueError("长周期仅支持 1、3 或 5 年")
    if topk < 2 or topk > 20 or n_drop < 1 or n_drop >= topk:
        raise ValueError("TopK 与 Dropout 参数不合法")

    sorted_dates = sorted({int(d) for d in calendar if isinstance(d, (int, float)) and not isinstance(d, bool)})
    if len(sorted_dates) < MIN_BARS + 15:
        raise ValueError("长期日历不足，无法开展多年度因子体检")

    end_dt = datetime.fromtimestamp(sorted_dates[-1] / 1000.0, tz=SH_TZ)
    try:
        start_dt = end_dt.replace(year=end_dt.year - years)
    except ValueError:
        start_dt = end_dt.replace(year=end_dt.year - years, day=28)
    start_ms = int(start_dt.timestamp() * 1000)

    eligible = [
        d for d in sorted_dates[MIN_BARS - 1 : len(sorted_dates) - 10]
        if d >= start_ms
    ]
    if len(eligible) < 5:
        raise ValueError("指定周期内有效截面日不足")

    step = 5 if years == 1 else (10 if years == 3 else 15)
    sample_dates = eligible[::step]
    date_pos = {d: i for i, d in enumerate(sorted_dates)}

    fut5_map = {t: sorted_dates[date_pos[t] + 5] for t in sample_dates}
    fut10_map = {t: sorted_dates[date_pos[t] + 10] for t in sample_dates}
    exec_map = {t: sorted_dates[date_pos[t] + 1] for t in sample_dates}
    exec_set = set(exec_map.values())
    # 逐日盯市窗口：首个调仓执行日到最后一个调仓执行日，仅为该窗口保存逐日收盘价。
    base_idx = date_pos[exec_map[sample_dates[0]]]
    last_idx = date_pos[exec_map[sample_dates[-1]]]
    n_win = last_idx - base_idx + 1
    daily_close: dict[str, np.ndarray] = {}

    cross_factors: dict[int, list[list[float]]] = {t: [] for t in sample_dates}
    cross_fut5: dict[int, list[float]] = {t: [] for t in sample_dates}
    cross_fut10: dict[int, list[float]] = {t: [] for t in sample_dates}
    cross_ranked: dict[int, list[tuple[float, str]]] = {t: [] for t in sample_dates}
    exec_bars: dict[int, dict[str, tuple[float, float, float, float, float, float | None]]] = {e: {} for e in exec_set}

    total_files = len(gz_paths)
    seen_codes: set[str] = set()

    for idx_file, raw_path in enumerate(gz_paths, start=1):
        p = Path(raw_path)
        if not p.exists():
            continue
        with gzip.open(p, "rt", encoding="utf-8") as stream:
            group_data = json.load(stream)
        for code, bars in group_data.items():
            if not isinstance(bars, list) or len(bars) < MIN_BARS:
                continue
            d2i: dict[int, int] = {}
            prev_ms = 0
            ok = True
            for bi, b in enumerate(bars):
                ms = b.get("date_ms")
                if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms <= prev_ms:
                    ok = False
                    break
                ms_i = int(ms)
                prev_ms = ms_i
                d2i[ms_i] = bi
            if not ok:
                continue
            seen_codes.add(code)

            close_arr = np.full(n_win, np.nan, dtype=np.float64)
            for ms_i, bi in d2i.items():
                p = date_pos.get(ms_i)
                if p is None or p < base_idx or p > last_idx:
                    continue
                c_day = _to_finite(bars[bi].get("close_price"))
                if c_day is not None and c_day > 0:
                    close_arr[p - base_idx] = c_day
            if np.isfinite(close_arr).any():
                daily_close[code] = close_arr

            for e_ms in exec_set:
                ei = d2i.get(e_ms)
                if ei is None:
                    continue
                eb = bars[ei]
                op = _to_finite(eb.get("open_price"))
                cp = _to_finite(eb.get("close_price"))
                hp = _to_finite(eb.get("high_price")) or op
                lp = _to_finite(eb.get("low_price")) or op
                vol = _to_finite(eb.get("volume"))
                prev_cp = _to_finite(bars[ei - 1].get("close_price")) if ei > 0 else None
                if op and cp and vol and op > 0 and cp > 0 and vol > 0:
                    exec_bars[e_ms][code] = (op, cp, float(hp or op), float(lp or op), float(vol), prev_cp)

            opens, highs, lows, closes, vols = _extract_ohlcv_arrays(bars)
            for t_ms in sample_dates:
                ti = d2i.get(t_ms)
                if ti is None or ti + 1 < MIN_BARS:
                    continue
                c_t = float(closes[ti])
                if not (math.isfinite(c_t) and c_t > 0):
                    continue
                w_start = max(0, ti + 1 - 30)
                fac = _compute_factors_from_arrays(
                    opens[w_start : ti + 1],
                    highs[w_start : ti + 1],
                    lows[w_start : ti + 1],
                    closes[w_start : ti + 1],
                    vols[w_start : ti + 1],
                    mode_norm=mode_norm,
                )
                if fac is None:
                    continue
                # 逐日按当日有效简称判定 ST/退市，避免用截止日名称反向剔除历史正常交易日。
                day_name = _name_on(names, t_ms, code)
                if (not clean_filter) or (day_name is not None and _passes_universe_filter(day_name, bars, ti)):
                    cross_ranked[t_ms].append((fac["alpha_score"], code))
                # 未来报价只用于评价，不得参与当日排名。
                i5 = d2i.get(fut5_map[t_ms])
                i10 = d2i.get(fut10_map[t_ms])
                if i5 is None or i10 is None:
                    continue
                c5 = _to_finite(bars[i5].get("close_price"))
                c10 = _to_finite(bars[i10].get("close_price"))
                if not c5 or not c10 or c5 <= 0 or c10 <= 0:
                    continue
                cross_factors[t_ms].append([fac[k] for k in FACTOR_KEYS])
                cross_fut5[t_ms].append((c5 / c_t - 1.0) * 100.0)
                cross_fut10[t_ms].append((c10 / c_t - 1.0) * 100.0)


        if progress and (idx_file % 40 == 0 or idx_file == total_files):
            progress(f"正在流式扫描 {years} 年历史日线 {idx_file}/{total_files} 批（共 {len(sample_dates)} 个截面）...")

    ic_series: dict[str, dict[int, list[float]]] = {k: {5: [], 10: []} for k in FACTOR_KEYS}
    quantile_returns: dict[int, list[list[float]]] = {5: [[] for _ in range(5)], 10: [[] for _ in range(5)]}
    annual_ic: dict[int, dict[str, list[float]]] = {}
    annual_qdiff: dict[int, list[float]] = {}
    total_cross = 0
    valid_days = 0

    for t_ms in sample_dates:
        rows = cross_factors[t_ms]
        if len(rows) < 15:
            continue
        valid_days += 1
        total_cross += len(rows)
        yr = datetime.fromtimestamp(t_ms / 1000.0, tz=SH_TZ).year
        annual_ic.setdefault(yr, {k: [] for k in FACTOR_KEYS})
        annual_qdiff.setdefault(yr, [])

        mat = np.asarray(rows, dtype=np.float64)
        v5 = np.asarray(cross_fut5[t_ms], dtype=np.float64)
        v10 = np.asarray(cross_fut10[t_ms], dtype=np.float64)

        for ci, key in enumerate(FACTOR_KEYS):
            col = mat[:, ci]
            ic5 = _spearman_ic(col, v5)
            ic10 = _spearman_ic(col, v10)
            if ic5 is not None:
                ic_series[key][5].append(ic5)
                annual_ic[yr][key].append(ic5)
            if ic10 is not None:
                ic_series[key][10].append(ic10)

        order = np.argsort(mat[:, -1], kind="mergesort")
        chunks = np.array_split(order, 5)
        q5_means = []
        for qi, grp in enumerate(chunks):
            if len(grp):
                m5 = float(np.mean(v5[grp]))
                m10 = float(np.mean(v10[grp]))
                quantile_returns[5][qi].append(m5)
                quantile_returns[10][qi].append(m10)
                q5_means.append(m5)
        if len(q5_means) == 5:
            annual_qdiff[yr].append(q5_means[4] - q5_means[0])

    alpha_label, alpha_desc = _alpha_meta_for_mode(mode_norm)
    factor_reports: list[dict[str, Any]] = []
    for meta in FACTOR_META:
        key = meta["key"]
        row_info: dict[str, Any] = {
            "key": key,
            "label": alpha_label if key == "alpha_score" else meta["label"],
            "direction": meta["direction"],
            "desc": alpha_desc if key == "alpha_score" else meta["desc"],
        }
        for h in (5, 10):
            vals = ic_series[key][h]
            if vals:
                arr = np.asarray(vals, dtype=np.float64)
                mean_ic = float(np.mean(arr))
                std_ic = float(np.std(arr))
                icir = (mean_ic / std_ic) if std_ic > 1e-9 else 0.0
                row_info[f"ic_{h}d"] = round(mean_ic, 4)
                row_info[f"icir_{h}d"] = round(icir, 3)
                row_info[f"pos_rate_{h}d"] = round(float(np.mean(arr > 0)) * 100.0, 1)
                row_info[f"days_{h}d"] = len(vals)
            else:
                row_info[f"ic_{h}d"] = None
                row_info[f"icir_{h}d"] = None
                row_info[f"pos_rate_{h}d"] = None
                row_info[f"days_{h}d"] = 0
        ic_ref = row_info.get("ic_5d")
        icir_ref = row_info.get("icir_5d")
        if ic_ref is None:
            verdict = "样本不足"
        elif ic_ref >= 0.025 and (icir_ref or 0) >= 0.25:
            verdict = "正向显著"
        elif ic_ref <= -0.025 and (icir_ref or 0) <= -0.25:
            verdict = "反向有效"
        elif abs(ic_ref) >= 0.015:
            verdict = "弱信号参考"
        else:
            verdict = "区分度偏弱"
        row_info["verdict"] = verdict
        factor_reports.append(row_info)

    quantiles_out = []
    for qi in range(5):
        ql = f"Q{qi + 1}" + (" (最低分)" if qi == 0 else " (最高分)" if qi == 4 else "")
        quantiles_out.append(
            {
                "quantile": f"Q{qi + 1}",
                "label": ql,
                "ret_5d": round(float(np.mean(quantile_returns[5][qi])), 3) if quantile_returns[5][qi] else None,
                "ret_10d": round(float(np.mean(quantile_returns[10][qi])), 3) if quantile_returns[10][qi] else None,
            }
        )

    q_summary = {
        f"q5_minus_q1_{h}d": (
            round(quantiles_out[4][f"ret_{h}d"] - quantiles_out[0][f"ret_{h}d"], 3)
            if quantiles_out[4][f"ret_{h}d"] is not None and quantiles_out[0][f"ret_{h}d"] is not None
            else None
        )
        for h in (5, 10)
    }

    label_by_key = {m["key"]: m["label"] for m in FACTOR_META}
    annual_stats = []
    for yr in sorted(annual_ic):
        a_ics = annual_ic[yr].get("alpha_score") or []
        qdiffs = annual_qdiff.get(yr) or []
        best_key = ""
        best_abs = -1.0
        best_val = 0.0
        for k in FACTOR_KEYS:
            if k == "alpha_score":
                continue
            vals = annual_ic[yr].get(k) or []
            if vals:
                m = float(np.mean(vals))
                if abs(m) > best_abs:
                    best_abs = abs(m)
                    best_key = k
                    best_val = m
        annual_stats.append(
            {
                "year": yr,
                "sample_days": len(a_ics),
                "alpha_ic_5d": round(float(np.mean(a_ics)), 4) if a_ics else None,
                "q5_minus_q1_5d": round(float(np.mean(qdiffs)), 3) if qdiffs else None,
                "best_factor": label_by_key.get(best_key, "--"),
                "best_factor_ic": round(best_val, 4) if best_key else None,
            }
        )

    factor_report = {
        "mode": mode_norm,
        "years": years,
        "rebalance_step": step,
        "sample_days": valid_days,
        "avg_universe_per_day": round(total_cross / max(1, valid_days), 1),
        "span": f"{_ms_to_ymd(sample_dates[0])} 至 {_ms_to_ymd(sample_dates[-1])}",
        "factors": factor_reports,
        "quantiles": quantiles_out,
        "quantile_summary": q_summary,
        "annual_stats": annual_stats,
    }

    cash = float(initial_cash)
    holdings: dict[str, dict[str, Any]] = {}
    trades: list[dict[str, Any]] = []
    writeoffs: list[dict[str, Any]] = []
    nav_curve: list[dict[str, Any]] = []
    peak_equity = cash
    max_drawdown = 0.0
    closed_trades = 0
    win_trades = 0
    exits = _extract_exits(names)
    long_dd_guard = trade_guard.DrawdownCircuitGuard(
        initial_equity=cash,
        drawdown_circuit_pct=drawdown_circuit_pct,
        drawdown_scale_pct=12.0,
        enable_recovery=enable_circuit_recovery,
        cooldown_steps=circuit_cooldown_steps,
        probe_scale_factor=circuit_probe_scale,
        probe_steps=circuit_probe_steps,
    )
    exec_stats = {
        "blocked_limit_up": 0,
        "blocked_limit_down": 0,
        "blocked_suspension": 0,
        "blocked_risk_gate": 0,
        "blocked_st_delisting": 0,
        "scaled_buys": 0,
        "slippage_bps": float(slippage_bps),
        "drawdown_circuit_pct": drawdown_circuit_pct if enable_risk_guard else None,
        "circuit_recovery_enabled": bool(enable_circuit_recovery) if enable_risk_guard else False,
        "circuit_cooldown_steps": long_dd_guard.cooldown_steps if (enable_risk_guard and enable_circuit_recovery) else None,
        "circuit_probe_scale": round(long_dd_guard.probe_scale_factor, 2) if (enable_risk_guard and enable_circuit_recovery) else None,
        "circuit_triggers": 0,
        "circuit_recoveries": 0,
        "circuit_trigger_dates": [],
        "probe_buys": 0,
        "writeoff_count": 0,
        "writeoff_amount": 0.0,
        "final_risk_state": "normal" if enable_risk_guard else "disabled",
        "final_risk_peak_equity": round(cash, 2),
    }
    long_risk_limits = trade_guard.RiskLimits(
        max_single_position_pct=max(35.0, 100.0 / topk + 5.0),
        max_sector_positions=0,
        max_daily_buys=max_daily_buys,
        drawdown_scale_pct=12.0,
        drawdown_circuit_pct=drawdown_circuit_pct,
    )
    exec_to_sample = {e: t for t, e in exec_map.items()}

    def _rebalance(t_ms: int) -> None:
        """仅在 sample_dates 的次日开盘调仓；净值与回撤由外层逐日盯市推进。"""
        nonlocal cash, closed_trades, win_trades
        e_ms = exec_map[t_ms]
        e_ymd = _ms_to_ymd(e_ms)
        ranked = sorted(cross_ranked[t_ms], key=lambda x: (-x[0], x[1]))
        rank_pos = {c: p for p, (_, c) in enumerate(ranked)}
        score_map = {c: s for s, c in ranked}
        day_bars = exec_bars[e_ms]

        sell_cands = [
            (rank_pos.get(c, 999999), c)
            for c, pos in holdings.items()
            if pos["buy_date_ms"] < e_ms and rank_pos.get(c, 999999) >= topk
        ]
        sell_cands.sort(key=lambda x: (-x[0], x[1]))
        for _, code in sell_cands[:n_drop]:
            bar = day_bars.get(code)
            if not bar:
                exec_stats["blocked_suspension"] += 1
                continue
            can_sell, block_reason = trade_guard.check_open_execution(
                side="sell",
                open_price=bar[0],
                volume=bar[4],
                prev_close=bar[5],
                code=code,
                name=_trade_name(names, e_ms, code),
                list_date=_extract_list_date(names, code),
                trade_date=e_ymd,
            )
            if not can_sell:
                if "跌停" in block_reason:
                    exec_stats["blocked_limit_down"] += 1
                else:
                    exec_stats["blocked_suspension"] += 1
                continue
            open_p = trade_guard.apply_slippage(bar[0], "sell", slippage_bps)
            pos = holdings.pop(code)
            shares = int(pos["shares"])
            gross = round(open_p * shares, 2)
            fee = _sell_fee(gross, trade_date_ymd=e_ymd, code=code)
            net_in = round(gross - fee, 2)
            pnl = round(net_in - pos["cost"] * shares, 2)
            cash = round(cash + net_in, 2)
            closed_trades += 1
            if pnl > 0:
                win_trades += 1
            rp = rank_pos.get(code)
            sell_reason = (
                f"跌出前{topk}名（#{rp + 1}）换弱卖出"
                if rp is not None
                else f"移出可买池（ST/退市或停牌）卖出"
            )
            trades.append(
                {
                    "date": e_ymd,
                    "side": "sell",
                    "code": code,
                    "name": _trade_name(names, e_ms, code),
                    "price": round(open_p, 2),
                    "shares": shares,
                    "fee": fee,
                    "pnl": pnl,
                    "reason": sell_reason,
                }
            )

        slots = topk - len(holdings)
        day_buys = 0
        if slots > 0 and cash > 1000.0:
            for _, code in ranked[: topk * 2]:
                if slots <= 0:
                    break
                if code in holdings:
                    continue
                bar = day_bars.get(code)
                if not bar:
                    continue
                if clean_filter and _name_blocks_entry(_name_on(names, e_ms, code)):
                    # 信号日后、开盘生效的 ST/退市整理状态：禁止新买。
                    exec_stats["blocked_st_delisting"] += 1
                    continue
                can_buy, block_reason = trade_guard.check_open_execution(
                    side="buy",
                    open_price=bar[0],
                    volume=bar[4],
                    prev_close=bar[5],
                    code=code,
                    name=_trade_name(names, e_ms, code),
                    list_date=_extract_list_date(names, code),
                    trade_date=e_ymd,
                )
                if not can_buy:
                    if "涨停" in block_reason:
                        exec_stats["blocked_limit_up"] += 1
                    else:
                        exec_stats["blocked_suspension"] += 1
                    continue
                open_p = trade_guard.apply_slippage(bar[0], "buy", slippage_bps)
                total_eq_est = cash + sum(p["shares"] * p["last_price"] for p in holdings.values())
                budget = min(cash * 0.995, total_eq_est / topk)
                if enable_risk_guard:
                    long_dd_guard.check_pre_buy(total_eq_est)
                    gate = trade_guard.evaluate_pre_trade_risk(
                        code=code,
                        planned_amount=budget,
                        total_equity=total_eq_est,
                        peak_equity=long_dd_guard.risk_peak_equity,
                        daily_buy_count=day_buys,
                        limits=long_risk_limits,
                        circuit_open=long_dd_guard.is_circuit_open,
                        scale_cap=long_dd_guard.position_scale_cap,
                    )
                    if not gate["allowed"]:
                        exec_stats["blocked_risk_gate"] += 1
                        continue
                    if gate["scale_factor"] < 1.0:
                        budget *= gate["scale_factor"]
                        exec_stats["scaled_buys"] += 1
                shares = int(budget // (open_p * LOT_SIZE)) * LOT_SIZE
                if shares < LOT_SIZE:
                    continue
                gross = round(open_p * shares, 2)
                fee = _buy_fee(gross, trade_date_ymd=e_ymd, code=code)
                if gross + fee > cash:
                    shares -= LOT_SIZE
                    if shares < LOT_SIZE:
                        continue
                    gross = round(open_p * shares, 2)
                    fee = _buy_fee(gross, trade_date_ymd=e_ymd, code=code)
                cash = round(cash - gross - fee, 2)
                day_buys += 1
                if enable_risk_guard:
                    long_dd_guard.record_buy()
                holdings[code] = {
                    "shares": shares,
                    "cost": (gross + fee) / shares,
                    "last_price": open_p,
                    "buy_date_ms": e_ms,
                    "last_quote_ms": e_ms,
                }
                slots -= 1
                trades.append(
                    {
                        "date": e_ymd,
                        "side": "buy",
                        "code": code,
                        "name": _trade_name(names, e_ms, code),
                        "price": round(open_p, 2),
                        "shares": shares,
                        "fee": fee,
                        "pnl": None,
                        "reason": f"Alpha分 {score_map.get(code, 0):.1f} 进入前{topk}建仓",
                    }
                )

    # 逐日盯市：调仓仍只在 sample_dates 次日开盘，但持仓市值、净值、回撤与熔断状态机每个交易日推进。
    for di in range(base_idx, last_idx + 1):
        d_ms = sorted_dates[di]
        d_ymd = _ms_to_ymd(d_ms)
        t_ms = exec_to_sample.get(d_ms)
        if t_ms is not None:
            _rebalance(t_ms)

        mv = 0.0
        for code in sorted(holdings):
            pos = holdings[code]
            arr = daily_close.get(code)
            px = float(arr[di - base_idx]) if arr is not None else float("nan")
            if math.isfinite(px) and px > 0:
                pos["last_price"] = px
                pos["last_quote_ms"] = d_ms
            else:
                last_day_ms = exits.get(code)
                if last_day_ms is not None and d_ms > last_day_ms:
                    # 超过最后可交易日且无行情：按退市零回收压力测试核销，不伪造成交。
                    held_shares = int(pos["shares"])
                    last_price = float(pos["last_price"])
                    writeoff_amount = round(held_shares * last_price, 2)
                    cost_amount = round(float(pos["cost"]) * held_shares, 2)
                    last_quote_ms = int(pos.get("last_quote_ms", pos["buy_date_ms"]))
                    last_ymd = _ms_to_ymd(last_quote_ms)
                    holdings.pop(code)
                    writeoffs.append(
                        {
                            "date": d_ymd,
                            "date_ms": d_ms,
                            "code": code,
                            "name": _trade_name(names, last_day_ms, code),
                            "shares": held_shares,
                            "last_price": round(last_price, 2),
                            "amount": writeoff_amount,
                            "cost_amount": cost_amount,
                            "pnl": round(-cost_amount, 2),
                            "recovery": 0.0,
                            "last_tradable_date": last_ymd,
                            "reason": f"超过最后可交易日({_ms_to_ymd(last_day_ms)})且无行情，按退市零回收压力测试核销",
                        }
                    )
                    exec_stats["writeoff_count"] += 1
                    exec_stats["writeoff_amount"] = round(exec_stats["writeoff_amount"] + writeoff_amount, 2)
                    closed_trades += 1  # 核销视作一笔亏损平仓，计入胜率分母
                    continue
            mv += pos["shares"] * pos["last_price"]
        equity = round(cash + mv, 2)
        if equity > peak_equity:
            peak_equity = equity
        dd = ((peak_equity - equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0
        if dd > max_drawdown:
            max_drawdown = dd
        if enable_risk_guard:
            guard_step = long_dd_guard.on_period_end(equity, has_holdings=bool(holdings))
            if guard_step["event"] in ("circuit_triggered", "circuit_retriggered"):
                exec_stats["circuit_trigger_dates"].append(d_ymd)
        nav_curve.append({"date": d_ymd, "equity": equity})

    if enable_risk_guard:
        exec_stats.update(long_dd_guard.snapshot())
    else:
        exec_stats["final_risk_peak_equity"] = round(peak_equity, 2)

    final_equity = nav_curve[-1]["equity"] if nav_curve else round(cash, 2)
    topk_report = {
        "mode": mode_norm,
        "clean_filter": bool(clean_filter),
        "years": years,
        "rebalance_step": step,
        "mtm_frequency": "daily",
        "topk": topk,
        "n_drop": n_drop,
        "initial_cash": round(initial_cash, 2),
        "final_equity": final_equity,
        "total_return_pct": round((final_equity / initial_cash - 1.0) * 100.0, 2),
        "max_drawdown_pct": round(max_drawdown, 2),
        "trade_count": len(trades),
        "closed_trades": closed_trades,
        "win_rate_pct": round(win_trades / closed_trades * 100.0, 1) if closed_trades > 0 else None,
        "execution_stats": exec_stats,
        "nav_curve": nav_curve,
        "trades": trades[-80:][::-1],
        "writeoffs": writeoffs[-40:][::-1],
        "universe": len(seen_codes),
    }
    return factor_report, topk_report
