"""python3 -B -m dashboard.book_lab --day 20261218"""
import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
from collections import Counter
from . import book_extra, book_scan, book_signals, book_groups, pick_feed, strategy_lab, regime
from . import replay_engine as engine

CONTROLS = {
    '06a': '降频，每隔5个交易日才接收信号',
    '09a': '延长持有上限至60日，保留止损和目标，仅测持有期限',
    '09b': '持有期对照，仍持10日，与09a同样提前60日停止发信号',
    '12a': '20日下行半标准差不超过1.5%',
    '13a': '近20日单日最差收益高于−7%',
    '15a': '快速止损，止损幅度收紧为3%，目标不变',
    '16a': '以信号日20日均线加两倍标准差为目标，低于或等于入场价则放弃',
    '19a': '目标提高至3倍初始价格风险',
    '22a': '当日任一平仓亏损，暂停当日和随后两个交易日的信号',
}
RULES = dict(sorted({**book_signals.RULES, **book_extra.RULES, **CONTROLS}.items()))
BASE = '10a'
WINDOWS = [('full',0,0),('train',1,0),('oos',2,0),('stress',2,.001)]

# 中长线趋势/突破规则追踪出场独立对照档（固定经典参数，严禁网格寻优）
VALID_EXIT_MODES = ('fixed_10d', 'trailing_atr_ma')
TRAILING_RULES = frozenset({'00a', '00b', '02a', '19b'})
TRAILING_ATR_WINDOW = 20
TRAILING_ATR_MULT = 2.5
TRAILING_MA_FAST = 20
TRAILING_MA_SLOW = 50
TRAILING_NO_CAP_MULT = 100.0

# 纯量价代理口径标注（尤其针对原书含基本面要素的规则 00a–00c / 01a–01c）
PROXY_NOTE = book_signals.PROXY_NOTE
FUNDAMENTAL_PROXY_RULES = (
    book_signals.FUNDAMENTAL_PROXY_RULES | book_extra.FUNDAMENTAL_PROXY_RULES
)
RULE_META = {
    key: {
        'title': title,
        'proxy_note': PROXY_NOTE if key in FUNDAMENTAL_PROXY_RULES else None,
        'has_fundamental_gap': key in FUNDAMENTAL_PROXY_RULES,
        'supports_trailing_exit': key in TRAILING_RULES,
    }
    for key, title in RULES.items()
}


def _resolve_exit_mode(key, exit_mode):
    if exit_mode not in VALID_EXIT_MODES:
        raise ValueError(f"Unsupported exit_mode {exit_mode!r}; expected one of {VALID_EXIT_MODES}")
    if exit_mode == 'trailing_atr_ma' and key in TRAILING_RULES:
        return 'trailing_atr_ma'
    return 'fixed_10d'


def _lookup_rs(rs_scores, day_ms, day_str, code):
    """按交易日与股票代码读取当日截面 RS 百分位，缺失或非有限返回 None。"""
    if rs_scores is None:
        return None
    bucket = None
    if day_ms in rs_scores:
        bucket = rs_scores[day_ms]
    elif day_str is not None and day_str in rs_scores:
        bucket = rs_scores[day_str]
    if bucket is None or code not in bucket:
        return None
    val = bucket[code]
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _extract_ohlc_history(stock, day_ms, max_bars):
    """提取截至 day_ms（含）最多 max_bars 根有效 (high, low, close) 序列，严格无未来数据。"""
    if stock is None:
        return []
    local_idx = engine._locate_local_idx(stock, day_ms)
    if local_idx is None:
        return []
    raw_idx = stock.offset + local_idx
    start_idx = max(0, raw_idx + 1 - max_bars)
    out = []
    for idx in range(start_idx, raw_idx + 1):
        bar = stock.raw_bars[idx]
        if not isinstance(bar, dict):
            continue
        h = engine._to_finite_float(bar.get('high_price'))
        l = engine._to_finite_float(bar.get('low_price'))
        c = engine._to_finite_float(bar.get('close_price'))
        if h is not None and l is not None and c is not None and h > 0 and l > 0 and c > 0:
            out.append((h, l, c))
    return out


def _compute_atr(ohlc_hist, period=TRAILING_ATR_WINDOW):
    """基于截至当日的 (high, low, close) 序列计算 period 日简单 ATR。"""
    if len(ohlc_hist) < period + 1:
        return None
    window_bars = ohlc_hist[-(period + 1):]
    tr_sum = 0.0
    for i in range(1, period + 1):
        h, l, _ = window_bars[i]
        prev_c = window_bars[i - 1][2]
        tr_sum += max(h - l, abs(h - prev_c), abs(l - prev_c))
    return tr_sum / period


def _compute_ma_triplet(closes, period):
    """返回 (MA[t], MA[t-1], MA[t-2])，数据不足对应位置返回 None。"""
    n = len(closes)
    ma_t = sum(closes[-period:]) / period if n >= period else None
    ma_p1 = sum(closes[-period - 1:-1]) / period if n >= period + 1 else None
    ma_p2 = sum(closes[-period - 2:-2]) / period if n >= period + 2 else None
    return ma_t, ma_p1, ma_p2


def _breaks_rising_ma(close_price, closes, period):
    """判定当日收盘是否跌破上升中的均线（仅用 <= 当日数据）。"""
    ma_t, ma_p1, ma_p2 = _compute_ma_triplet(closes, period)
    if ma_t is None or ma_p1 is None:
        return False
    rising = (ma_t > ma_p1) or (ma_p2 is not None and ma_p1 > ma_p2)
    return bool(rising and close_price < ma_t)


def orders(key, rows, pool, day, *, exit_mode='fixed_10d', rs_scores=None, rs_min=None, day_str=None):
    effective_mode = _resolve_exit_mode(key, exit_mode)
    result = []
    for score, code, high, downside, worst, channel in rows:
        if (key == '12a' and downside > .015) or (key == '13a' and worst <= -.07):
            continue
        if rs_min is not None:
            rs_val = _lookup_rs(rs_scores, day, day_str, code)
            if rs_val is None or rs_val < float(rs_min):
                continue
        entry = round(high,2)+.01
        entry = round(entry,2)
        stop = round(entry*(.97 if key=='15a' else .94),2)
        if effective_mode == 'trailing_atr_ma':
            target = round(entry * TRAILING_NO_CAP_MULT, 2)
        else:
            target = round(channel if key=='16a' else entry*(1.18 if key=='19a' else 1.12),2)
        if target <= entry:
            continue
        result.append(dict(code=code,name=pool.at(day,code),score=score,entry=entry,
                           stop=stop,target=target,strategy=key,reason=RULES[key]))
    return result


def _step_trailing_day(
    account,
    *,
    day_idx,
    day_ms,
    day_str,
    day_year,
    date_strs,
    prepared_map,
    highest_close_map,
    no_cap_horizon,
):
    """ATR/均线追踪出场对照模式单日撮合（严格因果、T+1、无 10 日到期与 12% 止盈封顶）。"""
    if account.current_year is None:
        account.current_year = day_year
        account.year_start_equity = engine.INITIAL_CASH
        account.year_last_equity = engine.INITIAL_CASH
        account.year_trades = 0
    elif day_year != account.current_year:
        account._flush_year()
        account.current_year = day_year

    # 1. 开盘/盘中执行前一日待成交信号
    if account.pending_signals:
        current_equity = account.cash + sum(p.shares * p.last_close for p in account.positions.values())
        day_buys = 0
        risk_limits = engine.trade_guard.RiskLimits(
            max_single_position_pct=25.0,
            max_sector_positions=0,
            max_daily_buys=engine.DAILY_TOP_K,
            drawdown_scale_pct=15.0,
            drawdown_circuit_pct=25.0,
        )
        account.circuit.check_pre_buy(current_equity)
        for sig_idx, sig in account.pending_signals:
            if account.circuit.is_circuit_open:
                break
            code = sig['code']
            if code in account.positions:
                continue
            stock = prepared_map.get(code)
            if stock is None:
                continue
            bar = engine._extract_valid_bar(stock, day_ms)
            if bar is None:
                continue
            o, c, h, l, v = bar
            entry = float(sig['entry'])
            stop = float(sig['stop'])
            target = float(sig['target'])
            if not (entry > stop > 0 and target > entry):
                continue
            if o > entry or h < entry:
                continue
            prev_c = engine._extract_prev_close(stock, day_ms)
            sig_name = str(sig.get('name') or '')
            can_buy, _ = engine.trade_guard.check_open_execution(
                side='buy',
                open_price=o,
                volume=v,
                prev_close=prev_c,
                code=code,
                name=sig_name,
                list_date=account._list_date(code),
                trade_date=day_str,
            )
            if not can_buy:
                continue
            fill_entry = engine._round2(
                engine.trade_guard.apply_slippage(entry, 'buy', account.slippage_bps)
            )
            budget = min(account.cash, current_equity * engine.MAX_POSITION_WEIGHT)
            gate = engine.trade_guard.evaluate_pre_trade_risk(
                code=code,
                planned_amount=budget,
                total_equity=current_equity,
                peak_equity=account.circuit.risk_peak_equity,
                daily_buy_count=day_buys,
                limits=risk_limits,
            )
            if not gate['allowed']:
                continue
            budget *= min(gate['scale_factor'], account.circuit.position_scale_cap or 1.0)
            shares, buy_cost = engine._calc_buy_shares(
                budget,
                account.cash,
                fill_entry,
                account.extra_cost_rate,
                trade_date_ymd=day_str,
                code=code,
            )
            if shares <= 0:
                continue

            # 用信号日（入场前一日）截至收盘的 ATR20 初始化 2.5*ATR 止损（无未来数据）
            prev_local = engine._locate_local_idx(stock, day_ms)
            init_stop = engine._round2(stop)
            if prev_local is not None and prev_local > 0:
                prev_ms = int(stock.date_ms[prev_local - 1])
                hist_prev = _extract_ohlc_history(stock, prev_ms, TRAILING_ATR_WINDOW + 2)
                atr_prev = _compute_atr(hist_prev, TRAILING_ATR_WINDOW)
                if atr_prev is not None and atr_prev > 0:
                    cand_stop = engine._round2(fill_entry - TRAILING_ATR_MULT * atr_prev)
                    if 0 < cand_stop < fill_entry:
                        init_stop = cand_stop

            day_buys += 1
            account.circuit.record_buy()
            account.cash = engine._round2(account.cash - buy_cost)
            account.positions[code] = engine._Position(
                code=code,
                name=sig_name,
                strategy=str(sig['strategy']),
                reason=str(sig.get('reason') or ''),
                signal_date=date_strs[sig_idx],
                entry_date=day_str,
                entry_idx=day_idx,
                max_exit_idx=no_cap_horizon,
                entry=fill_entry,
                stop=init_stop,
                target=engine._round2(fill_entry * TRAILING_NO_CAP_MULT),
                shares=shares,
                buy_cost=buy_cost,
                last_close=c,
                partial_taken=False,
            )
            # 收盘后更新只升不降追踪止损（T+1，仅从次日开始生效）
            highest = max(fill_entry, c)
            hist_today = _extract_ohlc_history(stock, day_ms, TRAILING_ATR_WINDOW + 2)
            atr_today = _compute_atr(hist_today, TRAILING_ATR_WINDOW)
            if atr_today is not None and atr_today > 0:
                cand_stop = engine._round2(highest - TRAILING_ATR_MULT * atr_today)
                if cand_stop > account.positions[code].stop:
                    account.positions[code].stop = cand_stop
            highest_close_map[code] = highest
        account.pending_signals = []

    # 1.5 退市零回收核销
    account._writeoff_delisted(day_ms, day_str, prepared_map)

    # 2. 已有持仓（满足 T+1）退出判定：仅追踪止损与上升 MA20/MA50 跌破，无 10 日到期与 12% 封顶
    to_close = []
    hist_needed = max(TRAILING_ATR_WINDOW + 2, TRAILING_MA_SLOW + 3)
    for code, pos in account.positions.items():
        stock = prepared_map.get(code)
        bar = engine._extract_valid_bar(stock, day_ms) if stock is not None else None
        if bar is None:
            continue
        o, c, h, l, v = bar
        pos.last_close = c
        if pos.entry_idx >= day_idx:
            continue

        prev_c = engine._extract_prev_close(stock, day_ms)
        pos_name = account._day_name(day_ms, code, pos.name) or pos.name
        can_sell_open, _ = engine.trade_guard.check_open_execution(
            side='sell',
            open_price=o,
            volume=v,
            prev_close=prev_c,
            code=code,
            name=pos_name,
            list_date=account._list_date(code),
            trade_date=day_str,
        )
        if not can_sell_open:
            continue

        active_stop = pos.stop
        if o <= active_stop:
            to_close.append((code, o, 'gap_trailing_stop'))
            continue
        if l <= active_stop:
            to_close.append((code, active_stop, 'trailing_stop'))
            continue

        ohlc_hist = _extract_ohlc_history(stock, day_ms, hist_needed)
        closes_hist = [row[2] for row in ohlc_hist]
        if _breaks_rising_ma(c, closes_hist, TRAILING_MA_FAST):
            to_close.append((code, c, 'ma20_exit'))
            continue
        if _breaks_rising_ma(c, closes_hist, TRAILING_MA_SLOW):
            to_close.append((code, c, 'ma50_exit'))
            continue

        # 未离场：收盘后上移追踪止损位（只升不降，次日生效）
        prev_high = highest_close_map.get(code, max(pos.entry, c))
        new_high = max(prev_high, c)
        highest_close_map[code] = new_high
        atr_today = _compute_atr(ohlc_hist, TRAILING_ATR_WINDOW)
        if atr_today is not None and atr_today > 0:
            cand_stop = engine._round2(new_high - TRAILING_ATR_MULT * atr_today)
            if cand_stop > pos.stop:
                pos.stop = cand_stop

    for code, exit_price, exit_reason in to_close:
        pos = account.positions.pop(code, None)
        if pos is None:
            continue
        highest_close_map.pop(code, None)
        raw_exit_px = engine.trade_guard.apply_slippage(exit_price, 'sell', account.slippage_bps)
        exit_px = engine._round2(raw_exit_px)
        sell_notional = pos.shares * exit_px
        sell_fee = engine._sell_fee(sell_notional, trade_date_ymd=day_str, code=code) + engine._round2(
            sell_notional * account.extra_cost_rate
        )
        sell_net = engine._round2(sell_notional - sell_fee)
        account.cash = engine._round2(account.cash + sell_net)
        account.year_trades += 1
        trade_ret_pct = engine._round2((sell_net - pos.buy_cost) / pos.buy_cost * 100.0)
        account.closed_trades.append(
            {
                'code': pos.code,
                'name': pos.name,
                'strategy': pos.strategy,
                'signal_date': pos.signal_date,
                'entry_date': pos.entry_date,
                'exit_date': day_str,
                'entry': pos.entry,
                'stop': pos.stop,
                'target': None,
                'exit': exit_px,
                'shares': pos.shares,
                'fees': engine._round2(pos.buy_cost - pos.shares * pos.entry + sell_fee),
                'net_pnl': engine._round2(sell_net - pos.buy_cost),
                'exit_reason': exit_reason,
                'return_pct': trade_ret_pct,
                'reason': pos.reason,
            }
        )

    # 3. 收盘持仓盯市与组合最大回撤更新
    market_value = sum(p.shares * p.last_close for p in account.positions.values())
    equity = account.cash + market_value
    if equity > account.peak_equity:
        account.peak_equity = equity
    elif account.peak_equity > 0.0:
        dd_pct = (account.peak_equity - equity) / account.peak_equity * 100.0
        if dd_pct > account.max_drawdown_pct:
            account.max_drawdown_pct = dd_pct
    account.circuit.on_period_end(equity, has_holdings=bool(account.positions))
    account.year_last_equity = equity


def replay(
    key,
    dates,
    queues,
    pool,
    stocks,
    states,
    rate,
    only=None,
    *,
    exit_mode='fixed_10d',
    sig04_states=None,
    rs_scores=None,
    rs_min=None,
):
    effective_mode = _resolve_exit_mode(key, exit_mode)
    use_trailing = effective_mode == 'trailing_atr_ma'
    account = engine._Portfolio(key,extra_cost_rate=rate)
    labels = [pool.day_keys[d] for d in dates]
    horizon = 60 if key == '09a' else engine.HOLD_HORIZON_DAYS
    no_cap_horizon = len(dates) + 10_000
    source = BASE if key in CONTROLS else key
    nav, pause_until = [], -1
    highest_close_map = {}
    for i, ms in enumerate(dates):
        account.pending_signals = [(j,s) for j,s in account.pending_signals if pool.can_enter(ms,s['code'])]
        for code,pos in account.positions.items():
            pos.name = pool.at(ms,code) or pos.name
            if ms > pool.exits.get(code,ms):
                pos.last_close = 0
        before = len(account.closed_trades)
        if use_trailing:
            _step_trailing_day(
                account,
                day_idx=i,
                day_ms=ms,
                day_str=labels[i],
                day_year=int(labels[i][:4]),
                date_strs=labels,
                prepared_map=stocks,
                highest_close_map=highest_close_map,
                no_cap_horizon=no_cap_horizon,
            )
        else:
            account.step_day(day_idx=i,day_ms=ms,day_str=labels[i],day_year=int(labels[i][:4]),
                             date_strs=labels,prepared_map=stocks)
            if key == '09a':
                for pos in account.positions.values():
                    pos.max_exit_idx = pos.entry_idx-1+horizon
        nav.append(round(account.cash+sum(p.shares*p.last_close for p in account.positions.values()),2))
        if key == '22a' and any(t['net_pnl']<0 for t in account.closed_trades[before:]):
            pause_until = i+2
        if use_trailing:
            if i + 1 >= len(dates):
                continue
        elif i+(60 if key=="09b" else horizon) >= len(dates) or i <= pause_until or (key == '06a' and i%5):
            continue
        if only and states[labels[i]] != only:
            continue
        if not regime.is_sig04_entry_allowed(sig04_states, ms, labels[i]):
            continue
        account.queue_signals(
            i,
            orders(
                key,
                queues.get((ms,source),()),
                pool,
                ms,
                exit_mode=effective_mode,
                rs_scores=rs_scores,
                rs_min=rs_min,
                day_str=labels[i],
            ),
        )
    result = account.finalize(start_ms=dates[0])
    trades = result['trades']
    if not account.positions and abs(nav[-1]-engine.INITIAL_CASH-sum(t['net_pnl'] for t in trades)) > .01:
        raise ValueError('账目不平')
    meta = RULE_META.get(key, {})
    summary = dict(
        result['summary'],
        open_count=len(account.positions),
        groups=book_groups.group_trades(trades,states),
        exit_mode=effective_mode,
        proxy_note=meta.get('proxy_note'),
        has_fundamental_gap=bool(meta.get('has_fundamental_gap')),
        filters={
            'sig04_enabled': sig04_states is not None,
            'rs_min': float(rs_min) if rs_min is not None else None,
        },
    )
    return summary,dict(nav=nav,trades=trades,open_codes=list(account.positions))


def evaluate(row):
    passed, reason = strategy_lab.verdict(row['oos'],row['stress'])
    if any(row[w]['open_count'] for w,_,_ in WINDOWS):
        return False,'存在未平仓'
    return passed,reason


def run(day, ranking, *, exit_mode='fixed_10d', sig04_states=None, rs_scores=None, rs_min=None):
    if exit_mode not in VALID_EXIT_MODES:
        raise ValueError(f"Unsupported exit_mode {exit_mode!r}; expected one of {VALID_EXIT_MODES}")
    sources = [Path(m.__file__) for m in (book_extra,book_signals,book_groups,book_scan,engine,
               engine.trade_guard,strategy_lab,regime)] + [Path(__file__)]
    revision = hashlib.sha256(b''.join(p.read_bytes() for p in sources)).hexdigest()
    pool, periods, stocks, queues, states, breadth = book_scan.scan(day, ranking)
    root = pick_feed.CACHE/'book-lab'/day/ranking/revision
    root.mkdir(parents=True,exist_ok=True)
    dates = periods[0][1]
    report = dict(ranking=ranking,revision=revision,covered=len(stocks),exits=len(pool.extra),states=states,
                  breadth={pool.day_keys[d]:breadth[d] for d in dates},strategies={},
                  exit_mode=exit_mode,proxy_note=PROXY_NOTE,
                  trailing_params=dict(atr_window=TRAILING_ATR_WINDOW,atr_mult=TRAILING_ATR_MULT,
                                       ma_fast=TRAILING_MA_FAST,ma_slow=TRAILING_MA_SLOW),
                  filters=dict(sig04_enabled=sig04_states is not None,
                               rs_min=float(rs_min) if rs_min is not None else None),
                  periods={w:[pool.day_keys[d] for d in periods[i][1]] for w,i,_ in WINDOWS})
    print(Counter(states.values()),flush=True)
    for key,title in RULES.items():
        meta = RULE_META[key]
        effective_mode = _resolve_exit_mode(key, exit_mode)
        record = dict(
            title=title,
            base=BASE if key in CONTROLS else None,
            exit_mode=effective_mode,
            proxy_note=meta['proxy_note'],
            has_fundamental_gap=meta['has_fundamental_gap'],
            supports_trailing_exit=meta['supports_trailing_exit'],
        )
        for group in ('all',*book_groups.STATES):
            row, ledger = {}, {}
            for w,i,rate in WINDOWS:
                row[w],ledger[w] = replay(
                    key,
                    periods[i][1],
                    queues,
                    pool,
                    stocks,
                    states,
                    rate,
                    None if group=='all' else group,
                    exit_mode=exit_mode,
                    sig04_states=sig04_states,
                    rs_scores=rs_scores,
                    rs_min=rs_min,
                )
            row['passed'],row['reason'] = evaluate(row)
            record[group] = row
            with gzip.open(root/f'{key}-{group}.json.gz','wt',compresslevel=1) as out:
                json.dump(ledger,out,ensure_ascii=False)
        report['strategies'][key] = record
        print(key,[(g,record[g]['oos']['return_pct'],record[g]['passed'])
                   for g in ('all',*book_groups.STATES)],flush=True)
    if revision != hashlib.sha256(b''.join(p.read_bytes() for p in sources)).hexdigest():
        raise RuntimeError('规则已变更')
    pick_feed.write_json(root/'summary.json',report)
    pick_feed.write_json(root.parent/'latest.json',report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--day',default='20261218')
    parser.add_argument('--ranking',choices=('ratio','volume'),default='ratio')
    parser.add_argument('--exit-mode',choices=VALID_EXIT_MODES,default='fixed_10d')
    parser.add_argument('--rs-min',type=float,default=None)
    args = parser.parse_args()
    run(args.day,args.ranking,exit_mode=args.exit_mode,rs_min=args.rs_min)
