"""分批并行计算技术信号。磁盘只存信号，组合成交在主进程独立推进。"""
import gzip
import hashlib
import json
import os
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from multiprocessing import get_context

if __package__:
    from . import pick_strategy, replay_engine as engine
else:
    import pick_strategy, replay_engine as engine


def _scan(task):
    path, names, start, end, target = task
    if target.exists():
        return target
    with gzip.open(path,"rt") as stream:
        histories = json.load(stream)
    signals = []
    for code,bars in histories.items():
        stock = engine._prepare_stock(code,names[code],bars,skip_excluded_name=True,
                                       first_needed_ms=start,last_needed_ms=end)
        if stock is None:
            continue
        for idx,ms in enumerate(stock.date_ms):
            if ms<start or ms>end or not engine._passes_prefilter(stock,idx,"all"):
                continue
            stop = stock.offset+idx+1
            result = pick_strategy.evaluate(code,names[code],bars[max(0,stop-engine.EVAL_WINDOW_BARS):stop])
            if result:
                signals.append((ms,result))
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as tmp:
        tmp.write(gzip.compress(json.dumps(signals,ensure_ascii=False).encode(),compresslevel=2))
    os.replace(tmp.name,target)
    return target


def collect(paths,names,start,end,progress):
    digest = hashlib.sha256()
    for file in (__file__,engine.__file__,pick_strategy.__file__):
        digest.update(Path(file).read_bytes())
    digest.update(json.dumps([start,end,names],sort_keys=True).encode())
    root = paths[0].parent/"signals"/digest.hexdigest()[:16]
    root.mkdir(parents=True,exist_ok=True)
    tasks = [(path,names,start,end,root/f"{path.stem}-{path.stat().st_mtime_ns}.gz") for path in paths]
    missing = [task for task in tasks if not task[-1].exists()]
    if missing:
        with ProcessPoolExecutor(max_workers=5,mp_context=get_context("spawn")) as pool:
            for idx,_ in enumerate(pool.map(_scan,missing),1):
                progress(f"计算历史信号 {len(tasks)-len(missing)+idx}/{len(tasks)} 批")
    daily = {}
    for *_,target in tasks:
        with gzip.open(target,"rt") as stream:
            for ms,signal in json.load(stream):
                daily.setdefault(ms,[]).append(signal)
    return daily


if __name__=="__main__":
    if __package__:
        from . import long_history, pick_feed
    else:
        import long_history, pick_feed
    folder = max(p.parent for p in pick_feed.CACHE.glob("[0-9]"*8+"/report.json"))
    root = pick_feed.CACHE/"history"/folder.name
    names = json.loads((folder/"symbols.json").read_text())
    dates = json.loads((root/"calendar.json").read_text())
    start = int(long_history.window(folder.name,5).timestamp()*1000)
    daily = collect(sorted(root.glob("*.gz")),names,start,dates[-11],lambda msg:print(msg,flush=True))
    print(len(daily))
