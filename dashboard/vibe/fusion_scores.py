"""Combine ranks using only development-period IC signs and rank correlations."""
import importlib
import json
import numpy as np
from fusion_factors import ROOT,build_panel,universe,pick_feed,rolling

GROUPS=('bull','bear','neutral')


def shortlist(rows,group,cfg):
    label = np.array(cfg['states'])==group
    label[cfg['cut']-5:]=False
    selected, history = [],[]
    eligible = [x for x in rows if x['stable'] and x[group]['train']['n']>=70]
    for r in sorted(eligible,key=lambda x:-abs(x[group]['train']['ic'])):
        mod = importlib.import_module(r['module'])
        if 'amount' in mod.__alpha_meta__['columns_required']:
            continue
        a = np.load(ROOT/'ranks'/(r['key']+'.npy'))[label].astype(float)
        a[a==0]=np.nan
        if np.isfinite(a).mean()<.65:
            continue
        correlations = [np.ma.corrcoef(np.ma.masked_invalid(a.ravel()),
                                       np.ma.masked_invalid(b.ravel()))[0,1] for b in history]
        if any(np.ma.is_masked(c) or not np.isfinite(c) or abs(c)>.70 for c in correlations):
            continue
        history.append(a)
        selected.append(r['key'])
        if len(selected)==3:
            break
    if len(selected)!=3:
        raise ValueError('not enough factors')
    return selected


def main():
    cfg=json.loads((ROOT/'sample.json').read_text())
    rows=json.loads((ROOT/'ics.json').read_text())
    if len(rows)!=412 or not all(r['stable'] for r in rows):
        raise ValueError('incomplete ranks')
    labels=np.array(cfg['states'])
    chosen={g:shortlist(rows,g,cfg) for g in GROUPS}
    print(chosen,flush=True)
    pick_feed.write_json(ROOT/'selection.json',chosen)
    shape=(len(labels),len(cfg['codes']))
    sums=np.zeros(shape)
    counts=np.zeros(shape)
    for r in rows:
        raw=np.load(ROOT/'ranks'/(r['key']+'.npy')).astype(float)/10000
        for g in GROUPS:
            m=r[g]['train']
            if m['n']<70 or m['ic']==0:
                continue
            take=(labels==g)[:,None] & (raw>0)
            sums[take]+=raw[take] if m['ic']>0 else 1-raw[take]
            counts[take]+=1
    np.save(ROOT/'blend',np.divide(sums,counts,out=np.full(shape,np.nan),where=counts>=206))
    paths,pool,dates,windows=universe()
    codes=sorted(pool)
    panel,eligible=build_panel(paths,pool,dates,codes)
    if cfg['dates']!=[rolling.iso(d) for d in dates]:
        raise ValueError('calendar mismatch')
    print('full panel',len(codes),flush=True)
    sums=np.zeros(eligible.shape)
    counts=np.zeros(eligible.shape)
    for r in rows:
        groups=[g for g in GROUPS if r['key'] in chosen[g]]
        if not groups:
            continue
        value=importlib.import_module(r['module']).compute(panel).where(eligible).replace([np.inf,-np.inf],np.nan)
        cut = cfg['cut']
        prefix = importlib.import_module(r['module']).compute({k:v.iloc[:cut] for k,v in panel.items()})
        prefix = prefix.where(eligible.iloc[:cut]).replace([np.inf,-np.inf],np.nan)
        if not np.allclose(value.iloc[:cut],prefix,equal_nan=True,rtol=1e-6,atol=1e-8):
            raise ValueError('full universe prefix mismatch: '+r['key'])
        value.iloc[:max(0,r['warm']-1)]=np.nan
        raw=value.rank(axis=1,pct=True).to_numpy()
        for g in groups:
            take=(labels==g)[:,None] & np.isfinite(raw)
            sums[take]+=raw[take] if r[g]['train']['ic']>0 else 1-raw[take]
            counts[take]+=1
        print(r['key'],flush=True)
    np.save(ROOT/'screen',np.divide(sums,counts,out=np.full(eligible.shape,np.nan),where=counts==3))
    pick_feed.write_json(ROOT/'codes.json',codes)


if __name__=='__main__':
    main()
