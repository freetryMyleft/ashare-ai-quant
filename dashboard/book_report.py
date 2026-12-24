"""生成可核对的策略对照表，逐户校验净值、成交日期和信号市况。"""
import csv
import gzip
import json
from collections import Counter
from pathlib import Path
from . import book_lab, pick_feed

GROUPS = {'all':'不限','bull':'牛','bear':'熊','neutral':'震荡'}
PROJECT = Path(__file__).resolve().parents[1]


def verify(root, report):
    if report['ranking'] != root.name or set(report['strategies']) != set(book_lab.RULES):
        raise ValueError('实验版本或排序不符')
    for key, rule in report['strategies'].items():
        for group in GROUPS:
            with gzip.open(root/report['revision']/f'{key}-{group}.json.gz','rt') as stream:
                ledger = json.load(stream)
            if set(ledger) != {'full','train','oos','stress'}:
                raise ValueError('回测区间缺失')
            for w, account in ledger.items():
                dates = report['periods'][w]
                stats = rule[group][w]
                trades = account['trades']
                if len(account['nav']) != len(dates) or stats['trades'] != len(trades):
                    raise ValueError((key,group,w))
                if len(account['open_codes']) != stats['open_count']:
                    raise ValueError('未平仓不符')
                if w == 'oos':
                    profits = sorted((t['net_pnl'] for t in trades if t['net_pnl']>0),reverse=True)
                    stats['without_top5'] = round(sum(t['net_pnl'] for t in trades)-sum(profits[:5]),2)
                    nav = account['nav']
                    mid = nav[len(nav)//2-1]
                    stats['halves'] = [round((mid/100000-1)*100,2), round((nav[-1]/mid-1)*100,2)]
                if not account['open_codes']:
                    pnl = sum(t['net_pnl'] for t in trades)
                    if abs(account['nav'][-1] - 100000 - pnl) > .01:
                        raise ValueError('净值不符')
                for t in trades:
                    if not dates[0] <= t['signal_date'] < t['entry_date'] < t['exit_date'] <= dates[-1]:
                        raise ValueError('交易越界')
                    if group != 'all' and report['states'][t['signal_date']] != group:
                        raise ValueError('分组错误')


def show(value):
    return '—' if value is None else f'{value:.2f}'


def generate(day):
    base = pick_feed.CACHE/'book-lab'/day
    reports = []
    for name in ('ratio','volume'):
        data = json.loads((base/name/'latest.json').read_text())
        verify(base/name,data)
        reports.append(data)
    main, alt = reports
    if any(main[k]!=alt[k] for k in ('states','periods','revision')):
        raise ValueError('两次验证口径不同')
    books = {p.name[:2]:p.stem[3:] for p in (PROJECT/'读书笔记'/'策略检索').glob('[0-9][0-9]*.md')}
    out = PROJECT/'docs'/'reports'/f'book-lab-{day}'
    stats = main['strategies']
    def counts(period):
        cnt = Counter(main['states'][d] for d in main['periods'][period])
        return '、'.join(f'{GROUPS[g]} {cnt[g]} 天' for g in ('bull','bear','neutral'))
    lines = ['# 23 本投资书的 A 股日线实验','',
             f"五年 {main['periods']['full'][0]} 至 {main['periods']['full'][-1]}，{main['covered']} 只证券，包含 {main['exits']} 只期间退出证券。{counts('full')}。",
             f"后两年从 {main['periods']['oos'][0]} 起，{counts('oos')}。历史区间已经看过，仅作回顾性验证。",
             '', '## 哪些规则值得继续观察','']
    details = []
    with out.with_suffix('.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['编号','书名','实验定义','信号市况','排序','区间','平仓数','期末持仓数','胜率%','累计收益%','最大回撤%','历史门槛'])
        for key,item in stats.items():
            for group in GROUPS:
                a,b = item[group],alt['strategies'][key][group]
                for method,row in [('量比',a),('均量',b)]:
                    for w,period in [('full','五年'),('train','前三年'),('oos','后两年'),('stress','后两年加成本')]:
                        m = row[w]
                        writer.writerow([key,books[key[:2]],item['title'],GROUPS[group],method,period,
                                         m['trades'],m['open_count'],m['win_rate'],m['return_pct'],m['max_drawdown'],row['reason']])
                if a['passed']:
                    details.append((key,group,a,b))
    both = [(key,g,a,b) for key,g,a,b in details if b['passed']]
    candidates = []
    open_count = sum(row[g][w]['open_count']>0 for r in reports for row in r['strategies'].values()
                     for g in GROUPS for w,_,_ in book_lab.WINDOWS)
    distribution = Counter(g for _,g,_,_ in both)
    lines += ['双排序均通过的组合按开仓环境分布为 '+ '、'.join(
              f'{GROUPS[g]} {distribution[g]} 个' for g in GROUPS)+'。',
              f'共 {len(stats)*32} 个模拟账户，其中 {open_count} 个期末仍有持仓。对这些账户保留期末估值并取消对应排序下组合的通过资格，不虚构卖出。','']

    lines += [f'每种排序检验 {len(stats)*4} 个规则与市况组合。量比通过 {len(details)} 个，其中 {len(both)} 个也通过均量复测。多重筛选可能产生偶然赢家。','',
              '### 双排序通过后的稳定性检查','',
              '下表每格顺序为量比 / 均量。两半均指后两年按交易日等分后的连续净值收益。剔除最大五笔盈利只做账面减法，单位为元，未重新模拟资金占用。','',
              '|编号|市况|规则|五年%|前三年%|留出前半%|留出后半%|剔除最大五笔后净盈亏|',
              '|---|---|---|---:|---:|---:|---:|---:|']
    for key,g,a,b in both:
        pairs = [[r['full']['return_pct'],r['train']['return_pct'],*r['oos']['halves'],
                  r['oos']['without_top5']] for r in (a,b)]
        cols = [show(x)+' / '+show(y) for x,y in zip(*pairs)]
        lines.append('|'+ '|'.join([key,GROUPS[g],stats[key]['title'],*cols])+'|')
        if key not in book_lab.CONTROLS and all(v is not None and v>0 for pair in pairs for v in pair):
            candidates.append(key+GROUPS[g])
    lines += ['', '额外观察条件要求独立入场、两种排序均通过，且上表各项均为正。满足条件的组合为'+('、'.join(candidates) or '零个')+'。这项探索性检查未用于修改线上准入规则。','',
              '### 后两年通过主检验的组合','']
    lines += ['量比为主检验，均量为换排序复测。下表只列量比达标组合，均为累计收益百分比。两次通过只代表初筛。','',
              '|编号|市况|五年|前三年|后两年|加成本|后两年回撤|笔数|均量后两年|均量达标|',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|---|']
    for key,g,a,b in sorted(details,key=lambda t:(not t[3]['passed'],t[0])):
        values = [show(a[w]['return_pct']) for w,_,_ in book_lab.WINDOWS]
        lines.append('|'+ '|'.join([key,GROUPS[g],*values,show(a['oos']['max_drawdown']),str(a['oos']['trades']),
                                    show(b['oos']['return_pct']),'是' if b['passed'] else '否'])+'|')
    lines += ['', '## 每本书实际测试了什么','',
              '每列市况为仅在该市况发信号的独立账户。表内收益均为百分比，后三列为后两年，详细数据见[逐账户明细](./'+out.name+'.csv)。','',
              '|编号|书名|日线实验|五年不限|后两年不限|牛|熊|震荡|','|---|---|---|---:|---:|---:|---:|---:|']
    for key,item in stats.items():
        values = [show(item['all']['full']['return_pct'])]+[show(item[g]['oos']['return_pct']) for g in GROUPS]
        lines.append('|'+ '|'.join([key,books[key[:2]],item['title'],*values])+'|')
    lines += ['','## 控制实验与基准的后两年收益差（百分点）','',
              '正值代表比基准少亏或多赚。每个单元格按量比 / 均量顺序展示。分账户资金占用和交易次数会随规则改变。','',
              '|编号|对照|不限|牛|熊|震荡|','|---|---|---:|---:|---:|---:|']
    for key in book_lab.CONTROLS:
        if key=='09b':
            continue
        ref = '09b' if key=='09a' else book_lab.BASE
        cols = []
        for g in GROUPS:
            diffs = []
            for r in reports:
                rows = r['strategies']
                x,y = [rows[k][g]['oos']['return_pct'] for k in (key,ref)]
                diffs.append(show(x-y if x is not None and y is not None else None))
            cols.append(' / '.join(diffs))
        lines.append('|'+ '|'.join([key,ref,*cols])+'|')
    lines += ['','## 如何解读','',
        '- [书目与出处](./book-sources.md)中87项包括多项复合方法、非交易原则和需要额外数据的假设。下列账户按本报告的实验定义运行。',
        '- 55 条入场假设、8 条过滤或退出实验，外加 09b 期限对照。06a、09a、09b、12a、13a、15a、16a、19a、22a 共用 10a 金叉候选。09a 对比 09b，其余对比 10a。控制规则单独不能选股。',
        '- 规则由笔记启发，阈值为工程假设。08、14 只测价格初筛，缺逐期基本面。09 只测延长持仓，20 是跨市场移植。心理规则只测行为约束。未还原原著完整业绩。',
        '- 按当日可交易池内有60根有效日线、收盘站上60日线的比例判断。连续3日不低于60%为牛，连续3日不高于40%为熊，其余震荡。信号日分组，跨市况正常卖出。',
        '- 只取各规则当日前五，先按当日量除以前20日均量排序，再独立改用含当日20日均量复测。成交量排序也会改变风格暴露。全部使用前复权价格，实际成交价、手数和涨跌停存在近似。沪市部分退市整理期为估算，北交所风险标记可能有遗漏。',
        '- 历史预热79天。最早可算日分别为 02b 2022-01-19、00a/00b/00c 2022-04-14、10c 2022-06-22、06b 2022-08-31、14a 2022-09-01、17c 2022-09-28，未满五年有效信号，上市时间短的股票另行预热。量比为前20日口径。150日线以5日变化判方向，00b要求5日前收盘已突破，01b要求量比至少1.4。',
        '- 每户10万元，次日突破信号日最高价一分钱才入场，跳空越过放弃。默认单票预算20%，止损6%，止盈12%，最长至信号后第10个交易日，期末预留持有期。执行项目 T+1、涨跌停、熔断风控。佣金双边万2.5最低5元，卖出印花税万5，压力组双边各加0.1%。',
        '- 后两年至少30笔平仓，累计收益及加成本后收益均为正，最大回撤≤25%，各期无未平仓才过历史门槛。分段账户独立重置，收益不可直接相加。多组筛选存在偶然胜出，未验证未来区间、盘中路径或AI复审，未改线上强推荐名单。',
        '',f"本地逐笔账本在 dashboard/.daily-picks/book-lab/{day}/ 下的 ratio 和 volume 目录，版本为 {main['revision']}。"]
    out.with_suffix('.md').write_text('\n'.join(lines)+'\n')
    print('主检验通过',len(details),'双排序通过',[(k,g) for k,g,a,b in details if b['passed']])


if __name__ == '__main__':
    generate('20261218')
