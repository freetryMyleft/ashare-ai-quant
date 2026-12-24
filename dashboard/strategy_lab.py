"""冻结逐日股票池，在各自独立账户中评估突破与回踩。"""
import argparse
import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path

if __package__:
    from . import oos_scan, pick_feed, replay_engine as engine, rolling
else:
    import oos_scan, pick_feed, replay_engine as engine, rolling

OUTPUT = pick_feed.CACHE / "oos" / "latest.json"
STRATEGIES = ("breakout", "pullback")


def version():
    digest = hashlib.sha256()
    for module in (Path(__file__), Path(oos_scan.__file__), Path(engine.__file__),
                   Path(engine.pick_strategy.__file__), Path(engine.trade_guard.__file__),
                   Path(rolling.__file__), Path(oos_scan.historical_pool.__file__)):
        digest.update(module.read_bytes())
    return digest.hexdigest()


def verdict(oos, stress):
    failures = []
    if oos["trades"] < 30:
        failures.append("样本外平仓不足30笔")
    if (oos["return_pct"] or 0) <= 0:
        failures.append("样本外扣费后未盈利")
    if (stress["return_pct"] or 0) <= 0:
        failures.append("加成本后未盈利")
    if oos["max_drawdown"] is None or oos["max_drawdown"] > 25:
        failures.append("最大回撤超25%或未知")
    return not failures, "、".join(failures) or "通过样本外与成本压力检查"


def ranked(files, pool):
    queues = defaultdict(list)
    covered = set()
    for path in files:
        batch = json.loads(path.read_text())
        covered.update(batch["codes"])
        for ms, strategy, code, score, entry, stop, target in batch["signals"]:
            queues[ms, strategy].append(dict(code=code, name=pool.at(ms, code), strategy=strategy,
                score=score, entry=entry, stop=stop, target=target,
                reason=f"{strategy} 收盘量价分 {score}，同策略排名前 {engine.DAILY_TOP_K}"))
    if len(covered) < len(pool) * .95:
        raise ValueError("历史覆盖率不足")
    for key, rows in queues.items():
        queues[key] = sorted(rows, key=lambda row: (-row["score"], row["code"]))[:engine.DAILY_TOP_K]
    return queues, len(covered)


def run_account(strategy, dates, queues, stocks, pool, rate=0):
    account = engine._Portfolio(strategy, extra_cost_rate=rate)
    labels = [rolling.iso(ms) for ms in dates]
    nav = []
    for i, ms in enumerate(dates):
        account.pending_signals = [(idx, sig) for idx, sig in account.pending_signals
                                   if pool.can_enter(ms, sig["code"])]
        for code, pos in account.positions.items():
            pos.name = pool.at(ms, code) or pos.name
            if ms > pool.exits.get(code, ms):
                pos.last_close = 0
        account.step_day(day_idx=i, day_ms=ms, day_str=labels[i], day_year=int(labels[i][:4]),
                         date_strs=labels, prepared_map=stocks)
        nav.append(round(account.cash + sum(p.last_close * p.shares for p in account.positions.values()), 2))
        if i + engine.HOLD_HORIZON_DAYS < len(dates):
            account.queue_signals(i, list(queues.get((ms, strategy), [])))
    result = account.finalize(start_ms=dates[0])
    summary = dict(result["summary"], start=labels[0], end=labels[-1], open_count=len(account.positions))
    return summary, dict(trades=result["trades"], nav=list(zip(labels, nav)), annual=result["annual"],
                         open_codes=list(account.positions))


def compute(day):
    revision = version()
    paths, pool, windows, files = oos_scan.inputs(day)
    queues, covered = ranked(files, pool)
    selected = {item["code"] for rows in queues.values() for item in rows}
    dates = windows[0][1]
    stocks = {}
    for path in paths:
        with gzip.open(path, "rt") as stream:
            batch = json.load(stream)
        for code in selected.intersection(batch):
            start, end = pool.members[code][1:]
            bars = [b for b in batch[code] if start <= pool.day_keys[b["date_ms"]]
                    and (not end or pool.day_keys[b["date_ms"]] < end)]
            stocks[code] = engine._prepare_stock(code, code, bars, skip_excluded_name=False,
                                                  first_needed_ms=dates[0], last_needed_ms=dates[-1])
    if not all(stocks.get(c) for c in selected):
        raise ValueError("缺少入选标的成交行情")
    results, ledgers = [], {}
    for strategy in STRATEGIES:
        row = dict(strategy=strategy)
        ledgers[strategy] = {}
        for name, idx, rate in (("full", 0, 0), ("train", 1, 0), ("oos", 2, 0), ("stress", 2, .001)):
            row[name], ledgers[strategy][name] = run_account(
                strategy, windows[idx][1], queues, stocks, pool, rate)
        row["passed"], row["reason"] = verdict(row["oos"], row["stress"])
        results.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    if revision != version():
        raise RuntimeError("运行期间策略发生变化，请重跑")
    run_id = files[0].parent.name + "-" + revision[:16]
    report = dict(as_of=rolling.iso(dates[-1]), days=len(dates), covered=covered, exits=len(pool.extra),
                  version=revision, run_id=run_id, strategies=results)
    pick_feed.write_json(OUTPUT.parent / (run_id + ".ledger.json"), ledgers)
    pick_feed.write_json(OUTPUT.parent / (run_id + ".json"), report)
    pick_feed.write_json(OUTPUT, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--day", default="20261218")
    compute(parser.parse_args().day)
