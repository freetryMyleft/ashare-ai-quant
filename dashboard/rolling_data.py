"""按股票一次计算全部历史信号。只使用截至信号收盘的后向窗口。"""
import gzip
import json
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view as windows

if __package__:
    from . import qlib_factors as q
else:
    import qlib_factors as q


def features(a, amount=None):
    o,c,h,l,v = a.T
    n = len(c)
    scores = np.full(n,np.nan)
    vol = np.zeros(n)
    breadth = np.full(n,np.nan)
    if n<q.MIN_BARS:
        return scores,vol,breadth
    valid = np.isfinite(a).all(axis=1) & (a[:,:4]>0).all(axis=1) & (v>=0)
    if n>=60:
        ok = windows(valid,60).all(1) & (v[59:]>0)
        breadth[59:] = np.where(ok,c[59:]>windows(c,60).mean(1),np.nan)
    def w(x,k):
        return windows(x,k)[20-k+1:]
    with np.errstate(invalid="ignore",divide="ignore"):
        last = c[20:]
        x,y = w(c,10),w(v,10)
        x,y = x-x.mean(1,keepdims=True),y-y.mean(1,keepdims=True)
        sx,sy = x.std(1),y.std(1)
        corr = np.where((sx>1e-9)&(sy>1e-9),(x*y).mean(1)/(sx*sy),0)
        low = w(l,20).min(1)
        spread = w(h,20).max(1)-low
        position = np.where(spread>1e-9,(last-low)/spread,0.5)
        shadow = w(np.where(h-l>1e-9,np.maximum(0,h-np.maximum(o,c))/(h-l),0),5)
        upper = shadow.sum(1)/np.maximum(1,w(h-l>1e-9,5).sum(1))
        z = (-.30*np.tanh(corr/.45)
             -.22*np.tanh((last/c[:-20]-1)*100/12)
             -.18*np.tanh((last/w(c,20).mean(1)-1)*100/8)
             -.12*np.tanh((last/c[15:-5]-1)*100/6)
             -.10*np.tanh((w(v,5).mean(1)/w(v,20).mean(1)-1)/.5)
             -.05*np.tanh((position-.5)/.35)
             -.03*np.tanh((upper-.25)/.20))
        vol[20:] = windows(np.diff(c)/c[:-1],20).std(1)
        if amount is not None:
            amt = np.asarray(amount, float)
            turn = np.where(np.isfinite(amt) & (amt > 0), amt, c * v)
        else:
            turn = c * v
        liquidity = w(turn,5).sum(1)/np.maximum(1,w(v>0,5).sum(1))
        ok = (v[20:]>0)&(last>=q.DEFAULT_MIN_PRICE)&(liquidity>=q.DEFAULT_MIN_AVG_TURNOVER)
        scores[20:] = np.where(ok,np.round(50+48*np.tanh(z*1.45),3),np.nan)
    scores[:q.MIN_BARS-1] = np.nan
    scores[np.cumsum(~valid)-np.r_[0,np.cumsum(~valid)][np.maximum(0,np.arange(n)+1-30)]>0] = np.nan
    return scores,vol,breadth


def prepare(paths,names,calendar,progress):
    codes = sorted(names)
    idx = {c:i for i,c in enumerate(codes)}
    dates = {d:i for i,d in enumerate(calendar)}
    prices = np.full((len(calendar),len(codes),6),np.nan)
    score = np.full(prices.shape[:2],np.nan)
    sigma = np.zeros_like(score)
    breadth = np.zeros(len(calendar))
    counts = np.zeros(len(calendar))
    seen = set()
    snapshots = getattr(names,"snapshots",{})
    compiled = getattr(names,"compiled",None)
    def eligible(name):
        return bool(name) and "ST" not in name.upper() and "退" not in name
    for num,path in enumerate(paths,1):
        with gzip.open(path,"rt") as f:
            batch = json.load(f)
        for code,rows in batch.items():
            if not rows or code not in idx:
                continue
            if compiled:
                start,end = names.members[code][1:]
                rows = [r for r in rows if start <= names.day_keys[r["date_ms"]]
                        and (not end or names.day_keys[r["date_ms"]] < end)]
                if not rows:
                    continue
            seen.add(code)
            i = idx[code]
            days = [dates[r["date_ms"]] for r in rows]
            a = np.array([[r.get(k) for k in ("open_price","close_price","high_price","low_price","volume")] for r in rows],float)
            amt = np.array([float(r["amount"]) if (r.get("amount") is not None and not isinstance(r.get("amount"), bool)) else np.nan for r in rows], float)
            prices[days,i,:5] = a
            prices[days[1:],i,5] = a[:-1,1]
            s,v,b = features(a, amount=amt)
            default = getattr(names,"current",names).get(code)
            if snapshots or compiled:
                allowed = np.full(len(days), eligible(default))
                for j, row in enumerate(rows):
                    day = row["date_ms"]
                    if compiled or day in snapshots:
                        name = names.at(day,code)
                        allowed[j] = eligible(name)
                        if not name:
                            b[j] = np.nan
                    elif not default:
                        b[j] = np.nan
                s[~allowed] = np.nan
            elif not eligible(default):
                s[:] = np.nan
            score[days,i] = s
            sigma[days,i] = v
            breadth[days] += np.nan_to_num(b)
            counts[days] += np.isfinite(b)
        if num%20==0:
            progress(f"计算逐日量价信号与市场宽度 {num}/{len(paths)}")
    if compiled and set(names)-seen:
        raise ValueError(f"股票池内有 {len(set(names)-seen)} 只完全缺失日线，请先核查")
    if len(seen)<.95*len(names):
        raise ValueError("日线覆盖不足95%")
    return prices,score,sigma,{d:float(breadth[i]/counts[i]) if counts[i]>=100 else None for d,i in dates.items()},len(seen)
