"""同花顺公开行情概览。按来源分别核验时间，禁止用残页外推全市场。"""
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

if __package__:
    from . import market_session
else:
    import market_session

INDEXES = {"000001.SH": "上证指数", "399001.SZ": "深证成指",
           "399006.SZ": "创业板指", "000300.SH": "沪深300"}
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


def breadth(data):
    rows = data.get("item") or []
    total = data.get("total", (data.get("pagination") or {}).get("total"))
    if not rows or data.get("truncated") or len(rows) != total:
        return None
    seen = set()
    up = down = flat = 0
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
    count = up + down + flat
    if not count:
        return None
    return dict(up=up, down=down, flat=flat, excluded=len(rows)-count,
                up_pct=round(100*up/count, 1), timestamp=data["timestamp"])


def summarize(now, state, indices, stocks, pool):
    result = dict(session=state, date=now.date().isoformat(), indices=[], direction=None,
                  breadth=None, limit_up=None, heat=None)
    if fresh(indices.get("timestamp"), now, state):
        items = {r.get("thscode"):r for r in indices.get("item") or []}
        for code, name in INDEXES.items():
            r = items.get(code, {})
            last, pct = r.get("last_price"), r.get("price_change_ratio_pct")
            if number(last) and last > 0 and number(pct):
                result["indices"].append(dict(name=name, price=last, pct=pct))
        result["index_ts"] = indices["timestamp"]
        if len(result["indices"]) == len(INDEXES):
            changes = [r["pct"] for r in result["indices"]]
            rising, falling = sum(p>0 for p in changes), sum(p<0 for p in changes)
            result["direction"] = ("偏强" if rising >= 3 else "偏弱" if falling >= 3 else
                                   "分化" if rising and falling else "方向不明")
    if fresh(stocks.get("timestamp"), now, state):
        result["breadth"] = breadth(stocks)
    if fresh(pool.get("timestamp"), now, state) and pool.get("trade_date") == result["date"]:
        n = pool.get("pool_total")
        if n is None and not pool.get("pool_truncated") and isinstance(pool.get("item"), list):
            n = len(pool["item"])
        if type(n) is int and n >= 0:
            result.update(limit_up=n, limit_ts=pool["timestamp"],
                          heat="高潮" if n>=90 else "发酵" if n>=50 else "修复" if n>=25 else "冰点")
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
        with ThreadPoolExecutor(max_workers=2) as workers:
            indices = workers.submit(get, ["index","snapshot","--thscodes",",".join(INDEXES)])
            stocks = workers.submit(get, ["market","snapshot","--limit","6000","--offset","0"])
            try:
                pool = limit_pool({"size":["200"]}, refresh)
            except (OSError, RuntimeError, ValueError):
                pool = {}
            idx, rows = indices.result(), stocks.result()
            result = summarize(datetime.now(market_session.SH), state, idx, rows, pool)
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
