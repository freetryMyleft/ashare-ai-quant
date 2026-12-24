"""上海时间交易时段及涨停池覆盖信息。缺失交易日历时避免猜测。"""
from datetime import datetime, timezone, timedelta

SH = timezone(timedelta(hours=8))


def date_key(value):
    try:
        return datetime.strptime(str(value).replace("-", ""), "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def session(now, calendar):
    if now.weekday() >= 5:
        return "closed"
    day = now.date().isoformat()
    try:
        days = {date_key(row["date"]) for row in calendar()["item"]} - {None}
    except (KeyError, TypeError, RuntimeError, ValueError):
        return "unknown"
    if day not in days:
        return "closed" if days and min(days) < day < max(days) else "unknown"
    return trading_phase(now)


def trading_phase(now):
    """Time of day for a confirmed trading date."""
    hm = now.strftime("%H:%M")
    if hm < "09:30":
        return "preopen"
    if "11:30" < hm < "13:00":
        return "break"
    return "open" if hm <= "15:00" else "after"


def pool(data, size, now, state):
    rows = data.get("item") or []
    total = None
    pagination = data.get("pagination") or {}
    for value in (pagination.get("total"), data.get("total"), data.get("total_count"),
                  data.get("total_num"), data.get("total_cnt")):
        raw = str(value)
        if raw.isdecimal() and int(raw) >= len(rows):
            total = int(raw)
            break
    truncated = bool(data.get("truncated") or
                     (len(rows) >= size if total is None else total > len(rows)))
    day = date_key(data.get("trade_date") or data.get("date"))
    if not day and rows:
        day = date_key(rows[0].get("trade_date") or rows[0].get("date"))
    if not day and rows:
        try:
            ts = float(data["timestamp"])
            day = datetime.fromtimestamp(ts / 1000 if ts > 1e11 else ts, SH).date().isoformat()
        except (KeyError, TypeError, OverflowError, OSError, ValueError):
            pass
    return dict(data, pool_total=total, pool_truncated=truncated, session_state=state,
                trade_date=day, session_date=now.date().isoformat())
