"""同花顺公开行情概览。按来源分别核验时间，禁止用残页外推全市场。"""
import math
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

if __package__:
    from . import market_session
else:
    import market_session

INDEXES = {"000001.SH": "上证指数", "399001.SZ": "深证成指",
           "399006.SZ": "创业板指", "000300.SH": "沪深300"}
EXTRA_INDEXES = {"000688.SH": "科创50", "000852.SH": "中证1000"}
_THEME_SPLIT_RE = re.compile(r"[+、，,/;；\s]+")
_THEME_NOISE = {"其他", "无", "公告", "异动", "复牌", "新股", "次新", "ST", "摘帽", "超跌反弹"}
_lock = threading.Lock()
_latest = None


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def fresh(ts, now, state):
    if not number(ts) or state not in ("open", "break", "after"):
        return False
    try:
        stamp = datetime.fromtimestamp(ts/1000, market_session.SH)
    except (OverflowError, OSError, ValueError):
        return False
    if stamp.date() != now.date() or ts > now.timestamp()*1000 + 60000:
        return False
    hm = stamp.strftime("%H:%M")
    if state == "after":
        return hm >= "15:00"
    if state == "break":
        return hm >= "11:29"
    return hm >= ("13:00" if now.hour >= 13 else "09:30") and now.timestamp()*1000-ts <= 300000


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return round(float(ordered[mid]), 2)
    return round((float(ordered[mid - 1]) + float(ordered[mid])) / 2.0, 2)


def _extract_pool_total(pool):
    if not isinstance(pool, dict):
        return None
    n = pool.get("pool_total")
    if n is None:
        pag = pool.get("pagination")
        if isinstance(pag, dict):
            n = pag.get("total")
    if n is None and not pool.get("pool_truncated") and isinstance(pool.get("item"), list):
        n = len(pool["item"])
    return n if (type(n) is int and n >= 0) else None


def _extract_hot_themes(items, limit=6):
    if not isinstance(items, list) or not items:
        return []
    counts = Counter()
    leaders = {}
    for row in items:
        if not isinstance(row, dict):
            continue
        raw_reason = str(row.get("limit_up_reason") or "").strip()
        if not raw_reason:
            continue
        name = str(row.get("name") or row.get("thscode") or "").strip()
        seen_in_row = set()
        for part in _THEME_SPLIT_RE.split(raw_reason):
            token = part.strip()
            if len(token) < 2 or token in _THEME_NOISE or token in seen_in_row:
                continue
            seen_in_row.add(token)
            counts[token] += 1
            if name:
                arr = leaders.setdefault(token, [])
                if name not in arr and len(arr) < 2:
                    arr.append(name)
    out = []
    for theme, cnt in counts.most_common(limit):
        out.append(dict(theme=theme, count=cnt, leaders=leaders.get(theme, [])))
    return out


def breadth(data):
    rows = data.get("item") or []
    total = data.get("total", (data.get("pagination") or {}).get("total"))
    if not rows or data.get("truncated") or len(rows) != total:
        return None
    seen = set()
    up = down = flat = 0
    pcts = []
    turnover_sum = 0.0
    turnover_hits = 0
    b_counts = {
        "dn_big": 0, "dn_mid": 0, "dn_sm": 0,
        "flat": 0,
        "up_sm": 0, "up_mid": 0, "up_big": 0,
    }
    for row in rows:
        code = row.get("thscode")
        if not code or code in seen:
            return None
        seen.add(code)
        pct, volume = row.get("price_change_ratio_pct"), row.get("volume")
        if not number(pct) or not number(volume) or volume <= 0:
            continue
        up += pct > 0
        down += pct < 0
        flat += pct == 0
        pcts.append(float(pct))
        tv = row.get("turnover")
        if not number(tv):
            tv = row.get("amount")
        if number(tv) and tv > 0:
            turnover_sum += float(tv)
            turnover_hits += 1
        if pct <= -7:
            b_counts["dn_big"] += 1
        elif pct <= -3:
            b_counts["dn_mid"] += 1
        elif pct < 0:
            b_counts["dn_sm"] += 1
        elif pct == 0:
            b_counts["flat"] += 1
        elif pct < 3:
            b_counts["up_sm"] += 1
        elif pct < 7:
            b_counts["up_mid"] += 1
        else:
            b_counts["up_big"] += 1
    count = up + down + flat
    if not count:
        return None
    buckets = [
        dict(key="dn_big", label="<-7%", count=b_counts["dn_big"], tone="down"),
        dict(key="dn_mid", label="-7~-3%", count=b_counts["dn_mid"], tone="down"),
        dict(key="dn_sm", label="-3~0%", count=b_counts["dn_sm"], tone="down"),
        dict(key="flat", label="0%", count=b_counts["flat"], tone="flat"),
        dict(key="up_sm", label="0~3%", count=b_counts["up_sm"], tone="up"),
        dict(key="up_mid", label="3~7%", count=b_counts["up_mid"], tone="up"),
        dict(key="up_big", label=">7%", count=b_counts["up_big"], tone="up"),
    ]
    return dict(
        up=up,
        down=down,
        flat=flat,
        excluded=len(rows) - count,
        up_pct=round(100 * up / count, 1),
        median_pct=_median(pcts),
        total_turnover_yi=round(turnover_sum / 1e8, 1) if turnover_hits else None,
        buckets=buckets,
        timestamp=data["timestamp"],
    )


def summarize(now, state, indices, stocks, pool, limit_down=None, limit_break=None):
    result = dict(
        session=state,
        date=now.date().isoformat(),
        indices=[],
        extra_indices=[],
        direction=None,
        breadth=None,
        limit_up=None,
        limit_down=None,
        limit_break=None,
        break_rate_pct=None,
        max_board=None,
        hot_themes=[],
        heat=None,
    )
    if fresh(indices.get("timestamp"), now, state):
        items = {r.get("thscode"): r for r in indices.get("item") or []}
        for code, name in INDEXES.items():
            r = items.get(code, {})
            last, pct = r.get("last_price"), r.get("price_change_ratio_pct")
            if number(last) and last > 0 and number(pct):
                result["indices"].append(dict(name=name, price=last, pct=pct))
        for code, name in EXTRA_INDEXES.items():
            r = items.get(code, {})
            last, pct = r.get("last_price"), r.get("price_change_ratio_pct")
            if number(last) and last > 0 and number(pct):
                result["extra_indices"].append(dict(name=name, price=last, pct=pct))
        result["index_ts"] = indices["timestamp"]
        if len(result["indices"]) == len(INDEXES):
            changes = [r["pct"] for r in result["indices"]]
            rising, falling = sum(p > 0 for p in changes), sum(p < 0 for p in changes)
            result["direction"] = ("偏强" if rising >= 3 else "偏弱" if falling >= 3 else
                                   "分化" if rising and falling else "方向不明")
    if fresh(stocks.get("timestamp"), now, state):
        result["breadth"] = breadth(stocks)
    if fresh(pool.get("timestamp"), now, state) and pool.get("trade_date") == result["date"]:
        n = _extract_pool_total(pool)
        if n is not None:
            result.update(
                limit_up=n,
                limit_ts=pool["timestamp"],
                heat="高潮" if n >= 90 else "发酵" if n >= 50 else "修复" if n >= 25 else "冰点",
            )
        rows = pool.get("item") or []
        if isinstance(rows, list) and rows:
            boards = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                cnt = row.get("continue_day_cnt")
                if type(cnt) in (int, float) and math.isfinite(cnt) and cnt > 0:
                    boards.append(int(cnt))
            if boards:
                result["max_board"] = max(boards)
            result["hot_themes"] = _extract_hot_themes(rows, limit=6)
    if isinstance(limit_down, dict) and fresh(limit_down.get("timestamp"), now, state):
        ld_n = _extract_pool_total(limit_down)
        if ld_n is not None:
            result["limit_down"] = ld_n
    if isinstance(limit_break, dict) and fresh(limit_break.get("timestamp"), now, state):
        lb_n = _extract_pool_total(limit_break)
        if lb_n is not None:
            result["limit_break"] = lb_n
    if type(result["limit_up"]) is int and type(result["limit_break"]) is int:
        denom = result["limit_up"] + result["limit_break"]
        if denom > 0:
            result["break_rate_pct"] = round(100.0 * result["limit_break"] / denom, 1)
    return result


def load(cli, session, limit_pool, refresh=False):
    global _latest

    def get(args):
        try:
            return cli(args, ttl=50, refresh=refresh) or {}
        except (OSError, RuntimeError, ValueError):
            return {}

    with _lock:
        now = datetime.now(market_session.SH)
        state = session(now)
        if state not in ("open", "break", "after"):
            return summarize(now, state, {}, {}, {})
        all_idx_codes = ",".join([*INDEXES.keys(), *EXTRA_INDEXES.keys()])
        with ThreadPoolExecutor(max_workers=4) as workers:
            indices = workers.submit(get, ["index", "snapshot", "--thscodes", all_idx_codes])
            stocks = workers.submit(get, ["market", "snapshot", "--limit", "6000", "--offset", "0"])
            ld_future = workers.submit(get, ["special", "limit-down-pool", "--size", "1"])
            lb_future = workers.submit(get, ["special", "limit-break-pool", "--size", "1"])
            try:
                pool = limit_pool({"size": ["200"]}, refresh)
            except (OSError, RuntimeError, ValueError):
                pool = {}
            idx, rows = indices.result(), stocks.result()
            ld_data, lb_data = ld_future.result(), lb_future.result()
            result = summarize(datetime.now(market_session.SH), state, idx, rows, pool, ld_data, lb_data)
            _latest = (time.monotonic(), result)
            return result


def recent_context(stock):
    """Use the dashboard snapshot without queuing the model behind a quote request."""
    cached = _latest
    now = datetime.now(market_session.SH)
    if not cached or time.monotonic()-cached[0] > 120:
        return None
    data = cached[1]
    if data["date"] != now.date().isoformat():
        return None
    phase = market_session.trading_phase(now)
    timestamps = (data.get("index_ts"), data.get("limit_ts"), (data.get("breadth") or {}).get("timestamp"))
    if phase != data["session"] or any(not fresh(ts, now, phase) for ts in timestamps if ts is not None):
        return None
    return context(data, stock)


def context(overview, stock):
    """Only public aggregate fields and a synchronized anonymous return enter the prompt."""
    data = dict(overview)
    benchmark = next((r for r in data["indices"] if r["name"] == "沪深300"), None)
    q = stock.get("snapshot") or {}
    ts = q.get("quote_ts") or stock.get("snapshot_timestamp")
    pct = q.get("price_change_ratio_pct")
    if benchmark and number(pct) and number(ts) and abs(ts-data["index_ts"]) <= 300000 and fresh(
            ts, datetime.now(market_session.SH), data["session"]):
        data.update(asset_pct=pct, vs_csi300_pp=round(pct-benchmark["pct"], 2))
    return data
