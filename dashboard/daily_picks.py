"""收盘后扫描并发布下一交易日的条件观察清单。"""
import fcntl
import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime

if __package__:
    from . import ai_book_advisor, review_store
    from . import pick_feed as feed, pick_graph, pick_sectors, pick_strategy, risk_explanation as neon
else:
    import ai_book_advisor, review_store
    import pick_feed as feed, pick_graph, pick_sectors, pick_strategy, risk_explanation as neon


def explain(items):
    """只传信号和公开量价比率、预设书名，不传持仓、笔记原文或价格。"""
    if not items or os.getenv("RISK_NEON_CLI") != "1":
        return
    tags = []
    for item in items:
        signals = ["放量突破平台" if item["strategy"]=="breakout" else "上升趋势缩量回踩"]
        signals.append("止损空间较宽" if item["stop"]/item["entry"] < .94 else "止损空间较窄")
        signals.extend(re.findall(r"(?:回撤[0-9.]+%|均量的[0-9.]+倍)",item["reason"]))
        signals.append("距触发位%.2f%%" % ((item["entry"]/item["price"]-1)*100))
        books = [e["book"] for e in item["graph"]["evidence"]
                 if e["book"] in pick_graph.BOOK_CATALOG.values()]
        tags.append([signals, books])
    prompt = ("不要使用工具，不读写文件。按以下列表顺序为每项写一句约四十字的中文观察提示，"
              "说明信号为何可能失效及如何确认。书名只供背景，不引用书名，不给数字、买卖指令、"
              "收益预测或承诺。只返回 JSON 对象，notes 为同长度字符串数组。"
              + json.dumps(tags, ensure_ascii=False))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = neon._build_neon_cli_command(prompt)
            cmd[cmd.index("--print-timeout")+1] = "90s"
            rc, text, _ = neon._default_neon_cli_runner(cmd, tmp, 95)
        if rc:
            return
        notes = neon._extract_cli_json_payload(text)["notes"]
        if not isinstance(notes,list) or len(notes) != len(items):
            return
        for item, note in zip(items,notes):
            if (isinstance(note,str) and 10 <= len(note) <= 160
                    and not re.search(r"[\d%《》<>]|保证|必涨|稳赚|收益|买|卖|下单",note)
                    and not any(p.search(note) for p in neon._FORBIDDEN_ACTION_PATTERNS)):
                item["model_note"] = note
    except Exception:
        return


def _scan_all_candidates(names, days, batches, report):
    candidates = []
    checked = missing = 0
    valid_days = {ms for _,ms in days}
    for codes, groups in batches:
        for code in codes:
            bars = groups.get(code) or []
            if (not pick_strategy.parse_history(bars) or bars[-1].get("date_ms") != days[-1][1]
                    or bars[-1]["volume"] <= 0
                    or any(b.get("date_ms") not in valid_days for b in bars)):
                missing += 1
                continue
            checked += 1
            result = pick_strategy.evaluate(code,names[code],bars)
            if result:
                candidates.append(result)
        report(checked=checked,missing=missing,qualified=len(candidates))
    candidates.sort(key=lambda r:(-r["score"],r["code"]))
    return candidates if checked >= .95*len(names) else []


def rank(names, days, batches, report):
    return _scan_all_candidates(names, days, batches, report)[:3]


def _extract_as_of_date(value):
    text = str(value or "").strip()
    match = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if match:
        return match.group(1)
    match = re.fullmatch(r"(\d{8})", text)
    if match:
        raw = match.group(1)
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return ""


def _with_as_of_date(payload):
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    if not out.get("as_of_date"):
        out["as_of_date"] = _extract_as_of_date(out.get("as_of"))
    return out


def empty():
    return dict(status="running",message="正在核对交易日历",as_of="",as_of_date="",universe=0,
                checked=0,missing=0,qualified=0,items=[],sectors=[],ai_selection={},
                quant_top5_control=[],ai_ab_control={})


def _stock_graph_terms(item):
    terms = []
    entry = float(item.get("entry") or 0)
    stop = float(item.get("stop") or 0)
    if entry > 0 and stop > 0:
        risk_ratio = (entry - stop) / entry
        if risk_ratio < 0.04:
            terms.extend(("止损", "纪律", "紧凑"))
        else:
            terms.extend(("仓位", "风险", "ATR", "回撤"))
    reason = str(item.get("reason") or "")
    vol_match = re.search(r"均量的([0-9.]+)倍", reason)
    if vol_match:
        vol_ratio = float(vol_match.group(1))
        if vol_ratio <= 0.6:
            terms.extend(("缩量", "支撑", "均线"))
        elif vol_ratio >= 1.8:
            terms.extend(("放量", "成交量", "突破"))
    dd_match = re.search(r"回撤([0-9.]+)%", reason)
    if dd_match and float(dd_match.group(1)) >= 6.0:
        terms.extend(("回调", "回抽", "反例", "破位"))
    if float(item.get("score") or 0) >= 88.0:
        terms.extend(("趋势", "第二阶段", "相对强度"))
    return tuple(dict.fromkeys(terms))


def generate(days, report, force=False, morning=False):
    day = days[-1][0]
    result_path = feed.CACHE/day/"report.json"
    feed.CACHE.mkdir(exist_ok=True)
    with (feed.CACHE/"scan.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        supplement = False
        if result_path.exists():
            saved = review_store.import_report(result_path)
        if result_path.exists() and not force:
            coverage = saved.get("coverage") or {}
            supplement = morning and not saved.get("coverage_retried") and (
                not coverage.get("mapped") or coverage.get("mapped") != coverage.get("expected")
                or coverage.get("valuations",0) < saved.get("qualified",0) or not coverage.get("hot")
            )
        if result_path.exists() and not force and not supplement:
            pending = [i for i in saved["items"] if not i.get("model_note") and i.get("graph")]
            if (os.getenv("RISK_NEON_CLI") == "1" and pending
                    and not saved.get("model_retried")):
                explain(pending)
                saved["model_retried"] = True
                review_store.save_report(result_path,saved)
            return _with_as_of_date(saved)
        result = empty()
        if supplement:
            result["coverage_retried"] = True
        def update(**kw):
            result.update(kw)
            report(**kw)
        names = feed.universe(day)
        as_of_date = datetime.strptime(day,"%Y%m%d").strftime("%Y-%m-%d")
        update(as_of=f"{as_of_date} 收盘",as_of_date=as_of_date,
               universe=len(names),message="正在分批核查沪深北前复权日线")
        # 即使个别股票停牌导致整批行情未缓存，也保存其余标的的收盘记录供跟踪。
        tracked = {r["item"]["code"] for r in review_store.records()}
        closing = {}
        def batches():
            for codes, groups in feed.stream(names,days):
                for code, rows in groups.items():
                    if rows and code in tracked:
                        closing[code] = rows
                yield codes,groups
        candidates = _scan_all_candidates(names,days,batches(),update)
        ranks = {}
        for item in candidates:
            strategy = item["strategy"]
            ranks[strategy] = ranks.get(strategy, 0) + 1
            item["strategy_rank"] = ranks[strategy]
        if result["checked"] < .95*len(names):
            return dict(result,status="error",message="最新日线覆盖不足 95%，暂停发布，请稍后重试")
        feed.write_json(result_path.parent/"close.json",dict(dates=[ms for _,ms in days],tracked=closing))
        update(message="正在分析行业板块强弱与估值热度")
        try:
            sector_data = pick_sectors.build_sector_snapshot(days)
        except Exception:
            sector_data = {"ranked_sectors": [], "stock_to_sector": {}}
        try:
            extra_signals = pick_sectors.fetch_extra_signals([c["code"] for c in candidates])
        except Exception:
            extra_signals = {}
        valuations = sum(s.get("pe_ttm") is not None and s.get("pb_mrq") is not None
                         for c in candidates for s in [extra_signals.get(c["code"], {})])
        result["coverage"] = dict(valuations=valuations, mapped=sector_data.get("mapped",0),
            expected=sector_data.get("expected",0), snapshot=datetime.now(feed.SH).strftime("%m-%d %H:%M"),
            hot=any(s.get("hot_checked") for s in extra_signals.values()))
        pool_items, sectors = pick_sectors.enrich_and_select(
            candidates,
            sector_data,
            extra_signals,
            max_items=12,
            max_per_sector=1,
        )
        update(message="正在核对策略出处与反例")
        seen_books = []
        for item in pool_items:
            item["model_note"] = ""
            try:
                graph = pick_graph.query_graph(
                    item["strategy"],
                    extra_terms=_stock_graph_terms(item),
                    prefer_exclude_books=seen_books,
                )
                item["graph"] = graph
                for ev in graph.get("evidence") or []:
                    book = ev.get("book")
                    if book and book not in seen_books:
                        seen_books.append(book)
            except Exception:
                item["graph"] = dict(mode="策略图暂不可用",books=0,evidence=[])
        update(message="正在用书本策略核对候选，最多保留 5 只")
        items, ai_selection = ai_book_advisor.review_and_select_picks(pool_items, max_items=5)
        ab_control = ai_book_advisor.build_ab_control_snapshot(pool_items, items, max_items=5)
        if not ai_selection.get("used_model"):
            update(message="正在生成条件解读")
            explain(items)
        incomplete = (result["missing"] or valuations < len(candidates) or
                      not sector_data.get("mapped") or sector_data.get("mapped") != sector_data.get("expected"))
        result.update(items=items,sectors=sectors,ai_selection=ai_selection,
                      quant_top5_control=ab_control["quant_top5_control"],
                      ai_ab_control=ab_control,
                      status="partial" if incomplete else "ready",
                      message="沪深北 A 股 · 量价使用收盘日线，估值和热榜使用生成时快照。缺失项不加分。")
        result = _with_as_of_date(result)
        review_store.save_report(result_path,result)
        return result


_lock = threading.Lock()
_state = {}
_period = None
_last = 0


def _worker(now, force=False):
    global _last
    def report(**kw):
        with _lock:
            _state.update(kw)
    try:
        result = generate(feed.calendar(now), report, force=force)
    except Exception as exc:
        print("每日选股失败",type(exc).__name__,file=sys.stderr)
        result = dict(status="error",message="无法获取完整交易数据，请核对同花顺登录和连接后重试",items=[])
    with _lock:
        _state.update(result)
        _last = time.monotonic()


def handle(params,refresh=False):
    global _period
    now = datetime.now(feed.SH)
    period = (now.date(),(now.hour,now.minute)>=(15,30))
    with _lock:
        retry = _state.get("status")=="error" and time.monotonic()-_last > (10 if refresh else 120)
        force_refresh = refresh and _period == period and time.monotonic() - _last > 10
        if _state.get("status")!="running" and (_period!=period or retry or force_refresh):
            _period = period
            _state.update(empty())
            threading.Thread(target=_worker,args=(now, force_refresh),daemon=True).start()
        return _with_as_of_date(dict(_state))


if __name__=="__main__":
    now = datetime.now(feed.SH)
    morning = "--morning" in sys.argv
    days = feed.calendar(now.replace(hour=9,minute=0) if morning else now)
    today = now.strftime("%Y%m%d")
    if morning and not any(x["date"]==today for x in feed.fetch("market","calendar")):
        print(json.dumps(dict(status="closed",message="今日休市"),ensure_ascii=False))
    elif "--today" in sys.argv and days[-1][0]!=today:
        print(json.dumps(dict(status="closed",message="今日无已完成交易日"),ensure_ascii=False))
    else:
        result = generate(days,lambda **kw:None,morning=morning)
        print(json.dumps(result,ensure_ascii=False))
        if morning and result.get("status")!="error":
            try:
                if __package__:
                    from . import review_api, sim_portfolio
                else:
                    import review_api, sim_portfolio
                review_api.ai(sim_portfolio.DEFAULT_ACCOUNT_PATH,wait=True)
            except Exception as exc:
                print("晨间复盘未完成",type(exc).__name__,file=sys.stderr)
