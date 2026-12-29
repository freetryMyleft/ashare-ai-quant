"""预先固定策略，逐日滚动、15组换仓偏移、独立账户历史留出验证。"""
import hashlib
import json
import statistics
import threading
from datetime import datetime
from pathlib import Path

import numpy as np

if __package__:
    from . import long_history, pick_feed as feed, rolling_data, historical_pool
else:
    import long_history, pick_feed as feed, rolling_data, historical_pool


def iso(ms):
    return datetime.fromtimestamp(ms/1000,feed.SH).date().isoformat()


def summary(rows,key):
    metrics = [r[key] for r in rows]
    values = [m["return_pct"] for m in metrics]
    return dict(median=round(statistics.median(values),2),worst=min(values),best=max(values),
                positive=sum(x>0 for x in values),drawdown=max(m["max_drawdown"] for m in metrics),
                exposure=round(statistics.mean(m["avg_exposure_pct"] for m in metrics),2))


def periods(calendar,day):
    first = int(long_history.window(day,5).timestamp()*1000)
    split = int(long_history.window(day,2).timestamp()*1000)
    dates = [d for d in calendar if d>=first]
    if len(dates)<1100 or dates[0]>first+14*86400000:
        raise ValueError("五年行情不足")
    result = [("五年全期",dates),("前三年 · 开发期",[d for d in dates if d<split]),
            ("后两年 · 历史留出（模拟样本外）",[d for d in dates if d>=split])]

    anchor = long_history.window(day,5)
    for step in range(9):
        import calendar as month_info
        year,m = divmod(anchor.year*12+anchor.month-1+step*6,12)
        def boundary(y):
            date = anchor.replace(year=y,month=m+1,day=min(anchor.day,month_info.monthrange(y,m+1)[1]))
            return int(date.timestamp()*1000)
        left,right = boundary(year),boundary(year+1)
        sample = [d for d in dates if left<=d<right or (step==8 and d>=left)]
        result.append((f"滚动一年 · {iso(sample[0])[:7]} 起",sample))
    return result


def compute(folder,progress):
    if __package__:
        from . import regime, rolling_sim
    else:
        import regime, rolling_sim
    paths,names,cal = long_history.prepare(folder,progress,historical=True)
    windows = periods(cal,folder.name)
    prices,scores,vol,breadth,count = rolling_data.prepare(paths,names,cal,progress)
    regimes = regime.classify(cal,breadth)
    codes = sorted(names)
    rankings,bars = {},{}
    for i,d in enumerate(cal):
        if d<windows[0][1][0]:
            continue
        order = np.argsort(-scores[i],kind="stable")
        rankings[d] = [(float(scores[i,j]),codes[j],float(vol[i,j])) for j in order[np.isfinite(scores[i,order])]]
        bars[d] = {codes[j]:tuple(prices[i,j].tolist()) for j in np.flatnonzero(
                    np.isfinite(prices[i,:,:5]).all(1)&(prices[i,:,4]>0))}
    del prices,scores,vol
    results = []
    ledgers = {}
    for label,dates in windows:
        rows = []
        ledgers[label] = []
        for offset in range(15):
            progress(f"{label} · 正在比较第 {offset+1}/15 组固定和动态仓位")
            row = dict(offset=offset)
            detail = dict(offset=offset)
            for mode in ("baseline","dynamic"):
                result = rolling_sim.simulate(dates,rankings,bars,names,regimes,offset,mode=="dynamic")
                row[mode] = {k:result[k] for k in ("return_pct","max_drawdown","avg_exposure_pct","trade_count")}
                detail[mode] = result
            ledgers[label].append(detail)
            rows.append(row)
        results.append(dict(label=label,start=iso(dates[0]),end=iso(dates[-1]),rows=rows,
                            baseline=summary(rows,"baseline"),dynamic=summary(rows,"dynamic")))
    days = windows[0][1]
    covered = names.coverage(days)
    reconstructed = len(days) if names.compiled else 0
    source = (f"按上市区间重建 {reconstructed} 天 · 原始目录 {covered} 天 · 补入 {len(names.extra)} 只退出证券"
              if names.compiled else f"当日目录 {covered}/{len(days)} 天")
    report = dict(reconstructed_days=reconstructed, universe_days=covered, total_days=len(days), historical_extra=len(names.extra), status="ready",as_of=iso(cal[-1]),regime=regimes[cal[-1]],windows=results,
                  message=f"五年 · 行情覆盖 {count}/{len(names)} 只 · {source} · 15 个换仓起点 · 9 个滚动年窗 · 360 个模拟账户",
                  assumptions=[
                  "按每日收盘信号、次日开盘模拟。每组初始10万元，低乖离反转 Top8，每15个交易日调仓，常规替换最多2只。收益为累计值，最大回撤按每日净值计算。",
                  "市场宽度为有成交且有60根日线的股票中站上60日均线的比例。连续3日不低于60%为牛市，不高于40%为熊市，其余为震荡。",
                  "固定组等额预算。动态组每15个交易日调仓，新仓按20日波动率反比配置，已有持仓超目标总仓位2%（相对值）时减持，牛市、震荡、熊市目标仓位上限分别为100%、65%、30%。停牌、跌停或价格波动可能导致实际仓位偏离。",
                  "前三年与后两年分别从现金开始，留出期只借用此前行情预热，不继承仓位。参数固定，历史整体结果此前已知，不能替代未来实测。",
                  "开盘涨停不买、跌停不卖，计佣金（万2.5最低5元）、双边过户费（0.001%）、卖出印花税（2023-08-28前0.1%，此后0.05%）及默认单边滑点10 bps。按当日目录筛选并补取历史证券，缺目录的日期回退至截止日名单及 ST 标记。前复权价格和缺失的退市记录仍可能导致偏差。各起点高度重叠，盈利组数不代表独立胜率。"])
    if names.compiled:
        report["assumptions"][-1] = (
            "本重建池仅用于滚动验证。按上市日（含）至摘牌日（不含）纳入沪深京证券，含并购退出。买入前复核当日 ST 和整理状态。三只北交所转板股在转板前已停牌，不生成交易。"
            "沪深退出股使用 BaoStock 前复权日线和逐日 ST，深市存续股用简称变更记录。北交所回填已核实的五只风险警示，仍可能漏掉其他历史标记。沪市44只整理股按末次 ST 后的14至15个有成交日估算整理期。"
            "持有至摘牌仍无法卖出按零回收压力情景核销，不代表实际清算金额。计佣金（万2.5最低5元）、双边过户费（0.001%）、卖出印花税（2023-08-28前0.1%，此后0.05%）及默认单边滑点10 bps。")
        report["exit_audit"] = {}
        for mode in ("baseline","dynamic"):
            runs=[entry[mode] for entry in ledgers[windows[0][0]]]
            affected=[t for run in runs for t in run["trades"] if t["side"]=="buy" and t["code"] in names.exits]
            report["exit_audit"][mode] = dict(buys=len(affected), securities=len({t["code"] for t in affected}),
                writeoffs=sum(len(run["writeoffs"]) for run in runs))
        fixed, dynamic = report["exit_audit"]["baseline"], report["exit_audit"]["dynamic"]
        report["assumptions"].append(
            f"五年全期 15 个起点合计，固定组买入后来退出的证券 {fixed['securities']} 只，核销 {fixed['writeoffs']} 次。"
            f"动态组买入 {dynamic['securities']} 只，核销 {dynamic['writeoffs']} 次。")
    return report,ledgers


_lock = threading.Lock()
_job = {}


def output(folder):
    key = hashlib.sha256()
    for name in ("rolling","historical_pool","rolling_data","rolling_sim","regime","trade_guard","qlib_factors","long_history"):
        key.update(Path(__file__).with_name(name+".py").read_bytes())
    root = feed.CACHE/"history"/folder.name
    for p in [historical_pool.archive(folder),*historical_pool.sources(folder),root/"calendar.json",*sorted(root.glob("*.gz"))]:
        if p.exists():
            key.update(f"{p.parent.name}/{p.name}:{p.stat().st_mtime_ns}:{p.stat().st_size}".encode())
    return folder/("rolling-"+key.hexdigest()[:16]+".json")


def handle(params,refresh=False):
    candidates = sorted(p.parent for p in feed.CACHE.glob("[0-9]"*8+"/report.json"))
    latest = candidates[-1] if candidates else None
    folder = next((f for f in reversed(candidates) if historical_pool.archive(f).exists()),latest)
    if folder is None:
        return dict(status="error",message="缺少每日行情")
    def progress(message):
        with _lock:
            _job.update(status="running",message=message)
    def run():
        try:
            long_history.prepare(folder,progress,historical=True)
            path = output(folder)
            report,ledgers = compute(folder,progress)
            if output(folder)!=path:
                raise ValueError("行情或策略已变动，请重新计算")
            feed.write_json(path.with_suffix(".ledger.json"),ledgers)
            feed.write_json(path,report)
            with _lock:
                _job.clear()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            with _lock:
                _job.update(status="error",message=str(exc) if isinstance(exc,ValueError) else "滚动验证失败，请检查行情和服务日志")
    with _lock:
        if _job:
            data = dict(_job)
            if data["status"]=="error":
                _job.clear()
            return data
        path = output(folder)
        if path.exists():
            result = json.loads(path.read_text())
            if latest != folder:
                result["message"] += f" · {latest.name} 日报尚无重建池，沿用 {folder.name} 验证结果"
            return result
        _job.update(status="running",message="准备五年行情与指标预热")
        threading.Thread(target=run,daemon=True).start()
        return dict(_job)
