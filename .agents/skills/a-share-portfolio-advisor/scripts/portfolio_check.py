#!/usr/bin/env python3
"""A 股与场内 ETF 本地持仓体检及短线情绪扫描脚本（基于 hithink-finance CLI）。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SH_TZ = timezone(timedelta(hours=8))
DEFAULT_HOLDINGS = Path(__file__).resolve().parent.parent / "resources" / "holdings.json"


def run_cli(args: list[str]) -> Any:
    """安全调用 hithink-finance CLI 并解析 data 字段。"""
    proc = subprocess.run(
        ["hithink-finance", *args, "--format", "json"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    stdout = (proc.stdout or "").strip()
    if not stdout:
        raise RuntimeError((proc.stderr or "").strip() or f"CLI 未返回输出 (exit={proc.returncode})")
    payload = json.loads(stdout)
    if proc.returncode != 0 or not payload.get("ok"):
        err = payload.get("error") or {}
        raise RuntimeError(err.get("message") or payload.get("message") or "CLI 调用失败")
    return payload.get("data")


def is_etf(pos: dict[str, Any]) -> bool:
    if pos.get("type") == "etf":
        return True
    code = str(pos.get("thscode", "")).upper()
    if "." not in code:
        return False
    digits, exch = code.split(".", 1)
    return (exch == "SH" and digits.startswith("5")) or (
        exch == "SZ" and digits.startswith(("15", "16", "18"))
    )


def fmt_ts(ms: Any) -> str:
    if not ms:
        return "--"
    return datetime.fromtimestamp(float(ms) / 1000.0, SH_TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def calc_ma(closes: list[float], n: int) -> float | None:
    if len(closes) < n:
        return None
    return sum(closes[-n:]) / n


def fetch_position_metrics(
    pos: dict[str, Any],
    val_map: dict[str, Any],
    start_ms: int,
    end_ms: int,
) -> dict[str, Any]:
    code = pos["thscode"]
    etf = is_etf(pos)
    with ThreadPoolExecutor(max_workers=2) as pool:
        if etf:
            f_snap = pool.submit(run_cli, ["fund", "snapshot", "--thscode", code])
            f_hist = pool.submit(
                run_cli,
                ["fund", "history", "--thscode", code, "--start-ms", str(start_ms), "--end-ms", str(end_ms)],
            )
        else:
            f_snap = pool.submit(run_cli, ["market", "snapshot", "--thscodes", code])
            f_hist = pool.submit(
                run_cli,
                [
                    "market",
                    "history",
                    "--thscode",
                    code,
                    "--start-ms",
                    str(start_ms),
                    "--end-ms",
                    str(end_ms),
                    "--adjust",
                    "forward",
                ],
            )
        snap_data = f_snap.result() or {}
        hist_data = f_hist.result() or {}

    snap = (snap_data.get("item") or [{}])[0]
    bars = (hist_data.get("item") or [])[-60:]
    closes = [float(b["close_price"]) for b in bars]
    highs = [float(b["high_price"]) for b in bars]
    lows = [float(b["low_price"]) for b in bars]
    vols = [float(b.get("volume") or 0) for b in bars]

    shares = int(pos.get("shares") or 0)
    cost = float(pos.get("cost") or 0)
    last_p = float(snap["last_price"]) if snap.get("last_price") is not None else None
    prev_p = float(snap["prev_price"]) if snap.get("prev_price") is not None else None

    cost_val = shares * cost
    mkt_val = shares * last_p if last_p is not None else None
    total_pnl = (mkt_val - cost_val) if mkt_val is not None else None
    total_pnl_pct = (total_pnl / cost_val * 100) if (total_pnl is not None and cost_val > 0) else None
    day_pnl = shares * (last_p - prev_p) if (last_p is not None and prev_p is not None) else None
    avg_vol5 = sum(vols[-6:-1]) / 5 if len(vols) >= 6 else None
    vol_ratio = (float(snap.get("volume") or 0) / avg_vol5) if (avg_vol5 and avg_vol5 > 0) else None

    val = val_map.get(code, {})
    return {
        "thscode": code,
        "name": pos.get("name") or val.get("name") or code,
        "type": "etf" if etf else "a-share",
        "role": pos.get("role") or "",
        "note": pos.get("note") or "",
        "shares": shares,
        "available": pos.get("available"),
        "cost": cost,
        "cost_value": round(cost_val, 2),
        "last_price": last_p,
        "prev_price": prev_p,
        "open_price": snap.get("open_price"),
        "high_price": snap.get("high_price"),
        "low_price": snap.get("low_price"),
        "change_pct": snap.get("price_change_ratio_pct"),
        "turnover_yi": round(float(snap.get("turnover") or 0) / 1e8, 2),
        "market_value": round(mkt_val, 2) if mkt_val is not None else None,
        "total_pnl": round(total_pnl, 2) if total_pnl is not None else None,
        "total_pnl_pct": round(total_pnl_pct, 2) if total_pnl_pct is not None else None,
        "day_pnl": round(day_pnl, 2) if day_pnl is not None else None,
        "snapshot_time": fmt_ts(snap_data.get("timestamp")),
        "history_adjust": "forward",
        "ma5": calc_ma(closes, 5),
        "ma10": calc_ma(closes, 10),
        "ma20": calc_ma(closes, 20),
        "ma60": calc_ma(closes, 60),
        "low_20d": min(lows[-20:]) if len(lows) >= 20 else (min(lows) if lows else None),
        "high_20d": max(highs[-20:]) if len(highs) >= 20 else (max(highs) if highs else None),
        "low_60d": min(lows) if lows else None,
        "high_60d": max(highs) if highs else None,
        "vol_ratio_5d": round(vol_ratio, 2) if vol_ratio is not None else None,
        "pe_ttm": val.get("pe_ttm"),
        "pb_mrq": val.get("pb_mrq"),
    }


def fetch_market_sentiment() -> dict[str, Any]:
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_pool = pool.submit(run_cli, ["special", "limit-up-pool", "--size", "100"])
        f_ladder = pool.submit(run_cli, ["special", "limit-up-ladder"])
        pool_data = f_pool.result() or {}
        ladder_data = f_ladder.result() or {}

    items = pool_data.get("item") or []
    total_lu = (pool_data.get("pagination") or {}).get("total", len(items))
    first_board = sum(1 for x in items if int(x.get("continue_day_cnt") or 0) == 1)
    multi_board = sum(1 for x in items if int(x.get("continue_day_cnt") or 0) > 1)

    max_board = 0
    max_board_names: list[str] = []
    day_obj = (ladder_data.get("item") or [None])[0]
    if day_obj and day_obj.get("boards"):
        boards = day_obj["boards"]
        for key in ["seven_over", "six_board", "five_board", "four_board", "three_board", "two_board"]:
            arr = boards.get(key) or []
            if arr:
                max_board = max(int(x.get("board_num") or 0) for x in arr)
                max_board_names = [f"{x.get('name')}({x.get('board_num')}板)" for x in arr[:5]]
                break

    return {
        "limit_up_total": total_lu,
        "sampled_count": len(items),
        "first_board_in_sample": first_board,
        "multi_board_in_sample": multi_board,
        "ladder_date": day_obj.get("date") if day_obj else None,
        "max_board_height": max_board,
        "top_board_stocks": max_board_names,
        "timestamp": fmt_ts(pool_data.get("timestamp")),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="持仓实时体检与市场情绪扫描")
    parser.add_argument("--holdings", default=str(DEFAULT_HOLDINGS), help="持仓 JSON 文件路径")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args()

    holdings_path = Path(args.holdings).expanduser()
    cfg = json.loads(holdings_path.read_text(encoding="utf-8"))
    cash = float(cfg.get("cash") or 0)
    positions = cfg.get("positions") or []

    end_ms = int(time.time() * 1000)
    start_ms = end_ms - int(130 * 86400 * 1000)

    a_codes = [p["thscode"] for p in positions if not is_etf(p)]
    val_map: dict[str, Any] = {}
    if a_codes:
        try:
            vdata = run_cli(["valuation", "snapshot", "--thscodes", ",".join(a_codes)]) or {}
            val_map = {x["thscode"]: x for x in (vdata.get("item") or []) if x.get("thscode")}
        except Exception:
            val_map = {}

    with ThreadPoolExecutor(max_workers=min(6, max(2, len(positions) + 1))) as pool:
        f_sent = pool.submit(fetch_market_sentiment)
        f_pos = [
            pool.submit(fetch_position_metrics, p, val_map, start_ms, end_ms)
            for p in positions
        ]
        sentiment = f_sent.result()
        pos_results = [f.result() for f in f_pos]

    total_mkt = sum(p["market_value"] or 0 for p in pos_results)
    total_cost = sum(p["cost_value"] for p in pos_results)
    total_day_pnl = sum(p["day_pnl"] or 0 for p in pos_results)
    total_assets = total_mkt + cash
    total_pnl = total_mkt - total_cost
    total_pnl_pct = (total_pnl / total_cost * 100) if total_cost > 0 else 0.0
    cash_ratio = (cash / total_assets * 100) if total_assets > 0 else 0.0

    for p in pos_results:
        p["weight_pct"] = round((p["market_value"] or 0) / total_assets * 100, 2) if total_assets > 0 else 0.0

    report = {
        "checked_at": datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S %z"),
        "holdings_updated_at": cfg.get("updated_at"),
        "summary": {
            "total_assets": round(total_assets, 2),
            "total_market_value": round(total_mkt, 2),
            "total_cost": round(total_cost, 2),
            "cash": round(cash, 2),
            "cash_ratio_pct": round(cash_ratio, 2),
            "total_pnl": round(total_pnl, 2),
            "total_pnl_pct": round(total_pnl_pct, 2),
            "day_pnl": round(total_day_pnl, 2),
        },
        "sentiment": sentiment,
        "positions": pos_results,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    s = report["summary"]
    print(f"=== 持仓体检报告 ({report['checked_at']}，日线均线为前复权口径) ===")
    print(
        f"总资产: {s['total_assets']:.2f} | 市值: {s['total_market_value']:.2f} | "
        f"可用现金: {s['cash']:.2f} ({s['cash_ratio_pct']:.2f}%)"
    )
    print(
        f"累计浮盈: {s['total_pnl']:+.2f} ({s['total_pnl_pct']:+.2f}%) | "
        f"当日参考盈亏(按昨收): {s['day_pnl']:+.2f}"
    )
    print(
        f"短线情绪 ({sentiment['ladder_date']} / {sentiment['timestamp']}): "
        f"涨停总数 {sentiment['limit_up_total']} | 最高连板 {sentiment['max_board_height']}板 "
        f"({', '.join(sentiment['top_board_stocks']) or '无'})"
    )
    print("--- 持仓明细 ---")
    for p in pos_results:
        d = 3 if p["type"] == "etf" else 2
        ma5 = f"{p['ma5']:.{d}f}" if p["ma5"] is not None else "--"
        ma20 = f"{p['ma20']:.{d}f}" if p["ma20"] is not None else "--"
        ma60 = f"{p['ma60']:.{d}f}" if p["ma60"] is not None else "--"
        lo20 = f"{p['low_20d']:.{d}f}" if p["low_20d"] is not None else "--"
        hi20 = f"{p['high_20d']:.{d}f}" if p["high_20d"] is not None else "--"
        last_s = f"{p['last_price']:.{d}f}" if p["last_price"] is not None else "--"
        chg_s = f"{p['change_pct']:+.2f}%" if p["change_pct"] is not None else "--"
        print(
            f"- {p['name']} ({p['thscode']}) [{p['role']}] | 仓位 {p['weight_pct']:.1f}% | "
            f"持仓/可用: {p['shares']}/{p['available']} | 成本 {p['cost']:.3f} -> 现价 {last_s} ({chg_s}) | "
            f"浮盈 {p['total_pnl']:+.2f} ({p['total_pnl_pct']:+.2f}%) | 当日 {p['day_pnl']:+.2f} | "
            f"MA5={ma5} MA20={ma20} MA60={ma60} | 20日区间=[{lo20}, {hi20}] | 量比={p['vol_ratio_5d'] or '--'}x | "
            f"时间: {p['snapshot_time']}"
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"体检脚本执行失败: {exc}", file=sys.stderr)
        sys.exit(1)
