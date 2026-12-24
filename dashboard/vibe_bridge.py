"""Private, read-only A-share adapter for selected Vibe-Trading components."""
import json
import math
import os
import re
from pathlib import Path
import subprocess
import threading
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parent
VT = ROOT/'vibe'
SH = timezone(timedelta(hours=8))
slots = threading.BoundedSemaphore(2)


def catalog():
    result = dict(teams=json.loads((VT/'teams.json').read_text()),ai=os.getenv('RISK_NEON_CLI')=='1')
    try:
        result['bench'] = json.loads((ROOT/'.daily-picks/vibe.json').read_text())
    except (OSError, ValueError):
        result['bench'] = None
    return result


def facts(stock, now):
    cutoff = now.date() if (now.hour,now.minute)>=(15,30) else now.date()-timedelta(days=1)
    bars = {}
    for b in stock.get('history') or []:
        ts, close, volume = (b.get(k) for k in ('date_ms', 'close_price', 'volume'))
        if not all(type(n) in (int, float) and math.isfinite(n) and n > 0 for n in (ts, close, volume)):
            continue
        date = datetime.fromtimestamp(ts/1000, SH).date()
        if date <= cutoff:
            bars[date] = (close, volume)
    if len(bars) < 21:
        return None
    values, volumes = zip(*(bars[d] for d in sorted(bars)[-21:]))
    last = values[-1]
    avg_volume = sum(volumes[:-1])/20
    return dict(asof=max(bars).isoformat(),close=round(last,4),
                change5=round((last/values[-6]-1)*100,2),
                ma20=round(sum(values[-20:])/20,4),
                ma20_delta=round((last-values[0])/20,5),
                volume_ratio=round(volumes[-1]/avg_volume,2),
                path=[[round(c,4),round(v/avg_volume,2)] for c,v in zip(values[1:],volumes[1:])],
                momentum=round((last/values[-21]-1)*100,2),
                deviation=round((last*20/sum(values[-20:])-1)*100,2),
                drawdown=round((last/max(values[-20:])-1)*100,2),
                low=round(min(values[-20:]),3),high=round(max(values[-20:]),3))


def research(code,etf,run_cli,stock,refresh):
    result = dict(code=code,etf=etf,events=[],errors=[])
    try:
        data = stock({'thscode':[code],'days':['90']},refresh)
        result['facts'] = facts(data,datetime.now(SH))
        result['valuation'] = {k:(data.get('valuation') or {}).get(k) for k in ('pe_ttm','pb_mrq','name')}
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,KeyError,TypeError):
        result['errors'].append('行情或估值暂不可用')
    try:
        args = ['fund','holdings','--thscode',code] if etf else ['news','notice-list','--thscode',code,'--limit','8']
        raw = run_cli(args,900,refresh)
        keys = ('stock_name','thscode','hold_ratio','security_market_value_rate_pct','end_date_ms') if etf else ('date','title','seq')
        result['events'] = [{k:r.get(k) for k in keys} for r in (raw.get('item' if etf else 'items') or [])[:10] if isinstance(r,dict)]
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,AttributeError):
        result['errors'].append('持仓披露暂不可用' if etf else '公告暂不可用')
    return result


class ReviewUnavailable(RuntimeError):
    """Public message only. Keep CLI diagnostics out of the HTTP response."""


def action(payload, stock, advisor, infer, is_fund=None, market=None):
    if not isinstance(payload,dict) or payload.get('kind') not in ('option','dcf','committee'):
        raise ValueError('不支持的研究操作')
    if not slots.acquire(False):
        raise ValueError('研究计算进行中，请稍后重试')
    try:
        if payload['kind']=='committee':
            code = infer(str(payload.get('code','')))
            team = next((t for t in catalog()['teams'] if t['key']==payload.get('team')),None)
            if not team or not code:
                raise ValueError('标的或团队无效')
            if os.getenv('RISK_NEON_CLI')!='1':
                raise ValueError('Neon 未启用，保留本地指标')
            source = stock({'thscode':[code],'days':['90']},False)
            data = facts(source,datetime.now(SH))
            if not data:
                raise ValueError('完整日线不足')
            asset = ('场内基金' if is_fund(code) else '股票') if is_fund else '证券'
            environment = market(source) if market else None
            prompt = (
                '最后一项为公开大盘快照，date为大盘日期，asof为标的日线日期。不得用今天盘面解释此前走势。'
                '在风险条件中结合指数方向、上涨家数占比或涨停热度。只有存在asset_pct才可比较同期涨跌，'
                'vs_csi300_pp是同期标的相对沪深300的百分点差。缺项不猜测。'
                '只做匿名收盘量价研究，中文短句。禁止推测标的、新闻、持仓，禁止下单或买卖指令。'
                '仅用所给数据。场内基金不按单家企业估值或盈利评判。不要罗列未提供的资料。'
                'path为最近20个有效交易日从旧到新的[收盘价,成交量相对此前20日均量的倍数]，'
                '全部使用同一基准，即最新交易日之前20日均量。volume_ratio是最新倍数，'
                'change5和momentum为5日、20日涨跌%，ma20_delta是20日均线较昨日变动额，'
                'deviation是偏离20日均线%，drawdown是距20日最高收盘%，low和high是20日收盘区间。'
                '仅返回JSON对象，views按成员顺序每人一句，不能加角色名或标题。每句不超65字。'
                '主席只写主要判断和原因，区分近期走势和此前涨幅。其他成员各补一条不同证据。'
                'bull和bear各给一条不同的量价证据，risk明确下一次收盘应核对什么、什么条件会改变判断。'
                '不得虚构阈值、把收盘区间当盘中高低或将均线方向视为独立于20日涨跌的证据。'
                '{"views":["角色观点"],"bull":"支持依据","bear":"反对依据","risk":"验证条件"}'
                +json.dumps([team,asset,data,environment],ensure_ascii=False,allow_nan=False))
            try:
                raw = advisor._run_neon_prompt(prompt,timeout_sec=75)
            except (TimeoutError, subprocess.TimeoutExpired) as exc:
                raise ReviewUnavailable('Neon 评审超时，请稍后重试') from exc
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                raise ReviewUnavailable('Neon 调用失败，请检查 agy 登录状态及模型可用性') from exc
            except ValueError as exc:
                raise ReviewUnavailable('Neon 未返回有效的评审格式，请重试') from exc
            if not isinstance(raw,dict) or not isinstance(raw.get('views'),list) or len(raw['views'])!=len(team['members']):
                raise ReviewUnavailable('模型缺少角色结论')
            lines = [advisor._sanitize_text(t) for t in raw['views']+[raw.get(k) for k in ('bull','bear','risk')]]
            if not all(lines):
                raise ReviewUnavailable('模型输出未通过校验')
            labels = [m['label'] for m in team['members']] + ['支持依据','反对依据','风险与失效条件']
            for i, label in enumerate(labels):
                trimmed = re.sub(r'^'+re.escape(label)+r'\s*[:：]\s*', '', lines[i])
                if trimmed != lines[i]:
                    lines[i] = advisor._sanitize_text(trimmed)
                    if not lines[i]:
                        raise ReviewUnavailable('模型输出未通过校验')
            return dict(lines=lines,asof=data['asof'],facts=data,market=environment)
        proc = subprocess.run([str(ROOT/'.vt-env/bin/python'),str(VT/'calc.py')],
                              input=json.dumps(payload,allow_nan=False),text=True,capture_output=True,timeout=25)
        if proc.returncode==2:
            raise ValueError('请核对输入范围。DCF 要求折现率大于永续增长率，第五年现金流为正。')
        if proc.returncode:
            raise ValueError('计算环境不可用，请检查独立依赖')
        return json.loads(proc.stdout)
    finally:
        slots.release()
