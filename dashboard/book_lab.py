"""python3 -B -m dashboard.book_lab --day 20261218"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
from collections import Counter
from . import book_extra, book_scan, book_signals, book_groups, pick_feed, strategy_lab, regime
from . import replay_engine as engine

CONTROLS = {
    '06a': '降频，每隔5个交易日才接收信号',
    '09a': '延长持有上限至60日，保留止损和目标，仅测持有期限',
    '09b': '持有期对照，仍持10日，与09a同样提前60日停止发信号',
    '12a': '20日下行半标准差不超过1.5%',
    '13a': '近20日单日最差收益高于−7%',
    '15a': '快速止损，止损幅度收紧为3%，目标不变',
    '16a': '以信号日20日均线加两倍标准差为目标，低于或等于入场价则放弃',
    '19a': '目标提高至3倍初始价格风险',
    '22a': '当日任一平仓亏损，暂停当日和随后两个交易日的信号',
}
RULES = dict(sorted({**book_signals.RULES, **book_extra.RULES, **CONTROLS}.items()))
BASE = '10a'
WINDOWS = [('full',0,0),('train',1,0),('oos',2,0),('stress',2,.001)]


def orders(key, rows, pool, day):
    result = []
    for score, code, high, downside, worst, channel in rows:
        if (key == '12a' and downside > .015) or (key == '13a' and worst <= -.07):
            continue
        entry = round(high,2)+.01
        entry = round(entry,2)
        stop = round(entry*(.97 if key=='15a' else .94),2)
        target = round(channel if key=='16a' else entry*(1.18 if key=='19a' else 1.12),2)
        if target <= entry:
            continue
        result.append(dict(code=code,name=pool.at(day,code),score=score,entry=entry,
                           stop=stop,target=target,strategy=key,reason=RULES[key]))
    return result


def replay(key, dates, queues, pool, stocks, states, rate, only=None):
    account = engine._Portfolio(key,extra_cost_rate=rate)
    labels = [pool.day_keys[d] for d in dates]
    horizon = 60 if key == '09a' else engine.HOLD_HORIZON_DAYS
    source = BASE if key in CONTROLS else key
    nav, pause_until = [], -1
    for i, ms in enumerate(dates):
        account.pending_signals = [(j,s) for j,s in account.pending_signals if pool.can_enter(ms,s['code'])]
        for code,pos in account.positions.items():
            pos.name = pool.at(ms,code) or pos.name
            if ms > pool.exits.get(code,ms):
                pos.last_close = 0
        before = len(account.closed_trades)
        account.step_day(day_idx=i,day_ms=ms,day_str=labels[i],day_year=int(labels[i][:4]),
                         date_strs=labels,prepared_map=stocks)
        if key == '09a':
            for pos in account.positions.values():
                pos.max_exit_idx = pos.entry_idx-1+horizon
        nav.append(round(account.cash+sum(p.shares*p.last_close for p in account.positions.values()),2))
        if key == '22a' and any(t['net_pnl']<0 for t in account.closed_trades[before:]):
            pause_until = i+2
        if i+(60 if key=="09b" else horizon) >= len(dates) or i <= pause_until or (key == '06a' and i%5):
            continue
        if only and states[labels[i]] != only:
            continue
        account.queue_signals(i,orders(key,queues.get((ms,source),()),pool,ms))
    result = account.finalize(start_ms=dates[0])
    trades = result['trades']
    if not account.positions and abs(nav[-1]-engine.INITIAL_CASH-sum(t['net_pnl'] for t in trades)) > .01:
        raise ValueError('账目不平')
    summary = dict(result['summary'],open_count=len(account.positions),
                   groups=book_groups.group_trades(trades,states))
    return summary,dict(nav=nav,trades=trades,open_codes=list(account.positions))


def evaluate(row):
    passed, reason = strategy_lab.verdict(row['oos'],row['stress'])
    if any(row[w]['open_count'] for w,_,_ in WINDOWS):
        return False,'存在未平仓'
    return passed,reason


def run(day, ranking):
    sources = [Path(m.__file__) for m in (book_extra,book_signals,book_groups,book_scan,engine,
               engine.trade_guard,strategy_lab,regime)] + [Path(__file__)]
    revision = hashlib.sha256(b''.join(p.read_bytes() for p in sources)).hexdigest()
    pool, periods, stocks, queues, states, breadth = book_scan.scan(day, ranking)
    root = pick_feed.CACHE/'book-lab'/day/ranking/revision
    root.mkdir(parents=True,exist_ok=True)
    dates = periods[0][1]
    report = dict(ranking=ranking,revision=revision,covered=len(stocks),exits=len(pool.extra),states=states,
                  breadth={pool.day_keys[d]:breadth[d] for d in dates},strategies={},
                  periods={w:[pool.day_keys[d] for d in periods[i][1]] for w,i,_ in WINDOWS})
    print(Counter(states.values()),flush=True)
    for key,title in RULES.items():
        record = dict(title=title,base=BASE if key in CONTROLS else None)
        for group in ('all',*book_groups.STATES):
            row, ledger = {}, {}
            for w,i,rate in WINDOWS:
                row[w],ledger[w] = replay(key,periods[i][1],queues,pool,stocks,states,rate,
                                           None if group=='all' else group)
            row['passed'],row['reason'] = evaluate(row)
            record[group] = row
            with gzip.open(root/f'{key}-{group}.json.gz','wt',compresslevel=1) as out:
                json.dump(ledger,out,ensure_ascii=False)
        report['strategies'][key] = record
        print(key,[(g,record[g]['oos']['return_pct'],record[g]['passed'])
                   for g in ('all',*book_groups.STATES)],flush=True)
    if revision != hashlib.sha256(b''.join(p.read_bytes() for p in sources)).hexdigest():
        raise RuntimeError('规则已变更')
    pick_feed.write_json(root/'summary.json',report)
    pick_feed.write_json(root.parent/'latest.json',report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--day',default='20261218')
    parser.add_argument('--ranking',choices=('ratio','volume'),default='ratio')
    args = parser.parse_args()
    run(args.day,args.ranking)
