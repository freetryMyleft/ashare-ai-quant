"""五年行情只读一次，按日保存各规则最活跃的五个信号。"""
import gzip
import json
import heapq
from collections import defaultdict
import numpy as np
from . import book_extra, long_history, pick_feed, rolling, regime, replay_engine as engine
from .book_signals import masks, window, lag

FIELDS = ('open_price','high_price','low_price','close_price','volume')


class Bars:
    """保留回放所需的数值列，取单根时恢复引擎的字典接口。"""
    def __init__(self, values):
        self.values = values

    def __getitem__(self, index):
        return dict(zip(FIELDS, self.values[index].tolist()))


def scan(day, ranking, *, capture=None):
    paths, pool, calendar = long_history.prepare(pick_feed.CACHE / day, lambda _: None, historical=True)
    if not pool.compiled:
        raise ValueError("必须使用逐日股票池")
    periods = rolling.periods(calendar,day)
    first, last = periods[0][1][0], calendar[-1]
    totals, above = defaultdict(int), defaultdict(int)
    queues, stocks = defaultdict(list), {}
    for batch_id, path in enumerate(paths,1):
        with gzip.open(path,'rt') as stream:
            batch = json.load(stream)
        for code, bars in batch.items():
            if code not in pool or not bars:
                continue
            _, start, end = pool.members[code]
            bars = [b for b in bars if start <= pool.day_keys[b['date_ms']]
                    and (not end or pool.day_keys[b['date_ms']] < end)]
            stock = engine._prepare_stock(code,code,bars,skip_excluded_name=False,
                                          first_needed_ms=first,last_needed_ms=last)
            if not stock:
                continue
            if stock.has_order_error or code in stocks:
                raise ValueError(code)
            values = np.array([[b.get(k) for k in FIELDS] for b in bars],dtype=float)
            stock.raw_bars = Bars(values)
            stocks[code] = stock
            valid = np.isfinite(values).all(axis=1) & (values > 0).all(axis=1)
            valid &= (values[:,1] >= values[:,[0,3]].max(axis=1)) & (values[:,2] <= values[:,[0,3]].min(axis=1))
            dates = [b['date_ms'] for b, ok in zip(bars,valid) if ok]
            if len(dates) < 60:
                continue
            o,h,l,c,v = values[valid].T
            ma = window(c,60)
            eligible = np.array([pool.can_enter(d,code) for d in dates])
            for i in np.flatnonzero(eligible & np.isfinite(ma)):
                d = dates[i]
                totals[d] += 1
                above[d] += int(c[i] > ma[i])
            active = eligible & (np.array(dates) >= first) & np.isfinite(ma)
            score = v / lag(window(v,20)) if ranking == "ratio" else window(v,20)
            ret = c / lag(c) - 1
            downside = np.sqrt(window(np.minimum(ret,0)**2,20))
            worst = window(ret,20,np.min)
            channel = window(c,20) + 2*window(c,20,np.std)
            signals = masks(o,h,l,c,v)
            signals.update(book_extra.masks(o,h,l,c,v,signals))
            if capture is not None:
                capture(code, dates, active, signals, score, window(v,20), h, downside, worst, channel)
                continue
            for key, mask in signals.items():
                for i in np.flatnonzero(active & mask):
                    d = dates[i]
                    heap = queues[d,key]
                    item = (float(score[i]),code,float(h[i]),float(downside[i]),float(worst[i]),float(channel[i]))
                    if len(heap) < engine.DAILY_TOP_K:
                        heapq.heappush(heap,item)
                    elif item > heap[0]:
                        heapq.heapreplace(heap,item)
        if batch_id % 100 == 0:
            print(batch_id, '批', len(stocks), '只',flush=True)
    if len(stocks) < .95*len(pool) or any(not totals[d] for d in periods[0][1]):
        raise ValueError("有效股票或市场宽度不足")
    breadth = {d:above[d]/n for d,n in totals.items()}
    labels = regime.classify(calendar,breadth)
    states = {pool.day_keys[d]: labels[d]['state'] for d in periods[0][1]}
    return pool, periods, stocks, queues, states, breadth
