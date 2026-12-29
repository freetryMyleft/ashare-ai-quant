"""每日推荐历史追踪纯函数（无网络、无文件 I/O、无副作用）。

基于交易日历与前复权日线，按实际发布时间（上海时间 09:30 开盘分界）统计：
- 发布后第 1 / 3 / 5 / 10 个交易日收盘相对推荐参考收盘价收益百分数（不带 %）
- 发布后最大有利变化（MFE）与最大不利变化（MAE）百分数
- 条件买点触发、开盘跳空放弃、T+1 限制及双触保守（同日触及止损与目标按止损计）
"""

from __future__ import annotations

import copy
import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping, Sequence

SH_TZ = timezone(timedelta(hours=8))
MARKET_OPEN_TIME = time(9, 30, 0)
RETURN_HORIZONS = (1, 3, 5, 10)

STATUS_PENDING = "待验证"
STATUS_NO_DATA = "无行情"
STATUS_UNTRIGGERED = "未触发"
STATUS_GAP_ABANDONED = "跳空放弃"
STATUS_TRIGGERED = "已触发"
STATUS_STOPPED = "已止损"
STATUS_TARGET_HIT = "已达目标"


def _to_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    if not math.isfinite(num):
        return None
    return num


def _to_positive_float(value: Any) -> float | None:
    num = _to_finite_float(value)
    if num is None or num <= 0.0:
        return None
    return num


def _round_pct(value: float) -> float:
    rounded = round(value, 2)
    return 0.0 if rounded == 0.0 else rounded


def _pct_change(price: float, ref_price: float) -> float:
    return _round_pct((price - ref_price) / ref_price * 100.0)


def _ms_to_sh_date(date_ms: Any) -> date | None:
    num = _to_positive_float(date_ms)
    if num is None:
        return None
    try:
        return datetime.fromtimestamp(num / 1000.0, tz=SH_TZ).date()
    except (OverflowError, OSError, ValueError):
        return None


def _parse_created_at(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SH_TZ)
    return dt.astimezone(SH_TZ)


def _parse_calendar(dates: Sequence[Any]) -> list[date]:
    seen: set[date] = set()
    result: list[date] = []
    for raw_ms in dates:
        day = _ms_to_sh_date(raw_ms)
        if day is None or day in seen:
            continue
        seen.add(day)
        result.append(day)
    result.sort()
    return result


def _parse_bar(raw: Any) -> tuple[date, dict[str, float]] | None:
    if not isinstance(raw, Mapping):
        return None
    day = _ms_to_sh_date(raw.get("date_ms"))
    if day is None:
        return None

    open_p = _to_positive_float(raw.get("open_price"))
    high_p = _to_positive_float(raw.get("high_price"))
    low_p = _to_positive_float(raw.get("low_price"))
    close_p = _to_positive_float(raw.get("close_price"))
    if open_p is None or high_p is None or low_p is None or close_p is None:
        return None
    if high_p < max(open_p, close_p) or low_p > min(open_p, close_p) or high_p < low_p:
        return None

    raw_vol = raw.get("volume")
    if raw_vol is not None:
        vol = _to_finite_float(raw_vol)
        if vol is None or vol <= 0.0:
            return None

    return day, {
        "open_price": open_p,
        "high_price": high_p,
        "low_price": low_p,
        "close_price": close_p,
    }


def _index_history(bars: Any) -> dict[date, dict[str, float]]:
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)):
        return {}
    indexed: dict[date, dict[str, float]] = {}
    for raw in bars:
        parsed = _parse_bar(raw)
        if parsed is None:
            continue
        day, clean_bar = parsed
        indexed[day] = clean_bar
    return indexed


def _post_pub_dates(calendar_dates: Sequence[date], created_dt: datetime | None) -> list[date]:
    if created_dt is None:
        return []
    result: list[date] = []
    for day in calendar_dates:
        open_dt = datetime.combine(day, MARKET_OPEN_TIME, tzinfo=SH_TZ)
        if created_dt < open_dt:
            result.append(day)
    return result


def _evaluate_trade_lifecycle(
    post_bars: Sequence[tuple[date, dict[str, float]]],
    entry: float | None,
    stop: float | None,
    target: float | None,
) -> tuple[str, str | None, str | None]:
    """按日推进条件单生命周期：跳空放弃、触发、T+1、双触保守。"""
    if entry is None:
        return STATUS_UNTRIGGERED, None, None

    valid_stop = stop if (stop is not None and stop < entry) else None
    valid_target = target if (target is not None and target > entry) else None

    triggered_day: date | None = None

    for day, bar in post_bars:
        open_p = bar["open_price"]
        high_p = bar["high_price"]
        low_p = bar["low_price"]

        if triggered_day is None:
            # 开盘即跳空越过触发价：放弃本次条件信号，不再追高
            if open_p > entry:
                return STATUS_GAP_ABANDONED, None, None
            # 开盘不高于触发价且盘中向上触及/越过触发价：当日触发，T+1 当日不可卖出
            if high_p >= entry:
                triggered_day = day
            else:
                return STATUS_UNTRIGGERED, None, None
            continue

        # T+1：仅在触发日之后的交易日检查止损与目标
        if day <= triggered_day:
            continue

        hit_stop = valid_stop is not None and low_p <= valid_stop
        hit_target = valid_target is not None and high_p >= valid_target

        # 双触保守：同一交易日同时触及止损和目标时，保守按止损计
        if hit_stop:
            return STATUS_STOPPED, triggered_day.isoformat(), day.isoformat()
        if hit_target:
            return STATUS_TARGET_HIT, triggered_day.isoformat(), day.isoformat()

    if triggered_day is not None:
        return STATUS_TRIGGERED, triggered_day.isoformat(), None
    return STATUS_UNTRIGGERED, None, None


def track(
    records: Sequence[Mapping[str, Any]],
    histories: Mapping[str, Sequence[Mapping[str, Any]]],
    dates: Sequence[int],
) -> list[dict[str, Any]]:
    """追踪每日推荐记录在发布后交易日的收益、极值与条件触发结果。

    参数:
        records: 按生成时刻升序排列的推荐记录列表，每项含 id/as_of/created_at/item
        histories: {code: 按日期升序排列的前复权日线列表}
        dates: 升序 date_ms 毫秒整数列表（交易日历）

    返回:
        与 records 等长的追踪结果列表，每项保留原始 item 快照且不修改入参。
    """
    calendar_dates = _parse_calendar(dates) if dates else []
    history_cache: dict[str, dict[date, dict[str, float]]] = {}

    results: list[dict[str, Any]] = []
    for record in records:
        item_raw = record.get("item")
        item_snapshot = copy.deepcopy(item_raw)

        created_at = record.get("created_at")
        created_dt = _parse_created_at(created_at)
        post_dates = _post_pub_dates(calendar_dates, created_dt)[:10]

        returns: dict[int, float | None] = {h: None for h in RETURN_HORIZONS}
        mfe: float | None = None
        mae: float | None = None
        first_date: str | None = post_dates[0].isoformat() if post_dates else None
        trigger_date: str | None = None
        exit_date: str | None = None

        if not post_dates:
            status = STATUS_PENDING
        else:
            code = item_raw.get("code") if isinstance(item_raw, Mapping) else None
            if isinstance(code, str) and code in histories:
                if code not in history_cache:
                    history_cache[code] = _index_history(histories[code])
                bar_by_date = history_cache[code]
            else:
                bar_by_date = {}

            post_bars = [(d, bar_by_date[d]) for d in post_dates if d in bar_by_date]

            if not post_bars:
                status = STATUS_NO_DATA
            else:
                ref_price = _to_positive_float(item_raw.get("price")) if isinstance(item_raw, Mapping) else None
                entry = _to_positive_float(item_raw.get("entry")) if isinstance(item_raw, Mapping) else None
                stop = _to_positive_float(item_raw.get("stop")) if isinstance(item_raw, Mapping) else None
                target = _to_positive_float(item_raw.get("target")) if isinstance(item_raw, Mapping) else None

                if ref_price is not None:
                    for horizon in RETURN_HORIZONS:
                        if len(post_dates) >= horizon:
                            target_day = post_dates[horizon - 1]
                            bar = bar_by_date.get(target_day)
                            if bar is not None:
                                returns[horizon] = _pct_change(bar["close_price"], ref_price)

                    mfe = _pct_change(max(b["high_price"] for _, b in post_bars), ref_price)
                    mae = _pct_change(min(b["low_price"] for _, b in post_bars), ref_price)

                status, trigger_date, exit_date = _evaluate_trade_lifecycle(
                    post_bars, entry, stop, target
                )
                if post_dates[0] not in bar_by_date:
                    status, trigger_date, exit_date = STATUS_NO_DATA, None, None
                elif status == STATUS_TRIGGERED and len(post_dates)==10:
                    if post_dates[-1] in bar_by_date:
                        status, exit_date = "到期退出", post_dates[-1].isoformat()
                    else:
                        status = "到期无行情"

        results.append(
            {
                **record,
                "id": record.get("id"),
                "as_of": record.get("as_of"),
                "created_at": created_at,
                "item": item_snapshot,
                "status": status,
                "returns": returns,
                "mfe": mfe,
                "mae": mae,
                "first_date": first_date,
                "trigger_date": trigger_date,
                "exit_date": exit_date,
            }
        )

    return results


DEFAULT_ROUND_TRIP_FEE_PCT = 0.15


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * q
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def _summarize_bucket(
    rows: Sequence[Mapping[str, Any]],
    horizon: int,
    fee_pct: float,
) -> dict[str, Any]:
    net_returns: list[float] = []
    mfes: list[float] = []
    maes: list[float] = []
    for row in rows:
        ret_map = row.get("returns") if isinstance(row.get("returns"), Mapping) else {}
        raw_ret = _to_finite_float(ret_map.get(horizon))
        if raw_ret is None:
            raw_ret = _to_finite_float(ret_map.get(str(horizon)))
        if raw_ret is None:
            continue
        net_returns.append(raw_ret - fee_pct)
        mfe_val = _to_finite_float(row.get("mfe"))
        if mfe_val is not None:
            mfes.append(mfe_val)
        mae_val = _to_finite_float(row.get("mae"))
        if mae_val is not None:
            maes.append(mae_val)

    sample_count = len(net_returns)
    if sample_count == 0:
        return {
            "horizon": horizon,
            "sample_count": 0,
            "win_count": 0,
            "win_rate_pct": None,
            "avg_net_return_pct": None,
            "median_net_return_pct": None,
            "p10_net_return_pct": None,
            "avg_mfe_pct": None,
            "avg_mae_pct": None,
        }

    net_sorted = sorted(net_returns)
    win_count = sum(1 for v in net_returns if v > 0.0)
    return {
        "horizon": horizon,
        "sample_count": sample_count,
        "win_count": win_count,
        "win_rate_pct": _round_pct(win_count / sample_count * 100.0),
        "avg_net_return_pct": _round_pct(sum(net_returns) / sample_count),
        "median_net_return_pct": _round_pct(_percentile(net_sorted, 0.5)),
        "p10_net_return_pct": _round_pct(_percentile(net_sorted, 0.1)),
        "avg_mfe_pct": _round_pct(sum(mfes) / len(mfes)) if mfes else None,
        "avg_mae_pct": _round_pct(sum(maes) / len(maes)) if maes else None,
    }


def summarize_horizons(
    tracked_rows: Sequence[Mapping[str, Any]],
    *,
    round_trip_fee_pct: float = DEFAULT_ROUND_TRIP_FEE_PCT,
    recent_limit: int = 30,
) -> dict[str, Any]:
    """按 1 / 3 / 5 / 10 个交易日聚合历史推荐的扣费后验表现与策略对比。"""
    rows = [r for r in (tracked_rows or []) if isinstance(r, Mapping)]
    fee = max(0.0, float(round_trip_fee_pct))

    horizons: list[dict[str, Any]] = []
    by_strategy: dict[str, dict[str, dict[str, Any]]] = {}

    strat_groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        item = row.get("item") if isinstance(row.get("item"), Mapping) else {}
        strat = str(item.get("strategy") or "other").strip().lower() or "other"
        strat_groups.setdefault(strat, []).append(row)

    for h in RETURN_HORIZONS:
        horizons.append(_summarize_bucket(rows, h, fee))
        strat_stats: dict[str, dict[str, Any]] = {}
        for strat, grp_rows in sorted(strat_groups.items()):
            strat_stats[strat] = _summarize_bucket(grp_rows, h, fee)
        by_strategy[str(h)] = strat_stats

    sorted_rows = sorted(
        rows,
        key=lambda r: str(r.get("created_at") or ""),
        reverse=True,
    )
    recent_items: list[dict[str, Any]] = []
    safe_limit = max(1, min(100, int(recent_limit or 30)))
    for row in sorted_rows[:safe_limit]:
        item = row.get("item") if isinstance(row.get("item"), Mapping) else {}
        ret_map = row.get("returns") if isinstance(row.get("returns"), Mapping) else {}

        def _get_ret(h: int) -> float | None:
            val = _to_finite_float(ret_map.get(h))
            return val if val is not None else _to_finite_float(ret_map.get(str(h)))

        recent_items.append(
            {
                "as_of": row.get("as_of"),
                "code": item.get("code"),
                "name": item.get("name"),
                "strategy": item.get("strategy"),
                "score": _to_finite_float(item.get("score")),
                "price": _to_positive_float(item.get("price")),
                "status": row.get("status"),
                "r1": _get_ret(1),
                "r3": _get_ret(3),
                "r5": _get_ret(5),
                "r10": _get_ret(10),
                "mfe": _to_finite_float(row.get("mfe")),
                "mae": _to_finite_float(row.get("mae")),
            }
        )

    return {
        "total_records": len(rows),
        "round_trip_fee_pct": _round_pct(fee),
        "horizons": horizons,
        "by_strategy": by_strategy,
        "recent_items": recent_items,
    }


def _extract_as_of_iso(raw: Any) -> str:
    text = str(raw or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    digits = text.replace("-", "").replace("/", "")
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def build_control_records(report: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """从日报字典中安全提取纯量化 Top5 对照追踪记录；旧日报缺字段时返回空列表。"""
    if not isinstance(report, Mapping):
        return []
    raw_list = report.get("quant_top5_control")
    if not isinstance(raw_list, Sequence) or isinstance(raw_list, (str, bytes)):
        ab_block = report.get("ai_ab_control")
        if isinstance(ab_block, Mapping):
            raw_list = ab_block.get("quant_top5_control")
        else:
            raw_list = None
    if not isinstance(raw_list, Sequence) or isinstance(raw_list, (str, bytes)):
        return []

    as_of = _extract_as_of_iso(report.get("as_of_date") or report.get("as_of"))
    created_at = report.get("published_at") or report.get("created_at")
    if not created_at and as_of:
        created_at = f"{as_of}T16:00:00+08:00"

    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_list, 1):
        if not isinstance(entry, Mapping):
            continue
        item_src = entry.get("item") if isinstance(entry.get("item"), Mapping) else entry
        code = str(item_src.get("code") or "").strip().upper()
        if not code:
            continue
        rank_raw = entry.get("rank")
        rank = int(rank_raw) if isinstance(rank_raw, int) and not isinstance(rank_raw, bool) and rank_raw > 0 else idx
        item_dict = copy.deepcopy(dict(item_src))
        item_dict["code"] = code
        eliminated = entry.get("eliminated_by_ai")
        rec_id = str(entry.get("id") or f"ctrl-{as_of or 'unknown'}-{rank}-{code}")
        out.append(
            {
                "id": rec_id,
                "as_of": str(entry.get("as_of") or as_of),
                "created_at": entry.get("created_at") or created_at,
                "rank": rank,
                "group": "quant_top5_control",
                "eliminated_by_ai": bool(eliminated) if eliminated is not None else None,
                "item": item_dict,
            }
        )
    return out


def _diff_round(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return _round_pct(a - b)


def summarize_ab_comparison(
    selected_tracked: Sequence[Mapping[str, Any]] | None,
    control_tracked: Sequence[Mapping[str, Any]] | None,
    *,
    round_trip_fee_pct: float = DEFAULT_ROUND_TRIP_FEE_PCT,
    horizons: Sequence[int] = (5, 10),
) -> dict[str, Any]:
    """汇总 AI 精选组与纯量化 Top5 对照组在指定周期（默认 5/10 日）的客观 A/B 对比。"""
    sel_rows = [r for r in (selected_tracked or []) if isinstance(r, Mapping)]
    ctrl_rows = [r for r in (control_tracked or []) if isinstance(r, Mapping)]
    elim_rows = [r for r in ctrl_rows if r.get("eliminated_by_ai") is True]
    fee = max(0.0, float(round_trip_fee_pct))

    comparison: list[dict[str, Any]] = []
    for h in horizons:
        horizon = int(h)
        sel_stat = _summarize_bucket(sel_rows, horizon, fee)
        ctrl_stat = _summarize_bucket(ctrl_rows, horizon, fee)
        elim_stat = _summarize_bucket(elim_rows, horizon, fee)
        available = sel_stat["sample_count"] > 0 and ctrl_stat["sample_count"] > 0
        comparison.append(
            {
                "horizon": horizon,
                "available": available,
                "selected": sel_stat,
                "control": ctrl_stat,
                "eliminated": elim_stat,
                "avg_return_diff_pct": _diff_round(
                    sel_stat["avg_net_return_pct"], ctrl_stat["avg_net_return_pct"]
                )
                if available
                else None,
                "median_return_diff_pct": _diff_round(
                    sel_stat["median_net_return_pct"], ctrl_stat["median_net_return_pct"]
                )
                if available
                else None,
                "win_rate_diff_pct": _diff_round(
                    sel_stat["win_rate_pct"], ctrl_stat["win_rate_pct"]
                )
                if available
                else None,
            }
        )

    return {
        "available": bool(ctrl_rows),
        "round_trip_fee_pct": _round_pct(fee),
        "selected_count": len(sel_rows),
        "control_count": len(ctrl_rows),
        "eliminated_count": len(elim_rows),
        "comparison": comparison,
    }


def track_ab(
    selected_records: Sequence[Mapping[str, Any]] | None,
    control_source: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    histories: Mapping[str, Sequence[Mapping[str, Any]]],
    dates: Sequence[int],
    *,
    round_trip_fee_pct: float = DEFAULT_ROUND_TRIP_FEE_PCT,
    horizons: Sequence[int] = (5, 10),
) -> dict[str, Any]:
    """用完全一致的追踪口径同步追踪入选组与纯量化 Top5 对照组并输出 A/B 汇总。

    `control_source` 支持三种输入：
    1) 单份日报 dict（自动从中提取 quant_top5_control，兼容旧日报安全为空）；
    2) 多份日报 dict 序列；
    3) 已经是 track() 记录格式的序列。
    """
    sel_list = [r for r in (selected_records or []) if isinstance(r, Mapping)]
    ctrl_records: list[dict[str, Any]] = []
    if isinstance(control_source, Mapping):
        ctrl_records = build_control_records(control_source)
    elif isinstance(control_source, Sequence) and not isinstance(control_source, (str, bytes)):
        for entry in control_source:
            if not isinstance(entry, Mapping):
                continue
            if "quant_top5_control" in entry or "ai_ab_control" in entry:
                ctrl_records.extend(build_control_records(entry))
            elif isinstance(entry.get("item"), Mapping):
                ctrl_records.append(dict(entry))

    selected_tracked = track(sel_list, histories, dates)
    control_tracked = track(ctrl_records, histories, dates) if ctrl_records else []
    summary = summarize_ab_comparison(
        selected_tracked,
        control_tracked,
        round_trip_fee_pct=round_trip_fee_pct,
        horizons=horizons,
    )
    return {
        "selected_tracked": selected_tracked,
        "control_tracked": control_tracked,
        **summary,
    }
