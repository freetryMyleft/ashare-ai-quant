"""Export paired research results. Never writes to the live recommendation list."""
import csv
import json
from pathlib import Path
from statistics import median

from .fusion_replay import DAY, GROUPS, ROOT, lab

OUT = Path(__file__).resolve().parents[1] / 'docs/reports'
NAMES = {'all':'不限', 'bull':'牛', 'bear':'熊', 'neutral':'震荡'}
KINDS = {'sample':'320只全因子', 'ratio':'历史池量比', 'volume':'历史池均量'}


def read(name):
    return json.loads((ROOT / name).read_text())


def export(name, rows):
    with (OUT / f'{name}-{DAY}.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def robust(row):
    oos = row['enhanced']['oos']
    return row['passed'] and min(oos[k] for k in ('first_pct','second_pct','without_top5')) > 0


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    selection = read('selection.json')
    factors = read('ics.json')
    if len({f['key'] for f in factors}) != 412:
        raise ValueError('factor manifest incomplete')
    export('fusion-factors', [
        dict(factor=f['key'], group=g, prefix_stable=f['stable'], selected=f['key'] in selection.get(g, []),
             **{w+'_'+k:v for w in ('train','oos') for k,v in f[g][w].items()})
        for f in factors for g in GROUPS
    ])
    lines = ['# 23 本书与 412 个因子的五年回测', '',
             '2021-12-20 至 2026-12-18。前三年定方向和选因子，2024-12-18 起独立重置账户验证。收益均为扣费后累计值。', '',
             '## 样本外交易频率和成本', '',
             '按不限市况的 55 条入场规则分别取中位数。每个账户起始 10 万元，费用只统计已平仓交易。前列为原规则，后列为加因子过滤。', '',
             '|实验|平仓笔数|费用（元）|通过组合数（含分市况）|',
             '|---|---:|---:|---:|']
    tables, flat = {}, []
    for kind,label in KINDS.items():
        rows = read(kind+'/summary.json')
        table = {(r['key'],r['group']):r for r in rows}
        if set(table) != {(k,g) for k in lab.RULES for g in GROUPS} or len(rows)!=len(table):
            raise ValueError('incomplete replay')
        tables[kind] = table
        if kind != 'sample':
            old = read(f'../../book-lab/{DAY}/{kind}/latest.json')['strategies']
            for (key,g),r in table.items():
                for w,m in r['base'].items():
                    for field in ('trades','return_pct','max_drawdown','open_count','signals'):
                        if m[field] != old[key][g][w][field]:
                            raise ValueError((kind,key,g,w,field))
        overall = [r for (key,g),r in table.items() if g=='all' and key not in lab.CONTROLS]
        def pair(field):
            return ' → '.join(str(median(r[s]['oos'][field] for r in overall)) for s in ('base','enhanced'))
        lines.append(f"|{label}|{pair('trades')}|{pair('fees')}|{sum(r['passed'] for r in rows)}|")
        for r in rows:
            data = {k:r[k] for k in ('key','title','group','passed','reason')}
            if not r['enhanced']['oos']['trades'] and r['key'] not in lab.CONTROLS:
                data['reason'] = '样本外无平仓交易'
            flat.append(dict(kind=kind, **data, **{
                f'{side}_{w}_{k}':v for side in ('base','enhanced')
                for w,m in r[side].items() for k,v in m.items()
            }))
    export('fusion',flat)
    lines += ['', '## 历史池两种排序都通过的组合', '',
              '每行是一份独立账户。压力测试在样本外对买卖各加 0.1% 成本。剔除最大五笔盈利只做账面减法。', '',
              '|策略与环境|排序|五年%|原样本外%|增强样本外%|最大回撤%|压力%|前半 / 后半%|剔除后净利（元）|',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    joint = [k for k,r in tables['ratio'].items() if r['passed'] and tables['volume'][k]['passed']]
    for k in joint:
        for kind in ('ratio','volume'):
            r = tables[kind][k]
            e = r['enhanced']
            m = e['oos']
            lines.append(f"|{k[0]} {NAMES[k[1]]} {r['title']}|{KINDS[kind]}|{e['full']['return_pct']}|"
                         f"{r['base']['oos']['return_pct']}|{m['return_pct']}|{m['max_drawdown']}|"
                         f"{e['stress']['return_pct']}|{m['first_pct']} / {m['second_pct']}|{m['without_top5']}|")
    lines += ['', '## 强推荐检查', '']
    for k in joint:
        sample = tables['sample'][k]['enhanced']['oos']
        result = '通过' if all(robust(tables[j][k]) for j in ('ratio','volume')) else '未通过'
        value = str(sample['return_pct'])+'%' if sample['trades'] else '无平仓交易，无法验证'
        lines.append(f"- {k[0]} {NAMES[k[1]]}在两种排序下的分半及剔除检查{result}。320 只全因子组样本外为{value}。")
    lines += ['', '## 方法与限制', '',
              '- 历史池共 5781 只，含 198 只期间退出证券。按信号日分组，站上 60 日均线占比连续三天至少 60% 为牛，至多 40% 为熊，其余为震荡。各组独立运行，不因市况切换强平。',
              '- 55 条入场规则加 9 条风控或对照变体，后者不参选。每日先取前五，再过滤综合分低于 0.5 或缺失的信号，不递补。排名变动不会触发卖出。本实验未模拟旧版换仓提示。',
              '- 期初可交易池固定抽取 320 只，种子 42。用次日开盘到第 5 日收盘的收益计算每日秩相关，训练尾部剔除 5 天。按市况用训练期相关方向对齐因子百分位，至少 206 个有效才等权合成。全因子组与历史池组同时改变了股票池和因子，无法单独归因。',
              '- 历史池每种市况按训练期绝对相关挑 3 个因子，要求至少 70 天、覆盖率至少 65%、两两绝对相关不超过 0.70，排除需要成交额的因子。三个因子齐全才计算。未穷举因子与策略的全部配对。']
    lines.extend(f"- {NAMES[g]}市况使用 "+'、'.join(ids) for g,ids in selection.items())
    lines += ['- 两种排序分别检查五年与训练期盈利、样本外至少 30 笔且盈利、回撤不高于 25%、压力后盈利。样本外收益须高于原规则，回撤和压力表现不能变差，双方各期均需结清。',
              '- 分半收益均为正且剔除最大五笔盈利仍赚钱才算通过稳定性检查。历史样本外区间曾用于其他研究，存在重复筛选、前复权价格及因子可用性偏差。五年结果包含训练期，不能视作全程盲测。保留观察，未修改线上强推荐名单。',
              '- 复现顺序依次为 dashboard/.vt-env/bin/python dashboard/vibe/fusion_factors.py、dashboard/.vt-env/bin/python dashboard/vibe/fusion_scores.py、python3 -m dashboard.fusion_replay、python3 -m dashboard.fusion_report。需要对应日期的本地行情、原始书籍基线和因子库。']
    (OUT/f'fusion-{DAY}.md').write_text('\n'.join(lines)+'\n')


if __name__ == '__main__':
    run()
