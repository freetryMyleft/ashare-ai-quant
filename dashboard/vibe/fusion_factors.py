"""Freeze a development-only factor screen, then evaluate the holdout separately."""
import gzip
import importlib
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from dashboard import long_history, pick_feed, rolling

DAY = '20261218'
ROOT = pick_feed.CACHE/'fusion'/DAY
FIELDS = dict(open='open_price',high='high_price',low='low_price',close='close_price',volume='volume',amount='turnover')


def universe():
    paths, pool, dates = long_history.prepare(pick_feed.CACHE/DAY,lambda _:None,historical=True)
    if not pool.compiled:
        raise ValueError('missing point-in-time pool')
    return paths,pool,dates,rolling.periods(dates,DAY)


def build_panel(paths,pool,dates,codes):
    idx = {d:i for i,d in enumerate(dates)}
    pos = {c:i for i,c in enumerate(codes)}
    shape = len(dates),len(codes)
    arrays = {k:np.full(shape,np.nan) for k in FIELDS}
    eligible = np.zeros(shape,bool)
    for path in paths:
        with gzip.open(path,'rt') as f:
            batch = json.load(f)
        for c in pos.keys() & batch.keys():
            j = pos[c]
            for b in batch[c]:
                d = b['date_ms']
                if not (b.get('volume') or 0)>0 or not pool.at(d,c):
                    continue
                i = idx[d]
                eligible[i,j] = pool.can_enter(d,c)
                for k,field in FIELDS.items():
                    arrays[k][i,j] = b.get(field)
    dates = pd.to_datetime(dates,unit='ms',utc=True).tz_convert('Asia/Shanghai').tz_localize(None)
    panel = {k:pd.DataFrame(a,index=dates,columns=codes) for k,a in arrays.items()}
    panel['returns'] = panel['close'].pct_change(fill_method=None)
    return panel,pd.DataFrame(eligible,index=dates,columns=codes)


def factors():
    ids = {r['id'] for r in json.loads((pick_feed.CACHE/'vibe.json').read_text())['items'] if r['ic'] is not None}
    found = {}
    for path in sorted((HERE/'src/factors/zoo').glob('*/*.py')):
        if path.stem.startswith('_'):
            continue
        module = 'src.factors.zoo.'+path.parent.name+'.'+path.stem
        key = importlib.import_module(module).__alpha_meta__['id']
        if key in ids:
            found[key] = module
    if set(found)!=ids or len(ids)!=412:
        raise ValueError('factor manifest changed')
    return found


def init():
    global panel, allowed, future, dates, states, cut, begin
    cfg = json.loads((ROOT/'sample.json').read_text())
    dates, states, cut, begin = (cfg[k] for k in ('dates','states','cut','begin'))
    time = pd.to_datetime(dates)
    def frame(k):
        return pd.DataFrame(np.load(ROOT/(k+'.npy'),mmap_mode='r'),index=time,columns=cfg['codes'])
    panel = {k:frame(k) for k in (*FIELDS,'returns')}
    allowed = frame('allowed')
    future = (panel['close'].shift(-5)/panel['open'].shift(-1)-1).where(allowed & allowed.shift(-1,fill_value=False))


def test_one(pair):
    key,module = pair
    mod = importlib.import_module(module)
    warm = int(mod.__alpha_meta__.get('min_warmup_bars',0) or 0)
    def compute(n):
        score = mod.compute({k:v.iloc[:n].copy() for k,v in panel.items()})
        score = score.reindex_like(allowed.iloc[:n]).where(allowed.iloc[:n]).replace([np.inf,-np.inf],np.nan)
        score.iloc[:max(0,warm-1)] = np.nan
        return score
    x = compute(len(dates))
    train = compute(cut)
    stable = bool(np.allclose(x.iloc[:cut].values,train.values,equal_nan=True,rtol=1e-6,atol=1e-8))
    mask = x.notna() & future.notna()
    y = future.where(mask).rank(axis=1)
    ic = x.where(mask).rank(axis=1).corrwith(y,axis=1).where(mask.sum(axis=1)>=50).to_numpy()
    label = np.asarray(states)
    def summary(start,end,group):
        values = ic[start:end]
        if group!='all':
            values = values[label[start:end]==group]
        values = values[np.isfinite(values)]
        return dict(n=len(values),ic=round(float(values.mean()),7) if len(values) else None)
    result = dict(key=key,module=module,stable=stable,warm=warm)
    for group in ('all','bull','bear','neutral'):
        result[group] = dict(train=summary(begin,cut-5,group),oos=summary(cut,len(dates)-5,group))
    ranks = x.rank(axis=1,pct=True).to_numpy()
    np.save(ROOT/'ranks'/key,np.nan_to_num(np.rint(10000*ranks),nan=0).astype(np.uint16))
    return result


def run():
    (ROOT/'ranks').mkdir(parents=True,exist_ok=True)
    paths,pool,calendar,windows = universe()
    dates = [rolling.iso(d) for d in calendar]
    first = windows[0][1][0]
    codes = sorted(random.Random(42).sample(sorted(c for c in pool if pool.can_enter(first,c)),320))
    old = json.loads((pick_feed.CACHE/'book-lab'/DAY/'ratio/latest.json').read_text())
    begin,cut = calendar.index(first),calendar.index(windows[2][1][0])
    pick_feed.write_json(ROOT/'sample.json',dict(dates=dates,codes=codes,begin=begin,cut=cut,
        states=['warm' if i<begin else old['states'][d] for i,d in enumerate(dates)]))
    panel,allowed = build_panel(paths,pool,calendar,codes)
    for k,table in dict(panel,allowed=allowed).items():
        np.save(ROOT/k,table.to_numpy())
    print('sample ready',flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=4,initializer=init) as workers:
        from concurrent.futures import as_completed
        jobs = {workers.submit(test_one,p):p for p in factors().items()}
        for job in as_completed(jobs):
            try:
                results.append(job.result())
            except Exception as e:
                print('failed',jobs[job],repr(e),flush=True)
            if len(results)%25==0:
                print(len(results),flush=True)
    if len(results)!=412 or not all(r['stable'] for r in results):
        raise ValueError('incomplete or unstable factors')
    results.sort(key=lambda r:r['key'])
    pick_feed.write_json(ROOT/'ics.json',results)
    print('finished',len(results),sum(r['stable'] for r in results),flush=True)


if __name__=='__main__':
    run()
