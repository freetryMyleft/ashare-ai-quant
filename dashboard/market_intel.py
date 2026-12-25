"""公开市场情报聚合模块（仅依赖 Python 标准库，复用本地 hithink-finance CLI）。

覆盖三大能力：
1. 7×24 财经快讯与今日最热新闻话题（news.flash-list / news.topic-hot-list）
2. 早盘集合竞价异动与严重异动监管监控红线（special.auction-opportunities / special.abnormal-monitor）
3. 同花顺行业/概念板块实时涨幅排行与成分股（index.catalog / index.snapshot / index.constituents）
4. 个股财务排雷体检指标与新闻时间线（financials.indicators / news.stock-timeline-list）
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping

SH_TZ = timezone(timedelta(hours=8))
ALLOWED_SECTOR_TAGS = ("industry", "cn_concept")
_SAFE_URL_PREFIXES = ("http://", "https://")


def _now_sh() -> datetime:
    return datetime.now(SH_TZ)


def _now_sh_iso() -> str:
    return _now_sh().strftime("%Y-%m-%d %H:%M:%S")


def _clean_code(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _safe_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if url.startswith(_SAFE_URL_PREFIXES):
        return url
    return ""


def _ms_to_date(ms: Any) -> str:
    num = _to_float(ms)
    if num is None or num <= 0:
        return ""
    try:
        return datetime.fromtimestamp(num / 1000.0, SH_TZ).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def _ms_to_datetime(ms: Any) -> str:
    num = _to_float(ms)
    if num is None or num <= 0:
        return ""
    try:
        return datetime.fromtimestamp(num / 1000.0, SH_TZ).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _safe_cli(cli: Callable[..., Any], args: list[str], ttl: int, refresh: bool) -> dict[str, Any]:
    try:
        res = cli(args, ttl=ttl, refresh=refresh)
        return res if isinstance(res, dict) else {}
    except Exception:
        return {}


def _candidate_report_periods(now: datetime | None = None) -> list[str]:
    ref = now or _now_sh()
    year = ref.year
    month = ref.month
    if month >= 11:
        start_y, start_q = year, 3
    elif month >= 9:
        start_y, start_q = year, 2
    elif month >= 5:
        start_y, start_q = year, 1
    else:
        start_y, start_q = year - 1, 4
    periods: list[str] = []
    y, q = start_y, start_q
    for _ in range(4):
        periods.append(f"{y}-{q}")
        q -= 1
        if q == 0:
            y -= 1
            q = 4
    return periods


def fetch_news_hub(cli: Callable[..., Any], *, refresh: bool = False) -> dict[str, Any]:
    """并发获取实时财经快讯与今日最热话题榜。"""
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_flash = pool.submit(_safe_cli, cli, ["news", "flash-list", "--tag-id", "21101", "--seq", "0"], 30, refresh)
        f_topic = pool.submit(_safe_cli, cli, ["news", "topic-hot-list"], 60, refresh)
        flash_raw = f_flash.result()
        topic_raw = f_topic.result()

    flashes: list[dict[str, Any]] = []
    for row in (flash_raw.get("items") or flash_raw.get("item") or [])[:25]:
        if not isinstance(row, Mapping):
            continue
        title = " ".join(str(row.get("title") or "").split())
        summary = " ".join(str(row.get("summary") or "").split())[:180]
        if not title and not summary:
            continue
        ts_val = row.get("publish_time_ms") or row.get("source_created_at") or row.get("ctime")
        time_str = _ms_to_datetime(ts_val) if _to_float(ts_val) else str(row.get("time") or "").strip()
        flashes.append(
            {
                "id": str(row.get("id") or row.get("seq") or ""),
                "title": title or summary[:48],
                "summary": summary,
                "url": _safe_url(row.get("encoded_url") or row.get("url")),
                "time_str": time_str,
            }
        )

    topics: list[dict[str, Any]] = []
    for row in (topic_raw.get("items") or topic_raw.get("item") or [])[:15]:
        if not isinstance(row, Mapping):
            continue
        title = " ".join(str(row.get("title") or "").split())
        if not title:
            continue
        topics.append(
            {
                "id": str(row.get("id") or ""),
                "title": title,
                "pin_label": str(row.get("pin_label") or "").strip(),
                "propagation_chain": str(row.get("propagation_chain") or "").strip(),
                "url": _safe_url(row.get("url")),
                "important_flag": int(row.get("important_flag") or 0),
            }
        )

    return {"flashes": flashes, "topics": topics, "fetched_at": _now_sh_iso()}


def fetch_tactical_signals(
    cli: Callable[..., Any],
    *,
    owned_codes: Iterable[str] | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """获取早盘集合竞价异动与严重异动重点监控红线，持仓标的自动置顶。"""
    owned = {_clean_code(c) for c in (owned_codes or ()) if _clean_code(c)}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_auc = pool.submit(_safe_cli, cli, ["special", "auction-opportunities"], 20, refresh)
        f_abn = pool.submit(_safe_cli, cli, ["special", "abnormal-monitor"], 120, refresh)
        auc_raw = f_auc.result()
        abn_raw = f_abn.result()

    auction: list[dict[str, Any]] = []
    for row in auc_raw.get("item") or []:
        if not isinstance(row, Mapping):
            continue
        code = _clean_code(row.get("thscode"))
        if not code:
            continue
        chg = _to_float(row.get("bid_change_ratio"))
        amt = _to_float(row.get("bid_amount"))
        auction.append(
            {
                "thscode": code,
                "name": str(row.get("name") or code).strip(),
                "warn_name": str(row.get("warn_name") or "竞价异动").strip(),
                "bid_price": _to_float(row.get("bid_price")),
                "bid_change_pct": round(chg * 100.0, 2) if chg is not None else None,
                "bid_amount_wan": round(amt / 1e4, 1) if amt is not None else None,
                "is_mine": code in owned,
            }
        )
    auction.sort(key=lambda x: (0 if x["is_mine"] else 1, -(x["bid_amount_wan"] or 0.0)))
    auction = auction[:40]

    abnormal: list[dict[str, Any]] = []
    for row in abn_raw.get("item") or []:
        if not isinstance(row, Mapping):
            continue
        code = _clean_code(row.get("thscode"))
        if not code:
            continue
        abnormal.append(
            {
                "thscode": code,
                "name": str(row.get("name") or code).strip(),
                "monitor_label": str(row.get("monitor_label") or "重点监控").strip(),
                "start_date": _ms_to_date(row.get("start_date_ms")),
                "end_date": _ms_to_date(row.get("end_date_ms")),
                "is_mine": code in owned,
            }
        )
    abnormal.sort(key=lambda x: (0 if x["is_mine"] else 1, x["thscode"]))
    abnormal = abnormal[:50]

    mine_hits = sum(1 for x in auction if x["is_mine"]) + sum(1 for x in abnormal if x["is_mine"])
    return {
        "trade_date": str(auc_raw.get("trade_date") or _now_sh().strftime("%Y-%m-%d")),
        "auction": auction,
        "abnormal": abnormal,
        "mine_hits": mine_hits,
        "fetched_at": _now_sh_iso(),
    }


def fetch_sector_board(
    cli: Callable[..., Any],
    *,
    tag: str = "industry",
    refresh: bool = False,
) -> dict[str, Any]:
    """获取同花顺行业或概念板块实时涨跌幅排行（Top 领涨 / Top 领跌）。"""
    clean_tag = str(tag or "industry").strip().lower()
    if clean_tag not in ALLOWED_SECTOR_TAGS:
        raise ValueError("板块类别仅支持 industry 或 cn_concept")

    cat_raw = _safe_cli(cli, ["index", "catalog", "--tag", clean_tag], 3600, refresh)
    catalog_items = [r for r in (cat_raw.get("item") or []) if isinstance(r, Mapping) and r.get("thscode")]
    if clean_tag == "industry":
        top_level = [r for r in catalog_items if str(r.get("thscode")).upper().startswith("881")]
        picked = top_level if len(top_level) >= 10 else catalog_items[:80]
    else:
        picked = catalog_items[:80]

    name_map = {_clean_code(r.get("thscode")): str(r.get("name") or r.get("thscode")).strip() for r in picked}
    codes = list(name_map.keys())
    chunks = [codes[i : i + 40] for i in range(0, len(codes), 40)]

    rows: list[dict[str, Any]] = []
    if chunks:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [
                pool.submit(_safe_cli, cli, ["index", "snapshot", "--thscodes", ",".join(ch)], 45, refresh)
                for ch in chunks
            ]
            for fut in futs:
                snap = fut.result()
                for item in snap.get("item") or []:
                    if not isinstance(item, Mapping):
                        continue
                    code = _clean_code(item.get("thscode"))
                    pct = _to_float(item.get("price_change_ratio_pct"))
                    last_px = _to_float(item.get("last_price"))
                    if not code or pct is None or last_px is None:
                        continue
                    tv = _to_float(item.get("turnover"))
                    rows.append(
                        {
                            "thscode": code,
                            "name": name_map.get(code, code),
                            "last_price": round(last_px, 2),
                            "pct": round(pct, 2),
                            "turnover_yi": round(tv / 1e8, 2) if tv is not None else None,
                        }
                    )

    rows.sort(key=lambda x: -x["pct"])
    gainers = rows[:18]
    losers = list(reversed(rows[-12:])) if len(rows) > 12 else []
    return {
        "tag": clean_tag,
        "total": len(rows),
        "gainers": gainers,
        "losers": losers,
        "fetched_at": _now_sh_iso(),
    }


def fetch_sector_constituents(
    cli: Callable[..., Any],
    thscode: str,
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    """查询板块指数对应的成分股名单。"""
    code = _clean_code(thscode)
    raw = _safe_cli(cli, ["index", "constituents", "--thscode", code], 600, refresh)
    items: list[dict[str, Any]] = []
    for row in (raw.get("item") or [])[:60]:
        if isinstance(row, Mapping):
            sc = _clean_code(row.get("thscode"))
            if sc:
                items.append({"thscode": sc, "name": str(row.get("name") or row.get("stock_name") or sc).strip()})
    return {"thscode": code, "items": items, "fetched_at": _now_sh_iso()}


def fetch_stock_intel(
    cli: Callable[..., Any],
    thscode: str,
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    """获取单只股票的最新财务排雷指标与个股新闻时间线。"""
    code = _clean_code(thscode)
    periods = _candidate_report_periods()

    def _probe_financials() -> tuple[str | None, dict[str, float | None]]:
        for period in periods:
            raw = _safe_cli(cli, ["financials", "indicators", "--thscode", code, "--report", period], 3600, refresh)
            abilities = raw.get("abilities")
            if not isinstance(abilities, list) or not abilities:
                continue
            flat: dict[str, float | None] = {}
            for ab in abilities:
                if not isinstance(ab, Mapping):
                    continue
                for ind in ab.get("indicators") or []:
                    if isinstance(ind, Mapping) and ind.get("index_id"):
                        flat[str(ind["index_id"])] = _to_float(ind.get("value"))
            if flat:
                return period, {
                    "revenue_yoy": flat.get("calculate_operating_income_yoy_growth_ratio"),
                    "profit_yoy": flat.get("calculate_parent_holder_net_profit_yoy_growth_ratio"),
                    "roe": flat.get("index_weighted_avg_roe"),
                    "gross_margin": flat.get("sale_gross_margin"),
                    "debt_ratio": flat.get("assets_debt_ratio"),
                    "cash_content": flat.get("net_profit_cash_content"),
                }
        return None, {}

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_news = pool.submit(
            _safe_cli,
            cli,
            ["news", "stock-timeline-list", "--thscode", code, "--offset", "first", "--size", "12"],
            120,
            refresh,
        )
        f_fin = pool.submit(_probe_financials)
        news_raw = f_news.result()
        report_period, financials = f_fin.result()

    risk_flags: list[dict[str, str]] = []
    if financials:
        debt = financials.get("debt_ratio")
        pyoy = financials.get("profit_yoy")
        roe = financials.get("roe")
        cash_c = financials.get("cash_content")
        if debt is not None:
            if debt >= 70:
                risk_flags.append({"label": "高负债警惕", "tone": "up"})
            elif debt <= 40:
                risk_flags.append({"label": "低负债稳健", "tone": "down"})
        if pyoy is not None:
            if pyoy <= -20:
                risk_flags.append({"label": "净利大降警惕", "tone": "up"})
            elif pyoy >= 20:
                risk_flags.append({"label": "业绩高增长", "tone": "down"})
        if roe is not None and roe >= 15:
            risk_flags.append({"label": "高ROE", "tone": "down"})
        if cash_c is not None and cash_c < 50:
            risk_flags.append({"label": "现金流偏弱", "tone": "warn"})

    timeline: list[dict[str, Any]] = []
    for row in (news_raw.get("items") or news_raw.get("item") or [])[:12]:
        if not isinstance(row, Mapping):
            continue
        title = " ".join(str(row.get("title") or "").split())
        if not title:
            continue
        timeline.append(
            {
                "title": title,
                "source": str(row.get("source") or "").strip(),
                "summary": " ".join(str(row.get("summary") or "").split())[:140],
                "publish_time": _ms_to_datetime(row.get("publish_time_ms")),
                "url": _safe_url(row.get("jump_url") or row.get("url")),
            }
        )

    return {
        "thscode": code,
        "report_period": report_period,
        "financials": financials,
        "risk_flags": risk_flags,
        "timeline": timeline,
        "fetched_at": _now_sh_iso(),
    }


DARK_FLOW_NOTE = (
    "A 股无独立暗盘交易所，此处「暗盘/隐性流」采用东方财富实时中单（拆单吸筹/派发代理）净额估算，"
    "与明盘主力（超大单+大单）对照参考。"
)
_FUND_FLOW_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_FUND_FLOW_CACHE_TTL = 15.0
_EM_FLOW_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"


def _thscode_to_em_secid(code: str) -> str | None:
    raw = str(code or "").strip().upper()
    if "." not in raw:
        return None
    sym, ex = raw.split(".", 1)
    if not sym.isdigit() or len(sym) != 6:
        return None
    if ex == "SH":
        return f"1.{sym}"
    if ex in ("SZ", "BJ"):
        return f"0.{sym}"
    return None


def _em_secid_to_thscode(market: Any, ticker: Any) -> str:
    tk = str(ticker or "").strip()
    if str(market) == "1":
        return f"{tk}.SH"
    if tk.startswith(("4", "8", "92")):
        return f"{tk}.BJ"
    return f"{tk}.SZ"


def classify_flow_signal(main_net: float | None, dark_net: float | None) -> tuple[str, str]:
    """根据明盘主力净额与暗盘（中单代理）净额归类资金信号。"""
    if main_net is None or dark_net is None:
        return ("待刷新", "flat")
    if main_net > 0 and dark_net > 0:
        return ("明暗共振流入", "bull")
    if main_net < 0 and dark_net > 0:
        return ("明出暗吸", "warn")
    if main_net > 0 and dark_net < 0:
        return ("明拉暗出", "neutral")
    if main_net < 0 and dark_net < 0:
        return ("明暗共振流出", "bear")
    return ("资金均衡", "flat")


def _default_em_flow_fetch(secids: list[str], timeout: float = 8.0) -> list[dict[str, Any]]:
    import json as _json
    import urllib.request as _req

    url = (
        f"{_EM_FLOW_URL}?fltt=2&invt=2"
        f"&fields=f12,f13,f14,f2,f3,f6,f62,f184,f66,f72,f78,f81,f84,f87"
        f"&secids={','.join(secids)}"
    )
    request = _req.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://data.eastmoney.com/",
        },
    )
    with _req.urlopen(request, timeout=timeout) as resp:
        payload = _json.loads(resp.read().decode("utf-8"))
    diff = (payload.get("data") or {}).get("diff") or []
    return diff if isinstance(diff, list) else []


def _to_float_or_none(val: Any) -> float | None:
    if val is None or val == "" or val == "-":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if (num == num and abs(num) != float("inf")) else None


def fetch_fund_flows_batch(
    thscodes: list[str],
    refresh: bool = False,
    fetcher: Any | None = None,
) -> dict[str, dict[str, Any]]:
    """批量拉取 A 股实时明盘主力（超大单+大单）与暗盘（中单代理）资金流，15 秒内存缓存。"""
    import time as _time

    now_mono = _time.monotonic()
    ordered: list[str] = []
    seen: set[str] = set()
    for c in thscodes or []:
        code = str(c or "").strip().upper()
        if not code or code in seen:
            continue
        if _thscode_to_em_secid(code) is None:
            continue
        seen.add(code)
        ordered.append(code)

    if not ordered:
        return {}

    out: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    use_cache = fetcher is None and not refresh
    if use_cache:
        for code in ordered:
            hit = _FUND_FLOW_CACHE.get(code)
            if hit and hit[0] > now_mono:
                out[code] = hit[1]
            else:
                missing.append(code)
    else:
        missing = ordered

    if missing:
        fetch_fn = fetcher or _default_em_flow_fetch
        for i in range(0, len(missing), 40):
            chunk = missing[i : i + 40]
            secids = [_thscode_to_em_secid(c) for c in chunk]
            secids = [s for s in secids if s]
            if not secids:
                continue
            try:
                rows = fetch_fn(secids)
            except Exception:
                rows = []
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                code = _em_secid_to_thscode(row.get("f13"), row.get("f12"))
                main_net = _to_float_or_none(row.get("f62"))
                super_net = _to_float_or_none(row.get("f66"))
                big_net = _to_float_or_none(row.get("f72"))
                dark_net = _to_float_or_none(row.get("f78"))
                small_net = _to_float_or_none(row.get("f84"))
                sig_label, sig_tone = classify_flow_signal(main_net, dark_net)
                entry = {
                    "last_price": _to_float_or_none(row.get("f2")),
                    "pct_change": _to_float_or_none(row.get("f3")),
                    "turnover": _to_float_or_none(row.get("f6")),
                    "main_net": main_net,
                    "main_net_pct": _to_float_or_none(row.get("f184")),
                    "super_net": super_net,
                    "big_net": big_net,
                    "dark_net": dark_net,
                    "dark_net_pct": _to_float_or_none(row.get("f81")),
                    "small_net": small_net,
                    "small_net_pct": _to_float_or_none(row.get("f87")),
                    "flow_signal": sig_label,
                    "flow_tone": sig_tone,
                }
                out[code] = entry
                if fetcher is None:
                    _FUND_FLOW_CACHE[code] = (now_mono + _FUND_FLOW_CACHE_TTL, entry)

    return out
