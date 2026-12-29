"""按书目核对后追加的入场假设，统一使用实验账户的退出规则。"""
import numpy as np
from .book_signals import (
    DEFAULT_RS_MIN,
    PROXY_NOTE,
    filter_by_rs,
    lag,
    window,
)

FUNDAMENTAL_PROXY_RULES = frozenset({"00c", "01c"})


def get_rule_meta(key):
    """返回扩展书籍规则元信息，显式标注纯量价代理口径。"""
    title = RULES.get(key)
    has_gap = key in FUNDAMENTAL_PROXY_RULES
    return {
        "key": key,
        "title": title,
        "proxy_note": PROXY_NOTE if has_gap else None,
        "has_fundamental_gap": has_gap,
    }


def apply_prefilters(signal_masks, *, rs_pct=None, rs_min=DEFAULT_RS_MIN, sig04_allow=None):
    """对规则信号掩码字典叠加可选 RS 百分位与 SIG-04 大盘允许开仓过滤。"""
    allow = None
    if sig04_allow is not None:
        allow = np.asarray(sig04_allow, dtype=bool)
    filtered = {}
    for key, mask in signal_masks.items():
        cur = np.asarray(mask, dtype=bool)
        if rs_pct is not None and rs_min is not None:
            cur = filter_by_rs(cur, rs_pct, rs_min=rs_min)
        if allow is not None:
            if cur.shape != allow.shape:
                raise ValueError("signal mask 与 sig04_allow 形状必须一致")
            cur = cur & allow
        filtered[key] = cur
    return filtered

RULES = {
    '00c':'上升150日线、60日新高、量比≥2、60日涨幅超20%',
    '01c':'50日线上方，前35日高低幅度12%至33%，末5日缩量且振幅收窄，放量突破',
    '02b':'放量突破20日高，10日收益波动小于100日收益波动',
    '02c':'10日EMA上穿30日EMA',
    '03c':'布林带半宽连续3日小于1.5倍20日ATR后扩张出界，12日回归斜率为正',
    '03d':'8日EMA高于21日EMA，回踩8日线收回',
    '03e':'前日创20日新低，收盘突破前日最高',
    '03f':'60日线向上且非压缩，刺穿21日EMA下1.5倍ATR后收阳',
    '04c':'14日简单RSI≤35，10日EMA不升，出现锤头或阳包阴',
    '04d':'阳线吞没且成交量大于前日两倍',
    '05c':'长下影占六成，刺穿10日低收回上半，前后日振幅更小，隔日确认',
    '06b':'距250日最高不超过5%，且收盘创20日新高',
    '07b':'三连阴且累计跌幅超过两倍14日ATR',
    '10c':'站上200日均线，KST上穿9日信号线',
    '10d':'14日简单ADX超过20，正向DI上穿负向DI',
    '11b':'14日简单RSI上穿30',
    '16b':'60日线向上，13日EMA高于26日EMA，收盘回到两线之间',
    '17c':'近250日乖离处于底部10%，出现锤头或阳包阴',
    '17d':'三线反转图，三根以上连续阴柱后收盘越过近三柱顶部',
    '18c':'突破前3日最高价',
    '18d':'连续3日收盘下跌',
    '19b':'突破前20日通道上沿',
    '19c':'收盘超过昨收加1.5倍昨日10日ATR，ADX大于20',
    '19d':'跌破20日低点且旧低距今至少4日，当日收复',
    '20b':'60日线上行，回撤前20日区间38.2%到61.8%后收阳',
    '20c':'前20日箱体振幅小于15%，日内跌破下沿，收回箱体中线',
    '21c':'过去3日平均振幅为20日最低，日高突破开盘加昨日振幅的0.8倍',
    '21d':'昨日收破此前5日低，今日收复昨日高',
    '21e':'跳空低开于昨日低点下，收盘收复昨日低点',
    '22b':'20日上涨且净涨幅超过逐日绝对变动总和的60%',
}


def ema(x,n):
    result = np.empty(len(x))
    result[0] = x[0]
    alpha = 2/(n+1)
    for i in range(1,len(x)):
        result[i] = result[i-1]+alpha*(x[i]-result[i-1])
    return result


def three_line(c):
    result = np.zeros(len(c),dtype=bool)
    lines = []
    for i,price in enumerate(c):
        if not lines:
            if price != c[0]:
                lines.append((c[0],price))
            continue
        opening,close = lines[-1]
        recent = lines[-3:]
        if close < opening:
            if price < close:
                lines.append((close,price))
            elif price > max(max(pair) for pair in recent):
                result[i] = len(recent)==3 and all(a>b for a,b in recent)
                lines.append((opening,price))
        elif price > close:
            lines.append((close,price))
        elif price < min(min(pair) for pair in recent):
            lines.append((opening,price))
    return result


def masks(o,h,l,c,v,base):
    prev = lag(c)
    diff = c-prev
    tr = np.maximum(h-l,np.maximum(abs(h-prev),abs(l-prev)))
    atr = window(tr,14)
    avg = lag(window(v,20))
    hi = lag(window(h,20,np.max))
    lo = lag(window(l,20,np.min))
    spread = hi-lo
    ma = window(c,60)
    up = ma > lag(ma,5)
    e8,e10,e13,e21,e26,e30 = (ema(c,n) for n in (8,10,13,21,26,30))
    width = 2*window(c,20,np.std)
    squeeze = width < 1.5*window(tr,20)
    slope = np.full(len(c),np.nan)
    slope[11:] = np.lib.stride_tricks.sliding_window_view(c,12) @ (np.arange(12)-5.5)
    rsi = 100*window(np.maximum(diff,0),14)/np.maximum(window(abs(diff),14),1e-12)
    plus,minus = h-lag(h),lag(l)-l
    p = window(np.where((plus>minus)&(plus>0),plus,0),14)
    m = window(np.where((minus>plus)&(minus>0),minus,0),14)
    adx = window(100*abs(p-m)/np.maximum(p+m,1e-12),14)
    kst = sum(i*window(c/lag(c,n)-1,s) for i,(n,s) in enumerate(((10,10),(15,10),(20,10),(30,15)),1))
    ksig = window(kst,9)
    tail = (np.minimum(c,o)-l >= .6*(h-l)) & (l < lag(window(l,10,np.min))) & (c > (h+l)/2)
    narrow = window(h-l,3)
    bias = c/window(c,20)-1
    bottom = np.zeros(len(c),bool)
    if len(c)>=269:
        spans = np.lib.stride_tricks.sliding_window_view(bias[19:],250)
        bottom[268:] = (spans <= spans[:,-1:]).sum(axis=1) <= 25
    high35 = lag(window(h,35,np.max))
    depth = 1-lag(window(l,35,np.min))/high35
    return {
        '00c': base['00a'] & (v>=2*avg) & (c>1.2*lag(c,60)),
        '01c': (c>window(c,50)) & (depth>=.12) & (depth<=.33) & (lag(window(v,5))<avg)
               & (lag(window(h-l,5))<lag(window(h-l,20))) & (c>high35) & (v>=1.4*avg),
        '02b': (c>hi) & (v>=1.5*avg) & (window(diff/prev,10,np.std)<window(diff/prev,100,np.std)),
        '02c': (e10>e30) & (lag(e10)<=lag(e30)),
        '03c': (lag(window(squeeze,3))==1) & ~squeeze & (slope>0),
        '03d': (e8>e21) & (l<=e8) & (c>=e8),
        '03e': (lag(l)<lag(lo)) & (c>lag(h)),
        '03f': up & ~squeeze & (l<e21-1.5*atr) & (c>o),
        '04c': (rsi<=35) & (e10<=lag(e10)) & (base['04a']|base['04b']),
        '04d': base['04a'] & (v>2*lag(v)),
        '05c': (lag(tail)==1) & (lag(h-l)>lag(h-l,2)) & (lag(h-l)>h-l),
        '06b': (c>=.95*window(h,250,np.max)) & (c>hi),
        '07b': (window(c<o,3)==1) & (lag(c,3)-c>2*atr),
        '10c': (c>window(c,200)) & (kst>ksig) & (lag(kst)<=lag(ksig)),
        '10d': (adx>20) & (p>m) & (lag(p)<=lag(m)),
        '11b': (rsi>30) & (lag(rsi)<=30),
        '16b': up & (e13>e26) & (c>=e26) & (c<=e13),
        '17c': bottom & (base['04a']|base['04b']),
        '17d': three_line(c),
        '18c': c>lag(window(h,3,np.max)),
        '18d': window(diff<0,3)==1,
        '19b': c>hi,
        '19c': (c>prev+1.5*lag(window(tr,10))) & (adx>20),
        '19d': base['11a'] & (lag(window(l,3,np.min))>lo),
        '20b': up & (l<=hi-.382*spread) & (l>=hi-.618*spread) & (c>o),
        '20c': (hi<lo*1.15) & (l<lo) & (c>(hi+lo)/2),
        '21c': (lag(narrow)==lag(window(narrow,20,np.min))) & (h>o+.8*lag(h-l)),
        '21d': (prev<lag(window(l,5,np.min),2)) & (c>lag(h)),
        '21e': (o<lag(l)) & (c>lag(l)),
        '22b': (c-lag(c,20))>12*window(abs(diff),20),
    }
