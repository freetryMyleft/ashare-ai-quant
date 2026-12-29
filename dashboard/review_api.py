"""本地复盘读取与后台回测。网页刷新不会改写模拟成交。"""
import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path

if __package__:
    from . import pick_feed as feed, review_store, sim_portfolio
else:
    import pick_feed as feed, review_store, sim_portfolio


def _market_files():
    return sorted(p.parent for p in feed.CACHE.glob("[0-9]"*8+"/report.json")
                  if (p.parent/"symbols.json").exists())


def _load_history(folder, wanted=None):
    names = json.loads((folder/"symbols.json").read_text())
    codes = sorted(names)
    histories = {}
    for i in range(0,len(codes),10):
        chunk = codes[i:i+10]
        if wanted is not None and not wanted.intersection(chunk):
            continue
        digest = hashlib.sha256(",".join(chunk).encode()).hexdigest()
        path = folder / (digest+".json")
        if not path.exists():
            continue
        for code, bars in json.loads(path.read_text()).items():
            if bars and code in chunk and (wanted is None or code in wanted):
                histories[code] = bars
    return histories,names


def overview(account_path):
    if __package__:
        from .pick_tracking import track
    else:
        from pick_tracking import track
    rows = review_store.records()
    codes = {r["item"]["code"] for r in rows}
    folders = _market_files()
    day = folders[-1].name if folders else ""
    # 每个版本使用一份包含基准收盘价的连续前复权序列，避免跨除权日混用价格。
    series = {}
    calendar = set()
    for folder in folders:
        path = folder/"close.json"
        if path.exists():
            data = json.loads(path.read_text())
            calendar.update(data["dates"])
            histories = data["tracked"]
        else:
            histories,_ = _load_history(folder,codes)
            calendar.update(b["date_ms"] for bars in histories.values() for b in bars)
        for code,bars in histories.items():
            if code in codes and bars:
                series.setdefault(code,[]).append(bars)

    events = sim_portfolio.journal(sim_portfolio.load_account(account_path))
    tracking = []
    dates = sorted(calendar)
    for row in rows:
        item = row["item"]
        code = item["code"]
        matching = []
        for bars in series.get(code,[]):
            anchor = next((b for b in bars if datetime.fromtimestamp(
                b["date_ms"]/1000,feed.SH).date().isoformat()==row["as_of"]),None)
            if not anchor or not anchor.get("close_price"):
                continue
            factor = item["price"]/anchor["close_price"]
            matching = [dict(b, **{k:round(b[k]*factor,6) for k in
                        ("open_price","close_price","high_price","low_price") if b.get(k) is not None})
                        for b in bars]
            # 满十日后冻结该版本，不使用更晚的复权数据重算。
            if sum(datetime.fromtimestamp(b["date_ms"]/1000,feed.SH).replace(hour=9,minute=30)
                   > datetime.fromisoformat(row["created_at"]) for b in bars)>=10:
                break
        tracking.extend(track([row],{code:matching},dates))
    tracking.sort(key=lambda r:r["created_at"],reverse=True)
    return dict(tracking=tracking,events=events[::-1],
                as_of=datetime.strptime(day,"%Y%m%d").date().isoformat() if day else "",
                warning="买点仅首个完整交易日有效，最多观察 10 个交易日。涨跌以推荐收盘价为基准，按同一批前复权日线估算，不代表实际成交。历史版按文件修改时间起算。")


def note(account_path,body):
    if not isinstance(body,dict) or set(body)!={"ref","reason"} or not isinstance(body["ref"],str):
        raise ValueError("请选定复盘记录并填写心得")
    ref = body["ref"]
    item = next((r["item"] for r in review_store.records() if r["id"]==ref),None)
    return sim_portfolio.add_review_note(account_path,ref,body["reason"],item)


if __package__:
    from . import historical_pool, long_history, replay_engine
else:
    import historical_pool, long_history, replay_engine

_lock = threading.Lock()
_compute = threading.Lock()
_jobs = {}
_strategies = ("all","breakout","pullback")


def _output(folder,years):
    source = Path(__file__).parent
    key = hashlib.sha256()
    for name in ("review_api.py","long_history.py","signal_cache.py","replay_engine.py","pick_strategy.py","trade_guard.py"):
        key.update((source/name).read_bytes())
    for path in sorted(folder.glob("*.json")):
        if path.name=="symbols.json" or (not years and len(path.stem)==64):
            stat = path.stat()
            key.update(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}".encode())
    if years:
        root = feed.CACHE/"history"/folder.name
        for path in [root/"calendar.json",*sorted(root.glob("*.gz"))]:
            if path.exists():
                stat = path.stat()
                key.update(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}".encode())
        pit_file = historical_pool.archive(folder)
        if pit_file.exists():
            stat = pit_file.stat()
            key.update(f"pit:{pit_file.name}:{stat.st_mtime_ns}:{stat.st_size}".encode())
    return folder/f"evaluation-{years}-{key.hexdigest()[:16]}.json"


def _survivorship_notice(has_pit: bool) -> str:
    if has_pit:
        return "已启用 PIT 历史股票池（逐日 ST/退市判定与退市零回收核销），仍未回放历史行业、估值、热榜、图谱与模型加分。首尾年份为区间内实际交易期。"
    return "含幸存者偏差：未检测到已编译 membership.json 历史股票池，当前仅使用截止日股票目录和前复权日线。未回放历史行业、估值、热榜、图谱与模型加分。首尾年份为区间内实际交易期。"


def _run(folder,output,years):
    def progress(message):
        with _lock:
            _jobs[output] = dict(status="running",message=message)
    try:
        with _compute:
            has_pit = bool(years) and long_history.compiled_pool_available(folder)
            if years:
                progress("正在准备同花顺历史行情，首次下载后将缓存在本机")
                paths,names,calendar = long_history.prepare(folder,progress,historical=has_pit)
                progress(f"读取 {years} 年历史日线和 60 个预热交易日")
                results,covered,start = long_history.evaluate(paths,names,calendar,years,folder.name,progress)
            else:
                histories,names = _load_history(folder)
                dates = sorted({b["date_ms"] for bars in histories.values() for b in bars})
                if len(dates)<41 or len(histories)<.95*len(names):
                    raise ValueError("短期日线不足，至少需要 41 个交易日和 95% 股票覆盖")
                start = dates[-30]
                covered = len(histories)
                results = replay_engine.backtest_all(histories,names,dates,start)
            span = f"{datetime.fromtimestamp(start/1000,feed.SH):%Y-%m-%d} 至 {folder.name[:4]}-{folder.name[4:6]}-{folder.name[6:]}"
            count = f"{covered}/{len(names)}"
            progress(f"正在评估综合、突破、回踩三组独立资金 · {span} · 覆盖 {count} 只")
            notice = _survivorship_notice(has_pit)
            warnings = [] if has_pit else ["含幸存者偏差：缺失已编译 PIT membership.json，长期回测仅含截止日存续股票"]
            for result in results.values():
                result.setdefault("assumptions",[]).append(notice)
                if warnings:
                    result["warnings"] = list(warnings)
            msg = f"{span} · 日线覆盖 {count} 只 · 各策略独立选股和计费"
            if warnings:
                msg = f"{msg} · 含幸存者偏差"
            feed.write_json(_output(folder,years) if years else output,dict(
                message=msg,
                results=results,
                years=years,
                historical=has_pit,
                warnings=warnings,
            ))
        with _lock:
            _jobs.pop(output,None)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        with _lock:
            _jobs[output] = dict(status="error",message=str(exc) if isinstance(exc,ValueError)
                                 else "回测中断，请检查同花顺登录和本地日线，点击重试可续传")


def _read_result(path,strategy):
    saved = json.loads(path.read_text())
    results = saved["results"]
    out = dict(results[strategy],status="ready",years=saved["years"],strategy=strategy,
               message=saved["message"],strategies={s:r["summary"] for s,r in results.items()})
    if "historical" in saved:
        out["historical"] = saved["historical"]
    if saved.get("warnings"):
        out["warnings"] = saved["warnings"]
    return out


def replay(years="0",strategy="all"):
    if str(years) not in ("0","3","5") or strategy not in _strategies:
        raise ValueError("请选择短期、3 年或 5 年，以及综合、突破或回踩")
    years = int(years)
    folders = _market_files()
    if not folders:
        return dict(status="error",message="尚无收盘行情，请先生成每日推荐")
    folder = folders[-1]
    output = _output(folder,years)
    with _lock:
        for path,running in _jobs.items():
            if path.parent==folder and path.name.startswith(f"evaluation-{years}-") and running["status"]=="running":
                return dict(running)
        if not output.exists():
            job = _jobs.get(output)
            if job:
                if job["status"]=="error":
                    _jobs.pop(output)
                return dict(job)
            _jobs[output] = dict(status="running",message="已排队，本机按顺序执行回测")
            threading.Thread(target=_run,args=(folder,output,years),daemon=True).start()
            return dict(_jobs[output])
    return _read_result(output,strategy)


def _context_file():
    # 晨间更新榜单后，沿用最近一次经过验证的长期回测并保留其截止日。
    folders = _market_files()
    for folder in reversed(folders):
        for years in (5,3):
            path = _output(folder,years)
            if path.exists():
                return path
    if folders:
        path = _output(folders[-1],0)
        if path.exists():
            return path
    return None


def _context():
    path = _context_file()
    if path:
        data = _read_result(path,"all")
        return {key:data[key] for key in ("summary","strategies","years","message")}
    return None


_ai_lock = threading.Lock()
_ai_jobs = {}


_LAB_VERSION = b"".join(Path(__file__).with_name(name).read_bytes()
                        for name in ("qlib_factors.py","trade_guard.py","long_history.py"))


def _lab_path(folder,output,years_int):
    key = hashlib.sha256(output.name.encode())
    key.update(_LAB_VERSION)
    root = feed.CACHE / "history" / folder.name
    inputs = [folder/"symbols.json"]
    if years_int:
        inputs.extend([root/"calendar.json",*sorted(root.glob("*.json.gz")),historical_pool.archive(folder)])
    else:
        inputs.extend(sorted(folder.glob("?"*64+".json")))
    for path in inputs:
        if path.exists():
            st = path.stat()
            key.update(f"{path.name}:{st.st_size}:{st.st_mtime_ns}".encode())
    return folder / f"{output.name}-{key.hexdigest()[:16]}.json"

def _latest_qlib_file():
    for folder in reversed(_market_files()):
        for tag in ("5y","3y","1y","0y"):
            paths = sorted(folder.glob(f"qlib-lab-*-{tag}-*.json"),
                           key=lambda p:p.stat().st_mtime_ns, reverse=True)
            for path in paths:
                base = folder/path.stem.rsplit("-",1)[0]
                if path == _lab_path(folder,base,int(tag[0])):
                    return path
    return None


def _latest_qlib_context():
    path = _latest_qlib_file()
    if not path:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("status") == "ready" else None
    except Exception:
        return None


def _generate(account_path):
    if __package__:
        from . import auto_review
    else:
        import auto_review
    data = overview(account_path)
    context = _context()
    qlib_ctx = _latest_qlib_context()
    report = auto_review.build(data, context, qlib=qlib_ctx)
    scope_parts = [context["message"] if context else "仅推荐跟踪和模拟仓"]
    if qlib_ctx:
        fr = qlib_ctx.get("factor_report") or {}
        yr = fr.get("years") or 0
        mode_val = qlib_ctx.get("mode") or fr.get("mode") or ""
        mode_tag = "·低乖离反转" if mode_val == "reversal" else ("·追涨动量" if mode_val == "momentum" else "")
        scope_parts.append(f"Qlib因子({yr}年{mode_tag})" if yr else f"Qlib因子(短期{mode_tag})")
    report.update(as_of=data["as_of"], scope=" + ".join(scope_parts))
    return report


def _history(current):
    rows = []
    for path in sorted(current.parent.glob("*.json"),reverse=True):
        if path!=current:
            row = json.loads(path.read_text())
            row.pop("signature",None)
            rows.append(row)
            if len(rows)==10:
                break
    return rows


def ai(account_path,refresh=False,wait=False):
    import os
    from concurrent.futures import Future
    root = feed.CACHE/"reviews"
    day = datetime.now(feed.SH).strftime("%Y%m%d")
    def signature():
        folders = _market_files()
        files = [account_path,Path(__file__).with_name("auto_review.py")]
        if folders:
            files += [folders[-1]/"report.json"]
            context = _context_file()
            if context:
                files.append(context)
            qlib_file = _latest_qlib_file()
            if qlib_file:
                files.append(qlib_file)
        return hashlib.sha256(str([(p.name,p.stat().st_mtime_ns) for p in files if p.exists()]+
                                   [os.getenv("RISK_NEON_CLI")]).encode()).hexdigest()
    key = signature()
    def run(future):
        try:
            result = _generate(account_path)
            output = root/(datetime.now(feed.SH).strftime("%Y%m%d-%H%M%S-%f")+".json")
            feed.write_json(output,dict(result,signature=key))
            future.set_result(result)
        except Exception:
            future.set_result(dict(status="error",message="复盘生成失败，请检查本地数据后重试"))
    with _ai_lock:
        future = _ai_jobs.get(root)
        if future and future.done():
            _ai_jobs.pop(root)
            if not refresh and future.result()["status"]=="error":
                return future.result()
            future = None
        if future is None:
            path = max(root.glob(day+"-*.json"),default=None)
            if path and not refresh:
                result = json.loads(path.read_text())
                # 有效报告当天复用。暂时失败后允许自动重试，避免整日锁在降级结果。
                age = datetime.now(feed.SH).timestamp()-path.stat().st_mtime
                retry = result.get("status")=="fallback" and os.getenv("RISK_NEON_CLI")=="1" and age>=900
                if result.pop("signature",None)==key and not retry:
                    return dict(result,history=_history(path))
            future = Future()
            _ai_jobs[root] = future
            threading.Thread(target=run,args=(future,),daemon=True).start()
    if wait:
        return future.result()
    return dict(status="running",message="正在复盘本地记录，仅将匿名汇总指标交给模型")


_qlib_lock = threading.Lock()
_qlib_jobs = {}


def qlib_lab(topk="5", n_drop="1", years="0", mode="reversal"):
    if str(years).strip() not in ("0", "1", "3", "5"):
        raise ValueError("周期仅支持 0（近20日）、1、3 或 5 年")
    years_int = int(str(years).strip())
    mode_str = str(mode or "reversal").strip().lower()
    if mode_str not in ("reversal", "momentum"):
        raise ValueError("策略模式仅支持 reversal（低乖离反转）或 momentum（追涨动量对照）")
    mode_label = "低乖离反转" if mode_str == "reversal" else "追涨动量对照"
    try:
        topk_int = int(str(topk).strip())
        drop_int = int(str(n_drop).strip())
    except ValueError:
        raise ValueError("TopK 与 Dropout 必须为整数") from None
    if topk_int < 3 or topk_int > 10 or drop_int < 1 or drop_int > 3 or drop_int >= topk_int:
        raise ValueError("参数范围：TopK 需在 3~10，Dropout 需在 1~3 且小于 TopK")

    folders = _market_files()
    if not folders:
        return dict(status="error", message="尚无本地日线缓存，请先生成每日推荐")
    folder = folders[-1]

    if __package__:
        from . import long_history, qlib_factors
    else:
        import long_history, qlib_factors

    # 行情补齐后重新计算缓存键，运行中的任务用固定参数去重。
    output = folder / f"qlib-lab-{mode_str}-{years_int}y-{topk_int}-{drop_int}"
    def cache_file():
        return _lab_path(folder,output,years_int)

    def progress(msg):
        with _qlib_lock:
            _qlib_jobs[output] = dict(status="running", message=msg)

    def run_job():
        try:
            target = cache_file()
            has_pit = years_int > 0 and long_history.compiled_pool_available(folder)
            if years_int == 0:
                histories, names = _load_history(folder)
                dates = sorted({b["date_ms"] for bars in histories.values() for b in bars})
                factor_report = qlib_factors.evaluate_factors(histories, dates, horizons=(5, 10), sample_days=20, mode=mode_str)
                factor_report["years"] = 0
                topk_report = qlib_factors.backtest_topk_dropout(
                    histories, names, dates, topk=topk_int, n_drop=drop_int, sample_days=20, initial_cash=100_000.0, mode=mode_str, clean_filter=True
                )
                univ = len(histories)
            else:
                gz_paths, names, calendar = long_history.prepare(folder, progress, historical=has_pit)
                target = cache_file()
                factor_report, topk_report = qlib_factors.evaluate_long_history(
                    gz_paths,
                    names,
                    calendar,
                    years=years_int,
                    topk=topk_int,
                    n_drop=drop_int,
                    initial_cash=100_000.0,
                    mode=mode_str,
                    clean_filter=True,
                    progress=progress,
                )
                univ = topk_report.get("universe") or len(names)

            warnings = [] if (years_int == 0 or has_pit) else [
                "含幸存者偏差：缺失已编译 PIT membership.json，长期体检仅含截止日存续股票"
            ]
            msg = f"已完成[{mode_label}]{'近20日' if years_int == 0 else f'近{years_int}年'} {univ} 只股票 · {factor_report['sample_days']} 个截面日的 RankIC 与 Top{topk_int}-Drop{drop_int} 体检"
            if warnings:
                msg = f"{msg} · 含幸存者偏差"
            payload = dict(
                status="ready",
                mode=mode_str,
                years=years_int,
                historical=has_pit,
                as_of=f"{folder.name[:4]}-{folder.name[4:6]}-{folder.name[6:]}",
                universe=univ,
                factor_report=factor_report,
                topk_report=topk_report,
                warnings=warnings,
                message=msg,
            )
            if target != cache_file():
                raise ValueError("行情已更新，请重新运行")
            feed.write_json(target, payload)
            with _qlib_lock:
                _qlib_jobs.pop(output, None)
        except Exception as exc:
            with _qlib_lock:
                _qlib_jobs[output] = dict(
                    status="error",
                    message=str(exc) if isinstance(exc, ValueError) else "Qlib 因子体检运行失败，请稍后重试",
                )

    with _qlib_lock:
        cached = cache_file()
        if cached.exists():
            return json.loads(cached.read_text(encoding="utf-8"))
        job = _qlib_jobs.get(output)
        if job:
            if job.get("status") == "error":
                _qlib_jobs.pop(output, None)
            return dict(job)
        _qlib_jobs[output] = dict(
            status="running",
            message=f"正在对 {folder.name}（{mode_label}·{'近20日' if years_int == 0 else f'近{years_int}年'}）计算 Alpha 因子 RankIC 与 Top{topk_int}-Dropout{drop_int} 回测...",
        )
        threading.Thread(target=run_job, daemon=True).start()
        return dict(_qlib_jobs[output])
