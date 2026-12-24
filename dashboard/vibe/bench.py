"""Offline smoke benchmark for the pinned Vibe factor zoo. No broker or model access."""
import gzip
import importlib
import json
import random
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent.parent))
from dashboard import long_history, pick_feed, rolling

DESK = HERE/'src/desk'
LABELS = ('商品研究 可转债研究 信用研究 加密资产研究 加密交易与风险 衍生品策略 财报研究 股票研究 ETF配置 '
          '事件驱动 因子研究 基金筛选 基本面研究 地缘风险 全球配置 全球股票 投资委员会 宏观利率与外汇 '
          '宏观策略 机器学习 配对交易 组合评审 量化策略 风险委员会 行业轮动 情绪研究 社交信号 统计套利 技术分析 价值投资').split()


def teams():
    roles = {p.stem:yaml.safe_load(p.read_text()) for p in (DESK/'roles').glob('*.yaml')}
    files = sorted(p for p in (DESK/'templates').glob('*.yaml') if p.stem!='research')
    result = []
    for p,label in zip(files,LABELS,strict=True):
        team = yaml.safe_load(p.read_text())
        members = []
        for node in team['nodes']:
            if 'role_ref' not in node:
                continue
            key = node['role_ref']['role_id'].split('/')[-1]
            role = roles[key]
            members.append(dict(key=key,label=role['name_zh'],mode=node.get('mode',''),
                                method=role['methods'][0][:400]))
        result.append(dict(key=p.stem,label=label,members=members))
    return result


def sample(day):
    paths,pool,cal = long_history.prepare(pick_feed.CACHE/day,lambda _:None,historical=True)
    if not pool.compiled:
        raise ValueError('缺少历史成分')
    dates = cal[-510:]
    codes = random.Random(42).sample(sorted(c for c in pool if pool.can_enter(dates[0],c)),80)
    cols = ['open','high','low','close','volume','amount']
    panel = {k:pd.DataFrame(index=dates,columns=codes,dtype=float) for k in cols}
    allowed = pd.DataFrame(False,index=dates,columns=codes)
    for path in paths:
        with gzip.open(path,'rt') as f:
            batch = json.load(f)
        for code in batch.keys() & set(codes):
            bars = [b for b in batch[code] if b['date_ms']>=dates[0] and (b.get('volume') or 0)>0]
            if not bars:
                continue
            data = pd.DataFrame(bars).set_index('date_ms').reindex(dates)
            for k in cols:
                field = {'volume':'volume','amount':'turnover'}.get(k,k+'_price')
                if field in data:
                    panel[k][code] = data[field]
            allowed[code] = [pool.can_enter(t,code) for t in dates]
    for table in [*panel.values(),allowed]:
        table.index = pd.to_datetime(table.index,unit='ms',utc=True).tz_convert('Asia/Shanghai').tz_localize(None)
    panel['returns'] = panel['close'].pct_change(fill_method=None)
    future = (panel['close'].shift(-5)/panel['open'].shift(-1)-1).where(allowed & allowed.shift(-1,fill_value=False))
    return panel,future,codes


def evaluate(panel,future):
    for path in sorted((HERE/'src/factors/zoo').glob('*/*.py')):
        if path.name.startswith('_'):
            continue
        mod = importlib.import_module('src.factors.zoo.'+path.parent.name+'.'+path.stem)
        meta = mod.__alpha_meta__
        name = re.search(r'中文名称[:：]\s*(.*)',path.read_text())
        item = dict(id=meta['id'],family=path.parent.name,name=name[1] if name else path.stem,
                    formula=meta.get('formula_latex',''),days=0,ic=None)
        missing = sorted((set(meta['columns_required']) | set(meta.get('extras_required',[])))-panel.keys())
        if missing:
            item['status'] = '缺少 '+', '.join(missing)
        else:
            try:
                scores = mod.compute({k:v.copy() for k,v in panel.items()})
                scores = scores.reindex_like(future).replace([np.inf,-np.inf],np.nan)
                a,b = scores.iloc[-125:-5],future.iloc[-125:-5]
                mask = a.notna() & b.notna()
                ic = a.where(mask).rank(axis=1).corrwith(b.where(mask).rank(axis=1),axis=1)
                ic = ic[mask.sum(axis=1)>=30].replace([np.inf,-np.inf],np.nan).dropna()
                item['days'] = len(ic)
                item['status'] = '已评测' if len(ic)>=60 else '有效截面不足'
                if len(ic)>=60:
                    item['ic'] = round(float(ic.mean()),5)
            except Exception as error:
                item['status'] = '计算异常 '+type(error).__name__
                print(item['id'],str(error)[:100],flush=True)
        yield item


if __name__=='__main__':
    day = '20261218'
    pick_feed.write_json(HERE/'teams.json',teams())
    panel,target,codes = sample(day)
    results = []
    for item in evaluate(panel,target):
        results.append(item)
        if len(results)%50==0:
            print(len(results),flush=True)
    pick_feed.write_json(pick_feed.CACHE/'vibe.json',dict(codes=codes,asof=target.index[-1].date().isoformat(),
                        start=target.index[-125].date().isoformat(),end=target.index[-6].date().isoformat(),items=results))
