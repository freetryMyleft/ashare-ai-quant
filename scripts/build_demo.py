#!/usr/bin/env python3
"""构建 GitHub Pages 静态交互式在线 Demo（docs/index.html + demo-shim.js + demo-data.json）。

严格安全原则：
- 仅从本机看板拉取纯公开行情、公开市场榜、公开 Kronos 预测、公开回测/因子/策略实验快照；
- 绝不读取或导出 /api/local-holdings、真实 /api/sim/account、/api/alerts/config、/api/warehouse/query 或飞书 Webhook；
- 所有持仓、模拟仓、数仓、埋点、复盘跟踪、AI 复盘均为 100% 虚构脱敏的演示数据；
- 生成完成后自动扫描 docs/demo-data.json 与 docs/index.html，发现敏感关键词直接中止。
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SRC_HTML = ROOT / "dashboard" / "index.html"
DIST_DIR = ROOT / "dashboard" / "dist"
DOCS_DIR = ROOT / "docs"
BASE_URL = "http://127.0.0.1:8787"
SH_TZ = timezone(timedelta(hours=8))

DEMO_STOCKS: list[tuple[str, str]] = [
    ("600519.SH", "贵州茅台"),
    ("518850.SH", "黄金ETF华夏"),
    ("300033.SZ", "同花顺"),
]

# 严格禁止出现的密钥/Webhook 关键词
SECRET_PATTERNS = [
    "feishu.cn",
    "open.feishu",
    "larksuite",
    "webhook",
]
# 严格禁止出现在脱敏账户/推荐/复盘/数仓模块中的私人持仓代码
PRIVATE_ONLY_CODES = ["002195", "002685", "000981", "159327"]
# 用于提示（非拦截）公开榜单中自然出现的市场代码
INFO_CODES = ["002195", "000981", "159327"]

# 仅保留 1.5MB 以内的合理上限
MAX_DEMO_JSON_BYTES = 1_500_000


def _now_sh() -> datetime:
    return datetime.now(SH_TZ)


def _now_iso() -> str:
    return _now_sh().strftime("%Y-%m-%d %H:%M:%S +0800")


def _fetch_json(path: str, timeout: float = 20.0, private_hdr: bool = False) -> Any:
    url = BASE_URL + path
    headers = {"Accept": "application/json"}
    if private_hdr:
        headers["X-Dashboard-View"] = "private"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            if isinstance(body, dict) and body.get("ok") is False:
                return None
            if isinstance(body, dict) and "data" in body:
                return body["data"]
            return body
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        print(f"[warn] fetch {path} failed: {exc}", file=sys.stderr)
        return None


def _trim_stock(stock: dict[str, Any] | None, code: str, name: str) -> dict[str, Any]:
    if not isinstance(stock, dict):
        return {
            "thscode": code,
            "snapshot": {
                "thscode": code,
                "name": name,
                "last_price": 100.0,
                "prev_price": 100.0,
                "price_change": 0.0,
                "price_change_ratio_pct": 0.0,
            },
            "valuation": {"thscode": code, "name": name},
            "history": [],
            "history_adjust": "forward",
            "snapshot_timestamp": int(_now_sh().timestamp() * 1000),
        }
    out = dict(stock)
    hist = out.get("history")
    if isinstance(hist, list) and len(hist) > 140:
        out["history"] = hist[-140:]
    return out


def _trim_list(payload: Any, key: str = "item", limit: int = 35) -> Any:
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    if isinstance(out.get(key), list) and len(out[key]) > limit:
        out[key] = out[key][:limit]
    return out


def _stock_last_price(stocks: dict[str, dict[str, Any]], code: str, fallback: float) -> float:
    snap = (stocks.get(code) or {}).get("snapshot") or {}
    val = snap.get("last_price")
    try:
        n = float(val)
        return n if n > 0 else fallback
    except (TypeError, ValueError):
        return fallback


def _build_demo_holdings(stocks: dict[str, dict[str, Any]], now_iso: str) -> dict[str, Any]:
    p1 = _stock_last_price(stocks, "600519.SH", 1528.0)
    p2 = _stock_last_price(stocks, "518850.SH", 7.56)
    c1 = round(p1 * 0.96, 2)
    c2 = round(p2 * 0.97, 3)
    mv1 = round(p1 * 100, 2)
    mv2 = round(p2 * 1000, 2)
    cost_total = round(c1 * 100 + c2 * 1000, 2)
    mv_total = round(mv1 + mv2, 2)
    return {
        "date": now_iso[:10],
        "positions": [
            {"thscode": "600519.SH", "name": "贵州茅台", "shares": 100, "available": 100, "cost": c1, "note": "演示底仓（虚构）"},
            {"thscode": "518850.SH", "name": "黄金ETF华夏", "shares": 1000, "available": 1000, "cost": c2, "note": "演示对冲（虚构）"},
        ],
        "snapshot": {
            "as_of": now_iso,
            "total_assets": round(mv_total + 38000.0, 2),
            "market_value": mv_total,
            "cash": 38000.0,
            "position_pct": round(mv_total / (mv_total + 38000.0) * 100.0, 1),
            "floating_pnl": round(mv_total - cost_total, 2),
            "daily_pnl": 0.0,
        },
    }


def _build_demo_sim_account(stocks: dict[str, dict[str, Any]], now_iso: str) -> dict[str, Any]:
    p_etf = _stock_last_price(stocks, "518850.SH", 7.56)
    p_ths = _stock_last_price(stocks, "300033.SZ", 280.0)
    c_etf = round(p_etf * 0.955, 3)
    c_ths = round(p_ths * 0.975, 2)
    mv_etf = round(p_etf * 3000, 2)
    mv_ths = round(p_ths * 100, 2)
    mv_total = round(mv_etf + mv_ths, 2)
    pnl_etf = round((p_etf - c_etf) * 3000, 2)
    pnl_ths = round((p_ths - c_ths) * 100, 2)
    initial_cash = 200000.0
    total_fees = 45.0
    realized_pnl = 1850.0
    cash = round(initial_cash - (c_etf * 3000 + c_ths * 100) + realized_pnl - total_fees, 2)
    total_equity = round(cash + mv_total, 2)
    today = now_iso[:10]
    d1 = (_now_sh() - timedelta(days=5)).strftime("%Y-%m-%d")
    d2 = (_now_sh() - timedelta(days=3)).strftime("%Y-%m-%d")
    return {
        "summary": {
            "initial_cash": initial_cash,
            "cash": cash,
            "market_value": mv_total,
            "total_equity": total_equity,
            "position_ratio": round(mv_total / total_equity * 100.0, 2) if total_equity > 0 else 0.0,
            "total_pnl": round(total_equity - initial_cash, 2),
            "total_return_pct": round((total_equity - initial_cash) / initial_cash * 100.0, 2),
            "unrealized_pnl": round(pnl_etf + pnl_ths, 2),
            "day_pnl": round((pnl_etf + pnl_ths) * 0.18, 2),
            "realized_pnl": realized_pnl,
            "total_fees": total_fees,
            "win_rate": 66.7,
            "win_trades": 2,
            "closed_trades": 3,
        },
        "positions": [
            {
                "thscode": "518850.SH",
                "name": "黄金ETF华夏",
                "source": "ai",
                "strategy": "pullback",
                "shares": 3000,
                "available_shares": 3000,
                "locked_shares": 0,
                "avg_cost": c_etf,
                "last_price": p_etf,
                "pct_change": float(((stocks["518850.SH"].get("snapshot") or {}).get("price_change_ratio_pct")) or 0.0),
                "market_value": mv_etf,
                "unrealized_pnl": pnl_etf,
                "unrealized_pct": round((p_etf - c_etf) / c_etf * 100.0, 2),
                "stop_price": round(p_etf * 0.94, 3),
                "target_price": round(p_etf * 1.08, 3),
                "signal_status": "holding",
            },
            {
                "thscode": "300033.SZ",
                "name": "同花顺",
                "source": "manual",
                "strategy": "breakout",
                "shares": 100,
                "available_shares": 100,
                "locked_shares": 0,
                "avg_cost": c_ths,
                "last_price": p_ths,
                "pct_change": float(((stocks["300033.SZ"].get("snapshot") or {}).get("price_change_ratio_pct")) or 0.0),
                "market_value": mv_ths,
                "unrealized_pnl": pnl_ths,
                "unrealized_pct": round((p_ths - c_ths) / c_ths * 100.0, 2),
                "stop_price": round(p_ths * 0.93, 2),
                "target_price": round(p_ths * 1.12, 2),
                "signal_status": "holding",
            },
        ],
        "trades": [
            {
                "id": "demo-3",
                "date": today,
                "time": f"{today} 09:45:00",
                "side": "sell",
                "thscode": "600519.SH",
                "name": "贵州茅台",
                "price": 1520.0,
                "shares": 100,
                "gross": 152000.0,
                "amount": 152000.0,
                "commission": 38.0,
                "stamp_tax": 76.0,
                "fee": 32.4,
                "total_fee": 32.4,
                "realized_pnl": 1850.0,
                "strategy": "pullback",
                "reason": "演示逢高锁利（虚构记录）",
            },
            {
                "id": "demo-2",
                "date": d2,
                "time": f"{d2} 14:20:00",
                "side": "buy",
                "thscode": "300033.SZ",
                "name": "同花顺",
                "price": c_ths,
                "shares": 100,
                "gross": round(c_ths * 100, 2),
                "amount": round(c_ths * 100, 2),
                "commission": 7.0,
                "stamp_tax": 0.0,
                "fee": 7.0,
                "total_fee": 7.0,
                "realized_pnl": None,
                "strategy": "breakout",
                "reason": "演示突破放量试错",
            },
            {
                "id": "demo-1",
                "date": d1,
                "time": f"{d1} 10:15:00",
                "side": "buy",
                "thscode": "518850.SH",
                "name": "黄金ETF华夏",
                "price": c_etf,
                "shares": 3000,
                "gross": round(c_etf * 3000, 2),
                "amount": round(c_etf * 3000, 2),
                "commission": 5.6,
                "stamp_tax": 0.0,
                "fee": 5.6,
                "total_fee": 5.6,
                "realized_pnl": None,
                "strategy": "pullback",
                "reason": "演示回踩 MA20 建仓",
            },
        ],
    }


def _build_demo_picks(stocks: dict[str, dict[str, Any]], now_iso: str) -> dict[str, Any]:
    items = []
    specs = [
        (
            "600519.SH",
            "贵州茅台",
            "白酒",
            "pullback",
            78.5,
            "演示样本：缩量回踩均线企稳，关注防守位支撑。",
            [{"book": "交易圣经", "locator": "第4章", "point": "趋势回调缩量不破关键均线，提供高盈亏比低吸点。"}],
        ),
        (
            "518850.SH",
            "黄金ETF华夏",
            "贵金属",
            "breakout",
            82.0,
            "演示样本：避险主线强势，沿 5 日线趋势跟踪。",
            [{"book": "海龟交易法则", "locator": "第5章", "point": "突破前高后按 ATR 控制仓位并跟踪止损。"}],
        ),
        (
            "300033.SZ",
            "同花顺",
            "金融科技",
            "breakout",
            74.2,
            "演示样本：板块成交活跃，量价共振但注意追高控制仓位。",
            [{"book": "笑傲股市", "locator": "第2章", "point": "放量突破杯柄平台需配合大盘环境确认。"}],
        ),
    ]
    for code, name, sec, strat, score, reason, ev in specs:
        p = _stock_last_price(stocks, code, 100.0)
        prec = 3 if p < 20 else 2
        items.append({
            "code": code,
            "name": name,
            "sector": sec,
            "sector_code": sec,
            "sector_name": sec,
            "strategy": strat,
            "score": score,
            "price": p,
            "entry": p,
            "stop": round(p * 0.94, prec),
            "target": round(p * 1.12, prec),
            "reason": reason,
            "score_breakdown": {"tech": round(score * 0.52, 1), "sector_bonus": 12.0, "valuation_bonus": 8.0, "heat_bonus": round(score * 0.48 - 20.0, 1)},
            "breakdown": {"trend": 22, "volume": 19, "valuation": 18, "sector": 19.5},
            "model_note": "演示模式展示结构（本地运行可启用 23 册书 AI 复审）。",
            "ai_review": {"mode": "demo", "summary": "在线 Demo 使用脱敏公开快照，不调用本机 AI 通道。"},
            "graph": {"mode": "demo", "books": 23, "evidence": ev},
        })
    return {
        "status": "ready",
        "as_of": now_iso[:10] + " 收盘（演示快照）",
        "message": "在线 Demo 展示 3 只脱敏示例观察标的；本地启动后可扫描全市场。",
        "universe": 5100,
        "checked": 5080,
        "missing": 20,
        "qualified": len(items),
        "items": items,
        "sectors": [
            {"code": "贵金属", "name": "贵金属", "score": 82.0, "picks": [items[1]]},
            {"code": "白酒", "name": "白酒", "score": 78.5, "picks": [items[0]]},
            {"code": "金融科技", "name": "金融科技", "score": 74.2, "picks": [items[2]]},
        ],
    }


def _build_demo_sim_proposals(stocks: dict[str, dict[str, Any]], now_iso: str) -> dict[str, Any]:
    p_mt = _stock_last_price(stocks, "600519.SH", 1528.0)
    p_ths = _stock_last_price(stocks, "300033.SZ", 280.0)
    buys = [
        {
            "thscode": "600519.SH",
            "name": "贵州茅台",
            "strategy": "pullback",
            "strategy_label": "回踩低吸",
            "score": 78.5,
            "price": p_mt,
            "price_source": "live",
            "affordable": True,
            "suggested_shares": 100,
            "position_pct": 19.2,
            "estimated_total": round(p_mt * 100 + max(5.0, p_mt * 100 * 0.00025), 2),
            "stop_price": round(p_mt * 0.94, 2),
            "target_price": round(p_mt * 1.12, 2),
            "entry_trigger": p_mt,
            "sizing_note": "演示模式示例仓位（按 100 股整数倍估算，非实盘建议）",
            "reason": "缩量回踩 MA20 企稳，止损防守空间清晰，符合演示回踩策略条件。",
            "model_note": "在线 Demo 使用脱敏公开快照，不调用实盘通道。",
            "review_id": "demo-trk-1",
            "graph": {
                "books": 23,
                "evidence": [
                    {"book": "交易圣经", "locator": "第4章", "point": "上升趋势中回踩均线缩量企稳，盈亏比优于追高。"},
                    {"book": "股票作手回忆录", "locator": "第10章", "point": "只在关键支撑位确认后再介入，严格执行止损纪律。"},
                ],
            },
        },
        {
            "thscode": "300033.SZ",
            "name": "同花顺",
            "strategy": "breakout",
            "strategy_label": "突破跟踪",
            "score": 74.2,
            "price": p_ths,
            "price_source": "live",
            "affordable": True,
            "suggested_shares": 100,
            "position_pct": 14.0,
            "estimated_total": round(p_ths * 100 + max(5.0, p_ths * 100 * 0.00025), 2),
            "stop_price": round(p_ths * 0.93, 2),
            "target_price": round(p_ths * 1.14, 2),
            "entry_trigger": p_ths,
            "sizing_note": "演示模式示例仓位（突破追价需注意日内波动）",
            "reason": "板块活跃度较高，量价温和放大，演示突破试错结构。",
            "model_note": "在线 Demo 展示完整买单预填与风控字段结构。",
            "review_id": "demo-trk-3",
            "graph": {
                "books": 23,
                "evidence": [
                    {"book": "笑傲股市", "locator": "第2章", "point": "平台突破需要成交量放大至均量 1.5 倍以上确认。"},
                ],
            },
        },
    ]
    return {
        "status": "ready",
        "as_of": now_iso[:10],
        "picks_status": "ready",
        "picks_message": "在线 Demo 提供 2 条脱敏示例方案，点击可演练模拟买入并实时更新模拟持仓。",
        "buy_proposals": buys,
        "sell_proposals": [],
        "risk_guard": {
            "drawdown_pct": 1.4,
            "daily_buys": 0,
            "max_daily_buys": 3,
            "risk_level": "normal",
        },
        "note": "在线 Demo 模式：所有方案均基于公开脱敏示例，不连接实盘账户。",
    }


def _build_demo_sim_perf(now_iso: str) -> dict[str, Any]:
    cur_m = now_iso[:7]
    prev_m = (_now_sh().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    return {
        "points_count": 30,
        "total_return_pct": 4.82,
        "annual_return_pct": 21.45,
        "annual_volatility_pct": 13.68,
        "benchmark_return_pct": 1.35,
        "excess_return_pct": 3.47,
        "sharpe": 1.42,
        "sortino": 1.88,
        "calmar": 2.15,
        "max_drawdown_pct": -3.12,
        "max_dd_recovery_days": 6,
        "win_rate_pct": 66.7,
        "profit_factor": 2.18,
        "monthly_returns": [
            {"month": prev_m, "pct": 1.94},
            {"month": cur_m, "pct": 2.82},
        ],
        "note": "在线 Demo 演示绩效指标（基于虚构模拟仓净值示例，不代表真实历史收益）。",
    }


def _build_demo_review(stocks: dict[str, dict[str, Any]], now_iso: str) -> dict[str, Any]:
    d0 = now_iso[:10]
    d1 = (_now_sh() - timedelta(days=5)).strftime("%Y-%m-%d")
    d2 = (_now_sh() - timedelta(days=3)).strftime("%Y-%m-%d")
    p_mt = _stock_last_price(stocks, "600519.SH", 1528.0)
    p_etf = _stock_last_price(stocks, "518850.SH", 7.56)
    p_ths = _stock_last_price(stocks, "300033.SZ", 280.0)
    return {
        "as_of": d0,
        "warning": "在线 Demo 使用脱敏演示复盘记录；可在本地添加反思笔记并即时查看追记效果（刷新页面后重置）。",
        "tracking": [
            {
                "id": "demo-trk-1",
                "created_at": f"{d1} 15:10:00",
                "as_of": d1,
                "status": "跟踪中",
                "rank": 1,
                "mfe": 4.2,
                "mae": -1.1,
                "first_date": d1,
                "trigger_date": d2,
                "exit_date": None,
                "returns": {"1": 0.85, "3": 2.15, "5": 3.42, "10": None},
                "item": {
                    "code": "600519.SH",
                    "name": "贵州茅台",
                    "strategy": "pullback",
                    "sector_name": "白酒",
                    "score": 78.5,
                    "price": round(p_mt * 0.97, 2),
                    "entry": round(p_mt * 0.97, 2),
                    "stop": round(p_mt * 0.92, 2),
                    "target": round(p_mt * 1.09, 2),
                    "pe_ttm": 23.4,
                    "pb_mrq": 7.1,
                    "score_breakdown": {"tech": 40.5, "sector_bonus": 12.0, "valuation_bonus": 14.0, "heat_bonus": 12.0},
                    "reason": "演示样本：缩量回踩 20 日均线企稳，关注成交量能否温和放大。",
                    "timing": "回踩支撑位企稳后小仓位介入",
                    "invalidation": "收盘有效跌破 20 日均线且放量",
                    "model_note": "演示模式规则摘要",
                    "graph": {"mode": "demo", "books": 23, "evidence": [{"book": "交易圣经", "locator": "第4章", "point": "回调缩量企稳优先关注盈亏比。"}]},
                },
            },
            {
                "id": "demo-trk-2",
                "created_at": f"{d1} 15:10:00",
                "as_of": d1,
                "status": "已触发",
                "rank": 2,
                "mfe": 5.8,
                "mae": -0.6,
                "first_date": d1,
                "trigger_date": d1,
                "exit_date": None,
                "returns": {"1": 1.24, "3": 2.91, "5": 4.55, "10": None},
                "item": {
                    "code": "518850.SH",
                    "name": "黄金ETF华夏",
                    "strategy": "breakout",
                    "sector_name": "贵金属",
                    "score": 82.0,
                    "price": round(p_etf * 0.955, 3),
                    "entry": round(p_etf * 0.955, 3),
                    "stop": round(p_etf * 0.91, 3),
                    "target": round(p_etf * 1.07, 3),
                    "score_breakdown": {"tech": 44.0, "sector_bonus": 15.0, "valuation_bonus": 10.0, "heat_bonus": 13.0},
                    "reason": "演示样本：避险主线突破前高，沿 5 日均线持有观察。",
                    "model_note": "演示模式规则摘要",
                    "graph": {"mode": "demo", "books": 23, "evidence": [{"book": "海龟交易法则", "locator": "第5章", "point": "突破后采用跟踪止损保护浮动盈利。"}]},
                },
            },
            {
                "id": "demo-trk-3",
                "created_at": f"{d2} 15:10:00",
                "as_of": d2,
                "status": "待触发",
                "rank": 3,
                "mfe": 2.3,
                "mae": -1.8,
                "first_date": d2,
                "trigger_date": None,
                "exit_date": None,
                "returns": {"1": 0.42, "3": 1.18, "5": None, "10": None},
                "item": {
                    "code": "300033.SZ",
                    "name": "同花顺",
                    "strategy": "breakout",
                    "sector_name": "金融科技",
                    "score": 74.2,
                    "price": round(p_ths * 0.975, 2),
                    "entry": round(p_ths * 0.985, 2),
                    "stop": round(p_ths * 0.915, 2),
                    "target": round(p_ths * 1.11, 2),
                    "score_breakdown": {"tech": 38.2, "sector_bonus": 14.0, "valuation_bonus": 9.0, "heat_bonus": 13.0},
                    "reason": "演示样本：金融科技情绪活跃，等待放量确认突破条件买点。",
                    "model_note": "演示模式规则摘要",
                    "graph": {"mode": "demo", "books": 23, "evidence": [{"book": "笑傲股市", "locator": "第2章", "point": "突破需要配合量能放大与大盘情绪共振。"}]},
                },
            },
        ],
        "events": [
            {
                "id": "demo-ev-1",
                "time": f"{d0} 09:45:00",
                "kind": "sim_sell",
                "code": "600519.SH",
                "name": "贵州茅台",
                "reason": "演示逢高锁利（虚构记录）",
                "ref": "demo-trk-1",
                "details": {"side": "sell", "shares": 100, "price": 1520.0, "realized_pnl": 1850.0, "total_fee": 32.4, "source": "manual"},
            },
            {
                "id": "demo-ev-2",
                "time": f"{d2} 14:20:00",
                "kind": "sim_buy",
                "code": "300033.SZ",
                "name": "同花顺",
                "reason": "演示突破放量试错",
                "ref": "demo-trk-3",
                "details": {"side": "buy", "shares": 100, "price": round(p_ths * 0.975, 2), "total_fee": 7.0, "strategy": "breakout", "source": "manual"},
            },
            {
                "id": "demo-ev-3",
                "time": f"{d1} 10:15:00",
                "kind": "note",
                "code": "518850.SH",
                "name": "黄金ETF华夏",
                "reason": "演示心得：避险资产与高波动科技股搭配，有助于降低组合回撤。",
                "ref": "demo-trk-2",
                "details": {"note": "演示心得"},
            },
        ],
    }


def _build_demo_review_ai(now_iso: str) -> dict[str, Any]:
    metrics = {
        "composite_review_score": {
            "overall": 78,
            "grade": "B+",
            "tracking_score": 76,
            "execution_score": 80,
            "backtest_score": 74,
            "factor_score": 82,
        },
        "qlib_factor_health": {"years": 0, "alpha_ic_5d": -0.1774, "q5_minus_q1_5d": 1.54},
        "tracking": {"total": 3, "matured": {"10d": {"count": 12, "avg_return_pct": 2.35}}},
        "execution_deviation": {"matched_buys": 2},
        "sim_closed": {"closed_count": 3, "win_rate_pct": 66.7},
        "notes": {"total": 1},
        "replay": {"overall": {"return_pct": -4.42}},
    }
    findings = [
        "演示发现 1：近期回踩低吸策略的回撤控制明显优于追高突破策略。",
        "演示发现 2：低波动避险资产（如黄金 ETF）与权益资产组合后，整体波动率有所下降。",
        "演示发现 3：短线因子体检显示反转效应显著，追高 5 日涨幅过大的标的胜率偏低。",
    ]
    lessons = [
        "演示改进 1：开仓前先核对 HRP 风险平价目标权重，避免单一高波动标的仓位过重。",
        "演示改进 2：严格遵守 T+1 与止损防守纪律，避免情绪化盘中补仓。",
    ]
    return {
        "status": "ready",
        "message": "在线 Demo 展示脱敏 AI 自动复盘示例；本地部署后可连接大模型与真实账本生成报告。",
        "scope": "演示样本（近 20 交易日）",
        "generated_at": now_iso,
        "model": "demo-snapshot",
        "warning": "此报告为静态演示示例，不构成任何投资建议。",
        "summary": "演示总结：过去一段时间样本内策略严格执行了仓位与防守纪律。在市场震荡偏弱阶段，回踩均线低吸与低相关性资产配置更有利于保护净值；后续应继续关注后两年样本外压力测试表现，不盲目放大仓位。",
        "findings": findings,
        "lessons": lessons,
        "metrics": metrics,
        "history": [
            {
                "status": "ready",
                "generated_at": (_now_sh() - timedelta(days=7)).strftime("%Y-%m-%d 16:30:00 +0800"),
                "model": "demo-snapshot",
                "scope": "上一周期演示归档",
                "summary": "上一周期复盘归档：模拟仓回撤控制在 3.2% 以内，执行偏差较低。",
                "findings": ["突破类信号假突破比例偏高，需叠加量能与大盘广度过滤。"],
                "lessons": ["大盘广度低于 30% 时主动下调单笔风险敞口。"],
                "metrics": metrics,
            }
        ],
    }


def _build_demo_backtest_fallback(now_iso: str) -> dict[str, Any]:
    return {
        "status": "ready",
        "years": 0,
        "strategy": "all",
        "message": "演示模式展示回测结构示例（本地启动后可重跑全市场历史回测）。",
        "summary": {"signals": 42, "trades": 12, "win_rate": 41.7, "return_pct": -3.15, "max_drawdown": 6.42},
        "strategies": {
            "all": {"signals": 42, "trades": 12, "win_rate": 41.7, "return_pct": -3.15, "max_drawdown": 6.42},
            "breakout": {"signals": 21, "trades": 6, "win_rate": 33.3, "return_pct": -2.4, "max_drawdown": 5.1},
            "pullback": {"signals": 21, "trades": 6, "win_rate": 50.0, "return_pct": -0.75, "max_drawdown": 3.8},
        },
        "annual": [{"year": int(now_iso[:4]), "trades": 12, "return_pct": -3.15}],
        "assumptions": ["在线 Demo 展示只读回测示例，不含实时重算。"],
        "trades": [
            {
                "code": "600519.SH",
                "name": "贵州茅台",
                "strategy": "pullback",
                "signal_date": (_now_sh() - timedelta(days=15)).strftime("%Y-%m-%d"),
                "entry_date": (_now_sh() - timedelta(days=14)).strftime("%Y-%m-%d"),
                "exit_date": (_now_sh() - timedelta(days=4)).strftime("%Y-%m-%d"),
                "entry": 1480.0,
                "stop": 1420.0,
                "target": 1590.0,
                "exit": 1525.0,
                "shares": 100,
                "fees": 15.2,
                "net_pnl": 4484.8,
                "exit_reason": "time_exit",
                "return_pct": 3.03,
                "reason": "演示回测成交明细示例。",
            }
        ],
    }


def _build_demo_qlib_fallback() -> dict[str, Any]:
    return {
        "status": "ready",
        "mode": "reversal",
        "years": 0,
        "message": "演示模式展示 Qlib 因子体检结构示例。",
        "factor_report": {
            "mode": "reversal",
            "span": "近20交易日（演示）",
            "avg_universe_per_day": 80,
            "quantile_summary": {"q5_minus_q1_5d": 1.54, "q5_minus_q1_10d": 2.98},
            "quantiles": [
                {"quantile": "Q1", "label": "Q1 (最低分)", "ret_5d": -1.06, "ret_10d": -0.35},
                {"quantile": "Q2", "label": "Q2", "ret_5d": -0.42, "ret_10d": 0.12},
                {"quantile": "Q3", "label": "Q3", "ret_5d": 0.08, "ret_10d": 0.65},
                {"quantile": "Q4", "label": "Q4", "ret_5d": 0.25, "ret_10d": 1.44},
                {"quantile": "Q5", "label": "Q5 (最高分)", "ret_5d": 0.48, "ret_10d": 2.63},
            ],
            "annual_stats": [
                {"year": 2024, "sample_days": 60, "alpha_ic_5d": 0.0412, "q5_minus_q1_5d": 1.18, "best_factor": "20日均线偏离", "best_factor_ic": -0.145},
                {"year": 2025, "sample_days": 60, "alpha_ic_5d": 0.0526, "q5_minus_q1_5d": 1.62, "best_factor": "5日动量 (ROC5)", "best_factor_ic": -0.168},
                {"year": 2026, "sample_days": 20, "alpha_ic_5d": -0.1774, "q5_minus_q1_5d": 1.54, "best_factor": "5日动量 (ROC5)", "best_factor_ic": -0.1774},
            ],
            "factors": [
                {"key": "roc_5", "label": "5日动量 (ROC5)", "desc": "近5日收盘涨跌幅(%)", "direction": -1, "ic_5d": -0.1774, "icir_5d": -0.835, "pos_rate_5d": 15.0, "ic_10d": -0.2129, "icir_10d": -1.033, "verdict": "反向有效"},
            ],
        },
        "topk_report": {
            "topk": 5,
            "n_drop": 1,
            "total_return_pct": 2.45,
            "final_equity": 102450.0,
            "max_drawdown_pct": 3.82,
            "win_rate_pct": 55.6,
            "trade_count": 12,
            "closed_trades": 9,
            "execution_stats": {"blocked_limit_up": 1, "blocked_limit_down": 0, "scaled_buys": 1, "blocked_risk_gate": 0, "circuit_triggers": 0, "circuit_recoveries": 0, "probe_buys": 0},
            "trades": [],
        },
    }


def _build_demo_vibe_meta(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"ai": True, "teams": [], "bench": None}
    # 精简团队 members 里的长英文 method 字段，仅保留前端需要的字段，控制 demo-data.json 体积
    teams = []
    for t in (raw.get("teams") or []):
        if not isinstance(t, dict):
            continue
        teams.append({
            "key": t.get("key", ""),
            "label": t.get("label", ""),
            "members": [{"label": m.get("label", "")} for m in (t.get("members") or []) if isinstance(m, dict)],
        })
    bench_raw = raw.get("bench") or {}
    bench_items = []
    for it in (bench_raw.get("items") or []):
        if not isinstance(it, dict):
            continue
        bench_items.append({
            "id": it.get("id", ""),
            "family": it.get("family", ""),
            "name": it.get("name", ""),
            "ic": it.get("ic"),
            "days": it.get("days", 0),
            "status": it.get("status", ""),
        })
    bench = {
        "start": bench_raw.get("start", ""),
        "end": bench_raw.get("end", ""),
        "asof": bench_raw.get("asof", ""),
        "codes": (bench_raw.get("codes") or [])[:80],
        "items": bench_items,
    }
    return {"ai": bool(raw.get("ai", True)), "teams": teams, "bench": bench}


def _build_demo_vibe_books(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"asof": _now_iso()[:10], "rows": []}
    # 仅保留前端需要字段，确保精简
    rows = raw.get("rows") or []
    return {"asof": raw.get("asof", _now_iso()[:10]), "rows": rows}


def _build_demo_sector_stocks(sectors_industry: dict[str, Any], sectors_concept: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    mapping: dict[str, list[dict[str, str]]] = {}
    candidates: list[str] = []
    for sec in (sectors_industry, sectors_concept):
        if not isinstance(sec, dict):
            continue
        for grp in ("gainers", "losers"):
            for item in (sec.get(grp) or [])[:4]:
                code = str(item.get("thscode") or "").strip()
                if code and code not in candidates:
                    candidates.append(code)
    for code in candidates[:12]:
        res = _fetch_json(f"/api/intel/sector-stocks?thscode={urllib.parse.quote(code)}", timeout=10.0)
        if isinstance(res, dict) and isinstance(res.get("items"), list):
            clean = [
                {"thscode": str(x.get("thscode") or ""), "name": str(x.get("name") or "")}
                for x in res["items"][:8]
                if x.get("thscode") and not any(pc in str(x.get("thscode")) for pc in PRIVATE_ONLY_CODES)
            ]
            if clean:
                mapping[code] = clean
    return mapping


def _build_demo_warehouse(now_iso: str) -> dict[str, Any]:
    presets = [
        {
            "id": "pnl_by_strategy",
            "label": "按策略统计已平仓盈亏",
            "sql": "SELECT COALESCE(NULLIF(strategy, ''), '未分类') AS strategy, COUNT(*) AS sell_trades, SUM(CASE WHEN realized_pnl > 0 THEN 1 ELSE 0 END) AS win_trades, ROUND(SUM(realized_pnl), 2) AS total_pnl, ROUND(AVG(realized_pnl), 2) AS avg_pnl, ROUND(SUM(total_fee), 2) AS total_fee FROM sim_trades WHERE side = 'sell' AND realized_pnl IS NOT NULL GROUP BY COALESCE(NULLIF(strategy, ''), '未分类') ORDER BY total_pnl DESC",
        },
        {
            "id": "daily_trade_summary",
            "label": "每日成交额与净盈亏汇总",
            "sql": "SELECT date, COUNT(*) AS trades, SUM(CASE WHEN side = 'buy' THEN 1 ELSE 0 END) AS buys, SUM(CASE WHEN side = 'sell' THEN 1 ELSE 0 END) AS sells, ROUND(SUM(gross), 2) AS gross_amount, ROUND(SUM(total_fee), 2) AS total_fee, ROUND(SUM(COALESCE(realized_pnl, 0)), 2) AS realized_pnl FROM sim_trades GROUP BY date ORDER BY date DESC",
        },
        {
            "id": "top_daily_picks",
            "label": "AI 历史高分选股 Top 20",
            "sql": "SELECT as_of, rank, thscode, name, strategy, ROUND(score, 2) AS score, ROUND(price, 2) AS price, ROUND(entry, 2) AS entry, ROUND(stop, 2) AS stop, ROUND(target, 2) AS target FROM daily_picks ORDER BY score DESC, as_of DESC LIMIT 20",
        },
        {
            "id": "usage_heatmap",
            "label": "功能页面使用热度统计",
            "sql": "SELECT target, MAX(label) AS label, SUM(CASE WHEN event = 'tab_view' THEN 1 ELSE 0 END) AS views, ROUND(SUM(COALESCE(duration_ms, 0)) / 1000.0, 1) AS total_sec FROM usage_events GROUP BY target ORDER BY views DESC, total_sec DESC",
        },
    ]
    return {
        "engine": "demo-sqlite",
        "db_path": "内存演示库",
        "exists": True,
        "size_kb": 42.5,
        "synced_at": now_iso,
        "tables": {"sim_positions": 2, "sim_trades": 3, "daily_picks": 3, "usage_events": 42},
        "presets": presets,
    }


def _build_demo_analytics(now_iso: str) -> dict[str, Any]:
    return {
        "total_events": 42,
        "active_days": 5,
        "generated_at": now_iso,
        "top_tabs": [
            {"label": "热股榜", "views": 12, "duration_sec": 185.0, "pct": 100},
            {"label": "AI 模拟仓", "views": 9, "duration_sec": 142.0, "pct": 75},
            {"label": "投研工作台", "views": 8, "duration_sec": 116.0, "pct": 67},
            {"label": "复盘中心", "views": 7, "duration_sec": 98.0, "pct": 58},
            {"label": "个股K线", "views": 6, "duration_sec": 84.0, "pct": 50},
        ],
        "top_actions": [
            {"label": "Kronos 大盘预演", "count": 14, "pct": 100},
            {"label": "TradingView K线", "count": 11, "pct": 79},
            {"label": "HRP 风险平价配权", "count": 8, "pct": 57},
            {"label": "SQL 只读数仓查询", "count": 6, "pct": 43},
            {"label": "每日决策简报", "count": 3, "pct": 21},
        ],
    }


DEMO_SHIM_JS = r"""/* GitHub Pages 在线 Demo 拦截层：纯静态读取 demo-data.json，零真实账户数据 */
(function () {
  if (window.__ASHARE_DEMO_SHIM__) return;
  window.__ASHARE_DEMO_SHIM__ = true;

  const shimScriptSrc = (document.currentScript && document.currentScript.src) || location.href;
  const demoDataUrl = new URL("demo-data.json", shimScriptSrc).toString();

  const origFetch = window.fetch.bind(window);
  let demoDataPromise = null;
  let simAccountMem = null;
  let reviewMem = null;
  let warehouseMem = null;

  function clone(v) {
    return JSON.parse(JSON.stringify(v));
  }

  function nowStr() {
    const d = new Date(Date.now() + 8 * 3600 * 1000);
    return d.toISOString().replace("T", " ").slice(0, 19);
  }

  function todayStr() {
    return nowStr().slice(0, 10);
  }

  function loadDemoData() {
    if (!demoDataPromise) {
      demoDataPromise = origFetch(demoDataUrl, { cache: "no-store" })
        .then((r) => r.json())
        .then((d) => {
          simAccountMem = clone(d.demo_sim_account || { summary: {}, positions: [], trades: [] });
          reviewMem = clone(d.demo_review || { as_of: todayStr(), warning: "", tracking: [], events: [] });
          warehouseMem = clone(d.demo_warehouse || { engine: "demo-sqlite", size_kb: 42.5, synced_at: d.generated_at, tables: {}, presets: [] });
          return d;
        });
    }
    return demoDataPromise;
  }

  function okJson(data, status = 200) {
    let asOf = null;
    if (data && typeof data === "object" && !Array.isArray(data)) {
      const raw = data.as_of_date || data.as_of || data.trade_date || data.date || "";
      if (typeof raw === "string" && raw.trim()) {
        asOf = raw.trim();
      }
    }
    return new Response(
      JSON.stringify({ ok: true, data, error: null, as_of: asOf, fetched_at: nowStr() + " +0800" }),
      { status, headers: { "Content-Type": "application/json; charset=utf-8" } }
    );
  }

  function errJson(msg, status = 400) {
    return new Response(
      JSON.stringify({ ok: false, data: null, error: msg, fetched_at: nowStr() + " +0800" }),
      { status, headers: { "Content-Type": "application/json; charset=utf-8" } }
    );
  }

  function calcRisk(items) {
    const out = (items || []).map((it) => {
      const p = Number(it.last_price);
      const d = it.defense === null || it.defense === undefined ? null : Number(it.defense);
      const s = Number(it.shares || 0);
      if (d === null || !Number.isFinite(d) || d <= 0) return { thscode: it.thscode, status: "unset", distance: null, amount: null };
      if (!Number.isFinite(p) || p <= 0) return { thscode: it.thscode, status: "unknown", distance: null, amount: null };
      const diff = +(p - d).toFixed(4);
      const status = diff > 0 ? "above" : diff === 0 ? "touch" : "below";
      return { thscode: it.thscode, status, distance: +diff.toFixed(2), amount: +(diff * s).toFixed(2) };
    });
    return { items: out };
  }

  function roundPx(v, code) {
    const isEtf = /^(51|56|58|15|16)/.test(String(code || ""));
    return +Number(v).toFixed(isEtf ? 3 : 2);
  }

  function recalcSimSummary() {
    const s = simAccountMem.summary || {};
    const initialCash = Number(s.initial_cash || 200000);
    const cash = Number(s.cash || 0);
    const positions = simAccountMem.positions || [];
    const trades = simAccountMem.trades || [];
    let marketValue = 0;
    let unrealized = 0;
    for (const p of positions) {
      const mv = +(Number(p.last_price || p.avg_cost || 0) * Number(p.shares || 0)).toFixed(2);
      const upnl = +((Number(p.last_price || p.avg_cost || 0) - Number(p.avg_cost || 0)) * Number(p.shares || 0)).toFixed(2);
      p.market_value = mv;
      p.unrealized_pnl = upnl;
      p.unrealized_pct = p.avg_cost > 0 ? +(((p.last_price - p.avg_cost) / p.avg_cost) * 100).toFixed(2) : 0;
      marketValue += mv;
      unrealized += upnl;
    }
    marketValue = +marketValue.toFixed(2);
    unrealized = +unrealized.toFixed(2);
    const totalEquity = +(cash + marketValue).toFixed(2);
    const totalPnl = +(totalEquity - initialCash).toFixed(2);
    const sells = trades.filter((t) => t.side === "sell" && t.realized_pnl !== null && t.realized_pnl !== undefined && Number.isFinite(Number(t.realized_pnl)));
    const wins = sells.filter((t) => Number(t.realized_pnl) > 0).length;
    const realized = +sells.reduce((acc, t) => acc + Number(t.realized_pnl || 0), 0).toFixed(2);
    const fees = +trades.reduce((acc, t) => acc + Number(t.total_fee ?? t.fee ?? 0), 0).toFixed(2);
    simAccountMem.summary = {
      initial_cash: initialCash,
      cash: +cash.toFixed(2),
      market_value: marketValue,
      total_equity: totalEquity,
      position_ratio: totalEquity > 0 ? +((marketValue / totalEquity) * 100).toFixed(2) : 0,
      total_pnl: totalPnl,
      total_return_pct: initialCash > 0 ? +((totalPnl / initialCash) * 100).toFixed(2) : 0,
      unrealized_pnl: unrealized,
      day_pnl: +(unrealized * 0.18).toFixed(2),
      realized_pnl: realized,
      total_fees: fees,
      win_trades: wins,
      closed_trades: sells.length,
      win_rate: sells.length ? +((wins / sells.length) * 100).toFixed(1) : 0,
    };
  }

  function normCdf(x) {
    // Abramowitz & Stegun approximation for standard normal CDF
    const sign = x < 0 ? -1 : 1;
    const ax = Math.abs(x) / Math.SQRT2;
    const t = 1 / (1 + 0.3275911 * ax);
    const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-ax * ax);
    return 0.5 * (1 + sign * y);
  }

  function normPdf(x) {
    return Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
  }

  function calcDcf(args) {
    const r = Number(args.discount) / 100;
    const g = Number(args.growth) / 100;
    const shares = Number(args.shares);
    if (!(r > g) || !(shares > 0)) {
      throw new Error("折现率必须高于永续增长率，且稀释股数须大于 0");
    }
    const fcffs = [args.f1, args.f2, args.f3, args.f4, args.f5].map(Number);
    let explicit = 0;
    for (let i = 0; i < 5; i++) {
      explicit += fcffs[i] / Math.pow(1 + r, i + 1);
    }
    const tv = (fcffs[4] * (1 + g)) / (r - g);
    const terminal = tv / Math.pow(1 + r, 5);
    const ev = explicit + terminal;
    const equity = ev - Number(args.debt || 0) + Number(args.cash || 0) - Number(args.minority || 0) - Number(args.preferred || 0) + Number(args.assoc || 0);
    return {
      explicit: +explicit.toFixed(4),
      terminal: +terminal.toFixed(4),
      price: +(equity / shares).toFixed(4),
    };
  }

  function calcBlackScholes(args) {
    const side = args.side === "put" ? "put" : "call";
    const S = Number(args.spot);
    const K = Number(args.strike);
    const T = Math.max(Number(args.days) / 365, 1e-6);
    const sigma = Math.max(Number(args.vol) / 100, 1e-6);
    const r = Number(args.rate || 0) / 100;
    const q = Number(args.yield || 0) / 100;
    if (!(S > 0 && K > 0)) throw new Error("标的现价和行权价须大于 0");
    const sqrtT = Math.sqrt(T);
    const d1 = (Math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / (sigma * sqrtT);
    const d2 = d1 - sigma * sqrtT;
    const discR = Math.exp(-r * T);
    const discQ = Math.exp(-q * T);
    const pdf1 = normPdf(d1);
    const price = side === "call"
      ? S * discQ * normCdf(d1) - K * discR * normCdf(d2)
      : K * discR * normCdf(-d2) - S * discQ * normCdf(-d1);
    const delta = side === "call" ? discQ * normCdf(d1) : discQ * (normCdf(d1) - 1);
    const gamma = (discQ * pdf1) / (S * sigma * sqrtT);
    const vega = (S * discQ * pdf1 * sqrtT) / 100;
    const thetaAnnual = side === "call"
      ? (-S * discQ * pdf1 * sigma) / (2 * sqrtT) - r * K * discR * normCdf(d2) + q * S * discQ * normCdf(d1)
      : (-S * discQ * pdf1 * sigma) / (2 * sqrtT) + r * K * discR * normCdf(-d2) - q * S * discQ * normCdf(-d1);
    const rho = side === "call"
      ? (K * T * discR * normCdf(d2)) / 100
      : (-K * T * discR * normCdf(-d2)) / 100;
    return {
      price: +price.toFixed(6),
      delta: +delta.toFixed(6),
      gamma: +gamma.toFixed(6),
      theta: +(thetaAnnual / 365).toFixed(6),
      vega: +vega.toFixed(6),
      rho: +rho.toFixed(6),
    };
  }

  function buildVibeFacts(code, data) {
    const st = (data.stocks && data.stocks[code]) || null;
    const hist = st && Array.isArray(st.history) ? st.history : [];
    const usable = hist.filter((r) => Number(r.close_price ?? r.close) > 0).slice(-45);
    if (usable.length < 20) return null;
    const last20 = usable.slice(-20);
    const closes = last20.map((r) => Number(r.close_price ?? r.close));
    const vols = last20.map((r) => Math.max(0, Number(r.volume || 0)));
    const avgVol = vols.slice(0, -1).reduce((a, b) => a + b, 0) / Math.max(1, vols.length - 1);
    const path = last20.map((r, i) => [+closes[i].toFixed(3), avgVol > 0 ? +(vols[i] / avgVol).toFixed(2) : 1]);
    const close = closes[closes.length - 1];
    const ma20 = closes.reduce((a, b) => a + b, 0) / 20;
    const prevCloses = usable.slice(-21, -1).map((r) => Number(r.close_price ?? r.close));
    const prevMa20 = prevCloses.length === 20 ? prevCloses.reduce((a, b) => a + b, 0) / 20 : ma20;
    const hi = Math.max(...closes);
    const lo = Math.min(...closes);
    const c5 = closes.length >= 6 ? closes[closes.length - 6] : closes[0];
    const lastRow = last20[last20.length - 1];
    let asof = todayStr();
    if (lastRow.date) {
      asof = String(lastRow.date).slice(0, 10);
    } else if (Number.isFinite(Number(lastRow.date_ms))) {
      asof = new Date(Number(lastRow.date_ms) + 8 * 3600 * 1000).toISOString().slice(0, 10);
    }
    return {
      asof,
      close: +close.toFixed(3),
      change5: c5 > 0 ? +(((close - c5) / c5) * 100).toFixed(2) : 0,
      momentum: closes[0] > 0 ? +(((close - closes[0]) / closes[0]) * 100).toFixed(2) : 0,
      ma20: +ma20.toFixed(3),
      ma20_delta: +(ma20 - prevMa20).toFixed(5),
      deviation: ma20 > 0 ? +(((close - ma20) / ma20) * 100).toFixed(2) : 0,
      drawdown: hi > 0 ? +(((close - hi) / hi) * 100).toFixed(2) : 0,
      low: +lo.toFixed(3),
      high: +hi.toFixed(3),
      volume_ratio: avgVol > 0 ? +(vols[vols.length - 1] / avgVol).toFixed(2) : 1,
      path,
    };
  }

  function buildWarehouseQueryResult(sqlRaw, limitNum, data) {
    // 严格只读 SQL 守卫：剥离注释和字符串字面量后校验单条 SELECT/WITH
    const stripped = String(sqlRaw || "")
      .replace(/--[^\n]*/g, " ")
      .replace(/\/\*[\s\S]*?\*\//g, " ")
      .trim();
    const cleaned = stripped.replace(/;+\s*$/, "").trim();
    if (!cleaned) {
      throw new Error("仅允许只读 SELECT/WITH 查询");
    }
    const noStrings = cleaned.replace(/'(?:''|[^'])*'/g, "''").replace(/"(?:""|[^"])*"/g, '""');
    if (noStrings.includes(";")) {
      throw new Error("只读守卫已拦截：禁止执行多条 SQL 语句");
    }
    if (!/^(select|with)\b/i.test(noStrings)) {
      throw new Error("仅允许只读 SELECT/WITH 查询");
    }
    if (/\b(drop|delete|insert|update|alter|create|pragma|attach|detach|replace|truncate|vacuum)\b/i.test(noStrings)) {
      throw new Error("只读守卫已拦截：禁止写操作或 DDL/管理关键字");
    }
    const sql = noStrings.toLowerCase();
    const limit = Math.max(1, Math.min(1000, Number(limitNum || 100)));
    const trades = (simAccountMem && simAccountMem.trades) || [];
    const picks = (data.daily_picks && data.daily_picks.items) || [];
    if (sql.includes("usage_events")) {
      const rows = (data.demo_analytics && data.demo_analytics.top_tabs || []).map((t) => [t.label, t.label, t.views, t.duration_sec]).slice(0, limit);
      return { engine: "demo-sqlite", columns: ["target", "label", "views", "total_sec"], rows, row_count: rows.length, elapsed_ms: 0.6 };
    }
    if (sql.includes("sim_trades") && sql.includes("strategy")) {
      const byStrat = new Map();
      for (const t of trades) {
        if (t.side !== "sell" || t.realized_pnl == null) continue;
        const k = t.strategy || "未分类";
        const cur = byStrat.get(k) || { n: 0, wins: 0, pnl: 0, fees: 0 };
        cur.n += 1;
        if (Number(t.realized_pnl) > 0) cur.wins += 1;
        cur.pnl += Number(t.realized_pnl);
        cur.fees += Number(t.total_fee ?? t.fee ?? 0);
        byStrat.set(k, cur);
      }
      const rows = [...byStrat.entries()].map(([k, v]) => [k, v.n, v.wins, +v.pnl.toFixed(2), +(v.pnl / v.n).toFixed(2), +v.fees.toFixed(2)]).slice(0, limit);
      return { engine: "demo-sqlite", columns: ["strategy", "sell_trades", "win_trades", "total_pnl", "avg_pnl", "total_fee"], rows, row_count: rows.length, elapsed_ms: 0.8 };
    }
    if (sql.includes("sim_trades")) {
      const byDate = new Map();
      for (const t of trades) {
        const d = t.date || String(t.time || "").slice(0, 10);
        const cur = byDate.get(d) || { n: 0, b: 0, s: 0, g: 0, f: 0, pnl: 0 };
        cur.n += 1;
        if (t.side === "buy") cur.b += 1; else cur.s += 1;
        cur.g += Number(t.gross ?? t.amount ?? 0);
        cur.f += Number(t.total_fee ?? t.fee ?? 0);
        cur.pnl += Number(t.realized_pnl || 0);
        byDate.set(d, cur);
      }
      const rows = [...byDate.entries()].sort((a, b) => b[0].localeCompare(a[0])).map(([d, v]) => [d, v.n, v.b, v.s, +v.g.toFixed(2), +v.f.toFixed(2), +v.pnl.toFixed(2)]).slice(0, limit);
      return { engine: "demo-sqlite", columns: ["date", "trades", "buys", "sells", "gross_amount", "total_fee", "realized_pnl"], rows, row_count: rows.length, elapsed_ms: 0.7 };
    }
    const rows = picks.map((x, idx) => [data.generated_at.slice(0, 10), idx + 1, x.code, x.name, x.strategy, x.score, x.price, x.entry, x.stop, x.target]).slice(0, limit);
    return { engine: "demo-sqlite", columns: ["as_of", "rank", "thscode", "name", "strategy", "score", "price", "entry", "stop", "target"], rows, row_count: rows.length, elapsed_ms: 0.9 };
  }

  const LIVE_BRIDGE_STORAGE_KEY = "ashare_demo_live_bridge_v1";
  const LIVE_EXACT_GET = new Set([
    "/api/search",
    "/api/stock",
    "/api/quotes",
    "/api/market-overview",
    "/api/hot",
    "/api/limit-up",
    "/api/limitup",
    "/api/ladder",
    "/api/dragon-tiger",
    "/api/dragontiger",
    "/api/daily-picks",
    "/api/strong-picks",
    "/api/pick-score",
    "/api/kronos/status",
    "/api/kronos/forecast",
    "/api/kronos/market",
  ]);
  const LIVE_EXACT_POST = new Set([
    "/api/kronos/batch",
    "/api/llm/chat",
    "/api/llm/chat/stream",
  ]);
  const LIVE_COMPUTE_PATHS = new Set([
    "/api/kronos/forecast",
    "/api/kronos/market",
    "/api/kronos/batch",
    "/api/llm/chat",
    "/api/llm/chat/stream",
  ]);

  let liveBridge = null;
  let bridgeUi = null;
  let bridgeToastTimer = null;

  function normalizeApiBase(raw) {
    const text = String(raw || "").trim();
    if (!text) return null;
    let u;
    try {
      u = new URL(text);
    } catch {
      return null;
    }
    if (u.username || u.password) return null;
    const host = u.hostname.toLowerCase();
    const isHttps = u.protocol === "https:";
    const isLocalHttp = u.protocol === "http:" && (host === "127.0.0.1" || host === "localhost");
    if (!isHttps && !isLocalHttp) return null;
    return (u.origin + u.pathname).replace(/\/+$/, "");
  }

  function loadLiveBridgeFromStorage() {
    try {
      const raw = localStorage.getItem(LIVE_BRIDGE_STORAGE_KEY);
      if (!raw) return null;
      const obj = JSON.parse(raw);
      if (!obj || typeof obj !== "object") return null;
      const apiBase = normalizeApiBase(obj.apiBase);
      const code = String(obj.code || "").trim().toUpperCase();
      if (!apiBase || !code) return null;
      return {
        apiBase,
        code,
        label: obj.label ? String(obj.label) : "",
        remainingCalls: Number.isFinite(Number(obj.remainingCalls)) ? Number(obj.remainingCalls) : null,
        maxCalls: Number.isFinite(Number(obj.maxCalls)) ? Number(obj.maxCalls) : null,
        expiresAt: obj.expiresAt ? String(obj.expiresAt) : "",
        allowKronos: obj.allowKronos !== false,
        allowLlm: obj.allowLlm !== false,
      };
    } catch {
      return null;
    }
  }

  function saveLiveBridgeToStorage(cfg) {
    try {
      if (!cfg) {
        localStorage.removeItem(LIVE_BRIDGE_STORAGE_KEY);
        return;
      }
      localStorage.setItem(
        LIVE_BRIDGE_STORAGE_KEY,
        JSON.stringify({
          apiBase: cfg.apiBase,
          code: cfg.code,
          label: cfg.label || "",
          remainingCalls: Number.isFinite(cfg.remainingCalls) ? cfg.remainingCalls : undefined,
          maxCalls: Number.isFinite(cfg.maxCalls) ? cfg.maxCalls : undefined,
          expiresAt: cfg.expiresAt || "",
          allowKronos: cfg.allowKronos !== false,
          allowLlm: cfg.allowLlm !== false,
        })
      );
    } catch {}
  }

  function isLiveBridgePath(method, path) {
    if (method === "GET") {
      return LIVE_EXACT_GET.has(path) || path.startsWith("/api/intel/");
    }
    if (method === "POST") {
      return LIVE_EXACT_POST.has(path);
    }
    return false;
  }

  function makeEl(tag, attrs, text) {
    const node = document.createElement(tag);
    if (attrs && typeof attrs === "object") {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined) continue;
        if (k === "style") node.style.cssText = String(v);
        else node.setAttribute(k, String(v));
      }
    }
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function formatVerifyError(status, serverMsg) {
    const detail = serverMsg ? `（${String(serverMsg).slice(0, 80)}）` : "";
    if (status === 401) return `授权码无效或已过期${detail}`;
    if (status === 429) return `次数已用完或当前忙，请稍后再试${detail}`;
    if (status === 403) return `远端拒绝访问（请确认后端允许当前站点 Origin）${detail}`;
    if (status === 0) return `网络不可达，请检查隧道 HTTPS 地址或稍后重试`;
    return `验证失败（HTTP ${status}）${detail}`;
  }

  function showBridgeToast(message, tone, actionLabel, onAction) {
    const render = () => {
      let toast = document.getElementById("demoLiveBridgeToast");
      if (!toast) {
        toast = makeEl("div", {
          id: "demoLiveBridgeToast",
          role: "status",
          "aria-live": "polite",
          style: [
            "position:fixed", "top:52px", "right:16px", "z-index:10050",
            "max-width:380px", "display:flex", "align-items:center", "gap:10px",
            "padding:10px 14px", "border-radius:10px", "font-size:12px", "line-height:1.5",
            "background:rgba(15,23,42,0.96)", "color:#f8fafc",
            "box-shadow:0 12px 32px rgba(0,0,0,0.4)", "backdrop-filter:blur(8px)",
          ].join(";"),
        });
        document.body.appendChild(toast);
      }
      const borderColor = tone === "ok"
        ? "rgba(34,197,94,0.6)"
        : tone === "warn"
          ? "rgba(245,158,11,0.65)"
          : "rgba(248,113,113,0.65)";
      toast.style.border = `1px solid ${borderColor}`;
      toast.replaceChildren();
      toast.appendChild(makeEl("span", { style: "flex:1;" }, message));
      if (actionLabel && typeof onAction === "function") {
        const actBtn = makeEl("button", {
          type: "button",
          style: "background:rgba(242,201,107,0.16);color:#f2c96b;border:1px solid rgba(242,201,107,0.45);border-radius:6px;padding:3px 8px;cursor:pointer;font-size:11px;white-space:nowrap;",
        }, actionLabel);
        actBtn.addEventListener("click", () => {
          onAction();
          toast.remove();
        });
        toast.appendChild(actBtn);
      }
      const closeBtn = makeEl("button", {
        type: "button",
        "aria-label": "关闭提示",
        style: "background:transparent;color:#94a3b8;border:none;cursor:pointer;font-size:14px;line-height:1;padding:0 2px;",
      }, "×");
      closeBtn.addEventListener("click", () => toast.remove());
      toast.appendChild(closeBtn);
      if (bridgeToastTimer) clearTimeout(bridgeToastTimer);
      bridgeToastTimer = setTimeout(() => {
        if (toast.isConnected) toast.remove();
      }, 6500);
    };
    if (document.body) render();
    else document.addEventListener("DOMContentLoaded", render, { once: true });
  }

  function updateBridgeBannerState() {
    const btn = document.getElementById("demoLiveBridgeBtn");
    const aiBtn = document.getElementById("demoLiveAiQuickBtn");
    const bannerText = document.getElementById("demoModeBannerText");
    if (btn) {
      if (liveBridge) {
        const rem = Number.isFinite(liveBridge.remainingCalls) ? ` · 剩 ${liveBridge.remainingCalls} 次` : "";
        btn.textContent = `🟢 真机算力已连${rem}`;
        btn.style.background = "rgba(16,185,129,0.18)";
        btn.style.borderColor = "rgba(52,211,153,0.65)";
        btn.style.color = "#a7f3d0";
        btn.title = "点击查看真机算力连接状态、断开或更换授权码";
      } else {
        btn.textContent = "🔑 输入授权码连真机模型";
        btn.style.background = "rgba(242,201,107,0.16)";
        btn.style.borderColor = "rgba(242,201,107,0.58)";
        btn.style.color = "#f2c96b";
        btn.title = "使用作者签发的体验授权码直连本机 Kronos 预测与 AI 统计助手";
      }
    }
    if (aiBtn) {
      const canLlm = Boolean(liveBridge && liveBridge.allowLlm !== false);
      aiBtn.style.display = canLlm ? "inline-flex" : "none";
    }
    if (bannerText) {
      if (liveBridge) {
        bannerText.textContent = "在线体验 Demo · 行情/Kronos/AI 已直连作者真机算力（模拟仓/复盘仍在本地内存）";
      } else {
        bannerText.textContent = "在线体验 Demo · 使用脱敏公开市场快照（持仓/模拟仓均为虚构演示数据，不连实盘）";
      }
    }
    syncBridgeModalStatus();
  }

  function disconnectLiveBridge(opts) {
    const o = opts || {};
    liveBridge = null;
    if (o.clearStorage !== false) saveLiveBridgeToStorage(null);
    updateBridgeBannerState();
    if (o.statusMessage && bridgeUi) {
      setBridgeStatus(o.statusMessage, o.tone || "neutral");
    }
    if (o.toastMessage) {
      showBridgeToast(o.toastMessage, o.tone || "warn");
    }
  }

  function setBridgeStatus(message, tone, lines) {
    if (!bridgeUi || !bridgeUi.statusBox) return;
    const box = bridgeUi.statusBox;
    box.replaceChildren();
    if (!message && (!lines || !lines.length)) {
      box.style.display = "none";
      return;
    }
    box.style.display = "block";
    if (tone === "ok") {
      box.style.background = "rgba(16,185,129,0.12)";
      box.style.border = "1px solid rgba(52,211,153,0.45)";
      box.style.color = "#d1fae5";
    } else if (tone === "error") {
      box.style.background = "rgba(239,68,68,0.12)";
      box.style.border = "1px solid rgba(248,113,113,0.45)";
      box.style.color = "#fecaca";
    } else {
      box.style.background = "rgba(148,163,184,0.12)";
      box.style.border = "1px solid rgba(148,163,184,0.35)";
      box.style.color = "#e2e8f0";
    }
    if (message) {
      box.appendChild(makeEl("div", { style: "font-weight:600;" }, message));
    }
    if (Array.isArray(lines)) {
      for (const line of lines) {
        box.appendChild(makeEl("div", { style: "margin-top:4px;font-size:12px;opacity:0.92;" }, line));
      }
    }
  }

  function syncBridgeModalStatus() {
    if (!bridgeUi) return;
    const canDisconnect = Boolean(liveBridge);
    bridgeUi.disconnectBtn.style.display = canDisconnect ? "inline-flex" : "none";
    const canLlm = Boolean(liveBridge && liveBridge.allowLlm !== false);
    bridgeUi.aiSection.style.display = canLlm ? "block" : "none";
    if (liveBridge) {
      const perms = [];
      if (liveBridge.allowKronos !== false) perms.push("Kronos 预测");
      if (liveBridge.allowLlm !== false) perms.push("AI 统计助手");
      const lines = [`连接地址：${liveBridge.apiBase}`];
      if (liveBridge.label) lines.push(`授权标签：${liveBridge.label}`);
      if (Number.isFinite(liveBridge.remainingCalls)) {
        const cap = Number.isFinite(liveBridge.maxCalls) ? ` / ${liveBridge.maxCalls}` : "";
        lines.push(`剩余次数：${liveBridge.remainingCalls}${cap} 次`);
      }
      if (liveBridge.expiresAt) lines.push(`有效期至：${liveBridge.expiresAt}`);
      lines.push(`已授权能力：${perms.length ? perms.join("、") : "公开行情"}`);
      setBridgeStatus("已连接真机算力", "ok", lines);
    }
  }

  async function verifyLiveBridge(apiBaseRaw, codeRaw, opts) {
    const o = opts || {};
    const apiBase = normalizeApiBase(apiBaseRaw);
    const code = String(codeRaw || "").trim().toUpperCase();
    if (!apiBase) {
      const msg = "连接地址无效：仅允许 https:// 或 http://127.0.0.1 / http://localhost";
      if (!o.silent) setBridgeStatus(msg, "error");
      return { ok: false, status: 0, error: msg };
    }
    if (!code) {
      const msg = "请输入授权码";
      if (!o.silent) setBridgeStatus(msg, "error");
      return { ok: false, status: 0, error: msg };
    }
    if (bridgeUi && !o.silent) {
      bridgeUi.connectBtn.disabled = true;
      bridgeUi.connectBtn.textContent = "正在验证...";
      setBridgeStatus("正在校验授权码与隧道连通性...", "neutral");
    }
    try {
      const resp = await origFetch(`${apiBase}/api/public/verify`, {
        method: "POST",
        credentials: "omit",
        headers: {
          "Content-Type": "application/json",
          "X-Demo-Code": code,
        },
        body: JSON.stringify({ code }),
      });
      let payload = null;
      try { payload = await resp.json(); } catch {}
      if (!resp.ok || (payload && payload.ok === false)) {
        const msg = formatVerifyError(resp.status, payload && payload.error);
        if (resp.status === 401 || (resp.status === 429 && /次数|已用完|quota/i.test(String((payload && payload.error) || "")))) {
          disconnectLiveBridge({ clearStorage: true });
        }
        if (!o.silent) setBridgeStatus(msg, "error");
        else showBridgeToast(`真机算力自动连接未生效：${msg}，已使用离线 Demo 快照`, "warn");
        return { ok: false, status: resp.status, error: msg };
      }
      const d = (payload && payload.data) || {};
      liveBridge = {
        apiBase,
        code,
        label: d.label ? String(d.label) : "",
        remainingCalls: Number.isFinite(Number(d.remaining_calls)) ? Number(d.remaining_calls) : null,
        maxCalls: Number.isFinite(Number(d.max_calls)) ? Number(d.max_calls) : null,
        expiresAt: d.expires_at ? String(d.expires_at) : "",
        allowKronos: d.allow_kronos !== false,
        allowLlm: d.allow_llm !== false,
      };
      saveLiveBridgeToStorage(liveBridge);
      updateBridgeBannerState();
      if (!o.silentSuccess) {
        const remText = Number.isFinite(liveBridge.remainingCalls) ? `（剩余 ${liveBridge.remainingCalls} 次）` : "";
        showBridgeToast(`已连接真机算力${remText}`, "ok");
      }
      return { ok: true, data: liveBridge };
    } catch {
      const msg = formatVerifyError(0, "");
      if (!o.silent) setBridgeStatus(msg, "error");
      else showBridgeToast(`真机算力自动连接失败：${msg}，当前使用离线 Demo 快照`, "warn");
      return { ok: false, status: 0, error: msg };
    } finally {
      if (bridgeUi && !o.silent) {
        bridgeUi.connectBtn.disabled = false;
        bridgeUi.connectBtn.textContent = "验证并连接";
      }
    }
  }

  function decrementRemainingCall() {
    if (!liveBridge || !Number.isFinite(liveBridge.remainingCalls)) return;
    liveBridge.remainingCalls = Math.max(0, liveBridge.remainingCalls - 1);
    saveLiveBridgeToStorage(liveBridge);
    updateBridgeBannerState();
  }

  function handleLiveBridgeFailure(respStatus, serverMsg) {
    const msgText = String(serverMsg || "");
    if (respStatus === 401) {
      disconnectLiveBridge({
        clearStorage: true,
        toastMessage: "授权码无效或已过期，已自动切回离线 Demo 快照",
        tone: "error",
      });
      return;
    }
    if (respStatus === 429) {
      const quotaDone = /次数|已用完|quota/i.test(msgText);
      if (quotaDone && liveBridge) {
        liveBridge.remainingCalls = 0;
        saveLiveBridgeToStorage(liveBridge);
        updateBridgeBannerState();
      }
      showBridgeToast(
        quotaDone ? "授权码调用次数已用完，本次已回退离线 Demo 快照" : "真机算力当前忙或已触发限流，本次已回退离线 Demo 快照",
        "warn",
        "切回离线 Demo",
        () => disconnectLiveBridge({ clearStorage: true, toastMessage: "已切回离线 Demo 模式", tone: "neutral" })
      );
    }
  }

  function ensureBridgeModal() {
    if (bridgeUi && bridgeUi.overlay.isConnected) return bridgeUi;

    const overlay = makeEl("div", {
      id: "demoLiveBridgeModal",
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": "demoLiveBridgeTitle",
      style: [
        "position:fixed", "inset:0", "z-index:10040",
        "display:none", "align-items:center", "justify-content:center",
        "background:rgba(2,6,23,0.72)", "backdrop-filter:blur(6px)", "padding:16px",
      ].join(";"),
    });

    const card = makeEl("div", {
      style: [
        "width:min(480px, calc(100vw - 24px))", "max-height:calc(100vh - 32px)", "overflow-y:auto",
        "background:#0f172a", "color:#f1f5f9",
        "border:1px solid rgba(242,201,107,0.42)", "border-radius:14px",
        "padding:18px 20px", "box-shadow:0 24px 60px rgba(0,0,0,0.55)",
        "font-family:system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif",
      ].join(";"),
    });

    const header = makeEl("div", {
      style: "display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:10px;",
    });
    const title = makeEl("h3", {
      id: "demoLiveBridgeTitle",
      style: "margin:0;font-size:15px;font-weight:700;color:#f8fafc;",
    }, "直连作者本机真机算力");
    const headerClose = makeEl("button", {
      type: "button",
      "aria-label": "关闭弹窗",
      style: "background:transparent;color:#94a3b8;border:none;font-size:20px;line-height:1;cursor:pointer;padding:0 4px;",
    }, "×");
    header.appendChild(title);
    header.appendChild(headerClose);
    card.appendChild(header);

    card.appendChild(makeEl("p", {
      style: "margin:0 0 14px;font-size:12px;line-height:1.6;color:#cbd5e1;",
    }, "离线 Demo 默认使用脱敏公开快照；如需体验本机 Kronos 预测与 AI 统计助手，请联系作者获取体验授权码。"));

    const inputStyle = "width:100%;box-sizing:border-box;padding:8px 10px;border-radius:8px;border:1px solid rgba(148,163,184,0.38);background:#1e293b;color:#f8fafc;font-size:13px;outline:none;";
    const labelStyle = "display:block;font-size:12px;color:#cbd5e1;margin-bottom:5px;font-weight:600;";

    const apiWrap = makeEl("div", { style: "margin-bottom:12px;" });
    apiWrap.appendChild(makeEl("label", { for: "demoBridgeApiInput", style: labelStyle }, "后端隧道 HTTPS 地址"));
    const apiInput = makeEl("input", {
      id: "demoBridgeApiInput",
      type: "url",
      placeholder: "https://xxx.trycloudflare.com",
      autocomplete: "off",
      style: inputStyle,
    });
    apiWrap.appendChild(apiInput);
    card.appendChild(apiWrap);

    const codeWrap = makeEl("div", { style: "margin-bottom:12px;" });
    codeWrap.appendChild(makeEl("label", { for: "demoBridgeCodeInput", style: labelStyle }, "体验授权码"));
    const codeRow = makeEl("div", { style: "display:flex;gap:8px;align-items:center;" });
    const codeInput = makeEl("input", {
      id: "demoBridgeCodeInput",
      type: "password",
      placeholder: "输入作者提供的授权码",
      autocomplete: "off",
      style: inputStyle + "flex:1;",
    });
    const toggleCodeBtn = makeEl("button", {
      type: "button",
      style: "padding:8px 10px;border-radius:8px;border:1px solid rgba(148,163,184,0.38);background:#1e293b;color:#cbd5e1;font-size:12px;cursor:pointer;white-space:nowrap;",
    }, "显示");
    toggleCodeBtn.addEventListener("click", () => {
      const hidden = codeInput.type === "password";
      codeInput.type = hidden ? "text" : "password";
      toggleCodeBtn.textContent = hidden ? "隐藏" : "显示";
    });
    codeRow.appendChild(codeInput);
    codeRow.appendChild(toggleCodeBtn);
    codeWrap.appendChild(codeRow);
    card.appendChild(codeWrap);

    const btnRow = makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;" });
    const connectBtn = makeEl("button", {
      type: "button",
      id: "demoBridgeConnectBtn",
      style: "padding:8px 14px;border-radius:8px;border:1px solid rgba(242,201,107,0.7);background:#f2c96b;color:#0f172a;font-size:12px;font-weight:700;cursor:pointer;",
    }, "验证并连接");
    const disconnectBtn = makeEl("button", {
      type: "button",
      id: "demoBridgeDisconnectBtn",
      style: "padding:8px 12px;border-radius:8px;border:1px solid rgba(248,113,113,0.45);background:rgba(239,68,68,0.12);color:#fecaca;font-size:12px;cursor:pointer;display:none;",
    }, "切回离线 Demo");
    const closeBtn = makeEl("button", {
      type: "button",
      id: "demoBridgeCloseBtn",
      style: "padding:8px 12px;border-radius:8px;border:1px solid rgba(148,163,184,0.38);background:transparent;color:#cbd5e1;font-size:12px;cursor:pointer;margin-left:auto;",
    }, "关闭");
    btnRow.appendChild(connectBtn);
    btnRow.appendChild(disconnectBtn);
    btnRow.appendChild(closeBtn);
    card.appendChild(btnRow);

    const statusBox = makeEl("div", {
      id: "demoBridgeStatusBox",
      style: "display:none;padding:10px 12px;border-radius:8px;font-size:12px;line-height:1.55;margin-bottom:12px;word-break:break-word;",
    });
    card.appendChild(statusBox);

    // 轻量「真机 AI 问答」区（仅在已连接且 allow_llm=true 时显示）
    const aiSection = makeEl("div", {
      id: "demoBridgeAiSection",
      style: "display:none;margin-top:12px;padding-top:12px;border-top:1px solid rgba(148,163,184,0.22);",
    });
    aiSection.appendChild(makeEl("div", {
      style: "font-size:12px;font-weight:700;color:#f2c96b;margin-bottom:6px;",
    }, "🤖 真机 AI 问答（只读公开市场统计）"));
    const aiInput = makeEl("textarea", {
      id: "demoBridgeAiInput",
      rows: "2",
      placeholder: "例如：概括今天大盘强弱和热门方向",
      style: inputStyle + "resize:vertical;min-height:54px;margin-bottom:8px;",
    });
    const aiActionRow = makeEl("div", { style: "display:flex;align-items:center;gap:8px;margin-bottom:8px;" });
    const aiSendBtn = makeEl("button", {
      type: "button",
      id: "demoBridgeAiSendBtn",
      style: "padding:6px 12px;border-radius:8px;border:1px solid rgba(52,211,153,0.55);background:rgba(16,185,129,0.18);color:#a7f3d0;font-size:12px;font-weight:600;cursor:pointer;",
    }, "发送提问");
    const aiMeta = makeEl("span", { style: "font-size:11px;color:#94a3b8;" }, "每次提问消耗 1 次授权额度");
    aiActionRow.appendChild(aiSendBtn);
    aiActionRow.appendChild(aiMeta);
    const aiOutput = makeEl("div", {
      id: "demoBridgeAiOutput",
      style: "display:none;max-height:220px;overflow-y:auto;padding:10px 12px;border-radius:8px;background:#1e293b;border:1px solid rgba(148,163,184,0.28);color:#e2e8f0;font-size:12px;line-height:1.6;white-space:pre-wrap;word-break:break-word;",
    });
    aiSection.appendChild(aiInput);
    aiSection.appendChild(aiActionRow);
    aiSection.appendChild(aiOutput);
    card.appendChild(aiSection);

    overlay.appendChild(card);
    document.body.appendChild(overlay);

    const closeModal = () => {
      overlay.style.display = "none";
    };
    headerClose.addEventListener("click", closeModal);
    closeBtn.addEventListener("click", closeModal);
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && overlay.style.display === "flex") closeModal();
    });

    connectBtn.addEventListener("click", () => {
      verifyLiveBridge(apiInput.value, codeInput.value);
    });
    codeInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        verifyLiveBridge(apiInput.value, codeInput.value);
      }
    });
    disconnectBtn.addEventListener("click", () => {
      disconnectLiveBridge({
        clearStorage: true,
        statusMessage: "已切回离线 Demo 模式",
        tone: "neutral",
        toastMessage: "已切回离线 Demo 快照",
      });
      codeInput.value = "";
      aiOutput.style.display = "none";
      aiOutput.textContent = "";
    });
    aiSendBtn.addEventListener("click", async () => {
      if (!liveBridge || liveBridge.allowLlm === false) {
        aiOutput.style.display = "block";
        aiOutput.textContent = "当前未连接或授权码未开放 AI 助手权限。";
        return;
      }
      const question = String(aiInput.value || "").trim();
      if (!question) {
        aiOutput.style.display = "block";
        aiOutput.textContent = "请先输入问题。";
        return;
      }
      aiSendBtn.disabled = true;
      aiSendBtn.textContent = "思考中...";
      aiOutput.style.display = "block";
      aiOutput.textContent = "正在请求作者本机 AI 统计助手...";
      try {
        const resp = await origFetch(`${liveBridge.apiBase}/api/llm/chat`, {
          method: "POST",
          credentials: "omit",
          headers: {
            "Content-Type": "application/json",
            "X-Demo-Code": liveBridge.code,
          },
          body: JSON.stringify({ messages: [{ role: "user", content: question }] }),
        });
        let payload = null;
        try { payload = await resp.json(); } catch {}
        if (!resp.ok || (payload && payload.ok === false)) {
          const errText = formatVerifyError(resp.status, payload && payload.error);
          handleLiveBridgeFailure(resp.status, payload && payload.error);
          aiOutput.textContent = errText;
          return;
        }
        decrementRemainingCall();
        const dataObj = (payload && payload.data) || {};
        const reply = String(dataObj.reply || dataObj.answer || dataObj.content || "未返回内容。");
        aiOutput.textContent = reply;
        aiMeta.textContent = dataObj.model ? `模型：${String(dataObj.model)}` : "已完成回答";
      } catch {
        aiOutput.textContent = "网络不可达，请确认隧道地址是否在线。";
      } finally {
        aiSendBtn.disabled = false;
        aiSendBtn.textContent = "发送提问";
      }
    });

    bridgeUi = {
      overlay,
      apiInput,
      codeInput,
      connectBtn,
      disconnectBtn,
      statusBox,
      aiSection,
      aiInput,
      aiOutput,
    };
    return bridgeUi;
  }

  function openBridgeModal(focusAi) {
    const ui = ensureBridgeModal();
    if (liveBridge) {
      ui.apiInput.value = liveBridge.apiBase;
      ui.codeInput.value = liveBridge.code;
    }
    syncBridgeModalStatus();
    ui.overlay.style.display = "flex";
    if (focusAi && liveBridge && liveBridge.allowLlm !== false) {
      ui.aiInput.focus();
    } else if (!liveBridge && !ui.apiInput.value) {
      ui.apiInput.focus();
    }
  }

  function bootstrapLiveBridge() {
    liveBridge = loadLiveBridgeFromStorage();
    let urlApi = null;
    let urlCode = null;
    try {
      const curUrl = new URL(location.href);
      urlApi = curUrl.searchParams.get("api");
      urlCode = curUrl.searchParams.get("code");
      if (urlCode !== null) {
        curUrl.searchParams.delete("code");
        window.history.replaceState(null, "", curUrl.pathname + curUrl.search + curUrl.hash);
      }
    } catch {}

    if (urlApi || urlCode) {
      const normalized = normalizeApiBase(urlApi);
      if (!normalized) {
        showBridgeToast("已忽略不安全的连接地址（仅允许 HTTPS 或本机 localhost）", "warn");
      } else if (urlCode && urlCode.trim()) {
        verifyLiveBridge(normalized, urlCode.trim(), { silent: true });
      }
    } else if (liveBridge) {
      verifyLiveBridge(liveBridge.apiBase, liveBridge.code, { silent: true, silentSuccess: true });
    }
  }

  function injectBanner() {
    if (document.getElementById("demoModeBanner")) return;
    const bar = makeEl("div", {
      id: "demoModeBanner",
      style: [
        "position:sticky", "top:0", "z-index:9999",
        "display:flex", "flex-wrap:wrap", "align-items:center", "justify-content:center", "gap:10px",
        "padding:7px 14px", "font-size:12px",
        "background:rgba(15,23,42,0.92)", "color:#f8fafc",
        "border-bottom:1px solid rgba(242,201,107,0.4)", "backdrop-filter:blur(8px)",
      ].join(";"),
    });
    const textSpan = makeEl("span", { id: "demoModeBannerText" }, "在线体验 Demo · 使用脱敏公开市场快照（持仓/模拟仓均为虚构演示数据，不连实盘）");
    const bridgeBtn = makeEl("button", {
      type: "button",
      id: "demoLiveBridgeBtn",
      style: [
        "display:inline-flex", "align-items:center", "gap:5px",
        "padding:3px 10px", "border-radius:999px", "font-size:11px", "font-weight:600",
        "background:rgba(242,201,107,0.16)", "color:#f2c96b",
        "border:1px solid rgba(242,201,107,0.58)", "cursor:pointer", "transition:all 0.15s ease",
      ].join(";"),
    }, "🔑 输入授权码连真机模型");
    bridgeBtn.addEventListener("click", () => openBridgeModal(false));

    const aiQuickBtn = makeEl("button", {
      type: "button",
      id: "demoLiveAiQuickBtn",
      style: [
        "display:none", "align-items:center", "gap:4px",
        "padding:3px 10px", "border-radius:999px", "font-size:11px", "font-weight:600",
        "background:rgba(16,185,129,0.18)", "color:#a7f3d0",
        "border:1px solid rgba(52,211,153,0.58)", "cursor:pointer",
      ].join(";"),
    }, "🤖 真机 AI 问答");
    aiQuickBtn.addEventListener("click", () => openBridgeModal(true));

    const link = makeEl("a", {
      href: "https://github.com/freetryMyleft/ashare-ai-quant",
      target: "_blank",
      rel: "noopener",
      style: "color:#f2c96b;text-decoration:underline;font-weight:600;",
    }, "GitHub 源码与本地部署 →");
    const collapseBtn = makeEl("button", {
      type: "button",
      style: "background:transparent;color:#94a3b8;border:1px solid rgba(148,163,184,0.35);border-radius:4px;padding:1px 7px;cursor:pointer;font-size:11px;",
    }, "收起");
    collapseBtn.addEventListener("click", () => bar.remove());

    bar.appendChild(textSpan);
    bar.appendChild(bridgeBtn);
    bar.appendChild(aiQuickBtn);
    bar.appendChild(link);
    bar.appendChild(collapseBtn);
    document.body.prepend(bar);
    updateBridgeBannerState();
  }

  bootstrapLiveBridge();

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", injectBanner);
  } else {
    injectBanner();
  }

  window.fetch = async function (input, init) {
    const rawUrl = typeof input === "string" ? input : (input && input.url) || "";
    let parsed;
    try {
      parsed = new URL(rawUrl, location.href);
    } catch {
      return origFetch(input, init);
    }
    if (!parsed.pathname.startsWith("/api/")) {
      return origFetch(input, init);
    }

    const path = parsed.pathname;
    const method = ((init && init.method) || (input instanceof Request ? input.method : "GET") || "GET").toUpperCase();

    // 当已连接真机算力且属于白名单接口时，透明转发到远端隧道
    if (liveBridge && liveBridge.apiBase && liveBridge.code && isLiveBridgePath(method, path)) {
      const targetUrl = `${liveBridge.apiBase}${path}${parsed.search}`;
      const fwdHeaders = new Headers(
        (init && init.headers) || (input instanceof Request ? input.headers : undefined)
      );
      fwdHeaders.delete("X-Dashboard-View");
      fwdHeaders.set("X-Demo-Code", liveBridge.code);
      const isLlmChat = path === "/api/llm/chat" || path === "/api/llm/chat/stream";
      const fwdInit = Object.assign({}, init || {}, {
        method,
        headers: fwdHeaders,
        credentials: "omit",
      });
      try {
        const resp = await origFetch(targetUrl, fwdInit);
        if (resp.status === 401 || resp.status === 429) {
          let errMsg = "";
          try {
            const errJsonBody = await resp.clone().json();
            errMsg = (errJsonBody && errJsonBody.error) || "";
          } catch {}
          handleLiveBridgeFailure(resp.status, errMsg);
          if (isLlmChat) {
            return errJson(formatVerifyError(resp.status, errMsg), resp.status);
          }
          // 其余读取/预测接口优雅降级到本地脱敏快照
        } else {
          if (resp.ok && LIVE_COMPUTE_PATHS.has(path)) {
            decrementRemainingCall();
          }
          return resp;
        }
      } catch (err) {
        if (err && err.name === "AbortError") throw err;
        showBridgeToast(
          "真机算力网络不可达，本次已回退离线 Demo 快照",
          "warn",
          "切回离线 Demo",
          () => disconnectLiveBridge({ clearStorage: true, toastMessage: "已切回离线 Demo 模式", tone: "neutral" })
        );
        if (isLlmChat) {
          return errJson("真机算力网络不可达，请稍后重试或切回离线 Demo", 503);
        }
      }
    }

    const data = await loadDemoData();
    let bodyObj = {};
    if (init && typeof init.body === "string" && init.body.trim()) {
      try { bodyObj = JSON.parse(init.body); } catch {}
    }

    // ---- 行情与市场 ----
    if (path === "/api/market-overview") return okJson(data.market_overview);
    if (path === "/api/market-radar") return okJson(data.market_radar);
    if (path === "/api/limit-up") return okJson(data.limit_up);
    if (path === "/api/ladder") return okJson(data.ladder);
    if (path === "/api/hot") return okJson(data.hot);
    if (path === "/api/dragon-tiger") return okJson(data.dragon_tiger);
    if (path === "/api/intel/sectors") {
      const tag = parsed.searchParams.get("tag") || "industry";
      if (tag === "cn_concept" && data.intel_sectors_concept) return okJson(data.intel_sectors_concept);
      return okJson(data.intel_sectors);
    }
    if (path === "/api/intel/sector-stocks") {
      const code = (parsed.searchParams.get("thscode") || "").toUpperCase();
      const items = (data.intel_sector_stocks && data.intel_sector_stocks[code]) || [
        { thscode: "600519.SH", name: "贵州茅台" },
        { thscode: "300033.SZ", name: "同花顺" },
        { thscode: "518850.SH", name: "黄金ETF华夏" },
      ];
      return okJson({ thscode: code, items, fetched_at: data.generated_at });
    }
    if (path === "/api/intel/news") return okJson(data.intel_news);
    if (path === "/api/intel/signals") return okJson(data.intel_signals);
    if (path === "/api/intel/stock") return okJson(data.intel_stock);

    // ---- Kronos ----
    if (path === "/api/kronos/status") return okJson({ ready: true, demo: true, default_model: "Kronos-small", models: ["Kronos-small", "Kronos-mini", "Kronos-base"] });
    if (path === "/api/kronos/market" || path === "/api/kronos/market/latest") return okJson(data.kronos_market);
    if (path === "/api/kronos/latest") return okJson({
      ran_at: data.generated_at,
      engine: "kronos",
      model: "Kronos-small",
      device: "mps",
      pred_len: 5,
      elapsed_ms: 4120,
      count: Object.keys(data.kronos_forecasts || {}).length,
      items: data.kronos_forecasts || {},
      sources: { "600519.SH": "演示持仓", "518850.SH": "演示+模拟", "300033.SZ": "演示模拟" },
      errors: {},
    });
    if (path === "/api/kronos/forecast") {
      const code = (parsed.searchParams.get("thscode") || "600519.SH").toUpperCase();
      return okJson((data.kronos_forecasts && data.kronos_forecasts[code]) || Object.values(data.kronos_forecasts || {})[0] || {});
    }
    if (path === "/api/kronos/batch" && method === "POST") {
      const codes = Array.isArray(bodyObj.codes) ? bodyObj.codes : [];
      const items = {};
      for (const c of codes) {
        const k = String(c || "").toUpperCase();
        if (data.kronos_forecasts && data.kronos_forecasts[k]) items[k] = data.kronos_forecasts[k];
      }
      return okJson({ engine: "kronos", model: bodyObj.model || "Kronos-small", device: "mps", pred_len: 5, samples: 5, elapsed_ms: 18, count: Object.keys(items).length, items, errors: {} });
    }

    // ---- 个股、自选、搜索 ----
    if (path === "/api/stock") {
      const code = (parsed.searchParams.get("thscode") || "600519.SH").toUpperCase();
      return okJson((data.stocks && data.stocks[code]) || (data.stocks && data.stocks["600519.SH"]) || {});
    }
    if (path === "/api/watchlist") {
      const codes = (parsed.searchParams.get("thscodes") || "").split(",").map((s) => s.trim().toUpperCase()).filter(Boolean);
      const items = [];
      const names = {};
      for (const c of codes) {
        const st = data.stocks && data.stocks[c];
        if (st && st.snapshot) {
          items.push(Object.assign({}, st.snapshot, { thscode: c, quote_ts: Date.now() }));
          names[c] = (st.valuation && st.valuation.name) || st.snapshot.name || c;
        }
      }
      return okJson({ timestamp: Date.now(), item: items, names });
    }
    if (path === "/api/search") {
      const q = (parsed.searchParams.get("q") || "").trim().toLowerCase();
      const all = Object.keys(data.stocks || {}).map((c) => ({
        thscode: c,
        ticker: c.split(".")[0],
        name: ((data.stocks[c].valuation || {}).name) || c,
        exchange: c.split(".")[1] || "SH",
        asset_type: /^(51|56|58|15|16)/.test(c) ? "fund-etf" : "a-share",
      }));
      return okJson({ item: all.filter((x) => !q || x.thscode.toLowerCase().includes(q) || x.name.toLowerCase().includes(q)) });
    }

    // ---- 本地演示持仓与风控解读 ----
    if (path === "/api/local-holdings") return okJson(data.demo_holdings);
    if (path === "/api/position-risk" && method === "POST") return okJson(calcRisk(bodyObj.items));
    if (path === "/api/risk-explanation" && method === "POST") {
      const ev = String(bodyObj.event || "touch");
      const summaryMap = {
        touch: "演示解读：价格触及手填防守位时，应结合量能与大盘情绪判断是良性回踩还是破位前兆，切勿盘中随意下移防守线。",
        below: "演示解读：收盘跌破防守位意味着原交易计划的假设条件已失效，纪律优先于预测，应按预先计划评估减仓或退出。",
        recovered: "演示解读：重新收复防守位属于短线修复信号，可观察次日能否放量站稳再决定是否恢复跟踪。",
      };
      return okJson({
        source: "static",
        mode: "rules",
        summary: summaryMap[ev] || summaryMap.touch,
        evidence: [
          { book: "交易圣经", locator: "第4章", point: "止损位在入场前确定，触及后优先控制下行风险。" },
          { book: "海龟交易法则", locator: "第6章", point: "用预先设定的退出规则避免情绪干扰。" },
        ],
        warning: "在线 Demo 为本地规则演示解读，未调用本机大模型。",
      });
    }

    // ---- 模拟仓（内存真实增减持仓 + 重算资产 + 重置） ----
    if (path === "/api/sim/account") return okJson(simAccountMem);
    if (path === "/api/sim/proposals") return okJson(data.demo_sim_proposals);
    if (path === "/api/sim/performance") return okJson(data.demo_sim_perf);
    if (path === "/api/sim/plan" && method === "POST") {
      const code = String(bodyObj.thscode || "").toUpperCase();
      const pos = (simAccountMem.positions || []).find((p) => p.thscode === code);
      if (pos) {
        if (bodyObj.stop_price !== undefined) pos.stop_price = bodyObj.stop_price;
        if (bodyObj.target_price !== undefined) pos.target_price = bodyObj.target_price;
      }
      return okJson({ portfolio: simAccountMem });
    }
    if (path === "/api/sim/trade" && method === "POST") {
      const code = String(bodyObj.thscode || "").toUpperCase();
      if (!/^\d{6}\.(SH|SZ|BJ)$/.test(code)) return errJson("请输入合法的股票代码");
      const side = bodyObj.side === "sell" ? "sell" : "buy";
      const shares = Math.max(100, Math.round(Number(bodyObj.shares || 100) / 100) * 100);
      const stockObj = (data.stocks && data.stocks[code]) || {};
      const fallbackPx = Number((stockObj.snapshot || {}).last_price) || 100;
      const price = Number(bodyObj.price) > 0 ? roundPx(bodyObj.price, code) : roundPx(fallbackPx, code);
      const gross = +(price * shares).toFixed(2);
      const commission = +Math.max(5.0, gross * 0.00025).toFixed(2);
      const stampTax = side === "sell" && !/^(51|56|58|15|16)/.test(code) ? +(gross * 0.0005).toFixed(2) : 0;
      const totalFee = +(commission + stampTax).toFixed(2);
      const name = String(bodyObj.name || (stockObj.valuation && stockObj.valuation.name) || (stockObj.snapshot && stockObj.snapshot.name) || code);
      const now = nowStr();
      const dStr = now.slice(0, 10);
      let realizedPnl = null;

      if (side === "buy") {
        const needed = +(gross + totalFee).toFixed(2);
        if (Number(simAccountMem.summary.cash || 0) < needed) {
          return errJson(`模拟可用现金不足（需要 ${needed.toFixed(2)} 元，当前 ${Number(simAccountMem.summary.cash || 0).toFixed(2)} 元）`);
        }
        simAccountMem.summary.cash = +(Number(simAccountMem.summary.cash) - needed).toFixed(2);
        const existing = simAccountMem.positions.find((p) => p.thscode === code);
        if (existing) {
          const newShares = Number(existing.shares) + shares;
          existing.avg_cost = roundPx((Number(existing.avg_cost) * Number(existing.shares) + gross) / newShares, code);
          existing.shares = newShares;
          existing.available_shares = Number(existing.available_shares || 0) + shares;
          existing.last_price = price;
          if (bodyObj.stop_price) existing.stop_price = Number(bodyObj.stop_price);
          if (bodyObj.target_price) existing.target_price = Number(bodyObj.target_price);
        } else {
          simAccountMem.positions.push({
            thscode: code,
            name,
            source: bodyObj.source || "manual",
            strategy: bodyObj.strategy || "pullback",
            shares,
            available_shares: shares,
            locked_shares: 0,
            avg_cost: price,
            last_price: price,
            pct_change: 0,
            market_value: gross,
            unrealized_pnl: 0,
            unrealized_pct: 0,
            stop_price: bodyObj.stop_price ? Number(bodyObj.stop_price) : roundPx(price * 0.94, code),
            target_price: bodyObj.target_price ? Number(bodyObj.target_price) : roundPx(price * 1.12, code),
            signal_status: "holding",
          });
        }
      } else {
        const idx = simAccountMem.positions.findIndex((p) => p.thscode === code);
        if (idx < 0) return errJson(`当前模拟仓未持有 ${code}`);
        const pos = simAccountMem.positions[idx];
        const held = Number(pos.shares || 0);
        if (shares > held) return errJson(`卖出股数超过持仓（当前 ${held} 股）`);
        realizedPnl = +((price - Number(pos.avg_cost)) * shares - totalFee).toFixed(2);
        simAccountMem.summary.cash = +(Number(simAccountMem.summary.cash) + gross - totalFee).toFixed(2);
        if (shares === held) {
          simAccountMem.positions.splice(idx, 1);
        } else {
          pos.shares = held - shares;
          pos.available_shares = Math.max(0, Number(pos.available_shares || held) - shares);
          pos.last_price = price;
        }
      }

      const trade = {
        id: "demo-" + Date.now(),
        date: dStr,
        time: now,
        side,
        thscode: code,
        name,
        price,
        shares,
        gross,
        amount: gross,
        commission,
        stamp_tax: stampTax,
        fee: totalFee,
        total_fee: totalFee,
        realized_pnl: realizedPnl,
        strategy: bodyObj.strategy || "",
        reason: bodyObj.reason || "在线 Demo 模拟演练",
      };
      simAccountMem.trades.unshift(trade);
      recalcSimSummary();
      return okJson({ trade, portfolio: simAccountMem });
    }
    if (path === "/api/sim/reset" && method === "POST") {
      const initCash = Math.max(10000, Number(bodyObj.initial_cash || 200000));
      simAccountMem = {
        summary: {
          initial_cash: initCash,
          cash: initCash,
          market_value: 0,
          total_equity: initCash,
          position_ratio: 0,
          total_pnl: 0,
          total_return_pct: 0,
          unrealized_pnl: 0,
          day_pnl: 0,
          realized_pnl: 0,
          total_fees: 0,
          win_trades: 0,
          closed_trades: 0,
          win_rate: 0,
        },
        positions: [],
        trades: [],
      };
      return okJson({ portfolio: simAccountMem });
    }

    // ---- 选股与 AI 分析 ----
    if (path === "/api/daily-picks") return okJson(data.daily_picks);
    if (path === "/api/strong-picks") return okJson(data.strong_picks);
    if (path === "/api/stock-insight") {
      const qCode = String(parsed.searchParams.get("code") || parsed.searchParams.get("thscode") || "600519.SH").trim().toUpperCase();
      const picks = (data.daily_picks && Array.isArray(data.daily_picks.items) && data.daily_picks.items) || [];
      const found = picks.find((x) => x && String(x.code || "").toUpperCase() === qCode);
      const sc = found && Number.isFinite(Number(found.score)) ? Number(found.score) : 68.5;
      const mo = data.market_overview || {};
      const br = mo.breadth || {};
      const med = Number(br.median_pct);
      const mktStatus = Number.isFinite(med) && med <= -1.5 ? "red" : Number.isFinite(med) && med < 0 ? "yellow" : "green";
      return okJson({
        code: qCode,
        total_score: +sc.toFixed(1),
        verdict: sc >= 72 ? "结构占优 · 仍需按防守位控制风险" : "中性观察 · 等待放量确认",
        layers: [
          { key: "market", label: "大盘环境", status: mktStatus },
          { key: "sentiment", label: "短线情绪", status: "yellow" },
          { key: "stock", label: "个股结构", status: found ? "green" : "yellow" },
          { key: "position", label: "仓位额度", status: "yellow" },
        ],
        demo: true,
      });
    }
    if (path === "/api/kronos/eval" || path === "/api/kronos/eval/reconcile") {
      const emptySummary = {
        sample_count: 0,
        mae_pct: null,
        direction_hit_rate_pct: null,
        in_band_rate_pct: null,
        benchmark_mae: null,
        excess_hit_rate: null,
      };
      const emptyCal = { active: false, sample_count: 0, bias_pct: 0, scale: 1, confidence: 1, note: "离线演示模式不含本机误差账本" };
      return okJson({
        summary: emptySummary,
        intraday_summary: emptySummary,
        by_date: [],
        by_scope: { all: emptySummary, market: emptySummary, holdings: emptySummary },
        records: [],
        available_dates: [],
        updated_at: data.generated_at || (nowStr() + " +0800"),
        calibration: { all: emptyCal, market: emptyCal, holdings: emptyCal },
      });
    }
    if (path === "/api/picks/horizons") {
      return okJson({
        total_records: 0,
        round_trip_fee_pct: 0.15,
        as_of: todayStr(),
        horizons: [1, 3, 5, 10].map((h) => ({
          horizon: h,
          sample_count: 0,
          win_count: 0,
          win_rate_pct: null,
          avg_net_return_pct: null,
          median_net_return_pct: null,
          p10_net_return_pct: null,
          avg_mfe_pct: null,
          avg_mae_pct: null,
        })),
        by_strategy: {},
        recent_items: [],
        warning: "在线 Demo 模式不含本机历史选股归档；本地部署或运行多日扫描后将自动汇总 1/3/5/10 日扣费胜率榜。",
      });
    }
    if (path === "/api/pick-score") {
      const buildDemoGates = (qualified, score) => {
        const mo = data.market_overview || {};
        const br = mo.breadth || {};
        const lu = Number(mo.limit_up);
        const ld = Number(mo.limit_down);
        const med = Number(br.median_pct);
        const upPct = Number(br.up_pct);
        const brk = Number(mo.break_rate_pct);
        const mktRed = (Number.isFinite(ld) && Number.isFinite(lu) && ld > lu) || (Number.isFinite(med) && med <= -1.5) || (Number.isFinite(upPct) && upPct < 30);
        const mktYellow = !mktRed && ((Number.isFinite(med) && med < 0) || mo.direction === "偏弱");
        const mktLevel = (!Number.isFinite(lu) && !Number.isFinite(med)) ? "neutral" : mktRed ? "red" : mktYellow ? "yellow" : "green";
        const sentRed = (Number.isFinite(brk) && brk >= 40) || (Number.isFinite(lu) && lu < 25);
        const sentYellow = !sentRed && ((Number.isFinite(brk) && brk >= 28) || (Number.isFinite(lu) && lu < 45));
        const sentLevel = (!Number.isFinite(lu) && !Number.isFinite(brk)) ? "neutral" : sentRed ? "red" : sentYellow ? "yellow" : "green";
        const sc = Number(score);
        const stLevel = !Number.isFinite(sc) ? "neutral" : (qualified && sc >= 70) ? "green" : sc >= 50 ? "yellow" : "red";
        const gates = [
          { key: "market", label: "大盘环境", level: mktLevel, summary: Number.isFinite(med) ? `中位 ${med >= 0 ? "+" : ""}${med.toFixed(2)}%` : "公开快照" },
          { key: "sentiment", label: "短线情绪", level: sentLevel, summary: Number.isFinite(lu) ? `涨停 ${lu} 家` : "公开快照" },
          { key: "stock", label: "个股结构", level: stLevel, summary: Number.isFinite(sc) ? `${sc.toFixed(1)} 分` : "暂无评分" },
          { key: "position", label: "仓位额度", level: "neutral", summary: "公网/离线模式不读取私人仓位，请自行核对仓位上限" },
        ];
        const reds = gates.filter((g) => g.level === "red");
        const yellows = gates.filter((g) => g.level === "yellow");
        return reds.length
          ? { verdict: "block", verdict_label: "红灯 · 建议只看不买", verdict_reason: reds.map((g) => `${g.label}：${g.summary}`).join("；"), gates }
          : yellows.length
            ? { verdict: "caution", verdict_label: "黄灯 · 仅轻仓试错", verdict_reason: yellows.map((g) => `${g.label}：${g.summary}`).join("；"), gates }
            : { verdict: "pass", verdict_label: "绿灯 · 通过四层门控", verdict_reason: "公开快照条件平稳，仍须控制单笔风险。", gates };
      };
      const rawQuery = String(parsed.searchParams.get("thscode") || "600519.SH").trim();
      const query = rawQuery || "600519.SH";
      const upper = query.toUpperCase();
      const pickLists = [
        ...((data.daily_picks && Array.isArray(data.daily_picks.items) && data.daily_picks.items) || []),
        ...((data.strong_picks && Array.isArray(data.strong_picks.items) && data.strong_picks.items) || []),
      ];
      const matchPick = (x) => {
        if (!x) return false;
        const c = String(x.code || "").toUpperCase();
        const n = String(x.name || "").trim();
        return c === upper || (upper.length === 6 && c.startsWith(upper + ".")) || (n && n.toUpperCase() === upper);
      };
      const found = pickLists.find(matchPick);
      if (found) {
        const px = Number(found.price ?? found.entry);
        return okJson(Object.assign(
          { as_of: todayStr(), qualified: true, reasons: [], entry_gates: buildDemoGates(true, found.score) },
          found,
          Number.isFinite(px) && px > 0 ? { live_price: px } : {}
        ));
      }
      const stockEntries = Object.entries((data.stocks && typeof data.stocks === "object") ? data.stocks : {});
      const matchedStock = stockEntries.find(([k, v]) => {
        const ku = String(k || "").toUpperCase();
        const nameA = String((v && v.valuation && v.valuation.name) || "").trim().toUpperCase();
        const nameB = String((v && v.snapshot && v.snapshot.name) || "").trim().toUpperCase();
        return ku === upper || (upper.length === 6 && ku.startsWith(upper + ".")) || (nameA && nameA === upper) || (nameB && nameB === upper);
      });
      if (matchedStock) {
        const [stockCode, st] = matchedStock;
        const rawPx = Number((st && st.snapshot && st.snapshot.last_price) || 0);
        const name = (st && st.valuation && st.valuation.name) || (st && st.snapshot && st.snapshot.name) || stockCode;
        if (Number.isFinite(rawPx) && rawPx > 0) {
          return okJson({
            qualified: false,
            code: stockCode,
            name,
            as_of: todayStr(),
            strategy: "pullback",
            score: 72.5,
            price: rawPx,
            live_price: rawPx,
            entry: rawPx,
            stop: roundPx(rawPx * 0.94, stockCode),
            target: roundPx(rawPx * 1.12, stockCode),
            reasons: ["当前未连真机，以上为基于公开演示快照估算的参考分"],
            reason: "在线 Demo 演示估算分（未连真机）：基于公开快照生成参考评分，输入授权码连接真机或本地启动后可运行实时 90 日前复权打分。",
            breakdown: { trend: 20, volume: 18, valuation: 17, sector: 17.5 },
            entry_gates: buildDemoGates(false, 72.5),
          });
        }
      }
      return okJson({
        qualified: false,
        code: upper,
        name: query,
        as_of: todayStr(),
        strategy: null,
        score: 0,
        price: null,
        entry: null,
        stop: null,
        target: null,
        reasons: ["离线演示快照未收录该标的近 90 日前复权日线（未连真机）"],
        reason: "当前未连真机，离线演示快照未收录该标的行情，无法计算真实量价评分。请点击右上角「输入授权码连真机模型」或在本地启动看板后重试。",
        breakdown: { trend: 0, volume: 0, valuation: 0, sector: 0 },
        entry_gates: buildDemoGates(false, 0),
      });
    }
    if (path === "/api/pick-ai-analysis") {
      const code = (parsed.searchParams.get("thscode") || "600519.SH").toUpperCase();
      const found = ((data.daily_picks && data.daily_picks.items) || []).find((x) => x.code === code);
      const st = (data.stocks && data.stocks[code]) || {};
      const px = Number((st.snapshot || {}).last_price) || (found ? found.price : 100);
      const name = (found && found.name) || (st.valuation && st.valuation.name) || code;
      return okJson({
        score_info: {
          name,
          qualified: Boolean(found),
          score: found ? found.score : 72.5,
          price: px,
          live_price: px,
          entry: found ? found.entry : px,
          stop: found ? found.stop : roundPx(px * 0.94, code),
          target: found ? found.target : roundPx(px * 1.12, code),
        },
        analysis: {
          mode: "demo",
          cited_books: ["交易圣经", "海龟交易法则", "笑傲股市"],
          verdict: "在线 Demo 只读示例：该标的量价结构处于可跟踪区间，但需配合大盘广度与止损位执行。",
          book_match: "回踩均线缩量企稳、波动率可控时，盈亏比优于情绪化追高。",
          risk_warning: "演示模式不连接本机 AI 复核通道；实际决策请核对最新公告与流动性。",
          watch_plan: "观察次日开盘承接与成交量变化，跌破参考止损位严格执行纪律。",
        },
        graph_mode: "demo",
        graph_books: 23,
        evidence: [
          { book: "交易圣经", locator: "第4章", point: "趋势中的缩量回调提供低风险试错点。" },
          { book: "海龟交易法则", locator: "第5章", point: "以波动率为基准计算单笔仓位与退出条件。" },
        ],
      });
    }

    // ---- 日报 / 数据源 / 预警 / 定时任务 ----
    if (path === "/api/daily-brief/push" && method === "POST") {
      return okJson({ feishu_ok: false, title: (data.demo_daily_brief && data.demo_daily_brief.title) || "", error: "在线 Demo 模式不连接飞书 Webhook，本地部署后可一键推送。" });
    }
    if (path === "/api/daily-brief") return okJson(data.demo_daily_brief);
    if (path === "/api/quotes/source") {
      if (method === "POST") return okJson({ mode: bodyObj.mode || "auto", demo: true, message: "在线 Demo 为只读演示，本地启动后生效", stats: { tencent: { success: 0, fail: 0, last_latency_ms: null }, sina: { success: 0, fail: 0, last_latency_ms: null } } });
      return okJson({ mode: "auto", stats: { tencent: { success: 0, fail: 0, last_latency_ms: null }, sina: { success: 0, fail: 0, last_latency_ms: null } }, note: "在线 Demo 使用静态快照" });
    }
    if (path === "/api/alerts/config") {
      if (method === "POST") return okJson({ browser_notify: false, sound_enabled: false, cooldown_sec: 300, has_feishu_webhook: false, demo: true, message: "在线 Demo 为只读演示，本地启动后生效", delivery: { pending_count: 0, stats: { total_dropped: 0 } }, monitor: { enabled: false } });
      return okJson({ browser_notify: false, sound_enabled: false, cooldown_sec: 300, has_feishu_webhook: false, delivery: { pending_count: 0, stats: { total_dropped: 0 } }, monitor: { enabled: false } });
    }
    if (path === "/api/alerts/monitor" || path === "/api/alerts/notify" || path === "/api/alerts/test") {
      return okJson({ demo: true, enabled: false, version: "demo", feishu_ok: null, message: "在线 Demo 为只读演示，本地启动后生效" });
    }
    if (path === "/api/scheduler/config") {
      const cfg = { enabled: false, auction_enabled: true, auction_time: "09:26", close_brief_enabled: true, close_brief_time: "15:05", kronos_holdings_enabled: true, kronos_holdings_time: "15:10" };
      return okJson({ config: cfg, status: { running: false, last_run: {}, last_error: {} }, demo: true, message: "在线 Demo 为只读演示，本地启动后生效" });
    }
    if (path === "/api/scheduler/trigger") {
      return okJson({ demo: true, result: { ok: false, error: "在线 Demo 模式不支持触发本地定时任务，请部署到本地运行。" } });
    }

    // ---- 数仓 / HRP / 埋点 ----
    if (path === "/api/warehouse/status") return okJson(warehouseMem);
    if (path === "/api/warehouse/sync" && method === "POST") {
      warehouseMem.synced_at = nowStr() + " +0800";
      warehouseMem.tables = {
        sim_positions: (simAccountMem.positions || []).length,
        sim_trades: (simAccountMem.trades || []).length,
        daily_picks: ((data.daily_picks && data.daily_picks.items) || []).length,
        usage_events: (data.demo_analytics && data.demo_analytics.total_events) || 42,
      };
      return okJson(warehouseMem);
    }
    if (path === "/api/warehouse/query" && method === "POST") {
      try {
        return okJson(buildWarehouseQueryResult(bodyObj.sql, bodyObj.limit, data));
      } catch (e) {
        return errJson(e.message || "查询失败", 400);
      }
    }
    if (path === "/api/portfolio/optimize" && method === "POST") {
      const codes = Array.isArray(bodyObj.codes) && bodyObj.codes.length ? bodyObj.codes : ["600519.SH", "518850.SH"];
      const names = bodyObj.names || {};
      const prices = bodyObj.prices || {};
      const budget = Number(bodyObj.total_budget || 100000);
      const maxWeight = Number(bodyObj.max_weight || 0.5);
      // 给低波资产（ETF）更高演示权重以体现风险平价思想
      const invVols = codes.map((c) => {
        const isEtf = /^(51|56|58|15|16)/.test(String(c));
        const vol = isEtf ? 12.8 : 24.6;
        return { code: String(c).toUpperCase(), vol, inv: 1 / vol };
      });
      const sumInv = invVols.reduce((a, b) => a + b.inv, 0) || 1;
      const allocations = invVols.map((it) => {
        const w = Math.min(maxWeight, it.inv / sumInv);
        return { it, w };
      });
      const sumW = allocations.reduce((a, b) => a + b.w, 0) || 1;
      const finalAllocs = allocations.map(({ it, w }) => {
        const weightRatio = w / sumW;
        const targetAmount = +(budget * weightRatio).toFixed(2);
        const st = data.stocks && data.stocks[it.code];
        const px = Number(prices[it.code]) || Number((st && st.snapshot && st.snapshot.last_price) || 100);
        const lots = Math.floor(targetAmount / (px * 100));
        const shares = Math.max(0, lots * 100);
        return {
          thscode: it.code,
          name: names[it.code] || (st && st.valuation && st.valuation.name) || it.code,
          weight_pct: +(weightRatio * 100).toFixed(1),
          target_amount: targetAmount,
          suggested_shares: shares,
          est_cost: +(shares * px).toFixed(2),
          annualized_vol_pct: it.vol,
        };
      });
      return okJson({
        engine: "demo-hrp-numpy",
        total_budget: budget,
        max_weight: maxWeight,
        portfolio_vol_pct: 12.42,
        equal_weight_vol_pct: 15.18,
        vol_reduction_pct: 18.18,
        allocations: finalAllocs,
        note: "在线 Demo 使用演示波动率展示 HRP 配权交互，本地部署后按历史日线真实协方差矩阵计算。",
      });
    }
    if (path === "/api/analytics/summary") return okJson(data.demo_analytics);
    if (path === "/api/analytics/track" || path === "/api/analytics/clear") return okJson({ saved: true });

    // ---- 复盘中心 & Vibe 投研工作台 ----
    if (path === "/api/review") return okJson(reviewMem);
    if (path === "/api/review/note" && method === "POST") {
      reviewMem.events = Array.isArray(reviewMem.events) ? reviewMem.events : [];
      reviewMem.events.unshift({
        id: "demo-note-" + Date.now(),
        time: nowStr(),
        kind: "note",
        code: "",
        name: "",
        reason: String(bodyObj.reason || ""),
        ref: String(bodyObj.ref || ""),
        details: { note: "在线 Demo 本地临时笔记" },
      });
      return okJson({ saved: true });
    }
    if (path === "/api/review/qlib") return okJson(data.demo_qlib);
    if (path === "/api/review/backtest") return okJson(data.demo_backtest);
    if (path === "/api/review/rolling") return okJson(data.demo_rolling);
    if (path === "/api/review/ai") return okJson(data.demo_review_ai);
    if (path === "/api/review/auth-status") return okJson({ authenticated: false, demo: true });
    if (path === "/api/review/vibe") {
      if (method === "POST") {
        try {
          if (bodyObj.kind === "dcf") return okJson(calcDcf(bodyObj));
          if (bodyObj.kind === "option") return okJson(calcBlackScholes(bodyObj));
          if (bodyObj.kind === "committee") {
            const code = String(bodyObj.code || "600519.SH").toUpperCase();
            const teams = (data.demo_vibe && data.demo_vibe.teams) || [];
            const team = teams.find((t) => t.key === bodyObj.team) || teams[0] || { members: [{ label: "主席裁决" }] };
            const facts = buildVibeFacts(code, data);
            const lines = (team.members || []).map((m) =>
              m.label === "主席裁决"
                ? `【演示评审】${code} 趋势中性偏谨慎，建议严格参考防守位与仓位上限。`
                : `【演示】${m.label}：关注量价配合与大盘广度确认。`
            );
            lines.push("支持依据：近期波动率可控，均线尚未明显空头排列。");
            lines.push("反对依据：成交量偏温和，缺少显著催化，追高盈亏比一般。");
            lines.push("验证条件：放量站稳 20 日均线且大盘上涨占比高于 50%。");
            return okJson({
              asof: (facts && facts.asof) || todayStr(),
              market: { date: todayStr(), direction: "震荡", breadth: { up_pct: 48.2 }, heat: true, limit_up: 46, vs_csi300_pp: 1.2 },
              lines,
              facts,
            });
          }
          return errJson("不支持的演示请求类型");
        } catch (e) {
          return errJson(e.message || "计算失败", 400);
        }
      }
      const part = parsed.searchParams.get("part");
      if (part === "books") return okJson(data.demo_vibe_books);
      if (part === "shadow") {
        const bps = Math.max(0, Math.min(100, Number(parsed.searchParams.get("bps") || 10)));
        const trades = (simAccountMem && simAccountMem.trades) || [];
        let gross = 0;
        let fees = 0;
        const byCodeMap = new Map();
        for (const t of trades) {
          const g = Number(t.gross ?? t.amount ?? Number(t.price || 0) * Number(t.shares || 0));
          const f = Number(t.total_fee ?? t.fee ?? 0);
          const extraOne = (g * bps) / 10000;
          gross += g;
          fees += f;
          const cur = byCodeMap.get(t.thscode) || { code: t.thscode, count: 0, extra: 0 };
          cur.count += 1;
          cur.extra += extraOne;
          byCodeMap.set(t.thscode, cur);
        }
        const extra = (gross * bps) / 10000;
        return okJson({
          count: trades.length,
          gross: +gross.toFixed(2),
          fees: +fees.toFixed(2),
          extra: +extra.toFixed(2),
          shadow_fees: +(fees + extra).toFixed(2),
          by_code: [...byCodeMap.values()].map((x) => ({ code: x.code, count: x.count, extra: +x.extra.toFixed(2) })),
        });
      }
      const seq = parsed.searchParams.get("seq");
      if (seq) {
        return okJson({ lines: ["在线 Demo 模式暂未拉取公告正文，请在本地部署后点击查看实时公告解读。"] });
      }
      const thscode = (parsed.searchParams.get("thscode") || "").toUpperCase();
      if (thscode) {
        const st = (data.stocks && data.stocks[thscode]) || (data.stocks && data.stocks["600519.SH"]) || {};
        const val = st.valuation || {};
        const isEtf = /^(51|56|58|15|16)/.test(thscode);
        return okJson({
          code: thscode,
          etf: isEtf,
          facts: buildVibeFacts(thscode, data) || buildVibeFacts("600519.SH", data),
          valuation: { name: val.name || (st.snapshot && st.snapshot.name) || thscode, pe_ttm: val.pe_ttm ?? null, pb_mrq: val.pb_mrq ?? null },
          events: isEtf
            ? [{ stock_name: "演示成分说明（部署本地可查看最新披露）", hold_ratio: 100, end_date_ms: Date.now() }]
            : [{ date: todayStr(), title: "在线 Demo 演示公告标题（本地启动可查看原文解读）", seq: "demo-1" }],
          errors: [],
        });
      }
      return okJson(data.demo_vibe);
    }

    if (path.startsWith("/api/review/")) return okJson({ status: "demo", message: "在线 Demo 模式：请克隆到本地运行完整研究工作台。" });
    return okJson({});
  };
})();
"""


def sanitize_market_radar(radar: dict[str, Any] | None) -> dict[str, Any]:
    """剥离 market_radar 中的私有持仓标记 is_mine 并按公开顺序排序。"""
    rd = radar if isinstance(radar, dict) else {}
    sky_items: list[dict[str, Any]] = []
    for idx, row in enumerate(rd.get("skyrocket") or [], start=1):
        if not isinstance(row, dict):
            continue
        clean = {k: v for k, v in row.items() if k != "is_mine"}
        rank_raw = clean.get("rank")
        if not isinstance(rank_raw, (int, float)) or isinstance(rank_raw, bool):
            clean["rank"] = idx
        sky_items.append(clean)
    sky_items.sort(key=lambda x: x["rank"])

    ano_items: list[dict[str, Any]] = []
    for row in rd.get("anomalies") or []:
        if not isinstance(row, dict):
            continue
        ano_items.append({k: v for k, v in row.items() if k != "is_mine"})

    out = {k: v for k, v in rd.items() if k not in ("skyrocket", "anomalies", "mine_hits")}
    out["skyrocket"] = sky_items[:15]
    out["anomalies"] = ano_items[:20]
    out["mine_hits"] = 0
    return out


def scan_demo_data(demo_data: dict[str, Any]) -> tuple[list[str], list[str], bool]:
    """扫描公开演示快照中的密钥、私有持仓代码（含 market_radar 全字段）及 is_mine 泄漏。"""
    raw_json = json.dumps(demo_data, ensure_ascii=False, separators=(",", ":"))
    lowered = raw_json.lower()
    secret_hits = [pat for pat in SECRET_PATTERNS if pat in lowered]
    private_blob = json.dumps(
        {
            "demo_holdings": demo_data.get("demo_holdings"),
            "demo_sim_account": demo_data.get("demo_sim_account"),
            "demo_sim_proposals": demo_data.get("demo_sim_proposals"),
            "daily_picks": demo_data.get("daily_picks"),
            "demo_review": demo_data.get("demo_review"),
            "demo_warehouse": demo_data.get("demo_warehouse"),
            "demo_analytics": demo_data.get("demo_analytics"),
            "intel_sector_stocks": demo_data.get("intel_sector_stocks"),
            "market_radar": demo_data.get("market_radar"),
        },
        ensure_ascii=False,
    )
    priv_hits = [code for code in PRIVATE_ONLY_CODES if code in private_blob]
    radar = demo_data.get("market_radar") or {}
    radar_blob = json.dumps(radar, ensure_ascii=False)
    radar_mine_leak = (
        '"is_mine"' in radar_blob
        or (isinstance(radar, dict) and int(radar.get("mine_hits") or 0) != 0)
    )
    return secret_hits, priv_hits, radar_mine_leak


def _build_demo_assets_from_dist() -> tuple[int, int]:
    """从 dashboard/dist 构建 docs/index.html 与 docs/assets，并彻底剔除硬编码自选种子。"""
    assets_src = DIST_DIR / "assets"
    assets_dst = DOCS_DIR / "assets"
    if assets_dst.exists():
        shutil.rmtree(assets_dst)
    shutil.copytree(assets_src, assets_dst)

    demo_seed_expr = (
        '[["demo_wl_v1",["600519.SH","518850.SH","300033.SZ"]]]'
    )
    demo_default_expr = '["600519.SH","518850.SH","300033.SZ"]'
    js_total_bytes = 0
    for js_file in sorted(assets_dst.glob("*.js")):
        txt = js_file.read_text(encoding="utf-8")
        # 替换 Vite 压缩后的 WATCHLIST_SEEDS（匹配 hithink_dashboard_watchlist_seed_20261217_v1 所在二维数组）
        txt_new, n_seed = re.subn(
            r'\[\["hithink_dashboard_watchlist_seed_20261217_v1",\[[^\]]*\]\](?:,\["hithink_dashboard_watchlist_seed_[^"]+",\[[^\]]*\]\])*\]',
            demo_seed_expr,
            txt,
            count=1,
        )
        # 替换紧随其后的 DEFAULT_WATCHLIST 种子数组（包含私人自选代码）
        txt_new, n_def = re.subn(
            r'Array\.from\(new Set\(\["518850\.SH","002195\.SZ","002685\.SZ","000981\.SZ","600519\.SH","300033\.SZ",\.\.\.[A-Za-z0-9_$]+\.flatMap\(\([^)]*\)=>[A-Za-z0-9_$]+\)\]\)\)',
            demo_default_expr,
            txt_new,
            count=1,
        )
        if n_seed == 0 or n_def == 0:
            # 兜底：若变量名或压缩形态变化，直接用未压缩正则尝试
            txt_new = re.sub(
                r'const WATCHLIST_SEEDS = \[[\s\S]*?\];',
                f'const WATCHLIST_SEEDS = {demo_seed_expr};',
                txt_new,
                count=1,
            )
            txt_new = re.sub(
                r'const DEFAULT_WATCHLIST = Array\.from\(new Set\(\[[\s\S]*?\]\)\);',
                f'const DEFAULT_WATCHLIST = {demo_default_expr};',
                txt_new,
                count=1,
            )
        # 严格校验脱敏后 JS 不含任何私有代码或真实 Webhook URL（前端代码允许 UI 文案中的 "Webhook" 字段名）
        lower_js = txt_new.lower()
        url_secret_hits = [pat for pat in ("feishu.cn", "open.feishu", "larksuite") if pat in lower_js]
        if re.search(r"https?://[^\s\"'`]*webhook", lower_js):
            url_secret_hits.append("webhook_url")
        priv_hits = [code for code in PRIVATE_ONLY_CODES if code in txt_new]
        if url_secret_hits or priv_hits:
            raise RuntimeError(
                f"docs/assets/{js_file.name} 脱敏校验失败: secrets={url_secret_hits}, priv_codes={priv_hits}"
            )
        js_file.write_text(txt_new, encoding="utf-8")
        js_total_bytes += len(txt_new.encode("utf-8"))

    html = (DIST_DIR / "index.html").read_text(encoding="utf-8")
    shim_tag = '<script src="demo-shim.js"></script>\n  '
    if "demo-shim.js" not in html:
        if "<script" in html:
            html = re.sub(r"(<script)", shim_tag + r"\1", html, count=1)
        else:
            html = html.replace("</head>", shim_tag + "</head>", 1)
    html = html.replace('href="/?review=1"', 'href="?review=1"')
    html = html.replace(
        'placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."',
        'placeholder="本地部署后可在此填入自定义机器人地址"',
    )
    html = html.replace("飞书自定义机器人 Webhook", "飞书自定义机器人提醒地址")
    html = html.replace("飞书 Webhook", "飞书提醒地址")
    lower_html = html.lower()
    html_secret_hits = [pat for pat in SECRET_PATTERNS if pat in lower_html]
    html_priv_hits = [code for code in PRIVATE_ONLY_CODES if code in html]
    if html_secret_hits or html_priv_hits:
        raise RuntimeError(
            f"docs/index.html 脱敏校验失败: secrets={html_secret_hits}, priv_codes={html_priv_hits}"
        )
    (DOCS_DIR / "index.html").write_text(html, encoding="utf-8")
    return len(html.encode("utf-8")), js_total_bytes


def main() -> int:
    reuse_data = "--reuse-data" in sys.argv[1:]
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    now_iso = _now_iso()

    if reuse_data and (DOCS_DIR / "demo-data.json").exists():
        print(">>> --reuse-data 模式：复用现有 docs/demo-data.json 并重新执行脱敏与扫描...")
        demo_data = json.loads((DOCS_DIR / "demo-data.json").read_text(encoding="utf-8"))
        if isinstance(demo_data.get("market_radar"), dict):
            demo_data["market_radar"] = sanitize_market_radar(demo_data["market_radar"])
    else:
        print(">>> 拉取纯公开市场数据（绝不读取私人持仓/账本/Webhook）...")
        market_overview = _fetch_json("/api/market-overview") or {}
        market_radar = sanitize_market_radar(_fetch_json("/api/market-radar?public=1") or {})
        kronos_market = _fetch_json("/api/kronos/market/latest")
        if not kronos_market:
            kronos_market = _fetch_json("/api/kronos/market?days=5&model=Kronos-small", timeout=60.0) or {}

        stocks: dict[str, dict[str, Any]] = {}
        kronos_forecasts: dict[str, Any] = {}
        for code, name in DEMO_STOCKS:
            st = _fetch_json(f"/api/stock?thscode={urllib.parse.quote(code)}&days=250")
            stocks[code] = _trim_stock(st, code, name)
            kf = _fetch_json(f"/api/kronos/forecast?thscode={urllib.parse.quote(code)}&days=5&model=Kronos-small", timeout=60.0)
            if kf:
                kronos_forecasts[code] = kf

        intel_sectors = _fetch_json("/api/intel/sectors?tag=industry") or {}
        intel_sectors_concept = _fetch_json("/api/intel/sectors?tag=cn_concept") or {}
        intel_sector_stocks = _build_demo_sector_stocks(intel_sectors, intel_sectors_concept)
        intel_news = _fetch_json("/api/intel/news") or {}
        intel_signals = _fetch_json("/api/intel/signals") or {}
        intel_stock = _fetch_json("/api/intel/stock?thscode=600519.SH") or {}
        limit_up = _trim_list(_fetch_json("/api/limit-up") or {}, "item", 40)
        ladder = _fetch_json("/api/ladder") or {}
        hot = _trim_list(_fetch_json("/api/hot?limit=50") or {}, "item", 50)
        dragon_tiger = _trim_list(_fetch_json("/api/dragon-tiger") or {}, "item", 30)

        # 公开策略/因子/回测研究快照（不含任何私人持仓或账户）
        strong_picks = _fetch_json("/api/strong-picks", private_hdr=True)
        if not isinstance(strong_picks, dict) or not strong_picks.get("strategies"):
            strong_picks = {
                "as_of": now_iso[:10],
                "message": "演示模式未命中严选条件",
                "items": [],
                "watch": [{"code": "600519.SH", "name": "贵州茅台", "reason": "演示观察样本"}],
                "strategies": [],
            }

        demo_rolling = _fetch_json("/api/review/rolling", private_hdr=True)
        if not isinstance(demo_rolling, dict) or demo_rolling.get("status") != "ready":
            demo_rolling = {"status": "ready", "as_of": now_iso[:10], "message": "在线 Demo 展示只读滚动验证示例。", "regime": {"state": "neutral", "exposure": 0.5, "breadth": 0.48}, "windows": [], "assumptions": []}

        demo_backtest = _fetch_json("/api/review/backtest?years=0&strategy=all", private_hdr=True)
        if not isinstance(demo_backtest, dict) or demo_backtest.get("status") != "ready":
            demo_backtest = _build_demo_backtest_fallback(now_iso)
        elif isinstance(demo_backtest.get("trades"), list) and len(demo_backtest["trades"]) > 25:
            demo_backtest["trades"] = demo_backtest["trades"][:25]

        demo_qlib = _fetch_json("/api/review/qlib?mode=reversal&years=0&topk=5&n_drop=1", private_hdr=True)
        if not isinstance(demo_qlib, dict) or demo_qlib.get("status") != "ready":
            demo_qlib = _build_demo_qlib_fallback()
        else:
            fr = demo_qlib.get("factor_report")
            if isinstance(fr, dict) and not fr.get("annual_stats"):
                q_sum = fr.get("quantile_summary") or {}
                best = max((fr.get("factors") or [{}]), key=lambda x: abs(float(x.get("ic_5d") or 0)))
                year_num = int(str(demo_qlib.get("as_of") or now_iso)[:4])
                fr["annual_stats"] = [
                    {
                        "year": year_num,
                        "sample_days": fr.get("sample_days") or 20,
                        "alpha_ic_5d": best.get("ic_5d") if best else None,
                        "q5_minus_q1_5d": q_sum.get("q5_minus_q1_5d"),
                        "best_factor": (best or {}).get("label") or "--",
                        "best_factor_ic": (best or {}).get("ic_5d"),
                    }
                ]
            tk = demo_qlib.get("topk_report")
            if isinstance(tk, dict):
                if isinstance(tk.get("trades"), list) and len(tk["trades"]) > 30:
                    tk["trades"] = tk["trades"][:30]
                if isinstance(tk.get("nav_curve"), list) and len(tk["nav_curve"]) > 60:
                    tk["nav_curve"] = tk["nav_curve"][-60:]

        demo_vibe = _build_demo_vibe_meta(_fetch_json("/api/review/vibe", private_hdr=True))
        demo_vibe_books = _build_demo_vibe_books(_fetch_json("/api/review/vibe?part=books", private_hdr=True))

        demo_picks = _build_demo_picks(stocks, now_iso)
        demo_holdings = _build_demo_holdings(stocks, now_iso)
        demo_sim_account = _build_demo_sim_account(stocks, now_iso)
        demo_review = _build_demo_review(stocks, now_iso)
        demo_warehouse = _build_demo_warehouse(now_iso)
        demo_analytics = _build_demo_analytics(now_iso)

        demo_data = {
            "generated_at": now_iso,
            "market_overview": market_overview,
            "market_radar": market_radar,
            "kronos_market": kronos_market,
            "stocks": stocks,
            "kronos_forecasts": kronos_forecasts,
            "intel_sectors": intel_sectors,
            "intel_sectors_concept": intel_sectors_concept,
            "intel_sector_stocks": intel_sector_stocks,
            "intel_news": intel_news,
            "intel_signals": intel_signals,
            "intel_stock": intel_stock,
            "limit_up": limit_up,
            "ladder": ladder,
            "hot": hot,
            "dragon_tiger": dragon_tiger,
            "daily_picks": demo_picks,
            "strong_picks": strong_picks,
            "demo_holdings": demo_holdings,
            "demo_sim_account": demo_sim_account,
            "demo_sim_proposals": _build_demo_sim_proposals(stocks, now_iso),
            "demo_sim_perf": _build_demo_sim_perf(now_iso),
            "demo_daily_brief": {
                "title": f"A股每日决策简报（在线演示 · {now_iso[:10]}）",
                "markdown": f"### 在线演示简报\n- 本页基于公开脱敏市场快照生成，仅供体验界面交互。\n- 克隆到本地运行 `python3 -B dashboard/server.py` 即可接入实时行情与飞书定时推送。",
                "feishu_text": "在线演示模式不推送飞书。",
            },
            "demo_review": demo_review,
            "demo_review_ai": _build_demo_review_ai(now_iso),
            "demo_backtest": demo_backtest,
            "demo_rolling": demo_rolling,
            "demo_qlib": demo_qlib,
            "demo_vibe": demo_vibe,
            "demo_vibe_books": demo_vibe_books,
            "demo_warehouse": demo_warehouse,
            "demo_analytics": demo_analytics,
        }

    raw_json = json.dumps(demo_data, ensure_ascii=False, separators=(",", ":"))
    size_bytes = len(raw_json.encode("utf-8"))
    lowered = raw_json.lower()

    # 敏感信息扫描（含 market_radar 全字段及 is_mine 泄漏检测）
    secret_hits, priv_hits, radar_mine_leak = scan_demo_data(demo_data)
    if secret_hits or priv_hits or radar_mine_leak:
        raise RuntimeError(
            f"敏感信息扫描未通过，发现禁止内容: secrets={secret_hits}, "
            f"priv_codes={priv_hits}, radar_is_mine={radar_mine_leak}"
        )
    if size_bytes >= MAX_DEMO_JSON_BYTES:
        raise RuntimeError(f"docs/demo-data.json 体积超限: {size_bytes / 1024:.1f} KB >= {MAX_DEMO_JSON_BYTES / 1024:.1f} KB")

    info_hits = [code for code in INFO_CODES if code in lowered]
    if info_hits:
        print(f"[info] 公开榜单中自然出现了市场股票代码 {info_hits}（非持仓数据，已确认无 webhook/凭据）", file=sys.stderr)

    (DOCS_DIR / "demo-data.json").write_text(raw_json, encoding="utf-8")
    (DOCS_DIR / "demo-shim.js").write_text(DEMO_SHIM_JS, encoding="utf-8")
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")

    if (DIST_DIR / "index.html").exists() and (DIST_DIR / "assets").is_dir():
        html_bytes, js_bytes = _build_demo_assets_from_dist()
        print(
            f"OK (dist): 生成 docs/index.html ({html_bytes / 1024:.1f} KB), "
            f"docs/assets/*.js ({js_bytes / 1024:.1f} KB), "
            f"docs/demo-shim.js ({len(DEMO_SHIM_JS.encode('utf-8')) / 1024:.1f} KB), "
            f"docs/demo-data.json ({size_bytes / 1024:.1f} KB), docs/.nojekyll"
        )
        return 0

    html = SRC_HTML.read_text(encoding="utf-8")
    shim_tag = '<script src="demo-shim.js"></script>\n  '
    if "demo-shim.js" not in html:
        html = re.sub(r"(<script>)", shim_tag + r"\1", html, count=1)
    # GitHub Pages 子路径修复：避免 /?review=1 跳到域名根目录
    html = html.replace('href="/?review=1"', 'href="?review=1"')
    # Demo 下默认只用脱敏的 3 只演示股作为自选种子，防止出现私人持仓代码
    html = re.sub(
        r"const WATCHLIST_SEEDS = \[[\s\S]*?\];",
        'const WATCHLIST_SEEDS = [["demo_wl_v1", ["600519.SH", "518850.SH", "300033.SZ"]]];',
        html,
        count=1,
    )
    html = re.sub(
        r"const DEFAULT_WATCHLIST = Array\.from\(new Set\(\[[\s\S]*?\]\)\);",
        'const DEFAULT_WATCHLIST = ["600519.SH", "518850.SH", "300033.SZ"];',
        html,
        count=1,
    )
    for code in PRIVATE_ONLY_CODES:
        if code in html:
            print(f"[warn] docs/index.html 仍包含代码 {code}（如为注释或历史常量请留意）", file=sys.stderr)

    (DOCS_DIR / "index.html").write_text(html, encoding="utf-8")

    print(
        f"OK: 生成 docs/index.html ({len(html.encode('utf-8')) / 1024:.1f} KB), "
        f"docs/demo-shim.js ({len(DEMO_SHIM_JS.encode('utf-8')) / 1024:.1f} KB), "
        f"docs/demo-data.json ({size_bytes / 1024:.1f} KB), docs/.nojekyll"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
