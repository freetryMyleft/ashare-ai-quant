"""Rebuild book queues before applying a regime-specific factor overlay."""
import gzip
import heapq
import json
from collections import defaultdict
import numpy as np
from . import book_lab as lab, book_scan, fusion_audit, fusion_gate, pick_feed, rolling

DAY = '20261218'
ROOT = pick_feed.CACHE/'fusion'/DAY
GROUPS = ('all','bull','bear','neutral')


class Queues:
    def __init__(self, sample):
        self.sample = set(sample)
        self.by_rank = {k:defaultdict(list) for k in ('sample','ratio','volume')}

    def __call__(self,code,dates,active,signals,ratio,volume,high,downside,worst,channel):
        def push(heap,item):
            if not np.isfinite(item[0]):
                raise ValueError('non-finite ranking value')
            if len(heap)<lab.engine.DAILY_TOP_K:
                heapq.heappush(heap,item)
            elif item>heap[0]:
                heapq.heapreplace(heap,item)
        sampled = code in self.sample
        for key,mask in signals.items():
            for i in np.flatnonzero(active & mask):
                k = dates[i],key
                rest = code,float(high[i]),float(downside[i]),float(worst[i]),float(channel[i])
                r = (float(ratio[i]),*rest)
                push(self.by_rank['ratio'][k],r)
                push(self.by_rank['volume'][k],(float(volume[i]),*rest))
                if sampled:
                    push(self.by_rank['sample'][k],r)


def overlay(queues, codes, dates, scores):
    pos = {c:i for i,c in enumerate(codes)}
    idx = {d:i for i,d in enumerate(dates)}
    result = {}
    for (d,k),items in queues.items():
        result[d,k] = [item for item in items if scores[idx[d],pos[item[1]]] >= .5]
    return result


def account(key, group, queues, pool, periods, stocks, states):
    row,ledger = {},{}
    only = None if group=='all' else group
    for name,i,rate in lab.WINDOWS:
        days = periods[i][1]
        metrics,log = lab.replay(key,days,queues,pool,stocks,states,rate,only)
        metrics.update(fusion_audit.audit(log,[pool.day_keys[d] for d in days],states,only))
        metrics['fees'] = round(sum(t['fees'] for t in log['trades']),2)
        metrics.pop('groups')
        row[name],ledger[name] = metrics,log
    return row,ledger


def run():
    config = json.loads((ROOT/'sample.json').read_text())
    captures = Queues(config['codes'])
    pool,periods,stocks,_,states,_ = book_scan.scan(DAY,'ratio',capture=captures)
    if list(states.values())!=config['states'][config['begin']:]:
        raise ValueError('regime mismatch')
    sample_scores = np.load(ROOT/'blend.npy')
    dates = list(periods[0][1])
    if [pool.day_keys[d] for d in dates]!=config['dates'][config['begin']:]:
        raise ValueError('date mismatch')
    for kind,queues in captures.by_rank.items():
        print('replay',kind,flush=True)
        if kind=='sample':
            codes,scores = config['codes'],sample_scores
        else:
            codes = json.loads((ROOT/'codes.json').read_text())
            scores = np.load(ROOT/'screen.npy')
        filtered = overlay(queues,codes,dates,scores[config['begin']:])
        out = ROOT/kind
        out.mkdir(exist_ok=True)
        result = []
        for key,title in lab.RULES.items():
            for group in GROUPS:
                base,base_log = account(key,group,queues,pool,periods,stocks,states)
                enhanced,enhanced_log = account(key,group,filtered,pool,periods,stocks,states)
                passed,reason = fusion_gate.assess(enhanced,base,control=key in lab.CONTROLS)
                with gzip.open(out/f'{key}-{group}.json.gz','wt',compresslevel=1) as f:
                    json.dump(dict(base=base_log,enhanced=enhanced_log),f,ensure_ascii=False)
                result.append(dict(key=key,title=title,group=group,base=base,enhanced=enhanced,
                                   passed=passed,reason=reason))
            if len(result)%40==0:
                print(kind,len(result),flush=True)
        pick_feed.write_json(out/'summary.json',result)


if __name__=='__main__':
    run()
