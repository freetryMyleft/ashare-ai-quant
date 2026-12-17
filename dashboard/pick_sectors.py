"""分板块强弱评估、估值与资金热度多维选股模块（复用同花顺二级行业指数）。"""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean
from typing import Any, Callable, Sequence

if __package__:
    from . import pick_feed as feed
else:
    import pick_feed as feed

Fetcher = Callable[..., Any]

MIN_SECTOR_BARS = 21


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def score_sector(code: str, name: str, bars: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """根据指数近 20 日量价计算板块强弱评分（0~100）。"""
    if not isinstance(bars, Sequence) or isinstance(bars, (str, bytes)) or len(bars) < MIN_SECTOR_BARS:
        return None

    cleaned: list[dict[str, float]] = []
    prev_ms = 0.0
    for row in bars:
        if not isinstance(row, dict):
            continue
        ms = _to_float(row.get("date_ms"))
        close = _to_float(row.get("close_price"))
        vol = _to_float(row.get("volume"))
        if ms is None or close is None or close <= 0 or ms <= prev_ms:
            continue
        prev_ms = ms
        cleaned.append({"date_ms": ms, "close": close, "volume": max(0.0, vol or 0.0)})

    if len(cleaned) < MIN_SECTOR_BARS:
        return None

    closes = [b["close"] for b in cleaned]
    vols = [b["volume"] for b in cleaned]
    close_now = closes[-1]

    ref_5d = closes[-6] if len(closes) >= 6 else closes[0]
    ref_20d = closes[-21]
    ret_5d = (close_now - ref_5d) / ref_5d * 100.0
    ret_20d = (close_now - ref_20d) / ref_20d * 100.0

    ma20 = mean(closes[-20:])
    ma20_prev5 = mean(closes[-25:-5]) if len(closes) >= 25 else mean(closes[:20])
    above_ma20 = close_now >= ma20
    ma20_slope = ((ma20 - ma20_prev5) / ma20_prev5 * 100.0) if ma20_prev5 > 0 else 0.0

    vol_20 = mean(vols[-20:])
    vol_3 = mean(vols[-3:])
    vol_ratio = (vol_3 / vol_20) if vol_20 > 0 else 1.0

    score = 50.0
    score += max(-18.0, min(18.0, ret_5d * 2.2))
    score += max(-14.0, min(14.0, ret_20d * 0.9))
    score += 8.0 if above_ma20 else -6.0
    score += max(-6.0, min(6.0, ma20_slope * 2.0))
    if vol_ratio >= 1.1 and ret_5d > 0:
        score += min(4.0, (vol_ratio - 1.0) * 8.0)

    clamped = round(max(0.0, min(100.0, score)), 1)
    if clamped >= 72.0:
        trend_label = "强势主线"
    elif clamped >= 58.0:
        trend_label = "温和走强"
    elif clamped >= 45.0:
        trend_label = "震荡整理"
    else:
        trend_label = "偏弱回避"

    return {
        "code": str(code).strip().upper(),
        "name": str(name or code).strip(),
        "score": clamped,
        "ret_5d": round(ret_5d, 2),
        "ret_20d": round(ret_20d, 2),
        "above_ma20": above_ma20,
        "vol_ratio": round(vol_ratio, 2),
        "trend_label": trend_label,
    }


def build_sector_snapshot(
    days: Sequence[tuple[str, int]],
    *,
    fetcher: Fetcher | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """拉取并缓存同花顺二级行业（8811xx）强弱排行及强势板块成分映射。"""
    if not days:
        return {"ranked_sectors": [], "stock_to_sector": {}}

    day = days[-1][0]
    root = cache_dir or feed.CACHE
    cache_path = root / day / "sectors-v3.json"
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and "ranked_sectors" in cached and "stock_to_sector" in cached:
                return cached
        except Exception:
            pass

    call = fetcher or feed.fetch
    try:
        catalog = call("index", "catalog", "--tag", "industry")
    except Exception:
        return {"ranked_sectors": [], "stock_to_sector": {}}

    industries = [
        item
        for item in (catalog or [])
        if isinstance(item, dict) and str(item.get("thscode") or "").startswith(("8811","8812"))
    ]
    if not industries:
        return {"ranked_sectors": [], "stock_to_sector": {}}

    name_map = {str(x["thscode"]).upper(): str(x.get("name") or x["thscode"]) for x in industries}
    codes = sorted(name_map)
    start_ms = str(days[max(0, len(days) - 30)][1])
    end_ms = str(days[-1][1])

    ranked_sectors: list[dict[str, Any]] = []
    chunks = [codes[i : i + 10] for i in range(0, len(codes), 10)]

    def fetch_hist_chunk(chunk: list[str]) -> list[dict[str, Any]]:
        try:
            return call(
                "index",
                "history-batch",
                "--thscodes",
                ",".join(chunk),
                "--start-ms",
                start_ms,
                "--end-ms",
                end_ms,
                "--interval",
                "1d",
            ) or []
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=4) as pool:
        for groups in pool.map(fetch_hist_chunk, chunks):
            for grp in groups:
                if not isinstance(grp, dict):
                    continue
                sec_code = str(grp.get("thscode") or "").strip().upper()
                bars = grp.get("item") or []
                if not bars or bars[-1].get("date_ms") != days[-1][1]:
                    continue
                scored = score_sector(sec_code, name_map.get(sec_code, sec_code), bars)
                if scored:
                    ranked_sectors.append(scored)

    ranked_sectors.sort(key=lambda r: (-r["score"], -r["ret_5d"], r["code"]))

    mapped = 0

    stock_to_sector: dict[str, dict[str, Any]] = {}

    def fetch_cons(sec: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        try:
            rows = call("index", "constituents", "--thscode", sec["code"]) or []
        except Exception:
            rows = []
        return sec, rows

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch_cons, sec) for sec in ranked_sectors]
        for fut in as_completed(futures):
            sec, rows = fut.result()
            mapped += bool(rows)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                stk_code = str(row.get("thscode") or "").strip().upper()
                if not stk_code:
                    continue
                prev = stock_to_sector.get(stk_code)
                if prev is None or sec["score"] > prev["score"]:
                    stock_to_sector[stk_code] = {
                        "code": sec["code"],
                        "name": sec["name"],
                        "score": sec["score"],
                        "ret_5d": sec["ret_5d"],
                        "ret_20d": sec["ret_20d"],
                        "trend_label": sec["trend_label"],
                    }

    result = {"ranked_sectors": ranked_sectors, "stock_to_sector": stock_to_sector}
    result.update(expected=len(codes), mapped=mapped)
    if mapped == len(codes):
        try:
            feed.write_json(cache_path, result)
        except Exception:
            pass
    return result


def fetch_extra_signals(
    codes: Sequence[str],
    *,
    fetcher: Fetcher | None = None,
) -> dict[str, dict[str, Any]]:
    """拉取候选股估值快照与热股榜排名。"""
    clean_codes = list(dict.fromkeys(str(c).strip().upper() for c in codes if str(c).strip()))
    if not clean_codes:
        return {}

    call = fetcher or feed.fetch
    signals: dict[str, dict[str, Any]] = {}

    def load_valuations() -> None:
        for i in range(0, len(clean_codes), 20):
            chunk = clean_codes[i : i + 20]
            try:
                rows = call("valuation", "snapshot", "--thscodes", ",".join(chunk)) or []
            except Exception:
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                code = str(row.get("thscode") or "").strip().upper()
                if not code:
                    continue
                entry = signals.setdefault(code, {})
                entry["pe_ttm"] = _to_float(row.get("pe_ttm"))
                entry["pb_mrq"] = _to_float(row.get("pb_mrq"))

    def load_hot() -> None:
        try:
            rows = call("special", "hot-stock", "--limit", "50") or []
        except Exception:
            return
        if rows:
            for code in clean_codes:
                signals.setdefault(code, {})["hot_checked"] = True
        for idx, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            code = str(row.get("thscode") or "").strip().upper()
            if not code:
                continue
            rank_val = row.get("rank")
            rank_int = int(rank_val) if isinstance(rank_val, (int, float)) and rank_val > 0 else idx
            entry = signals.setdefault(code, {})
            entry["hot_rank"] = rank_int

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(load_valuations)
        f2 = pool.submit(load_hot)
        f1.result()
        f2.result()

    return signals


def enrich_and_select(
    candidates: Sequence[dict[str, Any]],
    sector_data: dict[str, Any] | None,
    extra_signals: dict[str, dict[str, Any]] | None,
    *,
    max_items: int = 5,
    max_per_sector: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """融合板块强度、估值、热股信号重新评分，并做跨板块分散精选与强势板块推荐。"""
    s_data = sector_data if isinstance(sector_data, dict) else {}
    stock_to_sector: dict[str, dict[str, Any]] = s_data.get("stock_to_sector") or {}
    ranked_sectors: list[dict[str, Any]] = s_data.get("ranked_sectors") or []
    extras = extra_signals if isinstance(extra_signals, dict) else {}

    enriched: list[dict[str, Any]] = []
    by_sector_candidates: dict[str, list[dict[str, Any]]] = {}

    for raw in candidates:
        item = dict(raw)
        code = str(item.get("code") or "").strip().upper()
        tech_score = float(item.get("score") or 0.0)

        sec = stock_to_sector.get(code)
        sec_code = sec["code"] if sec else ""
        sec_name = sec["name"] if sec else "其他行业"
        sec_score = float(sec["score"]) if sec else None
        sec_trend = sec["trend_label"] if sec else ""

        sector_bonus = (
            round(min(8.0, (sec_score - 55.0) * 0.25), 1)
            if sec_score is not None and sec_score >= 55.0
            else 0.0
        )

        sig = extras.get(code) or {}
        pe_ttm = _to_float(sig.get("pe_ttm"))
        pb_mrq = _to_float(sig.get("pb_mrq"))
        hot_rank = sig.get("hot_rank")

        valuation_bonus = 0.0
        if pe_ttm is not None:
            if pe_ttm < 0:
                valuation_bonus = -2.0
            elif 0 < pe_ttm <= 45.0 and pb_mrq is not None and 0 < pb_mrq <= 6.0:
                valuation_bonus = 2.5

        heat_bonus = 2.0 if isinstance(hot_rank, int) and 1 <= hot_rank <= 50 else 0.0
        final_score = round(max(0.0, min(100.0, tech_score + sector_bonus + valuation_bonus + heat_bonus)), 1)

        item["tech_score"] = round(tech_score, 1)
        item["score"] = final_score
        item["sector_code"] = sec_code
        item["sector_name"] = sec_name
        item["sector_score"] = sec_score
        item["sector_trend"] = sec_trend
        item["pe_ttm"] = round(pe_ttm, 2) if pe_ttm is not None else None
        item["pb_mrq"] = round(pb_mrq, 2) if pb_mrq is not None else None
        item["hot_rank"] = hot_rank
        item["hot_checked"] = bool(sig.get("hot_checked") or hot_rank)
        item["score_breakdown"] = {
            "tech": round(tech_score, 1),
            "sector_bonus": sector_bonus,
            "valuation_bonus": valuation_bonus,
            "heat_bonus": heat_bonus,
        }
        enriched.append(item)
        if sec_code:
            by_sector_candidates.setdefault(sec_code, []).append(item)

    enriched.sort(key=lambda r: (-r["score"], -r["tech_score"], r["code"]))

    # 跨板块分散精选：同板块最多入选 max_per_sector 只
    selected: list[dict[str, Any]] = []
    sector_counts: dict[str, int] = {}

    for item in enriched:
        sec_key = item["sector_code"] or f"UNKNOWN:{item['code']}"
        if sector_counts.get(sec_key, 0) >= max_per_sector:
            continue
        selected.append(item)
        sector_counts[sec_key] = sector_counts.get(sec_key, 0) + 1
        if len(selected) >= max_items:
            break

    # 汇总 Top 6 强势行业板块与板块内候选股
    top_sectors: list[dict[str, Any]] = []
    for sec in ranked_sectors[:6]:
        sec_items = sorted(
            by_sector_candidates.get(sec["code"], []),
            key=lambda r: (-r["score"], r["code"]),
        )
        top_sectors.append(
            {
                **sec,
                "qualified_count": len(sec_items),
                "picks": [
                    {
                        "code": p["code"],
                        "name": p["name"],
                        "strategy": p["strategy"],
                        "score": p["score"],
                        "price": p["price"],
                        "entry": p["entry"],
                        "stop": p["stop"],
                        "target": p.get("target"),
                    }
                    for p in sec_items[:2]
                ],
            }
        )

    return selected, top_sectors
