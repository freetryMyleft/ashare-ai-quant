"""按信号日名单筛选，分批缓存两种形态的历史触发计划。"""
import gzip
import hashlib
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from datetime import datetime

if __package__:
    from . import historical_pool, long_history, pick_feed, pick_strategy, replay_engine, rolling
else:
    import historical_pool, long_history, pick_feed, pick_strategy, replay_engine, rolling




def _scan(task):
    path, first, last, output = task
    with gzip.open(path, "rt") as stream:
        batch = json.load(stream)
    signals = []
    covered = []
    for code, bars in batch.items():
        if code not in pool or not bars:
            continue
        stock = replay_engine._prepare_stock(code, code, bars, skip_excluded_name=False,
                                              first_needed_ms=first, last_needed_ms=last)
        if not stock:
            continue
        covered.append(code)
        for i, ms in enumerate(stock.date_ms):
            if not first <= ms <= last or not replay_engine._passes_prefilter(stock, i, "all"):
                continue
            name = pool.at(ms, code)
            if not name or not pool.can_enter(ms, code):
                continue
            end = stock.offset + i + 1
            window = bars[max(0, end - 61):end]
            if window[0]["date_ms"] < pool.first_day[code]:
                window = [b for b in window if b["date_ms"] >= pool.first_day[code]]
            item = pick_strategy.evaluate(code, name, window)
            if item:
                signals.append([ms, item["strategy"], code, item["score"], item["entry"],
                                item["stop"], item["target"]])
    pick_feed.write_json(output, dict(codes=covered, signals=signals))


def init_pool(folder, calendar):
    global pool
    pool = historical_pool.Pool(folder, calendar)
    pool.first_day = {c: int(datetime.fromisoformat(pool.members[c][1]).replace(
        tzinfo=pick_feed.SH).timestamp()*1000) for c in pool}


def inputs(day):
    folder = pick_feed.CACHE / day
    paths, names, dates = long_history.prepare(folder, lambda msg: None, historical=True)
    if not names.compiled:
        raise ValueError("缺少逐日历史股票池")
    periods = rolling.periods(dates, day)
    first, last = periods[0][1][0], dates[-1]
    digest = hashlib.sha256()
    for path in [Path(__file__), Path(pick_strategy.__file__), Path(historical_pool.__file__),
                 Path(replay_engine.__file__), historical_pool.archive(folder), *paths]:
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    digest.update(json.dumps([first, dates]).encode())
    root = pick_feed.CACHE / "oos" / digest.hexdigest()
    files = [root / (p.name + ".json") for p in paths]
    tasks = [(p, first, last, out) for p, out in zip(paths, files) if not out.exists()]
    if tasks:
        with ProcessPoolExecutor(max_workers=5, initializer=init_pool, initargs=(folder, dates)) as workers:
            for n, _ in enumerate(workers.map(_scan, tasks), 1):
                if n % 50 == 0:
                    print("已扫描", n, "/", len(tasks), flush=True)
    return paths, names, periods, files


if __name__ == "__main__":
    inputs("20261218")
