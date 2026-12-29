"""Kronos 预测准确度跟踪账本与复盘汇总模块。

纯 Python 标准库实现：
- 将 batch（持仓/自选）与 market（大盘指数）预测快照中的 T+1 预测归档到本地 JSON 账本。
- 对已到期/盘中的预测拉取实际收盘价或实时现价，计算收益偏差、方向命中率、区间命中率、MAE 与 Bias。
- 提供幂等保护：已 settled 的历史记录不会被重复归档覆盖，也不会在未指定 force=True 时被重算。
"""

from __future__ import annotations

import copy
import json
import math
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

if __package__:
    from .pick_feed import write_json
else:
    from pick_feed import write_json

SH = timezone(timedelta(hours=8))
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_HOLDINGS_SNAPSHOT_PATH = BASE_DIR / ".sim-portfolio" / "kronos_latest.json"
DEFAULT_MARKET_SNAPSHOT_PATH = BASE_DIR / ".sim-portfolio" / "kronos_market_latest.json"
DEFAULT_LEDGER_PATH = BASE_DIR / ".sim-portfolio" / "kronos_eval_ledger.json"

LEDGER_VERSION = 1
_LOCK = threading.RLock()

CALIBRATION_MIN_SAMPLES = 3
CALIBRATION_EWMA_ALPHA = 0.35
CALIBRATION_SHRINKAGE_DENOM = 8.0
CALIBRATION_BIAS_CLAMP = 6.0
CALIBRATION_BAND_MIN = 0.85
CALIBRATION_BAND_MAX = 2.5

EVAL_HORIZONS: tuple[tuple[str, int, int], ...] = (
    ("T+1", 0, 1),
    ("T+3", 2, 3),
    ("T+5", 4, 5),
)
HORIZON_DAYS_MAP: dict[str, int] = {label: days for label, _, days in EVAL_HORIZONS}
RANDOM_WALK_HIT_RATE_PCT = 50.0
MOMENTUM_WINDOW_DAYS = 5

_PREDICTION_COMPARE_FIELDS = (
    "pred_date",
    "name",
    "model",
    "engine",
    "base_close",
    "pred_close",
    "raw_pred_close",
    "calibrated_pred_close",
    "pred_open",
    "pred_high",
    "pred_low",
    "pred_upper",
    "pred_lower",
)


def _now_sh() -> datetime:
    return datetime.now(SH)


def _now_sh_iso() -> str:
    return _now_sh().strftime("%Y-%m-%d %H:%M:%S +0800")


def _to_sh_datetime(now: datetime | None) -> datetime:
    if now is None:
        return _now_sh()
    if now.tzinfo is None:
        return now.replace(tzinfo=SH)
    return now.astimezone(SH)


def _to_finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _round_opt(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    rounded = round(value, digits)
    return 0.0 if rounded == 0.0 else rounded


def _sign(value: float) -> int:
    if value > 0:
        return 1
    if value < 0:
        return -1
    return 0


def _resolve_path(path: Path | None) -> Path:
    return Path(path) if path is not None else DEFAULT_LEDGER_PATH


def _empty_ledger() -> dict[str, Any]:
    return {
        "version": LEDGER_VERSION,
        "updated_at": "",
        "records": {},
    }


def _load_ledger_unlocked(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _empty_ledger()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return _empty_ledger()
    if not isinstance(raw, dict):
        return _empty_ledger()
    records = raw.get("records")
    if not isinstance(records, dict):
        records = {}
    clean_records = {
        str(k): dict(v)
        for k, v in records.items()
        if isinstance(v, Mapping)
    }
    return {
        "version": int(raw.get("version") or LEDGER_VERSION),
        "updated_at": str(raw.get("updated_at") or ""),
        "records": clean_records,
    }


def _save_ledger_unlocked(path: Path, ledger: dict[str, Any]) -> None:
    ledger["version"] = LEDGER_VERSION
    ledger["updated_at"] = _now_sh_iso()
    write_json(path, ledger)


def _extract_momentum_5d_pct(entry: Mapping[str, Any]) -> float | None:
    """提取预测基准日前 5 日累计涨跌幅（%），兼容多种历史字段名。"""
    for field in ("momentum_5d_pct", "recent_return_5d_pct", "hist_return_5d_pct", "mom5_return_pct"):
        val = _to_finite_float(entry.get(field))
        if val is not None:
            return _round_opt(val, 4)
    return None


def _extract_horizon_entry(
    label: str,
    offset_days: int,
    bar: Mapping[str, Any],
    base_close: float,
) -> dict[str, Any] | None:
    target_date = str(bar.get("date") or "").strip()
    pred_close = _to_finite_float(bar.get("close"))
    if not target_date or pred_close is None or base_close <= 0:
        return None
    pred_return_pct = ((pred_close - base_close) / base_close) * 100.0
    return {
        "horizon": label,
        "offset_days": offset_days,
        "target_date": target_date,
        "base_close": _round_opt(base_close, 4),
        "pred_close": _round_opt(pred_close, 4),
        "pred_open": _round_opt(_to_finite_float(bar.get("open")), 4),
        "pred_high": _round_opt(_to_finite_float(bar.get("high")), 4),
        "pred_low": _round_opt(_to_finite_float(bar.get("low")), 4),
        "pred_upper": _round_opt(_to_finite_float(bar.get("upper")), 4),
        "pred_lower": _round_opt(_to_finite_float(bar.get("lower")), 4),
        "pred_return_pct": _round_opt(pred_return_pct, 4),
        "actual_close": None,
        "actual_return_pct": None,
        "price_diff": None,
        "return_diff_pct": None,
        "abs_error_pct": None,
        "direction_hit": None,
        "in_band": None,
        "status": "pending",
        "price_source": "",
        "settled_at": "",
    }


def _extract_horizons(entry: Mapping[str, Any], base_close: float) -> dict[str, dict[str, Any]]:
    bars = entry.get("forecast")
    if not isinstance(bars, list) or not bars or base_close <= 0:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for label, idx, offset_days in EVAL_HORIZONS:
        if idx < len(bars) and isinstance(bars[idx], Mapping):
            item = _extract_horizon_entry(label, offset_days, bars[idx], base_close)
            if item is not None:
                out[label] = item
    return out


def _extract_first_forecast_record(
    *,
    thscode: str,
    name: str,
    scope: str,
    entry: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> dict[str, Any] | None:
    code = str(thscode or "").strip()
    if not code:
        return None
    bars = entry.get("forecast")
    if not isinstance(bars, list) or not bars:
        return None
    first = bars[0]
    if not isinstance(first, Mapping):
        return None

    target_date = str(first.get("date") or "").strip()
    if not target_date:
        return None

    base_close = _to_finite_float(entry.get("last_close"))
    pred_close = _to_finite_float(first.get("close"))
    if base_close is None or base_close <= 0 or pred_close is None:
        return None

    pred_return_pct = ((pred_close - base_close) / base_close) * 100.0
    recorded_at = str(snapshot.get("ran_at") or entry.get("ran_at") or _now_sh_iso()).strip()

    raw_bars = entry.get("raw_forecast")
    raw_first = raw_bars[0] if isinstance(raw_bars, list) and raw_bars and isinstance(raw_bars[0], Mapping) else None
    cal_meta = entry.get("calibration") if isinstance(entry.get("calibration"), Mapping) else {}
    cal_active = bool(cal_meta.get("active"))

    if raw_first is not None:
        raw_close_val = _to_finite_float(raw_first.get("close"))
    else:
        raw_close_val = pred_close
    if raw_close_val is None:
        raw_close_val = pred_close
    raw_pred_return_pct = ((raw_close_val - base_close) / base_close) * 100.0

    calibrated_pred_close: float | None = pred_close if (cal_active and raw_first is not None) else None
    calibrated_pred_return_pct: float | None = pred_return_pct if calibrated_pred_close is not None else None
    horizons = _extract_horizons(entry, base_close)
    momentum_5d_pct = _extract_momentum_5d_pct(entry)

    return {
        "target_date": target_date,
        "pred_date": str(entry.get("last_date") or "").strip(),
        "thscode": code,
        "name": str(name or "").strip(),
        "scope": scope,
        "model": str(entry.get("model") or snapshot.get("model") or "").strip(),
        "engine": str(entry.get("engine") or snapshot.get("engine") or "").strip(),
        "base_close": _round_opt(base_close, 4),
        "pred_close": _round_opt(pred_close, 4),
        "raw_pred_close": _round_opt(raw_close_val, 4),
        "raw_pred_return_pct": _round_opt(raw_pred_return_pct, 4),
        "calibrated_pred_close": _round_opt(calibrated_pred_close, 4),
        "calibrated_pred_return_pct": _round_opt(calibrated_pred_return_pct, 4),
        "pred_open": _round_opt(_to_finite_float(first.get("open")), 4),
        "pred_high": _round_opt(_to_finite_float(first.get("high")), 4),
        "pred_low": _round_opt(_to_finite_float(first.get("low")), 4),
        "pred_upper": _round_opt(_to_finite_float(first.get("upper")), 4),
        "pred_lower": _round_opt(_to_finite_float(first.get("lower")), 4),
        "pred_return_pct": _round_opt(pred_return_pct, 4),
        "momentum_5d_pct": momentum_5d_pct,
        "actual_close": None,
        "actual_return_pct": None,
        "price_diff": None,
        "return_diff_pct": None,
        "abs_error_pct": None,
        "raw_abs_error_pct": None,
        "calibrated_abs_error_pct": None,
        "direction_hit": None,
        "in_band": None,
        "horizons": horizons,
        "status": "pending",
        "price_source": "",
        "recorded_at": recorded_at,
        "settled_at": "",
    }


def _merge_unsettled_horizons(existing: dict[str, Any], new_rec: Mapping[str, Any]) -> bool:
    """安全补全已有记录缺失且未结算的 T+3/T+5 子周期与动量特征，绝不覆盖已结算结果。"""
    mutated = False
    new_horizons = new_rec.get("horizons")
    if isinstance(new_horizons, Mapping) and new_horizons:
        cur_horizons = existing.get("horizons")
        if not isinstance(cur_horizons, dict):
            cur_horizons = {}
            existing["horizons"] = cur_horizons
        for label, _, _ in EVAL_HORIZONS:
            if label == "T+1" and existing.get("status") == "settled":
                continue
            cand = new_horizons.get(label)
            if not isinstance(cand, Mapping):
                continue
            cur = cur_horizons.get(label)
            if isinstance(cur, Mapping) and cur.get("status") == "settled":
                continue
            if not isinstance(cur, Mapping) or (
                cur.get("target_date") != cand.get("target_date")
                or cur.get("pred_close") != cand.get("pred_close")
            ):
                cur_horizons[label] = copy.deepcopy(dict(cand))
                mutated = True

    if existing.get("momentum_5d_pct") is None and new_rec.get("momentum_5d_pct") is not None:
        existing["momentum_5d_pct"] = new_rec.get("momentum_5d_pct")
        mutated = True
    return mutated


def _upsert_records(
    candidates: Sequence[tuple[str, dict[str, Any]]],
    *,
    path: Path | None = None,
) -> int:
    if not candidates:
        return 0
    ledger_path = _resolve_path(path)
    changed = 0
    with _LOCK:
        ledger = _load_ledger_unlocked(ledger_path)
        records = ledger["records"]
        for key, new_rec in candidates:
            existing = records.get(key)
            if existing is not None:
                if existing.get("status") == "settled":
                    if _merge_unsettled_horizons(existing, new_rec):
                        changed += 1
                    continue
                if all(existing.get(f) == new_rec.get(f) for f in _PREDICTION_COMPARE_FIELDS):
                    if _merge_unsettled_horizons(existing, new_rec):
                        changed += 1
                    continue
            records[key] = new_rec
            changed += 1
        if changed > 0:
            _save_ledger_unlocked(ledger_path, ledger)
    return changed


def record_batch_snapshot(
    snapshot: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> int:
    """归档批量持仓/自选股预测快照中的 T+1 预测。"""
    if not isinstance(snapshot, Mapping):
        return 0
    items = snapshot.get("items")
    if not isinstance(items, Mapping):
        return 0
    names_map = snapshot.get("names") if isinstance(snapshot.get("names"), Mapping) else {}

    candidates: list[tuple[str, dict[str, Any]]] = []
    for raw_code, entry in items.items():
        if not isinstance(entry, Mapping):
            continue
        code = str(entry.get("thscode") or raw_code or "").strip()
        name = str(entry.get("name") or names_map.get(code) or names_map.get(raw_code) or "").strip()
        rec = _extract_first_forecast_record(
            thscode=code,
            name=name,
            scope="holdings",
            entry=entry,
            snapshot=snapshot,
        )
        if rec is None:
            continue
        key = f"{rec['target_date']}|{rec['thscode']}|holdings"
        candidates.append((key, rec))
    return _upsert_records(candidates, path=path)


def record_market_snapshot(
    snapshot: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> int:
    """归档大盘指数预测快照中的 T+1 预测（兼容 indexes 为 list 或 dict）。"""
    if not isinstance(snapshot, Mapping):
        return 0
    indexes = snapshot.get("indexes")
    pairs: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(indexes, list):
        for item in indexes:
            if isinstance(item, Mapping):
                pairs.append(("", item))
    elif isinstance(indexes, Mapping):
        for raw_code, item in indexes.items():
            if isinstance(item, Mapping):
                pairs.append((str(raw_code), item))
    else:
        return 0

    candidates: list[tuple[str, dict[str, Any]]] = []
    for fallback_code, outer in pairs:
        nested = outer.get("forecast")
        if isinstance(nested, Mapping):
            inner: Mapping[str, Any] = nested
        else:
            inner = outer
        code = str(
            outer.get("code")
            or outer.get("thscode")
            or inner.get("thscode")
            or inner.get("code")
            or fallback_code
            or ""
        ).strip()
        name = str(outer.get("name") or inner.get("name") or "").strip()
        rec = _extract_first_forecast_record(
            thscode=code,
            name=name,
            scope="market",
            entry=inner,
            snapshot=snapshot,
        )
        if rec is None:
            continue
        key = f"{rec['target_date']}|{rec['thscode']}|market"
        candidates.append((key, rec))
    return _upsert_records(candidates, path=path)


def _read_json_mapping(path: Path) -> Mapping[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, Mapping) else None


def seed_from_latest_snapshots(
    holdings_path: Path | None = None,
    market_path: Path | None = None,
    *,
    path: Path | None = None,
) -> int:
    """从最新的本地持仓/大盘预测快照幂等补录到评估账本。"""
    h_path = Path(holdings_path) if holdings_path is not None else DEFAULT_HOLDINGS_SNAPSHOT_PATH
    m_path = Path(market_path) if market_path is not None else DEFAULT_MARKET_SNAPSHOT_PATH
    total = 0

    holdings_snap = _read_json_mapping(h_path)
    if holdings_snap is not None:
        total += record_batch_snapshot(holdings_snap, path=path)

    market_snap = _read_json_mapping(m_path)
    if market_snap is not None:
        total += record_market_snapshot(market_snap, path=path)

    return total


def _extract_quote_price(payload: Any) -> float | None:
    if isinstance(payload, Mapping):
        for field in ("last_price", "price", "close", "close_price"):
            val = _to_finite_float(payload.get(field))
            if val is not None and val > 0:
                return val
        return None
    val = _to_finite_float(payload)
    return val if val is not None and val > 0 else None


def _compute_metrics(rec: Mapping[str, Any], actual_close: float) -> dict[str, Any]:
    base_close = _to_finite_float(rec.get("base_close"))
    pred_close = _to_finite_float(rec.get("pred_close"))
    raw_pred_close = _to_finite_float(rec.get("raw_pred_close"))
    if raw_pred_close is None:
        raw_pred_close = pred_close
    calibrated_pred_close = _to_finite_float(rec.get("calibrated_pred_close"))

    pred_return_raw: float | None = None
    raw_pred_return_raw: float | None = None
    cal_pred_return_raw: float | None = None
    actual_return_raw: float | None = None
    return_diff_raw: float | None = None
    abs_error_raw: float | None = None
    raw_abs_error_raw: float | None = None
    cal_abs_error_raw: float | None = None
    price_diff_raw: float | None = None
    direction_hit: bool | None = None

    if base_close is not None and base_close > 0:
        actual_return_raw = ((actual_close - base_close) / base_close) * 100.0
        if pred_close is not None:
            pred_return_raw = ((pred_close - base_close) / base_close) * 100.0
            return_diff_raw = actual_return_raw - pred_return_raw
            abs_error_raw = abs(return_diff_raw)
            direction_hit = _sign(pred_return_raw) == _sign(actual_return_raw)
        if raw_pred_close is not None:
            raw_pred_return_raw = ((raw_pred_close - base_close) / base_close) * 100.0
            raw_abs_error_raw = abs(actual_return_raw - raw_pred_return_raw)
        if calibrated_pred_close is not None:
            cal_pred_return_raw = ((calibrated_pred_close - base_close) / base_close) * 100.0
            cal_abs_error_raw = abs(actual_return_raw - cal_pred_return_raw)

    if pred_close is not None:
        price_diff_raw = actual_close - pred_close

    pred_lower = _to_finite_float(rec.get("pred_lower"))
    pred_upper = _to_finite_float(rec.get("pred_upper"))
    pred_low = _to_finite_float(rec.get("pred_low"))
    pred_high = _to_finite_float(rec.get("pred_high"))

    in_band: bool | None = None
    if pred_lower is not None and pred_upper is not None:
        in_band = pred_lower <= actual_close <= pred_upper
    elif pred_low is not None and pred_high is not None:
        in_band = pred_low <= actual_close <= pred_high

    return {
        "pred_return_pct": _round_opt(pred_return_raw, 4)
        if pred_return_raw is not None
        else rec.get("pred_return_pct"),
        "raw_pred_close": _round_opt(raw_pred_close, 4),
        "raw_pred_return_pct": _round_opt(raw_pred_return_raw, 4)
        if raw_pred_return_raw is not None
        else rec.get("raw_pred_return_pct"),
        "calibrated_pred_close": _round_opt(calibrated_pred_close, 4),
        "calibrated_pred_return_pct": _round_opt(cal_pred_return_raw, 4)
        if cal_pred_return_raw is not None
        else rec.get("calibrated_pred_return_pct"),
        "actual_close": _round_opt(actual_close, 4),
        "actual_return_pct": _round_opt(actual_return_raw, 4),
        "price_diff": _round_opt(price_diff_raw, 4),
        "return_diff_pct": _round_opt(return_diff_raw, 4),
        "abs_error_pct": _round_opt(abs_error_raw, 4),
        "raw_abs_error_pct": _round_opt(raw_abs_error_raw, 4),
        "calibrated_abs_error_pct": _round_opt(cal_abs_error_raw, 4),
        "direction_hit": direction_hit,
        "in_band": in_band,
    }


def _sync_t1_horizon(rec: dict[str, Any]) -> None:
    """将顶层 T+1 结算状态同步写入 horizons['T+1']（若记录已启用 horizons）。"""
    horizons = rec.get("horizons")
    if not isinstance(horizons, dict):
        return
    t1 = horizons.get("T+1")
    if not isinstance(t1, dict):
        return
    for field in (
        "pred_return_pct",
        "actual_close",
        "actual_return_pct",
        "price_diff",
        "return_diff_pct",
        "abs_error_pct",
        "direction_hit",
        "in_band",
        "status",
        "price_source",
        "settled_at",
    ):
        t1[field] = rec.get(field)


def _compute_horizon_metrics(base_close: float | None, h_item: Mapping[str, Any], actual_close: float) -> dict[str, Any]:
    h_base = _to_finite_float(h_item.get("base_close"))
    if h_base is None or h_base <= 0:
        h_base = base_close
    proxy = dict(h_item)
    proxy["base_close"] = h_base
    m = _compute_metrics(proxy, actual_close)
    return {
        "pred_return_pct": m["pred_return_pct"],
        "actual_close": m["actual_close"],
        "actual_return_pct": m["actual_return_pct"],
        "price_diff": m["price_diff"],
        "return_diff_pct": m["return_diff_pct"],
        "abs_error_pct": m["abs_error_pct"],
        "direction_hit": m["direction_hit"],
        "in_band": m["in_band"],
    }


def reconcile_predictions(
    quote_fetcher: Callable[[list[str]], Mapping[str, Any]] | None,
    history_fetcher: Callable[[str, str], float | None] | None = None,
    *,
    now: datetime | None = None,
    force: bool = False,
    path: Path | None = None,
) -> dict[str, Any]:
    """核对账本中的 T+1 / T+3 / T+5 预测记录并回填实际收盘价/盘中现价与误差指标。"""
    now_sh = _to_sh_datetime(now)
    today_str = now_sh.strftime("%Y-%m-%d")
    is_closed_today = now_sh.hour >= 15
    ledger_path = _resolve_path(path)

    with _LOCK:
        ledger = _load_ledger_unlocked(ledger_path)
        records = ledger["records"]

        # target = (record_key, horizon_label_or_None)
        settle_targets: list[tuple[str, str | None]] = []
        intraday_targets: list[tuple[str, str | None]] = []

        for key, rec in records.items():
            # 1) 顶层 T+1
            target_date = str(rec.get("target_date") or "").strip()
            if target_date and target_date <= today_str:
                status = str(rec.get("status") or "pending")
                if status != "settled" or force:
                    if target_date < today_str or (target_date == today_str and is_closed_today):
                        settle_targets.append((key, None))
                    elif target_date == today_str:
                        intraday_targets.append((key, None))

            # 2) 多日路径子周期（T+3 / T+5；旧账本缺失 horizons 时安全跳过）
            horizons = rec.get("horizons")
            if isinstance(horizons, Mapping):
                for h_label, _, _ in EVAL_HORIZONS:
                    if h_label == "T+1":
                        continue
                    h_item = horizons.get(h_label)
                    if not isinstance(h_item, Mapping):
                        continue
                    h_date = str(h_item.get("target_date") or "").strip()
                    if not h_date or h_date > today_str:
                        continue
                    h_status = str(h_item.get("status") or "pending")
                    if h_status == "settled" and not force:
                        continue
                    if h_date < today_str or (h_date == today_str and is_closed_today):
                        settle_targets.append((key, h_label))
                    elif h_date == today_str:
                        intraday_targets.append((key, h_label))

        def _target_date(ref: tuple[str, str | None]) -> str:
            rkey, hlabel = ref
            rec = records[rkey]
            if hlabel is None:
                return str(rec.get("target_date") or "").strip()
            return str(rec["horizons"][hlabel].get("target_date") or "").strip()

        resolved_prices: dict[tuple[str, str | None], tuple[float, str]] = {}

        # 1) 已收盘/历史日期优先调用 history_fetcher(code, target_date)
        settle_missing_codes: set[str] = set()
        if history_fetcher is not None:
            hist_cache: dict[tuple[str, str], float | None] = {}
            for ref in settle_targets:
                rkey, _ = ref
                rec = records[rkey]
                code = str(rec.get("thscode") or "").strip()
                tdate = _target_date(ref)
                pair = (code, tdate)
                if pair not in hist_cache:
                    try:
                        val = _to_finite_float(history_fetcher(code, tdate))
                    except Exception:
                        val = None
                    hist_cache[pair] = val if (val is not None and val > 0) else None
                hist_price = hist_cache[pair]
                if hist_price is not None:
                    resolved_prices[ref] = (hist_price, "history")
                elif code:
                    settle_missing_codes.add(code)
        else:
            for ref in settle_targets:
                code = str(records[ref[0]].get("thscode") or "").strip()
                if code:
                    settle_missing_codes.add(code)

        # 2) 对历史价缺失记录及盘中记录统一调用 quote_fetcher
        quote_codes = set(settle_missing_codes)
        for ref in intraday_targets:
            code = str(records[ref[0]].get("thscode") or "").strip()
            if code:
                quote_codes.add(code)

        quote_map: Mapping[str, Any] = {}
        if quote_fetcher is not None and quote_codes:
            try:
                fetched = quote_fetcher(sorted(quote_codes))
                if isinstance(fetched, Mapping):
                    quote_map = fetched
            except Exception:
                quote_map = {}

        for ref in settle_targets:
            if ref in resolved_prices:
                continue
            code = str(records[ref[0]].get("thscode") or "").strip()
            q_price = _extract_quote_price(quote_map.get(code))
            if q_price is not None:
                resolved_prices[ref] = (q_price, "quote")

        for ref in intraday_targets:
            code = str(records[ref[0]].get("thscode") or "").strip()
            q_price = _extract_quote_price(quote_map.get(code))
            if q_price is not None:
                resolved_prices[ref] = (q_price, "quote")

        changed = False
        settled_ts = _now_sh_iso()
        for ref in settle_targets:
            if ref not in resolved_prices:
                continue
            rkey, hlabel = ref
            actual_close, price_source = resolved_prices[ref]
            rec = records[rkey]
            if hlabel is None:
                metrics = _compute_metrics(rec, actual_close)
                rec.update(metrics)
                rec["status"] = "settled"
                rec["price_source"] = price_source
                rec["settled_at"] = settled_ts
                _sync_t1_horizon(rec)
            else:
                h_item = rec["horizons"][hlabel]
                h_metrics = _compute_horizon_metrics(_to_finite_float(rec.get("base_close")), h_item, actual_close)
                h_item.update(h_metrics)
                h_item["status"] = "settled"
                h_item["price_source"] = price_source
                h_item["settled_at"] = settled_ts
            changed = True

        for ref in intraday_targets:
            if ref not in resolved_prices:
                continue
            rkey, hlabel = ref
            actual_close, price_source = resolved_prices[ref]
            rec = records[rkey]
            if hlabel is None:
                metrics = _compute_metrics(rec, actual_close)
                rec.update(metrics)
                rec["status"] = "intraday"
                rec["price_source"] = price_source
                rec["settled_at"] = ""
                _sync_t1_horizon(rec)
            else:
                h_item = rec["horizons"][hlabel]
                h_metrics = _compute_horizon_metrics(_to_finite_float(rec.get("base_close")), h_item, actual_close)
                h_item.update(h_metrics)
                h_item["status"] = "intraday"
                h_item["price_source"] = price_source
                h_item["settled_at"] = ""
            changed = True

        if changed:
            _save_ledger_unlocked(ledger_path, ledger)

    return get_eval_report(path=ledger_path)


def _mean_opt(values: Sequence[float], digits: int = 4) -> float | None:
    if not values:
        return None
    return _round_opt(sum(values) / len(values), digits)


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _ewma(values: Sequence[float], alpha: float = CALIBRATION_EWMA_ALPHA) -> float:
    if not values:
        return 0.0
    acc = values[0]
    for v in values[1:]:
        acc = alpha * v + (1.0 - alpha) * acc
    return acc


def _settled_sort_asc_key(rec: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(rec.get("target_date") or ""),
        str(rec.get("scope") or ""),
        str(rec.get("thscode") or ""),
    )


def _sample_residual_pct(rec: Mapping[str, Any]) -> float | None:
    actual_ret = _to_finite_float(rec.get("actual_return_pct"))
    raw_pred_ret = _to_finite_float(rec.get("raw_pred_return_pct"))
    if actual_ret is not None and raw_pred_ret is not None:
        return actual_ret - raw_pred_ret
    return _to_finite_float(rec.get("return_diff_pct"))


def _sample_stats_for_calibration(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ordered = sorted(rows, key=_settled_sort_asc_key)
    residuals: list[float] = []
    dir_hits: list[bool] = []
    band_hits: list[bool] = []
    width_ratios: list[float] = []

    for r in ordered:
        res = _sample_residual_pct(r)
        if res is not None:
            residuals.append(res)
        actual_ret = _to_finite_float(r.get("actual_return_pct"))
        raw_pred_ret = _to_finite_float(r.get("raw_pred_return_pct"))
        if actual_ret is not None and raw_pred_ret is not None:
            dir_hits.append(_sign(raw_pred_ret) == _sign(actual_ret))
        elif isinstance(r.get("direction_hit"), bool):
            dir_hits.append(r["direction_hit"])

        if isinstance(r.get("in_band"), bool):
            band_hits.append(r["in_band"])

        base_close = _to_finite_float(r.get("base_close"))
        actual_close = _to_finite_float(r.get("actual_close"))
        pred_close = _to_finite_float(r.get("raw_pred_close"))
        if pred_close is None:
            pred_close = _to_finite_float(r.get("pred_close"))
        upper = _to_finite_float(r.get("pred_upper"))
        lower = _to_finite_float(r.get("pred_lower"))
        if (
            base_close is not None and base_close > 0
            and actual_close is not None
            and pred_close is not None
            and upper is not None and lower is not None
            and upper > lower
        ):
            half_width = max((upper - lower) / 2.0, base_close * 0.002)
            width_ratios.append(abs(actual_close - pred_close) / half_width)

    n = len(residuals)
    shrinkage = min(1.0, n / CALIBRATION_SHRINKAGE_DENOM) if n > 0 else 0.0
    ewma_bias = _ewma(residuals, CALIBRATION_EWMA_ALPHA) if residuals else 0.0
    bias_corr = _clamp(shrinkage * ewma_bias, -CALIBRATION_BIAS_CLAMP, CALIBRATION_BIAS_CLAMP)
    mae = (sum(abs(x) for x in residuals) / n) if n > 0 else None
    dir_rate = (sum(1 for x in dir_hits if x) / len(dir_hits)) * 100.0 if dir_hits else None
    band_rate = (sum(1 for x in band_hits if x) / len(band_hits)) * 100.0 if band_hits else None

    if n < CALIBRATION_MIN_SAMPLES:
        band_scale = 1.0
    elif band_rate is not None and band_rate < 60.0:
        hit_scale = (0.65 / max(band_rate / 100.0, 0.2)) ** 0.5
        if width_ratios:
            err_scale = sum(width_ratios) / len(width_ratios)
            band_scale = _clamp(max(hit_scale, min(err_scale, CALIBRATION_BAND_MAX)), 1.0, CALIBRATION_BAND_MAX)
        else:
            band_scale = _clamp(hit_scale, 1.0, CALIBRATION_BAND_MAX)
    elif band_rate is not None and band_rate > 90.0:
        band_scale = _clamp(0.92, CALIBRATION_BAND_MIN, CALIBRATION_BAND_MAX)
    else:
        band_scale = 1.0

    return {
        "n": n,
        "bias_corr": bias_corr,
        "band_scale": band_scale,
        "mae": mae,
        "dir_rate": dir_rate,
        "band_rate": band_rate,
    }


def _compute_trust_score(
    n: int,
    dir_rate: float | None,
    mae: float | None,
) -> float:
    if n <= 0:
        return 0.0
    dir_component = dir_rate if dir_rate is not None else 50.0
    mae_component = max(0.0, 100.0 - (mae * 20.0)) if mae is not None else 50.0
    raw_score = 0.55 * dir_component + 0.45 * mae_component
    weight = 0.4 + 0.6 * min(1.0, n / CALIBRATION_SHRINKAGE_DENOM)
    return round(_clamp(raw_score * weight, 0.0, 100.0), 1)


def compute_calibration_profile(
    *,
    scope: str = "all",
    thscode: str = "",
    path: Path | None = None,
) -> dict[str, Any]:
    """基于已结算历史误差样本计算在线滚动自动纠偏画像。"""
    ledger_path = _resolve_path(path)
    with _LOCK:
        ledger = _load_ledger_unlocked(ledger_path)
    all_settled = [
        r for r in ledger["records"].values()
        if r.get("status") == "settled" and _sample_residual_pct(r) is not None
    ]

    norm_scope = str(scope or "all").strip().lower()
    norm_code = str(thscode or "").strip().upper()

    scope_rows = [
        r for r in all_settled
        if norm_scope in ("", "all") or str(r.get("scope") or "").lower() == norm_scope
    ]
    stock_rows = [
        r for r in all_settled
        if norm_code and str(r.get("thscode") or "").upper() == norm_code
    ]

    scope_stats = _sample_stats_for_calibration(scope_rows)
    stock_stats = _sample_stats_for_calibration(stock_rows) if norm_code else None

    blended_stock = False
    if stock_stats is not None and stock_stats["n"] >= CALIBRATION_MIN_SAMPLES:
        if scope_stats["n"] >= CALIBRATION_MIN_SAMPLES and len(stock_rows) != len(scope_rows):
            blended_stock = True
            n = max(scope_stats["n"], stock_stats["n"])
            bias_corr = _clamp(
                0.5 * stock_stats["bias_corr"] + 0.5 * scope_stats["bias_corr"],
                -CALIBRATION_BIAS_CLAMP,
                CALIBRATION_BIAS_CLAMP,
            )
            band_scale = _clamp(
                0.5 * stock_stats["band_scale"] + 0.5 * scope_stats["band_scale"],
                CALIBRATION_BAND_MIN,
                CALIBRATION_BAND_MAX,
            )
            mae = (
                0.5 * stock_stats["mae"] + 0.5 * scope_stats["mae"]
                if stock_stats["mae"] is not None and scope_stats["mae"] is not None
                else (stock_stats["mae"] if stock_stats["mae"] is not None else scope_stats["mae"])
            )
            dir_rate = (
                0.5 * stock_stats["dir_rate"] + 0.5 * scope_stats["dir_rate"]
                if stock_stats["dir_rate"] is not None and scope_stats["dir_rate"] is not None
                else (stock_stats["dir_rate"] if stock_stats["dir_rate"] is not None else scope_stats["dir_rate"])
            )
            band_rate = (
                0.5 * stock_stats["band_rate"] + 0.5 * scope_stats["band_rate"]
                if stock_stats["band_rate"] is not None and scope_stats["band_rate"] is not None
                else (stock_stats["band_rate"] if stock_stats["band_rate"] is not None else scope_stats["band_rate"])
            )
        else:
            n = stock_stats["n"]
            bias_corr = stock_stats["bias_corr"]
            band_scale = stock_stats["band_scale"]
            mae = stock_stats["mae"]
            dir_rate = stock_stats["dir_rate"]
            band_rate = stock_stats["band_rate"]
    else:
        n = scope_stats["n"]
        bias_corr = scope_stats["bias_corr"]
        band_scale = scope_stats["band_scale"]
        mae = scope_stats["mae"]
        dir_rate = scope_stats["dir_rate"]
        band_rate = scope_stats["band_rate"]

    active = n >= CALIBRATION_MIN_SAMPLES
    if not active:
        trust_level = "cold_start"
    elif (dir_rate is not None and dir_rate < 45.0) or (mae is not None and mae > 3.5):
        trust_level = "low_confidence"
    else:
        trust_level = "normal"

    bias_rounded = round(bias_corr, 4) if active else 0.0
    band_rounded = round(band_scale, 4) if active else 1.0
    dir_rounded = _round_opt(dir_rate, 2)
    band_rate_rounded = _round_opt(band_rate, 2)
    mae_rounded = _round_opt(mae, 4)
    trust_score = _compute_trust_score(n, dir_rate, mae)

    if trust_level == "cold_start":
        note = f"已结算 {n}/{CALIBRATION_MIN_SAMPLES} 条，样本不足，暂按原始预测输出并继续积累误差。"
    elif trust_level == "low_confidence":
        dir_txt = f"{dir_rounded:.1f}%" if dir_rounded is not None else "--"
        mae_txt = f"{mae_rounded:.2f}pp" if mae_rounded is not None else "--"
        note = (
            f"已结算 {n} 条，近期置信偏低（胜率 {dir_txt}、MAE {mae_txt}），"
            f"已纠偏 {bias_rounded:+.2f}pp、区间缩放 {band_rounded:.2f}×，建议降权参考。"
        )
    else:
        note = f"已结算 {n} 条，自动按 EWMA 纠偏 {bias_rounded:+.2f}pp、区间缩放 {band_rounded:.2f}×。"

    return {
        "active": active,
        "scope": norm_scope or "all",
        "thscode": norm_code,
        "settled_count": n,
        "bias_correction_pct": 0.0 if bias_rounded == 0.0 else bias_rounded,
        "band_scale": band_rounded,
        "trust_score": trust_score,
        "trust_level": trust_level,
        "direction_hit_rate_pct": dir_rounded,
        "in_band_rate_pct": band_rate_rounded,
        "mae_return_pct": mae_rounded,
        "blended_stock": blended_stock,
        "note": note,
    }


def apply_calibration(
    forecast_result: Mapping[str, Any],
    *,
    scope: str = "holdings",
    path: Path | None = None,
) -> dict[str, Any]:
    """将在线滚动纠偏画像应用到单只标的/指数的 Kronos 预测结果。"""
    res = copy.deepcopy(dict(forecast_result))
    code = str(res.get("thscode") or res.get("code") or "").strip()
    profile = compute_calibration_profile(scope=scope, thscode=code, path=path)

    # 幂等保护：若已纠偏过，基于 raw_forecast / raw_summary 重新应用，避免重复叠加偏移
    if isinstance(res.get("raw_summary"), Mapping):
        raw_summary = copy.deepcopy(dict(res["raw_summary"]))
    elif isinstance(res.get("summary"), Mapping):
        raw_summary = copy.deepcopy(dict(res["summary"]))
    else:
        raw_summary = {}
    res["raw_summary"] = raw_summary
    res["calibration"] = profile

    raw_forecast_src = res.get("raw_forecast") if isinstance(res.get("raw_forecast"), list) else res.get("forecast")
    if not isinstance(raw_forecast_src, list) or not raw_forecast_src:
        return res

    last_close = _to_finite_float(res.get("last_close"))
    if not profile["active"] or last_close is None or last_close <= 0:
        return res

    raw_forecast = copy.deepcopy(raw_forecast_src)
    res["raw_forecast"] = raw_forecast

    factor = 1.0 + float(profile["bias_correction_pct"]) / 100.0
    band_scale = float(profile["band_scale"])

    cal_forecast: list[dict[str, Any]] = []
    for bar in raw_forecast:
        if not isinstance(bar, Mapping):
            continue
        item = dict(bar)
        c0 = _to_finite_float(bar.get("close"))
        if c0 is None or c0 <= 0:
            cal_forecast.append(item)
            continue
        o0 = _to_finite_float(bar.get("open"))
        h0 = _to_finite_float(bar.get("high"))
        l0 = _to_finite_float(bar.get("low"))
        u0 = _to_finite_float(bar.get("upper"))
        dn0 = _to_finite_float(bar.get("lower"))

        c1 = max(1e-4, c0 * factor)
        o1 = max(1e-4, (o0 if o0 is not None else c0) * factor)
        h1 = max(c1, o1, (h0 if h0 is not None else c0) * factor)
        l1 = max(1e-4, min(c1, o1, (l0 if l0 is not None else c0) * factor))

        item["close"] = round(c1, 4)
        item["open"] = round(o1, 4)
        item["high"] = round(h1, 4)
        item["low"] = round(l1, 4)

        if u0 is not None:
            up_half = max(0.0, u0 - c0) * band_scale
            item["upper"] = round(max(c1, c1 + up_half), 4)
        if dn0 is not None:
            dn_half = max(0.0, c0 - dn0) * band_scale
            item["lower"] = round(max(1e-4, min(c1, c1 - dn_half)), 4)
        cal_forecast.append(item)

    if not cal_forecast:
        return res
    res["forecast"] = cal_forecast

    pred_close = float(cal_forecast[-1]["close"])
    expected_ret = ((pred_close - last_close) / last_close) * 100.0
    max_up = max(
        ((float(p.get("upper", p.get("high", p["close"]))) - last_close) / last_close) * 100.0
        for p in cal_forecast
    )
    max_dn = min(
        ((float(p.get("lower", p.get("low", p["close"]))) - last_close) / last_close) * 100.0
        for p in cal_forecast
    )
    up_prob = _to_finite_float(raw_summary.get("up_prob_pct"))
    if up_prob is None:
        up_prob = 50.0
    if expected_ret >= 1.5 and up_prob >= 55.0:
        direction = "偏多"
    elif expected_ret <= -1.5 and up_prob <= 45.0:
        direction = "偏空"
    else:
        direction = "震荡"

    new_summary = dict(raw_summary)
    new_summary.update(
        {
            "pred_close": round(pred_close, 4),
            "expected_return_pct": round(expected_ret, 2),
            "max_upside_pct": round(max_up, 2),
            "max_downside_pct": round(max_dn, 2),
            "direction": direction,
        }
    )
    res["summary"] = new_summary

    if isinstance(res.get("plan"), Mapping):
        new_plan = dict(res["plan"])
        digits = 3 if last_close < 20.0 else 2
        step = 10 ** (-digits)

        def_p = _to_finite_float(new_plan.get("defense_price"))
        stop_p = _to_finite_float(new_plan.get("stop_loss_price"))
        tp_p = _to_finite_float(new_plan.get("take_profit_price"))

        if def_p is not None:
            def_p = round(max(step, def_p * factor), digits)
            new_plan["defense_price"] = def_p
            new_plan["defense_pct"] = round((def_p - last_close) / last_close * 100.0, 2)
        if stop_p is not None:
            stop_p = round(max(step, stop_p * factor), digits)
            if def_p is not None and stop_p >= def_p:
                stop_p = round(max(step, def_p - step), digits)
            new_plan["stop_loss_price"] = stop_p
            new_plan["stop_loss_pct"] = round((stop_p - last_close) / last_close * 100.0, 2)
        if tp_p is not None:
            tp_p = round(max(step, tp_p * factor), digits)
            if def_p is not None and tp_p <= def_p:
                tp_p = round(def_p + step, digits)
            new_plan["take_profit_price"] = tp_p
            new_plan["take_profit_pct"] = round((tp_p - last_close) / last_close * 100.0, 2)
        if stop_p is not None and tp_p is not None:
            risk = max(1e-6, last_close - stop_p)
            new_plan["risk_reward_ratio"] = round((tp_p - last_close) / risk, 2)

        if profile["trust_level"] == "low_confidence":
            label = str(new_plan.get("action_label") or "").strip()
            prefix = "低置信降权 · "
            if not label.startswith(prefix):
                new_plan["action_label"] = f"{prefix}{label}" if label else "低置信降权"
        res["plan"] = new_plan

    return res


def _compute_benchmarks(
    rows: Sequence[Mapping[str, Any]],
    *,
    horizon_days: int = 1,
    model_mae: float | None = None,
    model_hit_rate: float | None = None,
) -> dict[str, Any]:
    """计算随机游走（预测 0 收益）与 5 日动量基准对比指标。"""
    actual_rets: list[float] = []
    rw_zero_hits: list[bool] = []

    mom_abs_errors: list[float] = []
    mom_dir_hits: list[bool] = []
    mom_model_abs_errors: list[float] = []
    mom_model_dir_hits: list[bool] = []

    scale = float(max(1, int(horizon_days))) / float(MOMENTUM_WINDOW_DAYS)

    for r in rows:
        actual_ret = _to_finite_float(r.get("actual_return_pct"))
        if actual_ret is None:
            continue
        actual_rets.append(actual_ret)
        rw_zero_hits.append(_sign(0.0) == _sign(actual_ret))

        mom5 = _to_finite_float(r.get("momentum_5d_pct"))
        if mom5 is not None:
            mom_pred = mom5 * scale
            mom_abs_errors.append(abs(actual_ret - mom_pred))
            mom_dir_hits.append(_sign(mom_pred) == _sign(actual_ret))

            m_err = _to_finite_float(r.get("abs_error_pct"))
            if m_err is not None:
                mom_model_abs_errors.append(m_err)
            if isinstance(r.get("direction_hit"), bool):
                mom_model_dir_hits.append(r["direction_hit"])

    rw_count = len(actual_rets)
    rw_mae = _mean_opt([abs(x) for x in actual_rets], 4)
    rw_hit_rate = RANDOM_WALK_HIT_RATE_PCT if rw_count > 0 else None
    rw_zero_hit_rate = (
        _round_opt((sum(1 for x in rw_zero_hits if x) / rw_count) * 100.0, 2)
        if rw_count > 0
        else None
    )
    excess_hit_rate = (
        _round_opt(model_hit_rate - rw_hit_rate, 2)
        if (model_hit_rate is not None and rw_hit_rate is not None)
        else None
    )
    mae_improvement = (
        _round_opt(rw_mae - model_mae, 4)
        if (rw_mae is not None and model_mae is not None)
        else None
    )

    mom_count = len(mom_abs_errors)
    mom_mae = _mean_opt(mom_abs_errors, 4)
    mom_hit_rate = (
        _round_opt((sum(1 for x in mom_dir_hits if x) / mom_count) * 100.0, 2)
        if mom_count > 0
        else None
    )
    mom_model_mae = _mean_opt(mom_model_abs_errors, 4)
    mom_model_hit_rate = (
        _round_opt((sum(1 for x in mom_model_dir_hits if x) / len(mom_model_dir_hits)) * 100.0, 2)
        if mom_model_dir_hits
        else None
    )
    mom_excess_hit = (
        _round_opt(mom_model_hit_rate - mom_hit_rate, 2)
        if (mom_model_hit_rate is not None and mom_hit_rate is not None)
        else None
    )
    mom_mae_improvement = (
        _round_opt(mom_mae - mom_model_mae, 4)
        if (mom_mae is not None and mom_model_mae is not None)
        else None
    )

    return {
        "benchmark_mae": rw_mae,
        "benchmark_hit_rate": rw_hit_rate,
        "excess_hit_rate": excess_hit_rate,
        "mae_improvement_pct": mae_improvement,
        "random_walk": {
            "method": "random_walk_zero_return",
            "sample_count": rw_count,
            "mae_return_pct": rw_mae,
            "hit_rate_pct": rw_hit_rate,
            "zero_sign_hit_rate_pct": rw_zero_hit_rate,
            "mae_improvement_pct": mae_improvement,
            "excess_hit_rate_pct": excess_hit_rate,
        },
        "momentum_benchmark": {
            "rule": "momentum_5d_scaled",
            "horizon_days": int(horizon_days),
            "sample_count": mom_count,
            "mae_return_pct": mom_mae,
            "hit_rate_pct": mom_hit_rate,
            "model_mae_return_pct": mom_model_mae,
            "model_hit_rate_pct": mom_model_hit_rate,
            "mae_improvement_pct": mom_mae_improvement,
            "excess_hit_rate_pct": mom_excess_hit,
        },
    }


def _summarize_metrics(
    rows: Sequence[Mapping[str, Any]],
    *,
    horizon_days: int = 1,
) -> dict[str, Any]:
    dir_hits = [r["direction_hit"] for r in rows if isinstance(r.get("direction_hit"), bool)]
    band_hits = [r["in_band"] for r in rows if isinstance(r.get("in_band"), bool)]
    abs_errors = [
        float(v)
        for r in rows
        if (v := _to_finite_float(r.get("abs_error_pct"))) is not None
    ]
    cal_abs_errors = [
        float(v)
        for r in rows
        if (v := _to_finite_float(r.get("calibrated_abs_error_pct"))) is not None
    ]
    diffs = [
        float(v)
        for r in rows
        if (v := _to_finite_float(r.get("return_diff_pct"))) is not None
    ]

    dir_hit_rate = (
        _round_opt((sum(1 for x in dir_hits if x) / len(dir_hits)) * 100.0, 2)
        if dir_hits
        else None
    )
    mae_return_pct = _mean_opt(abs_errors, 4)
    bench = _compute_benchmarks(
        rows,
        horizon_days=horizon_days,
        model_mae=mae_return_pct,
        model_hit_rate=dir_hit_rate,
    )

    return {
        "direction_hit_rate_pct": dir_hit_rate,
        "in_band_rate_pct": (
            _round_opt((sum(1 for x in band_hits if x) / len(band_hits)) * 100.0, 2)
            if band_hits
            else None
        ),
        "mae_return_pct": mae_return_pct,
        "calibrated_mae_return_pct": _mean_opt(cal_abs_errors, 4),
        "bias_return_pct": _mean_opt(diffs, 4),
        "benchmark_mae": bench["benchmark_mae"],
        "benchmark_hit_rate": bench["benchmark_hit_rate"],
        "excess_hit_rate": bench["excess_hit_rate"],
        "mae_improvement_pct": bench["mae_improvement_pct"],
        "momentum_benchmark": bench["momentum_benchmark"],
    }


def _build_group_summary(
    rows: Sequence[Mapping[str, Any]],
    *,
    metric_status: str = "settled",
    horizon_days: int = 1,
) -> dict[str, Any]:
    settled_rows = [r for r in rows if r.get("status") == "settled"]
    intraday_rows = [r for r in rows if r.get("status") == "intraday"]
    pending_rows = [r for r in rows if r.get("status") not in ("settled", "intraday")]

    target_rows = intraday_rows if metric_status == "intraday" else settled_rows
    summary = {
        "total": len(rows),
        "settled_count": len(settled_rows),
        "intraday_count": len(intraday_rows),
        "pending_count": len(pending_rows),
    }
    summary.update(_summarize_metrics(target_rows, horizon_days=horizon_days))
    return summary


def _collect_horizon_rows(records: Sequence[Mapping[str, Any]], label: str) -> list[dict[str, Any]]:
    """提取指定周期（T+1 / T+3 / T+5）的评测行；旧账本缺失 horizons 时安全兼容 T+1。"""
    out: list[dict[str, Any]] = []
    for rec in records:
        horizons = rec.get("horizons")
        h_item = horizons.get(label) if isinstance(horizons, Mapping) else None
        mom5 = _to_finite_float(rec.get("momentum_5d_pct"))
        if isinstance(h_item, Mapping):
            row = dict(h_item)
            row["momentum_5d_pct"] = mom5
            out.append(row)
        elif label == "T+1":
            row = {
                "horizon": "T+1",
                "offset_days": 1,
                "target_date": rec.get("target_date"),
                "base_close": rec.get("base_close"),
                "pred_close": rec.get("pred_close"),
                "pred_return_pct": rec.get("pred_return_pct"),
                "actual_close": rec.get("actual_close"),
                "actual_return_pct": rec.get("actual_return_pct"),
                "abs_error_pct": rec.get("abs_error_pct"),
                "calibrated_abs_error_pct": rec.get("calibrated_abs_error_pct"),
                "return_diff_pct": rec.get("return_diff_pct"),
                "direction_hit": rec.get("direction_hit"),
                "in_band": rec.get("in_band"),
                "status": rec.get("status"),
                "momentum_5d_pct": mom5,
            }
            out.append(row)
    return out


def _build_horizon_summaries(records: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for label, _, offset_days in EVAL_HORIZONS:
        h_rows = _collect_horizon_rows(records, label)
        entry = {"horizon": label, "offset_days": offset_days}
        entry.update(_build_group_summary(h_rows, metric_status="settled", horizon_days=offset_days))
        out[label] = entry
    return out


def _record_sort_key(rec: Mapping[str, Any]) -> tuple[Any, ...]:
    tdate = str(rec.get("target_date") or "")
    # target_date 倒序：对 YYYY-MM-DD 转为整数负值，非标准日期放后
    date_digits = tdate.replace("-", "")
    if date_digits.isdigit() and len(date_digits) == 8:
        date_key = (0, -int(date_digits), "")
    else:
        date_key = (1, 0, tdate)

    abs_err = _to_finite_float(rec.get("abs_error_pct"))
    err_key = (0, -abs_err) if abs_err is not None else (1, 0.0)
    return (
        date_key,
        err_key,
        str(rec.get("scope") or ""),
        str(rec.get("thscode") or ""),
    )


def get_eval_report(
    *,
    scope: str = "all",
    target_date: str = "",
    path: Path | None = None,
) -> dict[str, Any]:
    """生成评估账本汇总报告与排序后的明细列表。"""
    ledger_path = _resolve_path(path)
    with _LOCK:
        ledger = _load_ledger_unlocked(ledger_path)
    all_records = list(ledger["records"].values())
    updated_at = str(ledger.get("updated_at") or "")

    available_dates = sorted(
        {str(r.get("target_date") or "").strip() for r in all_records if r.get("target_date")},
        reverse=True,
    )

    norm_scope = str(scope or "all").strip().lower()
    norm_date = str(target_date or "").strip()

    filtered = [
        dict(r)
        for r in all_records
        if (norm_scope in ("", "all") or str(r.get("scope") or "").lower() == norm_scope)
        and (not norm_date or str(r.get("target_date") or "") == norm_date)
    ]
    filtered.sort(key=_record_sort_key)

    summary = _build_group_summary(filtered, metric_status="settled")
    intraday_summary = _build_group_summary(filtered, metric_status="intraday")

    date_buckets: dict[str, list[dict[str, Any]]] = {}
    scope_buckets: dict[str, list[dict[str, Any]]] = {}
    for rec in filtered:
        d = str(rec.get("target_date") or "")
        s = str(rec.get("scope") or "")
        date_buckets.setdefault(d, []).append(rec)
        scope_buckets.setdefault(s, []).append(rec)

    by_date = []
    for d in sorted(date_buckets.keys(), reverse=True):
        bucket = date_buckets[d]
        entry = {"target_date": d}
        entry.update(_build_group_summary(bucket, metric_status="settled"))
        entry["intraday_summary"] = _build_group_summary(bucket, metric_status="intraday")
        by_date.append(entry)

    by_scope = {
        s: _build_group_summary(scope_buckets[s], metric_status="settled")
        for s in sorted(scope_buckets.keys())
    }
    by_horizon = _build_horizon_summaries(filtered)
    settled_filtered = [r for r in filtered if r.get("status") == "settled"]
    benchmarks = _compute_benchmarks(
        settled_filtered,
        horizon_days=1,
        model_mae=summary.get("mae_return_pct"),
        model_hit_rate=summary.get("direction_hit_rate_pct"),
    )

    calibration = {
        "all": compute_calibration_profile(scope="all", path=ledger_path),
        "market": compute_calibration_profile(scope="market", path=ledger_path),
        "holdings": compute_calibration_profile(scope="holdings", path=ledger_path),
    }

    return {
        "summary": summary,
        "intraday_summary": intraday_summary,
        "benchmark_mae": summary["benchmark_mae"],
        "benchmark_hit_rate": summary["benchmark_hit_rate"],
        "excess_hit_rate": summary["excess_hit_rate"],
        "momentum_benchmark": summary["momentum_benchmark"],
        "benchmarks": {
            "random_walk": benchmarks["random_walk"],
            "momentum_5d": benchmarks["momentum_benchmark"],
        },
        "by_horizon": by_horizon,
        "by_date": by_date,
        "by_scope": by_scope,
        "calibration": calibration,
        "records": filtered,
        "available_dates": available_dates,
        "updated_at": updated_at,
    }
