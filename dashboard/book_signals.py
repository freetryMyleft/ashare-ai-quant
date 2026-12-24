"""读书笔记的日线实验定义。所有窗口均右端对齐，信号在收盘后形成。"""
import numpy as np

RULES = {
    "00a": "上升150日线之上，收破前60日高且量比≥1.5",
    "00b": "上升150日线之上，回踩5日前的60日阻力±2%，缩量守住",
    "01a": "收破前50日高，量比≥1.4，60日涨幅≥20%，站上50日线",
    "01b": "60日涨幅≥20%，近10日振幅≤12%，放量突破前10日高",
    "02a": "55日通道向上突破",
    "03a": "低开≥2%后收复昨收，次日确认",
    "03b": "20日相对标准差由低于3%转为不低于3%，收于上轨之上",
    "04a": "下行中阳包阴",
    "04b": "下行中锤头，下影≥2倍实体，上影≤实体",
    "05a": "60日线向上，5日回落，收盘突破昨日高点",
    "05b": "收盘在上行20日线上，连续两日量价强力指标为负",
    "07a": "60日动量为正，收破前20日高且20日相对标准差≤5%",
    "08a": "60日跌幅≥20%后向上穿越20日线",
    "10a": "20日均线上穿60日均线",
    "10b": "收盘向上穿越20日均线加2倍标准差",
    "11a": "收复前20日低点，日内曾跌破该支撑",
    "14a": "收盘创近250日新低，仅检验寻股入口",
    "14b": "单日下跌8%至30%，仅检验寻股入口",
    "17a": "下行中刺透，低开于昨日低点下，阳收进阴线实体上半部",
    "17b": "下行中早晨之星，小实体低于前阴实体，阳收过前阴中点",
    "18a": "连续两段10日高低点均抬升，收破前10日高",
    "18b": "跌破前20日低点后收复，次日收过反转日高点",
    "20a": "上行20日线附近企稳，最低价触线后收回且收阳",
    "21a": "当日高低价差为最近7日最小，次日突破",
    "21b": "外包日收跌，次日向上突破",
}

def lag(x, n=1):
    out = np.full(len(x), np.nan)
    out[n:] = x[:-n]
    return out


def window(x, n, op=np.mean):
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n-1:] = op(np.lib.stride_tricks.sliding_window_view(x, n), axis=1)
    return out


def masks(o, h, l, c, v):
    prev, po = lag(c), lag(o)
    m20, m60, m150 = (window(c, n) for n in (20, 60, 150))
    hi10, hi20, hi60 = (lag(window(h, n, np.max)) for n in (10, 20, 60))
    lo10, lo20 = (lag(window(l, n, np.min)) for n in (10, 20))
    avg = lag(window(v, 20))
    sd = window(c, 20, np.std)
    upper = m20 + 2 * sd
    rising = (m150 > lag(m150, 5)) & (c > m150)
    resistance = lag(hi60, 5)
    down = (prev < lag(c, 6)) & (prev < lag(m20))
    red = (prev < po) & (c > o)
    spring = (l < lo20) & (c > lo20)
    force = (c - prev) * v
    return {
        "00a": rising & (c > hi60) & (v >= 1.5 * avg),
        "00b": rising & (lag(c, 5) > resistance) & (abs(l / resistance - 1) <= .02)
               & (c >= resistance) & (v < avg),
        "01a": (c > lag(window(h, 50, np.max))) & (v >= 1.4 * avg)
               & (c >= 1.2 * lag(c, 60)) & (c > window(c, 50)),
        "01b": (c >= 1.2 * lag(c, 60)) & (hi10 <= 1.12 * lo10) & (c > hi10) & (v >= 1.4 * avg),
        "02a": c > lag(window(h, 55, np.max)),
        "03a": (o <= .98 * prev) & (c >= prev),
        "03b": (lag(sd) < .03 * lag(m20)) & (sd >= .03 * m20) & (c > upper),
        "04a": down & red & (o <= prev) & (c >= po),
        "04b": down & (abs(c-o) > 0) & (np.minimum(c,o)-l >= 2*abs(c-o))
               & (h-np.maximum(c,o) <= abs(c-o)),
        "05a": (m60 > lag(m60,5)) & (prev < lag(c,6)) & (c > lag(h)),
        "05b": (m20 > lag(m20)) & (c > m20) & (force < 0) & (lag(force) < 0),
        "07a": (c > lag(c,60)) & (c > hi20) & (sd <= .05*m20),
        "08a": (c <= .8*lag(c,60)) & (c > m20) & (prev <= lag(m20)),
        "10a": (m20 > m60) & (lag(m20) <= lag(m60)),
        "10b": (c > upper) & (prev <= lag(upper)),
        "11a": spring,
        "14a": c < lag(window(l, 250, np.min)),
        "14b": (c <= .92 * prev) & (c >= .7 * prev),
        "17a": down & red & (o < lag(l)) & (c > (po+prev)/2) & (c < po),
        "17b": (lag(down) == 1) & (lag(c,2) < lag(o,2)) & (np.maximum(prev,po) < lag(c,2))
               & (abs(prev-po) < .3*abs(lag(c,2)-lag(o,2))) & (c > o) & (c > (lag(o,2)+lag(c,2))/2),
        "18a": (hi10 > lag(hi10,10)) & (lo10 > lag(lo10,10)) & (c > hi10),
        "18b": (lag(spring) == 1) & (c > lag(h)),
        "20a": (m20 > lag(m20,5)) & (l <= m20) & (c > m20) & (c > o),
        "21a": (h-l) == window(h-l,7,np.min),
        "21b": (h > lag(h)) & (l < lag(l)) & (c < prev),
    }
