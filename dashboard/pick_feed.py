"""按完整交易日缓存同花顺沪深北 A 股前复权行情。"""
import hashlib
import json
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

SH = timezone(timedelta(hours=8))
CACHE = Path(__file__).resolve().parent / ".daily-picks"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        json.dump(value, out, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    os.replace(out.name, path)


def fetch(*args):
    proc = subprocess.run(["hithink-finance", *args, "--format", "json"],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
    body = json.loads(proc.stdout)
    if proc.returncode or not body.get("ok") or body.get("meta", {}).get("truncated"):
        raise ValueError("同花顺数据不可用或返回不完整")
    return body["data"]["item"]


def calendar(now):
    end = now.replace(hour=15, minute=30, second=0, microsecond=0)
    cutoff = (now if now >= end else now-timedelta(days=1)).strftime("%Y%m%d")
    days = sorted((x["date"], x["date_ms"]) for x in fetch("market","calendar")
                  if x["date"] <= cutoff)
    if len(days) < 61:
        raise ValueError("交易日历不足")
    return days[-61:]


def universe(day):
    path = CACHE / day / "symbols.json"
    if path.exists():
        return json.loads(path.read_text())
    rows = fetch("symbol","list","--asset-type","a-share","--exchange","SH,SZ,BJ",
                 "--limit","10000")
    if len(rows) >= 10000 or {s["exchange"] for s in rows} != {"SH","SZ","BJ"}:
        raise ValueError("股票目录覆盖不完整")
    names = {s["thscode"]:s["name"] for s in rows if s["asset_type"]=="a-share"
             and not s.get("end_date") and (s.get("list_date") or "").replace("-","") <= day}
    if len(names) < 3000:
        raise ValueError("股票目录异常")
    write_json(path,names)
    return names


def batch(codes, days):
    key = ",".join(codes)
    path = CACHE / days[-1][0] / (hashlib.sha256(key.encode()).hexdigest() + ".json")
    def current(found):
        return all(found.get(code) and found[code][-1].get("date_ms")==days[-1][1] for code in codes)
    if path.exists():
        cached = json.loads(path.read_text())
        if current(cached):
            return cached
    for attempt in range(3):
        try:
            groups = fetch("market","history-batch","--thscodes",key,
                           "--start-ms",str(days[0][1]),"--end-ms",str(days[-1][1]),
                           "--adjust","forward","--interval","1d")
            found = {g["thscode"]:g["item"] for g in groups if g["thscode"] in codes}
            if len(found) == len(codes) and any(found.values()):
                if current(found):
                    write_json(path,found)
                return found
            if attempt == 2:
                return found
        except (ValueError, KeyError, OSError, subprocess.TimeoutExpired):
            if attempt == 2:
                return {}
        time.sleep(2**attempt)


def stream(names, days):
    codes = sorted(names)
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {pool.submit(batch,codes[i:i+10],days):codes[i:i+10] for i in range(0,len(codes),10)}
        failures = 0
        for future in as_completed(tasks):
            data = future.result()
            failures = 0 if data else failures + 1
            if failures >= 8:
                for f in tasks:
                    f.cancel()
                raise ValueError("同花顺批量行情连续失败，暂停本轮")
            yield tasks[future], data


if __name__ == "__main__":
    dates = calendar(datetime.now(SH))
    stocks = universe(dates[-1][0])
    print(dates[-1],len(stocks),flush=True)
    count = received = 0
    for group, response in stream(stocks,dates):
        count += len(group)
        received += len(response)
        if count % 500 == 0 or count == len(stocks):
            print(count,received,flush=True)
