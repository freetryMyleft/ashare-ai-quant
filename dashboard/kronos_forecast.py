"""Kronos 金融 K 线大模型调度与缓存模块（主进程零 torch 依赖）。

- 就绪时通过子进程调用隔离环境 `dashboard/.kronos-env/bin/python` 运行 `kronos_worker.py`。
- 环境不可用或推理异常时，自动回退纯 NumPy 统计基线（engine="fallback-numpy"），保证接口结构一致。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
KRONOS_REPO_DIR = BASE_DIR / ".kronos-repo"
KRONOS_VENV_PYTHON = BASE_DIR / ".kronos-env" / "bin" / "python"
KRONOS_WORKER_PATH = BASE_DIR / "kronos_worker.py"
CACHE_DIR = BASE_DIR / ".sim-portfolio" / "kronos_cache"
CALENDAR_CACHE_PATH = BASE_DIR / ".sim-portfolio" / "trading_calendar.json"
DAILY_PICKS_DIR = BASE_DIR / ".daily-picks"

SH_TZ = timezone(timedelta(hours=8))

MODEL_SPECS: dict[str, tuple[str, str, int]] = {
    "Kronos-small": ("NeoQuasar/Kronos-small", "NeoQuasar/Kronos-Tokenizer-base", 512),
    "Kronos-mini": ("NeoQuasar/Kronos-mini", "NeoQuasar/Kronos-Tokenizer-2k", 2048),
    "Kronos-base": ("NeoQuasar/Kronos-base", "NeoQuasar/Kronos-Tokenizer-base", 512),
}

DEFAULT_MODEL = "Kronos-small"
DEFAULT_TEMPERATURE = 0.6
DEFAULT_TOP_P = 0.85
MAX_INFER_BARS = 90
MIN_BARS = 20
CACHE_KEY_HASH_BARS = 30
WORKER_TIMEOUT_SEC = 180
DISCLAIMER = "仅基于历史量价序列的模型推演，不包含公告/突发消息/政策面，不构成投资建议。"
INDEX_CODES: frozenset[str] = frozenset(
    {"000001.SH", "399001.SZ", "399006.SZ", "000300.SH", "000688.SH", "000852.SH"}
)


def _expand_holiday_ranges(ranges: Sequence[tuple[str, str]]) -> frozenset[str]:
    days: set[str] = set()
    for start_s, end_s in ranges:
        cur = date.fromisoformat(start_s)
        end = date.fromisoformat(end_s)
        while cur <= end:
            days.add(cur.isoformat())
            cur += timedelta(days=1)
    return frozenset(days)


# 中国 A 股主要法定休市日表（2025–2027，依国务院办公厅及沪深北交易所公告；调休周末股市均休市）
DEFAULT_HOLIDAYS_2025_2027: frozenset[str] = _expand_holiday_ranges(
    [
        # 2025：元旦、春节、清明、劳动节、端午、国庆+中秋
        ("2025-01-01", "2025-01-01"),
        ("2025-01-28", "2025-02-04"),
        ("2025-04-04", "2025-04-06"),
        ("2025-05-01", "2025-05-05"),
        ("2025-05-31", "2025-06-02"),
        ("2025-10-01", "2025-10-08"),
        # 2026：元旦、春节、清明、劳动节、端午、中秋、国庆
        ("2026-01-01", "2026-01-03"),
        ("2026-02-15", "2026-02-23"),
        ("2026-04-04", "2026-04-06"),
        ("2026-05-01", "2026-05-05"),
        ("2026-06-19", "2026-06-21"),
        ("2026-09-25", "2026-09-27"),
        ("2026-10-01", "2026-10-07"),
        # 2027：元旦、春节、清明、劳动节、端午、中秋、国庆
        ("2027-01-01", "2027-01-03"),
        ("2027-02-05", "2027-02-13"),
        ("2027-04-03", "2027-04-05"),
        ("2027-05-01", "2027-05-05"),
        ("2027-06-09", "2027-06-09"),
        ("2027-09-15", "2027-09-15"),
        ("2027-10-01", "2027-10-07"),
    ]
)

_MEM_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()


def validate_model_key(model_key: str | None) -> str:
    key = (model_key or DEFAULT_MODEL).strip()
    if key not in MODEL_SPECS:
        allowed = ", ".join(MODEL_SPECS.keys())
        raise ValueError(f"不支持的模型: {key}（可选: {allowed}）")
    return key


def kronos_status() -> dict[str, Any]:
    repo_ok = (KRONOS_REPO_DIR / "model" / "kronos.py").exists()
    venv_ok = KRONOS_VENV_PYTHON.exists()
    worker_ok = KRONOS_WORKER_PATH.exists()
    ready = bool(repo_ok and venv_ok and worker_ok)
    return {
        "ready": ready,
        "repo_ready": repo_ok,
        "venv_ready": venv_ok,
        "worker_ready": worker_ok,
        "default_model": DEFAULT_MODEL,
        "models": list(MODEL_SPECS.keys()),
        "repo_dir": str(KRONOS_REPO_DIR),
        "venv_python": str(KRONOS_VENV_PYTHON),
    }


def _bar_date_str(bar: dict[str, Any]) -> str:
    raw_date = bar.get("date")
    if isinstance(raw_date, str) and len(raw_date) >= 10:
        return raw_date[:10]
    ms = bar.get("date_ms")
    if ms is None:
        return ""
    try:
        dt = datetime.fromtimestamp(float(ms) / 1000.0, tz=SH_TZ)
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError, OSError):
        return ""


def normalize_bars(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将 dashboard K 线列表清洗成升序、无缺失值的标准 OHLCVA 序列。"""
    by_date: dict[str, dict[str, Any]] = {}
    for b in bars or []:
        if not isinstance(b, dict):
            continue
        d_str = _bar_date_str(b)
        if not d_str:
            continue
        try:
            o = float(b.get("open_price", b.get("open")))
            h = float(b.get("high_price", b.get("high")))
            l = float(b.get("low_price", b.get("low")))
            c = float(b.get("close_price", b.get("close")))
        except (ValueError, TypeError):
            continue
        if not all(math.isfinite(x) and x > 0 for x in (o, h, l, c)):
            continue
        try:
            v = float(b.get("volume") or 0.0)
            if not math.isfinite(v) or v < 0:
                v = 0.0
        except (ValueError, TypeError):
            v = 0.0
        amt_raw = b.get("turnover", b.get("amount"))
        try:
            amt = float(amt_raw) if amt_raw is not None else v * (o + h + l + c) / 4.0
            if not math.isfinite(amt) or amt < 0:
                amt = v * (o + h + l + c) / 4.0
        except (ValueError, TypeError):
            amt = v * (o + h + l + c) / 4.0

        by_date[d_str] = {
            "date": d_str,
            "open": o,
            "high": max(h, o, c),
            "low": min(l, o, c),
            "close": c,
            "volume": v,
            "amount": amt,
        }

    return [by_date[k] for k in sorted(by_date.keys())]


def _normalize_date_token(value: Any) -> str | None:
    """将日期字符串或毫秒时间戳统一规范为 YYYY-MM-DD。"""
    if isinstance(value, Mapping):
        for k in ("date", "trade_date", "date_ms"):
            if k in value and value[k] is not None:
                norm = _normalize_date_token(value[k])
                if norm:
                    return norm
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            return None
        try:
            sec = float(value) / 1000.0 if abs(float(value)) > 1e11 else float(value)
            return datetime.fromtimestamp(sec, tz=SH_TZ).strftime("%Y-%m-%d")
        except (ValueError, TypeError, OSError, OverflowError):
            return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, datetime):
        return value.astimezone(SH_TZ).date().isoformat() if value.tzinfo else value.date().isoformat()
    if isinstance(value, str):
        raw = value.strip()
        if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
            cand = raw[:10]
            try:
                date.fromisoformat(cand)
                return cand
            except ValueError:
                return None
        digits = raw.replace("-", "").replace("/", "")
        if len(digits) == 8 and digits.isdigit():
            try:
                return datetime.strptime(digits, "%Y%m%d").date().isoformat()
            except ValueError:
                return None
    return None


def _normalize_calendar_dates(raw: Any) -> frozenset[str]:
    """兼容 list/set/dict 结构的交易日历缓存并提取 YYYY-MM-DD 集合。"""
    if raw is None:
        return frozenset()
    items: Iterable[Any]
    if isinstance(raw, Mapping):
        for key in ("trading_dates", "dates", "item", "calendar"):
            val = raw.get(key)
            if isinstance(val, (list, tuple, set, frozenset)):
                items = val
                break
        else:
            items = raw.keys()
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = raw
    else:
        return frozenset()

    out: set[str] = set()
    for entry in items:
        norm = _normalize_date_token(entry)
        if norm:
            out.add(norm)
    return frozenset(out)


def _load_local_trading_calendar(calendar_path: Path | None = None) -> frozenset[str]:
    """优先读取本地 A 股交易日历缓存；缺失或损坏时返回空集合。"""
    candidates: list[Path] = []
    if calendar_path is not None:
        candidates.append(Path(calendar_path))
    else:
        candidates.append(CALENDAR_CACHE_PATH)
        if DAILY_PICKS_DIR.is_dir():
            try:
                dated = sorted(
                    (p / "calendar.json" for p in DAILY_PICKS_DIR.iterdir() if p.is_dir() and (p / "calendar.json").is_file()),
                    reverse=True,
                )
                candidates.extend(dated[:1])
            except OSError:
                pass

    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        dates = _normalize_calendar_dates(raw)
        if dates:
            return dates
    return frozenset()


def next_trading_dates(
    last_date_str: str,
    count: int,
    *,
    trading_calendar: Iterable[Any] | None = None,
    holidays: Iterable[Any] | None = None,
    calendar_path: Path | None = None,
) -> list[str]:
    """生成未来 count 个 A 股交易日 YYYY-MM-DD。

    优先级：
    1. 显式注入的 trading_calendar（覆盖范围内严格按注入集合判断）；
    2. 本地 A 股交易日历缓存（CALENDAR_CACHE_PATH 或最新 .daily-picks/*/calendar.json）；
    3. 内置 2025–2027 中国主要法定节假日表 + 跳过周末（超出日历覆盖范围时自动衔接）。
    """
    if count <= 0:
        return []
    dt = datetime.strptime(last_date_str[:10], "%Y-%m-%d").date()

    if trading_calendar is not None:
        cal_dates = _normalize_calendar_dates(list(trading_calendar))
    else:
        cal_dates = _load_local_trading_calendar(calendar_path)
    max_cal = max(cal_dates) if cal_dates else ""

    if holidays is not None:
        active_holidays = _normalize_calendar_dates(list(holidays))
    else:
        active_holidays = DEFAULT_HOLIDAYS_2025_2027

    out: list[str] = []
    cur = dt
    max_steps = max(366, count * 15)
    for _ in range(max_steps):
        if len(out) >= count:
            break
        cur = cur + timedelta(days=1)
        cur_str = cur.strftime("%Y-%m-%d")
        if cal_dates and cur_str <= max_cal:
            if cur_str in cal_dates:
                out.append(cur_str)
            continue
        if cur.weekday() < 5 and cur_str not in active_holidays:
            out.append(cur_str)
    return out


def _build_summary(
    last_close: float,
    forecast: list[dict[str, Any]],
    up_prob_pct: float,
) -> dict[str, Any]:
    pred_close = float(forecast[-1]["close"])
    expected_ret = ((pred_close - last_close) / last_close) * 100.0 if last_close > 0 else 0.0
    max_up = max(((float(p["upper"]) - last_close) / last_close) * 100.0 for p in forecast) if last_close > 0 else 0.0
    max_dn = min(((float(p["lower"]) - last_close) / last_close) * 100.0 for p in forecast) if last_close > 0 else 0.0
    if expected_ret >= 1.5 and up_prob_pct >= 55:
        direction = "偏多"
    elif expected_ret <= -1.5 and up_prob_pct <= 45:
        direction = "偏空"
    else:
        direction = "震荡"
    return {
        "pred_close": round(pred_close, 4),
        "expected_return_pct": round(expected_ret, 2),
        "max_upside_pct": round(max_up, 2),
        "max_downside_pct": round(max_dn, 2),
        "up_prob_pct": round(float(up_prob_pct), 1),
        "direction": direction,
        "disclaimer": DISCLAIMER,
    }


def _build_action_plan(
    last_close: float,
    forecast: list[dict[str, Any]],
    summary: dict[str, Any],
) -> dict[str, Any]:
    """根据 Kronos 预测路径与风控夹逼规则，生成可执行的防守位/止损位/止盈位与持仓建议。"""
    lc = float(last_close) if last_close > 0 else 1.0
    digits = 3 if lc < 20 else 2

    raw_low = min(min(float(p.get("lower", p["close"])), float(p.get("low", p["close"]))) for p in forecast)
    raw_high = max(max(float(p.get("upper", p["close"])), float(p.get("high", p["close"]))) for p in forecast)

    def_lo, def_hi = lc * 0.94, lc * 0.985
    defense_clamped = raw_low < def_lo or raw_low > def_hi
    defense_price = round(min(max(raw_low, def_lo), def_hi), digits)

    stop_lo = lc * 0.90
    stop_hi = min(defense_price * 0.985, lc * 0.97)
    stop_raw = min(raw_low, defense_price * 0.985)
    stop_clamped = stop_raw < stop_lo or stop_raw > stop_hi
    stop_loss_price = round(min(max(stop_raw, stop_lo), stop_hi), digits)
    # 保证四舍五入后仍严格满足 stop_loss_price < defense_price < lc
    step = 10 ** (-digits)
    if stop_loss_price >= defense_price:
        stop_loss_price = round(max(stop_lo, defense_price - step), digits)

    tp_lo, tp_hi = lc * 1.03, lc * 1.18
    tp_clamped = raw_high < tp_lo or raw_high > tp_hi
    take_profit_price = round(min(max(raw_high, tp_lo), tp_hi), digits)
    if take_profit_price <= lc:
        take_profit_price = round(lc + step, digits)

    defense_pct = round((defense_price - lc) / lc * 100.0, 2)
    stop_loss_pct = round((stop_loss_price - lc) / lc * 100.0, 2)
    take_profit_pct = round((take_profit_price - lc) / lc * 100.0, 2)
    risk_per_share = max(1e-6, lc - stop_loss_price)
    rr = round((take_profit_price - lc) / risk_per_share, 2)

    direction = str(summary.get("direction") or "震荡")
    exp_ret = float(summary.get("expected_return_pct") or 0.0)
    up_prob = float(summary.get("up_prob_pct") if summary.get("up_prob_pct") is not None else 50.0)

    if direction == "偏多" and up_prob >= 60.0 and rr >= 1.5:
        action_label = "持有待涨 / 上移防守"
        action_tone = "bull"
        position_hint = "保持现有仓位，可把防守位上移至建议防守位；跌破防守位先减半，接近止盈位分批锁利。"
    elif direction == "偏多":
        action_label = "谨慎持有 / 逢高分批止盈"
        action_tone = "bull"
        position_hint = "顺势持有但留意上方压力，反弹至止盈位附近先落袋 1/3~1/2 仓位，守住防守位再看高。"
    elif direction == "偏空" and (exp_ret <= -5.0 or up_prob <= 25.0):
        action_label = "控制回撤 / 逢反抽减仓"
        action_tone = "bear"
        position_hint = "模型短期偏弱，建议优先逢反抽减仓 1/3~1/2，严守止损位，暂不盲目补仓。"
    elif direction == "偏空":
        action_label = "收缩防守 / 破位止损"
        action_tone = "bear"
        position_hint = "短期动能偏弱，暂不加仓，把防守位贴近现价；一旦跌破止损位按纪律果断退出。"
    else:
        action_label = "区间观望 / 严守防守"
        action_tone = "neutral"
        position_hint = "方向暂不明确，不建议追高；守住防守位继续观察，放量跌破防守位先减仓控险。"

    clamped = bool(defense_clamped or stop_clamped or tp_clamped)
    return {
        "defense_price": defense_price,
        "defense_pct": defense_pct,
        "stop_loss_price": stop_loss_price,
        "stop_loss_pct": stop_loss_pct,
        "take_profit_price": take_profit_price,
        "take_profit_pct": take_profit_pct,
        "risk_reward_ratio": rr,
        "action_label": action_label,
        "action_tone": action_tone,
        "position_hint": position_hint,
        "clamped": clamped,
    }


def _ensure_plan(result: dict[str, Any]) -> dict[str, Any]:
    """确保结果（含旧磁盘/内存缓存）都包含最新的 plan 字段。"""
    if isinstance(result, dict) and not result.get("plan") and result.get("forecast"):
        lc = float(result.get("last_close") or result["forecast"][0].get("open") or 1.0)
        sm = result.get("summary") or _build_summary(lc, result["forecast"], 50.0)
        result = dict(result)
        result["plan"] = _build_action_plan(lc, result["forecast"], sm)
    return result


def _fallback_numpy_forecast(
    clean_bars: list[dict[str, Any]],
    future_dates: list[str],
    samples: int,
) -> tuple[list[dict[str, Any]], float, int]:
    """纯 NumPy 漂移-波动率蒙特卡洛基线（环境未就绪或 worker 失败时无缝回退）。"""
    t0 = time.monotonic()
    closes = np.array([b["close"] for b in clean_bars], dtype=np.float64)
    log_rets = np.diff(np.log(closes[-min(len(closes), 61) :]))
    mu = float(np.clip(np.mean(log_rets), -0.015, 0.015))
    sigma = float(np.clip(np.std(log_rets, ddof=1) if len(log_rets) > 1 else 0.02, 0.008, 0.06))
    last_close = float(closes[-1])
    pred_len = len(future_dates)

    # 确定性种子，确保同日重复请求稳定
    seed_val = int(hashlib.md5(f"{clean_bars[-1]['date']}:{last_close:.4f}".encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed_val)
    n_paths = max(64, samples * 32)
    shocks = rng.normal(loc=mu, scale=sigma, size=(n_paths, pred_len))
    cum_paths = last_close * np.exp(np.cumsum(shocks, axis=1))

    mean_path = np.mean(cum_paths, axis=0)
    p15_path = np.percentile(cum_paths, 15, axis=0)
    p85_path = np.percentile(cum_paths, 85, axis=0)

    forecast: list[dict[str, Any]] = []
    prev_c = last_close
    for i, d_str in enumerate(future_dates):
        c = float(max(0.01, mean_path[i]))
        o = prev_c
        spread = float(max(0.005 * c, (p85_path[i] - p15_path[i]) * 0.35))
        hi = max(o, c) + spread * 0.5
        lo = max(0.01, min(o, c) - spread * 0.5)
        upper = float(max(p85_path[i], c))
        lower = float(max(0.01, min(p15_path[i], c)))
        forecast.append(
            {
                "date": d_str,
                "open": round(o, 4),
                "high": round(hi, 4),
                "low": round(lo, 4),
                "close": round(c, 4),
                "upper": round(upper, 4),
                "lower": round(lower, 4),
            }
        )
        prev_c = c

    up_prob = float(np.mean(cum_paths[:, -1] > last_close) * 100.0)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return forecast, up_prob, elapsed_ms


def _daily_limit_for_code(thscode: str, is_index: bool = False) -> float:
    """返回 A 股/ETF/宽基指数的单日物理涨跌幅约束比例。"""
    code = str(thscode or "").strip().upper()
    if is_index or code in INDEX_CODES:
        return 0.05
    sym = code.split(".", 1)[0]
    if code.endswith(".BJ") or sym.startswith(("4", "8", "92")):
        return 0.30
    if sym.startswith(("300", "301", "688", "689")):
        return 0.20
    return 0.10


def _enforce_ashare_limits(
    thscode: str,
    last_close: float,
    forecast: list[dict[str, Any]],
    *,
    is_index: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """首日连续性锚定 + 逐日 A 股涨跌停物理夹逼，消除反归一化跳变与突破涨跌停的异常预测。"""
    if not forecast or not math.isfinite(last_close) or last_close <= 0:
        return forecast, False

    limit = _daily_limit_for_code(thscode, is_index=is_index)
    gap_cap = 0.015 if (is_index or str(thscode).strip().upper() in INDEX_CODES) else min(0.03, limit * 0.5)
    clamped = False

    # 1. 首日开盘连续性锚定：若预测首日相对 last_close 跳空超阈值，等比平移整条路径保留相对走势形态
    raw_open0 = float(forecast[0].get("open") or forecast[0].get("close") or last_close)
    scale = 1.0
    if raw_open0 > 0:
        lo_open = last_close * (1.0 - gap_cap)
        hi_open = last_close * (1.0 + gap_cap)
        if raw_open0 < lo_open:
            scale = lo_open / raw_open0
            clamped = True
        elif raw_open0 > hi_open:
            scale = hi_open / raw_open0
            clamped = True

    # 2. 逐日涨跌停物理夹逼（保持 low <= min(open, close) <= max(open, close) <= high 且 lower <= close <= upper）
    out: list[dict[str, Any]] = []
    prev_close = float(last_close)
    for row in forecast:
        lo_lim = max(0.01, prev_close * (1.0 - limit))
        hi_lim = max(lo_lim, prev_close * (1.0 + limit))

        def _clamp(val: float) -> float:
            nonlocal clamped
            scaled = val * scale
            if scaled < lo_lim:
                clamped = True
                return lo_lim
            if scaled > hi_lim:
                clamped = True
                return hi_lim
            return scaled

        o = _clamp(float(row.get("open", row.get("close", prev_close))))
        c = _clamp(float(row.get("close", prev_close)))
        h = _clamp(float(row.get("high", max(o, c))))
        l = _clamp(float(row.get("low", min(o, c))))
        up = _clamp(float(row.get("upper", max(h, c))))
        dn = _clamp(float(row.get("lower", min(l, c))))

        hi = max(h, o, c)
        lo = min(l, o, c)
        upper = max(up, c)
        lower = min(dn, c)

        out.append(
            {
                "date": str(row.get("date") or ""),
                "open": round(o, 4),
                "high": round(hi, 4),
                "low": round(lo, 4),
                "close": round(c, 4),
                "upper": round(upper, 4),
                "lower": round(lower, 4),
            }
        )
        prev_close = c

    return out, clamped


def _bars_content_hash(bars: Sequence[Mapping[str, Any]] | None, n: int = CACHE_KEY_HASH_BARS) -> str:
    """对输入 K 线最近 n 根的日期、收盘价与成交量计算 8 位 SHA-256 哈希。"""
    if not bars:
        return ""
    tail = bars[-max(1, int(n)) :]
    canonical: list[list[Any]] = []
    for b in tail:
        if not isinstance(b, Mapping):
            continue
        d_str = _bar_date_str(dict(b))
        raw_c = b.get("close", b.get("close_price"))
        raw_v = b.get("volume", 0.0)
        try:
            c_val = round(float(raw_c), 6) if raw_c is not None else 0.0
        except (ValueError, TypeError):
            c_val = 0.0
        try:
            v_val = round(float(raw_v or 0.0), 4)
        except (ValueError, TypeError):
            v_val = 0.0
        canonical.append([d_str, c_val, v_val])
    if not canonical:
        return ""
    digest = hashlib.sha256(
        json.dumps(canonical, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    return digest[:8]


def _model_version_tag(model_key: str) -> str:
    """安全探测本地 Kronos 代码/权重/配置文件最大 mtime（容错缺失）。"""
    max_mtime = 0
    probe_paths: list[Path] = [
        KRONOS_REPO_DIR / "model" / "kronos.py",
        KRONOS_WORKER_PATH,
    ]
    spec = MODEL_SPECS.get(model_key)
    if spec is not None:
        model_id, tokenizer_id, _ = spec
        hf_roots: list[Path] = []
        hf_home = os.environ.get("HF_HOME")
        if hf_home:
            hf_roots.append(Path(hf_home) / "hub")
        hf_roots.append(Path.home() / ".cache" / "huggingface" / "hub")
        for hub in hf_roots:
            for repo_id in (model_id, tokenizer_id):
                repo_dir = hub / f"models--{repo_id.replace('/', '--')}"
                if repo_dir.is_dir():
                    probe_paths.append(repo_dir)
                    snaps = repo_dir / "snapshots"
                    if snaps.is_dir():
                        try:
                            for snap in snaps.iterdir():
                                if snap.is_dir():
                                    for name in ("config.json", "model.safetensors", "pytorch_model.bin"):
                                        cand = snap / name
                                        if cand.exists():
                                            probe_paths.append(cand)
                        except OSError:
                            pass

    for p in probe_paths:
        try:
            if p.exists():
                mt = int(p.stat().st_mtime)
                if mt > max_mtime:
                    max_mtime = mt
        except OSError:
            continue
    return str(max_mtime)


def _calc_momentum_5d_pct(clean_bars: Sequence[Mapping[str, Any]]) -> float | None:
    """计算预测基准日前 5 个交易日累计涨跌幅（%），用于 5 日动量基准对照。"""
    if len(clean_bars) < 6:
        return None
    try:
        prev_c = float(clean_bars[-6]["close"])
        last_c = float(clean_bars[-1]["close"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(prev_c) and math.isfinite(last_c) and prev_c > 0):
        return None
    return round(((last_c - prev_c) / prev_c) * 100.0, 4)


def _cache_key(
    thscode: str,
    last_date: str,
    pred_len: int,
    model_key: str,
    samples: int,
    *,
    bars: Sequence[Mapping[str, Any]] | None = None,
    model_mtime: int | str | None = None,
) -> str:
    base = f"v2__{thscode.upper()}__{last_date}__{pred_len}__{model_key}__{samples}"
    bar_hash = _bars_content_hash(bars)
    if bar_hash or model_mtime is not None:
        h_part = bar_hash or "nohash"
        m_part = str(model_mtime) if model_mtime is not None else _model_version_tag(model_key)
        return f"{base}__{h_part}__{m_part}"
    return base


def _read_disk_cache(key: str) -> dict[str, Any] | None:
    path = CACHE_DIR / f"{key}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("forecast"):
            return data
    except (OSError, json.JSONDecodeError):
        return None
    return None


def _write_disk_cache(key: str, payload: dict[str, Any]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = CACHE_DIR / f"{key}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _invoke_worker(payload: dict[str, Any], timeout_sec: int = WORKER_TIMEOUT_SEC) -> dict[str, Any]:
    env = os.environ.copy()
    env.setdefault("TOKENIZERS_PARALLELISM", "false")
    env.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    proc = subprocess.run(
        [str(KRONOS_VENV_PYTHON), str(KRONOS_WORKER_PATH)],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        timeout=timeout_sec,
        env=env,
    )
    stdout = (proc.stdout or "").strip()
    if not stdout:
        err = (proc.stderr or "").strip()[:300]
        raise RuntimeError(f"Kronos worker 无输出 (rc={proc.returncode}): {err}")
    last_line = stdout.splitlines()[-1]
    res = json.loads(last_line)
    if proc.returncode != 0 or not res.get("ok"):
        raise RuntimeError(str(res.get("error") or proc.stderr or "worker 推理失败")[:300])
    return res


def _apply_online_calibration(
    result: dict[str, Any],
    *,
    scope: str = "holdings",
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """容错应用在线滚动纠偏画像，绝不阻断预测返回或修改缓存中的原始对象。"""
    try:
        if __package__:
            from . import kronos_eval
        else:
            import kronos_eval
        return kronos_eval.apply_calibration(result, scope=scope, path=ledger_path)
    except Exception:
        return result


def forecast_stock(
    thscode: str,
    bars: list[dict[str, Any]],
    pred_len: int = 5,
    model_key: str = DEFAULT_MODEL,
    samples: int = 5,
    refresh: bool = False,
    allow_fallback: bool = True,
    *,
    eval_scope: str = "holdings",
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """生成单只标的未来 pred_len 个交易日的 Kronos 预测结果。"""
    model_key = validate_model_key(model_key)
    pred_len = max(3, min(20, int(pred_len)))
    samples = max(1, min(10, int(samples)))

    clean_bars = normalize_bars(bars)
    if len(clean_bars) < MIN_BARS:
        raise ValueError(f"历史日线不足 {MIN_BARS} 根（当前 {len(clean_bars)} 根），无法预测")

    model_id, tokenizer_id, max_context = MODEL_SPECS[model_key]
    feed_bars = clean_bars[-min(len(clean_bars), max_context, MAX_INFER_BARS) :]
    last_date = clean_bars[-1]["date"]
    last_close = float(clean_bars[-1]["close"])
    momentum_5d_pct = _calc_momentum_5d_pct(clean_bars)
    key = _cache_key(
        thscode,
        last_date,
        pred_len,
        model_key,
        samples,
        bars=feed_bars,
        model_mtime=_model_version_tag(model_key),
    )

    if not refresh:
        with _CACHE_LOCK:
            mem_hit = _MEM_CACHE.get(key)
        if mem_hit is not None:
            out = _ensure_plan(dict(mem_hit))
            out["cached"] = True
            return _apply_online_calibration(out, scope=eval_scope, ledger_path=ledger_path)
        disk_hit = _read_disk_cache(key)
        if disk_hit is not None:
            disk_hit = _ensure_plan(disk_hit)
            with _CACHE_LOCK:
                _MEM_CACHE[key] = disk_hit
            out = dict(disk_hit)
            out["cached"] = True
            return _apply_online_calibration(out, scope=eval_scope, ledger_path=ledger_path)

    future_dates = next_trading_dates(last_date, pred_len)

    status = kronos_status()
    engine = "kronos"
    device = "cpu"
    elapsed_ms = 0
    up_prob_pct = 50.0
    fallback_reason = None
    forecast: list[dict[str, Any]] = []

    if status["ready"]:
        payload = {
            "repo_dir": str(KRONOS_REPO_DIR),
            "model_id": model_id,
            "tokenizer_id": tokenizer_id,
            "max_context": max_context,
            "pred_len": pred_len,
            "temperature": DEFAULT_TEMPERATURE,
            "top_p": DEFAULT_TOP_P,
            "sample_count": samples,
            "bars": feed_bars,
            "future_dates": future_dates,
        }
        try:
            res = _invoke_worker(payload)
            device = str(res.get("device") or "cpu")
            elapsed_ms = int(res.get("elapsed_ms") or 0)
            raw_up_prob = res.get("up_prob_pct")
            up_prob_pct = float(raw_up_prob) if raw_up_prob is not None else 50.0
            forecast = list(res.get("forecast") or [])
            if len(forecast) != pred_len:
                raise RuntimeError("Kronos 返回长度异常")
        except Exception as exc:
            if not allow_fallback:
                raise
            engine = "fallback-numpy"
            fallback_reason = str(exc)[:200]
            forecast, up_prob_pct, elapsed_ms = _fallback_numpy_forecast(clean_bars, future_dates, samples)
    else:
        if not allow_fallback:
            raise RuntimeError("Kronos 环境未就绪")
        engine = "fallback-numpy"
        fallback_reason = "Kronos 隔离环境未就绪"
        forecast, up_prob_pct, elapsed_ms = _fallback_numpy_forecast(clean_bars, future_dates, samples)

    is_index = eval_scope == "market"
    daily_limit = _daily_limit_for_code(thscode, is_index=is_index)
    forecast, clamped_outliers = _enforce_ashare_limits(thscode, last_close, forecast, is_index=is_index)
    summary = _build_summary(last_close, forecast, up_prob_pct)
    result: dict[str, Any] = {
        "thscode": thscode.upper(),
        "engine": engine,
        "model": model_key if engine == "kronos" else "numpy-mc-baseline",
        "device": device,
        "samples": samples,
        "pred_len": pred_len,
        "last_date": last_date,
        "last_close": round(last_close, 4),
        "momentum_5d_pct": momentum_5d_pct,
        "elapsed_ms": elapsed_ms,
        "cached": False,
        "daily_limit_pct": round(daily_limit * 100.0, 1),
        "clamped_outliers": clamped_outliers,
        "summary": summary,
        "plan": _build_action_plan(last_close, forecast, summary),
        "forecast": forecast,
    }
    if fallback_reason:
        result["fallback_reason"] = fallback_reason

    # 仅缓存真实 kronos 推理结果到磁盘，避免短暂网络问题把 fallback 永久缓存；缓存保留原始结果供后续滚动重纠偏
    if engine == "kronos":
        with _CACHE_LOCK:
            _MEM_CACHE[key] = result
        _write_disk_cache(key, result)

    return _apply_online_calibration(result, scope=eval_scope, ledger_path=ledger_path)


MAX_BATCH_CODES = 20


def forecast_batch(
    bars_by_code: dict[str, list[dict[str, Any]]],
    pred_len: int = 5,
    model_key: str = DEFAULT_MODEL,
    samples: int = 5,
    refresh: bool = False,
    allow_fallback: bool = True,
    *,
    eval_scope: str = "holdings",
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """批量生成多只标的的 Kronos 预测（复用缓存，未命中标的只启动一次 worker）。"""
    t0 = time.monotonic()
    model_key = validate_model_key(model_key)
    pred_len = max(3, min(20, int(pred_len)))
    samples = max(1, min(10, int(samples)))

    # 去重并限制单次最多 MAX_BATCH_CODES 只
    ordered_codes: list[str] = []
    seen: set[str] = set()
    for raw_code in bars_by_code.keys():
        code = str(raw_code).strip().upper()
        if not code or code in seen:
            continue
        seen.add(code)
        ordered_codes.append(code)
        if len(ordered_codes) >= MAX_BATCH_CODES:
            break

    items_out: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    pending: list[dict[str, Any]] = []
    pending_meta: dict[str, tuple[str, float, list[dict[str, Any]], list[str], str]] = {}

    model_id, tokenizer_id, max_context = MODEL_SPECS[model_key]
    model_mtime = _model_version_tag(model_key)

    for code in ordered_codes:
        raw_bars = bars_by_code.get(code) or []
        clean_bars = normalize_bars(raw_bars)
        if len(clean_bars) < MIN_BARS:
            errors[code] = f"历史日线不足 {MIN_BARS} 根（当前 {len(clean_bars)} 根）"
            continue
        feed_bars = clean_bars[-min(len(clean_bars), max_context, MAX_INFER_BARS) :]
        last_date = clean_bars[-1]["date"]
        last_close = float(clean_bars[-1]["close"])
        key = _cache_key(
            code,
            last_date,
            pred_len,
            model_key,
            samples,
            bars=feed_bars,
            model_mtime=model_mtime,
        )

        if not refresh:
            with _CACHE_LOCK:
                mem_hit = _MEM_CACHE.get(key)
            if mem_hit is not None:
                out = _ensure_plan(dict(mem_hit))
                out["cached"] = True
                items_out[code] = out
                continue
            disk_hit = _read_disk_cache(key)
            if disk_hit is not None:
                disk_hit = _ensure_plan(disk_hit)
                with _CACHE_LOCK:
                    _MEM_CACHE[key] = disk_hit
                out = dict(disk_hit)
                out["cached"] = True
                items_out[code] = out
                continue

        future_dates = next_trading_dates(last_date, pred_len)
        pending.append({"thscode": code, "bars": feed_bars, "future_dates": future_dates})
        pending_meta[code] = (last_date, last_close, clean_bars, future_dates, key)

    batch_engine = "kronos"
    batch_device = "cpu"
    worker_err: str | None = None

    if pending:
        status = kronos_status()
        worker_results: dict[str, dict[str, Any]] = {}
        worker_item_errors: dict[str, str] = {}

        if status["ready"]:
            payload = {
                "repo_dir": str(KRONOS_REPO_DIR),
                "model_id": model_id,
                "tokenizer_id": tokenizer_id,
                "max_context": max_context,
                "pred_len": pred_len,
                "temperature": DEFAULT_TEMPERATURE,
                "top_p": DEFAULT_TOP_P,
                "sample_count": samples,
                "items": pending,
            }
            timeout_sec = max(WORKER_TIMEOUT_SEC, 60 + 25 * len(pending))
            try:
                res = _invoke_worker(payload, timeout_sec=timeout_sec)
                batch_device = str(res.get("device") or "cpu")
                worker_results = dict(res.get("results") or {})
                worker_item_errors = dict(res.get("errors") or {})
            except Exception as exc:
                if not allow_fallback:
                    raise
                worker_err = str(exc)[:200]
                batch_engine = "fallback-numpy"
        else:
            if not allow_fallback:
                raise RuntimeError("Kronos 环境未就绪")
            worker_err = "Kronos 隔离环境未就绪"
            batch_engine = "fallback-numpy"

        for item in pending:
            code = item["thscode"]
            last_date, last_close, clean_bars, future_dates, key = pending_meta[code]
            w_one = worker_results.get(code)
            if w_one and isinstance(w_one.get("forecast"), list) and len(w_one["forecast"]) == pred_len:
                raw_up_prob = w_one.get("up_prob_pct")
                up_prob_pct = float(raw_up_prob) if raw_up_prob is not None else 50.0
                is_index = eval_scope == "market"
                daily_limit = _daily_limit_for_code(code, is_index=is_index)
                fc, clamped_outliers = _enforce_ashare_limits(code, last_close, w_one["forecast"], is_index=is_index)
                sm = _build_summary(last_close, fc, up_prob_pct)
                res_obj: dict[str, Any] = {
                    "thscode": code,
                    "engine": "kronos",
                    "model": model_key,
                    "device": batch_device,
                    "samples": samples,
                    "pred_len": pred_len,
                    "last_date": last_date,
                    "last_close": round(last_close, 4),
                    "momentum_5d_pct": _calc_momentum_5d_pct(clean_bars),
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    "cached": False,
                    "daily_limit_pct": round(daily_limit * 100.0, 1),
                    "clamped_outliers": clamped_outliers,
                    "summary": sm,
                    "plan": _build_action_plan(last_close, fc, sm),
                    "forecast": fc,
                }
                with _CACHE_LOCK:
                    _MEM_CACHE[key] = res_obj
                _write_disk_cache(key, res_obj)
                items_out[code] = res_obj
            elif allow_fallback:
                reason = worker_item_errors.get(code) or worker_err or "Kronos 推理未返回该标的"
                is_index = eval_scope == "market"
                daily_limit = _daily_limit_for_code(code, is_index=is_index)
                raw_fc, up_prob_pct, fb_ms = _fallback_numpy_forecast(clean_bars, future_dates, samples)
                fc, clamped_outliers = _enforce_ashare_limits(code, last_close, raw_fc, is_index=is_index)
                sm = _build_summary(last_close, fc, up_prob_pct)
                items_out[code] = {
                    "thscode": code,
                    "engine": "fallback-numpy",
                    "model": "numpy-mc-baseline",
                    "device": "cpu",
                    "samples": samples,
                    "pred_len": pred_len,
                    "last_date": last_date,
                    "last_close": round(last_close, 4),
                    "momentum_5d_pct": _calc_momentum_5d_pct(clean_bars),
                    "elapsed_ms": fb_ms,
                    "cached": False,
                    "daily_limit_pct": round(daily_limit * 100.0, 1),
                    "clamped_outliers": clamped_outliers,
                    "fallback_reason": reason[:200],
                    "summary": sm,
                    "plan": _build_action_plan(last_close, fc, sm),
                    "forecast": fc,
                }
                if not worker_results:
                    batch_engine = "fallback-numpy"
            else:
                errors[code] = worker_item_errors.get(code) or worker_err or "Kronos 推理失败"
    else:
        # 全部命中缓存时，从命中结果推断展示引擎与设备
        first_hit = next(iter(items_out.values()), None)
        if first_hit:
            batch_engine = str(first_hit.get("engine") or "kronos")
            batch_device = str(first_hit.get("device") or "cpu")

    # 若混有 kronos 与 fallback，标注实际引擎
    engines = {str(v.get("engine")) for v in items_out.values()}
    if "kronos" in engines:
        first_k = next(v for v in items_out.values() if v.get("engine") == "kronos")
        batch_engine = "kronos" if len(engines) == 1 else "mixed"
        batch_device = str(first_k.get("device") or batch_device)
    elif "fallback-numpy" in engines:
        batch_engine = "fallback-numpy"

    calibrated_items = {
        code: _apply_online_calibration(item, scope=eval_scope, ledger_path=ledger_path)
        for code, item in items_out.items()
    }

    return {
        "engine": batch_engine,
        "model": model_key if batch_engine != "fallback-numpy" else "numpy-mc-baseline",
        "device": batch_device,
        "pred_len": pred_len,
        "samples": samples,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "count": len(calibrated_items),
        "items": calibrated_items,
        "errors": errors,
    }


LATEST_SNAPSHOT_PATH = BASE_DIR / ".sim-portfolio" / "kronos_latest.json"


def save_latest_snapshot(
    batch_result: dict[str, Any],
    sources: dict[str, str] | None = None,
    ran_at: str | None = None,
    *,
    merge: bool = True,
    path: Path | None = None,
) -> dict[str, Any]:
    """原子落盘最新一次 Kronos 批量预测快照（可选与现有快照合并）。"""
    target = Path(path) if path is not None else LATEST_SNAPSHOT_PATH
    now_str = ran_at or datetime.now(SH_TZ).isoformat(timespec="seconds")

    merged_items: dict[str, Any] = {}
    merged_sources: dict[str, str] = {}
    merged_errors: dict[str, str] = {}
    if merge and target.exists():
        try:
            old = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                if isinstance(old.get("items"), dict):
                    merged_items.update(old["items"])
                if isinstance(old.get("sources"), dict):
                    merged_sources.update(old["sources"])
                if isinstance(old.get("errors"), dict):
                    merged_errors.update(old["errors"])
        except (OSError, json.JSONDecodeError):
            pass

    new_items = batch_result.get("items") if isinstance(batch_result.get("items"), dict) else {}
    for code, item in new_items.items():
        c = str(code).upper()
        merged_items[c] = _ensure_plan(dict(item))
        merged_errors.pop(c, None)

    if isinstance(sources, dict):
        for code, src in sources.items():
            merged_sources[str(code).upper()] = str(src)

    new_errors = batch_result.get("errors") if isinstance(batch_result.get("errors"), dict) else {}
    for code, err in new_errors.items():
        merged_errors[str(code).upper()] = str(err)

    snapshot = {
        "ran_at": now_str,
        "engine": str(batch_result.get("engine") or "kronos"),
        "model": str(batch_result.get("model") or DEFAULT_MODEL),
        "device": str(batch_result.get("device") or "cpu"),
        "pred_len": int(batch_result.get("pred_len") or 5),
        "elapsed_ms": int(batch_result.get("elapsed_ms") or 0),
        "count": len(merged_items),
        "sources": merged_sources,
        "items": merged_items,
        "errors": merged_errors,
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass
    else:
        if path is None:
            try:
                if __package__:
                    from . import kronos_eval
                else:
                    import kronos_eval
                kronos_eval.record_batch_snapshot(snapshot)
            except Exception:
                pass
    return snapshot


def load_latest_snapshot(path: Path | None = None) -> dict[str, Any] | None:
    """读取最新落盘的 Kronos 批量预测快照；不存在或损坏时返回 None。"""
    target = Path(path) if path is not None else LATEST_SNAPSHOT_PATH
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return None
    items = {str(k).upper(): _ensure_plan(dict(v)) for k, v in data["items"].items() if isinstance(v, dict)}
    out = dict(data)
    out["items"] = items
    out["count"] = len(items)
    return out


def find_cached_forecast(thscode: str) -> dict[str, Any] | None:
    """只读查找某只股票最新的本地 Kronos 预测缓存（先查定时快照，再扫缓存目录）。"""
    code = str(thscode or "").strip().upper()
    if not code:
        return None
    try:
        latest = load_latest_snapshot()
        items = (latest or {}).get("items") or {}
        hit = items.get(code)
        if isinstance(hit, dict) and hit.get("summary") and hit.get("forecast"):
            out = _ensure_plan(dict(hit))
            out["cached"] = True
            return out
    except Exception:
        pass

    try:
        if CACHE_DIR.is_dir():
            files = sorted(
                CACHE_DIR.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:80]
            for f in files:
                try:
                    obj = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if (
                    isinstance(obj, dict)
                    and str(obj.get("thscode") or "").upper() == code
                    and obj.get("summary")
                    and obj.get("forecast")
                ):
                    out = _ensure_plan(dict(obj))
                    out["cached"] = True
                    return out
    except Exception:
        pass
    return None


LATEST_MARKET_SNAPSHOT_PATH = BASE_DIR / ".sim-portfolio" / "kronos_market_latest.json"


def save_latest_market_snapshot(
    market_result: dict[str, Any],
    ran_at: str | None = None,
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """原子落盘最新一次 Kronos 大盘指数预测快照。"""
    target = Path(path) if path is not None else LATEST_MARKET_SNAPSHOT_PATH
    now_str = ran_at or datetime.now(SH_TZ).isoformat(timespec="seconds")
    snapshot = dict(market_result)
    snapshot["ran_at"] = now_str
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass
    else:
        if path is None:
            try:
                if __package__:
                    from . import kronos_eval
                else:
                    import kronos_eval
                kronos_eval.record_market_snapshot(snapshot)
            except Exception:
                pass
    return snapshot


def load_latest_market_snapshot(path: Path | None = None) -> dict[str, Any] | None:
    """读取最新落盘的 Kronos 大盘指数预测快照；不存在或损坏时返回 None。"""
    target = Path(path) if path is not None else LATEST_MARKET_SNAPSHOT_PATH
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("indexes"), list):
        return None
    return data


def format_feishu_summary(
    snapshot: dict[str, Any],
    market_snapshot: dict[str, Any] | None = None,
) -> str:
    """生成持仓（及可选大盘）Kronos 定时预演的简洁飞书摘要文本。"""
    ran_at = str(snapshot.get("ran_at") or "")[:19].replace("T", " ")
    engine = str(snapshot.get("engine") or "kronos")
    model = str(snapshot.get("model") or DEFAULT_MODEL)
    device = str(snapshot.get("device") or "cpu").upper()
    sources = snapshot.get("sources") if isinstance(snapshot.get("sources"), dict) else {}
    items = snapshot.get("items") if isinstance(snapshot.get("items"), dict) else {}

    header = f"[Kronos 持仓预演] {ran_at} ({model}·{device if engine == 'kronos' else '基线'})"
    lines = [header]
    if isinstance(market_snapshot, dict):
        ms = market_snapshot.get("market_summary") or {}
        if ms:
            avg_ret = float(ms.get("avg_return_pct") or 0.0)
            stance = ms.get("stance") or "大盘震荡分化"
            idx_cnt = len(market_snapshot.get("indexes") or [])
            lines.append(
                f"大盘({idx_cnt}指数): {stance} · 5日均值 {avg_ret:+.2f}% "
                f"(偏多{ms.get('bull_count', 0)}/震荡{ms.get('flat_count', 0)}/偏空{ms.get('bear_count', 0)})"
            )
            pos_sug = str(ms.get("position_suggestion") or "").strip()
            if pos_sug:
                lines.append(f"仓位建议: {pos_sug}")
    if not items:
        lines.append("当前无有效持仓预测结果。")
        return "\n".join(lines)

    for code, item in sorted(items.items()):
        sm = item.get("summary") or {}
        pl = item.get("plan") or {}
        src = sources.get(code)
        src_tag = f"[{src}]" if src else ""
        ret = float(sm.get("expected_return_pct") or 0.0)
        direction = sm.get("direction") or "震荡"
        action = pl.get("action_label") or "区间观望"
        line = f"- {src_tag}{code} 5日{ret:+.2f}%({direction})｜{action}"
        if pl:
            line += f"｜防 {pl.get('defense_price')} / 损 {pl.get('stop_loss_price')} / 盈 {pl.get('take_profit_price')}"
        lines.append(line)
    lines.append(f"提示：{DISCLAIMER}")
    return "\n".join(lines)
