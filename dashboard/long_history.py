"""按行情截止日隔离前复权批次，三年和五年共用一次下载。"""
import gzip
import hashlib
import json
import os
import tempfile
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

if __package__:
    from . import pick_feed as feed
else:
    import pick_feed as feed


def window(day, years):
    end = datetime.strptime(day, "%Y%m%d").replace(tzinfo=feed.SH)
    try:
        return end.replace(year=end.year-years)
    except ValueError:
        return end.replace(year=end.year-years,day=28)


def compiled_pool_available(folder):
    """已编译 PIT 成员面板（membership.json）是否存在，决定是否可无幸存者偏差地回测。"""
    if __package__:
        from .historical_pool import archive
    else:
        from historical_pool import archive
    return archive(folder).exists()


def _pit_names(names):
    """支持逐日名称查询的股票池（已编译 Pool 或实现 at/can_enter 的对象）时返回 True。"""
    return callable(getattr(names, "at", None)) and callable(getattr(names, "can_enter", None))


def _neutral_names(names):
    """给信号扫描用的去未来化名称：把今日 ST/退市简称替换为代码，避免静态名称剔除早年正常交易日。

    真正的 ST/退市判定改在 evaluate() 里逐日用 names.can_enter(day, code) 完成。"""
    if __package__:
        from . import pick_strategy
    else:
        import pick_strategy
    return {code: (code if pick_strategy._is_excluded_name(str(name)) else str(name))
            for code, name in dict.items(names)}


def prepare(folder, progress, *, historical=False):
    root = feed.CACHE/"history"/folder.name
    root.mkdir(parents=True,exist_ok=True)
    calendar = root/"calendar.json"
    if not calendar.exists():
        # calendar 只返回最近一年。旧交易日按沪深多只长期上市股票的日线日期并集恢复。
        start = int((window(folder.name,5)-timedelta(days=120)).timestamp()*1000)
        end = int(window(folder.name,0).timestamp()*1000)
        reference = feed.fetch("market","history-batch","--thscodes","000001.SZ,600519.SH,601398.SH,600036.SH",
                               "--start-ms",str(start),"--end-ms",str(end),"--adjust","forward","--interval","1d")
        dates = sorted({b["date_ms"] for group in reference for b in group["item"]})
        recent = {x["date_ms"] for x in feed.fetch("market","calendar") if start<=x["date_ms"]<=end}
        if not recent.issubset(dates):
            raise ValueError("近期交易日历交叉校验失败")
        if len(dates)<1200 or int(window(folder.name,0).timestamp()*1000)!=dates[-1]:
            raise ValueError("交易日历不足五年或截止日不一致")
        feed.write_json(calendar,dates)
    dates = json.loads(calendar.read_text())
    names = json.loads((folder/"symbols.json").read_text())
    codes = sorted(names)
    groups = [codes[i:i+10] for i in range(0,len(codes),10)]
    if historical:
        if __package__:
            from .historical_pool import Pool
        else:
            from historical_pool import Pool
        names = Pool(folder,dates)
        # 原先的股票分组保持不变，只补取旧目录中消失的证券。
        if not names.compiled:
            groups.extend(names.extra[i:i+10] for i in range(0,len(names.extra),10))
    valid_dates = set(dates)
    def batch(group):
        key = ",".join(group)
        path = root/(hashlib.sha256(key.encode()).hexdigest()+".json.gz")
        if path.exists():
            return path
        for retry in range(3):
            try:
                data = feed.fetch("market","history-batch","--thscodes",key,
                    "--start-ms",str(dates[0]),"--end-ms",str(dates[-1]),
                    "--adjust","forward","--interval","1d")
                found = {g["thscode"]:g["item"] for g in data if g["thscode"] in group}
                if set(found)!=set(group) or not any(found.values()):
                    raise ValueError("日线分组不全")
                for bars in found.values():
                    days = [b["date_ms"] for b in bars]
                    if days!=sorted(set(days)) or not valid_dates.issuperset(days):
                        raise ValueError("日线日期异常")
                with tempfile.NamedTemporaryFile(dir=root,delete=False) as tmp:
                    tmp.write(gzip.compress(json.dumps(found,separators=(",",":")).encode(),compresslevel=2))
                os.replace(tmp.name,path)
                return path
            except (ValueError,KeyError,TypeError,TimeoutError,OSError,subprocess.TimeoutExpired) as exc:
                if retry==2:
                    raise ValueError(f"历史日线批次 {group[0]} 暂不可用，重试将续传。{str(exc)[:55]}") from exc
                time.sleep(2**retry)
    paths = []
    pool = ThreadPoolExecutor(max_workers=5)
    try:
        for path in pool.map(batch,groups):
            paths.append(path)
            progress(f"同花顺五年日线下载 {len(paths)}/{len(groups)} 批，三年和五年共用")
    finally:
        pool.shutdown(cancel_futures=True)
    if historical and names.compiled:
        paths.append(names.compiled)
    return paths,names,dates


if __name__=="__main__":
    folder = max(p.parent for p in feed.CACHE.glob("[0-9]"*8+"/report.json"))
    paths,names,dates = prepare(folder,lambda msg:print(msg,flush=True))
    print(len(paths),len(names),len(dates))


def evaluate(paths,names,dates,years,day,progress):
    if __package__:
        from . import replay_engine as engine, signal_cache
    else:
        import replay_engine as engine, signal_cache
    start = int(window(day,years).timestamp()*1000)
    start_idx = next(i for i,t in enumerate(dates) if t>=start)
    if start_idx<60 or len(dates)-start_idx < years*220:
        raise ValueError("交易日历或预热期不足")
    end = dates[-1-engine.HOLD_HORIZON_DAYS]
    pit = _pit_names(names)
    signals = signal_cache.collect(paths,_neutral_names(names) if pit else names,
                                   int(window(day,5).timestamp()*1000),end,progress)
    progress("筛选三组候选并核对日线覆盖")
    name_at = names.at if pit else None
    exits = {str(c):int(d) for c,d in getattr(names,"exits",{}).items()} if pit else {}
    portfolios = {s:engine._Portfolio(strategy=s,name_at=name_at,exits=exits) for s in engine.VALID_STRATEGIES}
    queues = {}
    selected = set()
    for ms,rows in signals.items():
        if start<=ms<=end:
            if pit:
                # 逐日 PIT 判定：信号日名称含 ST/退市或不在当日股票池则不进候选；
                # 同时将候选名修正为信号日真实简称，避免显示去未来化后的代码占位。
                filtered = []
                for r in rows:
                    if names.can_enter(ms,r["code"]):
                        day_nm = names.at(ms,r["code"])
                        filtered.append({**r, "name": day_nm} if day_nm else r)
                rows = filtered
            ranked = sorted(rows,key=lambda r:(-r["score"],r["code"]))
            for strategy in portfolios:
                top = [r for r in ranked if strategy=="all" or r["strategy"]==strategy][:engine.DAILY_TOP_K]
                selected.update(r["code"] for r in top)
                queues[ms,strategy] = top
    del signals
    prepared = {}
    count = early = 0
    for idx,path in enumerate(paths,1):
        with gzip.open(path,"rt") as stream:
            histories = json.load(stream)
        for code,bars in histories.items():
            if not bars or bars[-1]["date_ms"]<start:
                continue
            count += 1
            early += bars[0]["date_ms"]<=dates[start_idx]
            if code in selected:
                stock = engine._prepare_stock(code,names[code],bars,skip_excluded_name=not pit,
                                              first_needed_ms=start,last_needed_ms=dates[-1])
                if stock:
                    prepared[code] = stock
        if idx%20==0:
            progress(f"读取候选股成交行情 {idx}/{len(paths)} 批")
    if count<len(names)*.95 or early<len(names)*.5:
        raise ValueError("长期日线起点或覆盖率不足，拒绝用短数据代替")
    days = [engine._ms_to_ymd(ms) for ms in dates]
    for idx in range(start_idx,len(dates)):
        ms = dates[idx]
        for strategy,portfolio in portfolios.items():
            portfolio.step_day(day_idx=idx,day_ms=ms,day_str=days[idx],day_year=int(days[idx][:4]),
                               date_strs=days,prepared_map=prepared)
            portfolio.queue_signals(idx,queues.get((ms,strategy),[]))
    return {s:p.finalize(start_ms=start) for s,p in portfolios.items()},count,start
