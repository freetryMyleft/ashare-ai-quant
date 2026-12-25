#!/usr/bin/env python3
"""构建 GitHub Pages 静态交互式在线 Demo（docs/index.html + demo-shim.js + demo-data.json）。

严格安全原则：
- 仅从本机看板拉取纯公开行情与公开 Kronos 预测快照；
- 绝不读取或导出 /api/local-holdings、真实 /api/sim/account、/api/alerts/config 或飞书 Webhook；
- 所有持仓、模拟仓、数仓、埋点均为 100% 虚构脱敏的演示数据；
- 生成完成后自动扫描 docs/demo-data.json，发现敏感关键词直接中止。
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SRC_HTML = ROOT / "dashboard" / "index.html"
DOCS_DIR = ROOT / "docs"
BASE_URL = "http://127.0.0.1:8787"
SH_TZ = timezone(timedelta(hours=8))

DEMO_STOCKS: list[tuple[str, str]] = [
    ("600519.SH", "贵州茅台"),
    ("518850.SH", "黄金ETF华夏"),
    ("300033.SZ", "同花顺"),
]

# 仅严格扫描私人凭据 / webhook / 持仓私密结构（公开热股榜/连板榜可能自然出现任意 A 股代码）
FORBIDDEN_PATTERNS = [
    "feishu.cn",
    "open.feishu",
    "larksuite",
    "webhook",
    "002195",
    "000981",
    "159327",
]
# 同时只校验 demo_holdings / demo_sim_account / daily_picks 中绝不出现任何私人代码
PRIVATE_ONLY_CODES = ["002195", "002685", "000981", "159327"]


def _now_iso() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S +0800")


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
            "snapshot": {"thscode": code, "name": name, "last_price": 100.0, "prev_price": 100.0, "price_change": 0.0, "price_change_ratio_pct": 0.0},
            "valuation": {"thscode": code, "name": name},
            "history": [],
            "history_adjust": "forward",
            "snapshot_timestamp": int(datetime.now(SH_TZ).timestamp() * 1000),
        }
    out = dict(stock)
    hist = out.get("history")
    if isinstance(hist, list) and len(hist) > 160:
        out["history"] = hist[-160:]
    return out


def _trim_list(payload: Any, key: str = "item", limit: int = 35) -> Any:
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    if isinstance(out.get(key), list) and len(out[key]) > limit:
        out[key] = out[key][:limit]
    return out


def _build_demo_holdings(stocks: dict[str, dict[str, Any]], now_iso: str) -> dict[str, Any]:
    p1 = float(((stocks["600519.SH"].get("snapshot") or {}).get("last_price")) or 1528.0)
    p2 = float(((stocks["518850.SH"].get("snapshot") or {}).get("last_price")) or 7.56)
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
    p_etf = float(((stocks["518850.SH"].get("snapshot") or {}).get("last_price")) or 7.56)
    p_ths = float(((stocks["300033.SZ"].get("snapshot") or {}).get("last_price")) or 280.0)
    c_etf = round(p_etf * 0.955, 3)
    c_ths = round(p_ths * 0.975, 2)
    mv_etf = round(p_etf * 3000, 2)
    mv_ths = round(p_ths * 100, 2)
    mv_total = round(mv_etf + mv_ths, 2)
    pnl_etf = round((p_etf - c_etf) * 3000, 2)
    pnl_ths = round((p_ths - c_ths) * 100, 2)
    initial_cash = 200000.0
    cash = round(initial_cash - (c_etf * 3000 + c_ths * 100) + 1850.0 - 45.0, 2)
    total_equity = round(cash + mv_total, 2)
    today = now_iso[:10]
    d1 = (datetime.now(SH_TZ) - timedelta(days=5)).strftime("%Y-%m-%d")
    d2 = (datetime.now(SH_TZ) - timedelta(days=3)).strftime("%Y-%m-%d")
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
            "realized_pnl": 1850.0,
            "total_fees": 45.0,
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
            {"id": "demo-1", "time": f"{d1} 10:15:00", "side": "buy", "thscode": "518850.SH", "name": "黄金ETF华夏", "price": c_etf, "shares": 3000, "amount": round(c_etf * 3000, 2), "fee": 5.6, "reason": "演示回踩 MA20 建仓"},
            {"id": "demo-2", "time": f"{d2} 14:20:00", "side": "buy", "thscode": "300033.SZ", "name": "同花顺", "price": c_ths, "shares": 100, "amount": round(c_ths * 100, 2), "fee": 7.0, "reason": "演示突破放量试错"},
            {"id": "demo-3", "time": f"{today} 09:45:00", "side": "sell", "thscode": "600519.SH", "name": "贵州茅台", "price": 1520.0, "shares": 100, "amount": 152000.0, "fee": 32.4, "reason": "演示逢高锁利（虚构记录）"},
        ],
    }


def _build_demo_picks(stocks: dict[str, dict[str, Any]], now_iso: str) -> dict[str, Any]:
    items = []
    specs = [
        ("600519.SH", "贵州茅台", "白酒", "pullback", 78.5, "演示样本：缩量回踩均线企稳，关注防守位支撑。"),
        ("518850.SH", "黄金ETF华夏", "贵金属", "breakout", 82.0, "演示样本：避险主线强势，沿 5 日线趋势跟踪。"),
        ("300033.SZ", "同花顺", "金融科技", "breakout", 74.2, "演示样本：板块成交活跃，量价共振但注意追高控制仓位。"),
    ]
    for code, name, sec, strat, score, reason in specs:
        p = float(((stocks[code].get("snapshot") or {}).get("last_price")) or 100.0)
        items.append({
            "code": code,
            "name": name,
            "sector": sec,
            "sector_code": sec,
            "strategy": strat,
            "score": score,
            "price": p,
            "entry": p,
            "stop": round(p * 0.94, 3 if p < 20 else 2),
            "target": round(p * 1.12, 3 if p < 20 else 2),
            "reason": reason,
            "breakdown": {"trend": 22, "volume": 19, "valuation": 18, "sector": 19.5},
            "model_note": "演示模式展示结构（本地运行可启用 23 册书 AI 复审）。",
            "ai_review": {"mode": "demo", "summary": "在线 Demo 使用脱敏公开快照，不调用本机 AI 通道。"},
            "graph": {"mode": "demo", "books": 23, "evidence": []},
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


DEMO_SHIM_JS = r"""/* GitHub Pages 在线 Demo 拦截层：纯静态读取 demo-data.json，零真实账户数据 */
(function () {
  if (window.__ASHARE_DEMO_SHIM__) return;
  window.__ASHARE_DEMO_SHIM__ = true;

  // 隔离 localStorage，避免和用户本地 127.0.0.1 冲突（同一域名下）
  const origFetch = window.fetch.bind(window);
  let demoDataPromise = null;
  let simAccountMem = null;

  function loadDemoData() {
    if (!demoDataPromise) {
      demoDataPromise = origFetch("demo-data.json", { cache: "no-store" })
        .then((r) => r.json())
        .then((d) => {
          simAccountMem = JSON.parse(JSON.stringify(d.demo_sim_account || { summary: {}, positions: [], trades: [] }));
          return d;
        });
    }
    return demoDataPromise;
  }

  function okJson(data, status = 200) {
    return new Response(
      JSON.stringify({ ok: true, data, error: null, fetched_at: new Date().toISOString().replace("T", " ").slice(0, 19) + " +0800" }),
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

  function injectBanner() {
    if (document.getElementById("demoModeBanner")) return;
    const bar = document.createElement("div");
    bar.id = "demoModeBanner";
    bar.style.cssText = [
      "position:sticky", "top:0", "z-index:9999",
      "display:flex", "flex-wrap:wrap", "align-items:center", "justify-content:center", "gap:10px",
      "padding:7px 14px", "font-size:12px",
      "background:rgba(15,23,42,0.92)", "color:#f8fafc",
      "border-bottom:1px solid rgba(242,201,107,0.4)", "backdrop-filter:blur(8px)"
    ].join(";");
    bar.innerHTML =
      '<span><strong>在线体验 Demo</strong> · 使用脱敏公开市场快照（持仓/模拟仓均为虚构演示数据，不连实盘）</span>' +
      '<a href="https://github.com/freetryMyleft/ashare-ai-quant" target="_blank" rel="noopener" style="color:#f2c96b;text-decoration:underline;font-weight:600;">GitHub 源码与本地部署 →</a>' +
      '<button type="button" style="background:transparent;color:#94a3b8;border:1px solid rgba(148,163,184,0.35);border-radius:4px;padding:1px 7px;cursor:pointer;font-size:11px;">收起</button>';
    bar.querySelector("button").addEventListener("click", () => bar.remove());
    document.body.prepend(bar);
  }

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

    const data = await loadDemoData();
    const path = parsed.pathname;
    const method = ((init && init.method) || "GET").toUpperCase();
    let bodyObj = {};
    if (init && typeof init.body === "string" && init.body.trim()) {
      try { bodyObj = JSON.parse(init.body); } catch {}
    }

    if (path === "/api/market-overview") return okJson(data.market_overview);
    if (path === "/api/market-radar") return okJson(data.market_radar);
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
          items.push(Object.assign({}, st.snapshot, { thscode: c, quote_ts: st.snapshot_timestamp || Date.now() }));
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
        asset_type: c.startsWith("51") ? "fund-etf" : "a-share",
      }));
      return okJson({ item: all.filter((x) => !q || x.thscode.toLowerCase().includes(q) || x.name.toLowerCase().includes(q)) });
    }
    if (path === "/api/local-holdings") return okJson(data.demo_holdings);
    if (path === "/api/position-risk" && method === "POST") return okJson(calcRisk(bodyObj.items));
    if (path === "/api/sim/account") return okJson(simAccountMem);
    if (path === "/api/sim/proposals") return okJson({ status: "ready", items: [], buy_proposals: [], sell_proposals: [], note: "在线 Demo 模式展示预置持仓与交易交互。" });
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
    if (path === "/api/sim/order" && method === "POST") {
      const code = String(bodyObj.thscode || "").toUpperCase();
      const side = bodyObj.side === "sell" ? "sell" : "buy";
      const shares = Math.max(100, Math.round(Number(bodyObj.shares || 100) / 100) * 100);
      const price = Number(bodyObj.price || (((data.stocks[code] || {}).snapshot || {}).last_price) || 100);
      simAccountMem.trades.unshift({
        id: "demo-" + Date.now(),
        time: new Date().toISOString().replace("T", " ").slice(0, 19),
        side, thscode: code, name: bodyObj.name || code,
        price, shares, amount: +(price * shares).toFixed(2), fee: 5.0,
        reason: bodyObj.reason || "在线 Demo 模拟演练",
      });
      return okJson({ portfolio: simAccountMem });
    }
    if (path === "/api/daily-picks") return okJson(data.daily_picks);
    if (path === "/api/strong-picks") return okJson({ status: "ready", items: (data.daily_picks && data.daily_picks.items) || [], watch: [] });
    if (path === "/api/limit-up") return okJson(data.limit_up);
    if (path === "/api/ladder") return okJson(data.ladder);
    if (path === "/api/hot") return okJson(data.hot);
    if (path === "/api/dragon-tiger") return okJson(data.dragon_tiger);
    if (path === "/api/intel/sectors") return okJson(data.intel_sectors);
    if (path === "/api/intel/news") return okJson(data.intel_news);
    if (path === "/api/intel/signals") return okJson(data.intel_signals);
    if (path === "/api/intel/stock") return okJson(data.intel_stock);
    if (path === "/api/daily-brief") return okJson(data.demo_daily_brief);
    if (path === "/api/quotes/source") return okJson({ mode: "auto", stats: {}, note: "在线 Demo 使用静态快照" });
    if (path === "/api/alerts/config") return okJson({ browser_notify: false, sound_enabled: false, cooldown_sec: 300, has_feishu_webhook: false, monitor: { enabled: false } });
    if (path === "/api/scheduler/config") return okJson({ config: { enabled: false, auction_enabled: true, auction_time: "09:26", close_brief_enabled: true, close_brief_time: "15:05", kronos_holdings_enabled: true, kronos_holdings_time: "15:10" }, status: { running: false, last_run: {}, last_error: {} } });
    if (path === "/api/warehouse/status") return okJson({ engine: "demo-sqlite", db_path: "内存演示库", tables: [{ name: "sim_trades", rows: 3 }, { name: "daily_picks", rows: 3 }] });
    if (path === "/api/warehouse/query" && method === "POST") {
      return okJson({ engine: "demo-sqlite", columns: ["thscode", "name", "strategy", "score"], rows: (data.daily_picks.items || []).map((x) => [x.code, x.name, x.strategy, x.score]), row_count: (data.daily_picks.items || []).length, elapsed_ms: 1 });
    }
    if (path === "/api/portfolio/optimize" && method === "POST") {
      const codes = Array.isArray(bodyObj.codes) && bodyObj.codes.length ? bodyObj.codes : ["600519.SH", "518850.SH"];
      const w = +(100 / codes.length).toFixed(1);
      return okJson({ engine: "demo-hrp-numpy", vol_reduction_pct: 18.4, allocations: codes.map((c) => ({ thscode: c, weight_pct: w, annualized_vol_pct: 16.5, budget_amount: +(((bodyObj.total_budget || 100000) / codes.length)).toFixed(2) })) });
    }
    if (path === "/api/analytics/summary") return okJson({ total_events: 42, by_event: {}, top_features: [{ label: "Kronos 大盘预演", count: 14 }, { label: "TradingView K线", count: 11 }, { label: "AI 模拟仓", count: 9 }] });
    if (path === "/api/analytics/track" || path === "/api/analytics/clear") return okJson({ saved: true });
    if (path === "/api/review") return okJson(data.demo_review);
    if (path === "/api/review/qlib") return okJson(data.demo_qlib);
    if (path === "/api/review/backtest") return okJson({ status: "ready", trades: [], metrics: { total_return_pct: 12.6, max_drawdown_pct: -6.4, win_rate: 58.3 } });
    if (path === "/api/review/ai") return okJson({ status: "ready", summary: "在线 Demo 展示只读示例，本地运行后可连接 23 册书与 AI 复审。" });
    if (path === "/api/review/auth-status") return okJson({ authenticated: false, demo: true });
    if (path.startsWith("/api/review/")) return okJson({ status: "demo", message: "在线 Demo 模式：请克隆到本地运行完整研究工作台。" });
    return okJson({});
  };
})();
"""


def main() -> int:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    now_iso = _now_iso()

    print(">>> 拉取纯公开市场数据（绝不读取私人持仓/账本/Webhook）...")
    market_overview = _fetch_json("/api/market-overview") or {}
    market_radar = _fetch_json("/api/market-radar") or {}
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

    intel_sectors = _fetch_json("/api/intel/sectors") or {}
    intel_news = _fetch_json("/api/intel/news") or {}
    intel_signals = _fetch_json("/api/intel/signals") or {}
    intel_stock = _fetch_json("/api/intel/stock?thscode=600519.SH") or {}
    limit_up = _trim_list(_fetch_json("/api/limit-up") or {}, "item", 40)
    ladder = _fetch_json("/api/ladder") or {}
    hot = _trim_list(_fetch_json("/api/hot") or {}, "item", 30)
    dragon_tiger = _trim_list(_fetch_json("/api/dragon-tiger") or {}, "item", 30)

    demo_picks = _build_demo_picks(stocks, now_iso)
    demo_data: dict[str, Any] = {
        "generated_at": now_iso,
        "market_overview": market_overview,
        "market_radar": market_radar,
        "kronos_market": kronos_market,
        "stocks": stocks,
        "kronos_forecasts": kronos_forecasts,
        "intel_sectors": intel_sectors,
        "intel_news": intel_news,
        "intel_signals": intel_signals,
        "intel_stock": intel_stock,
        "limit_up": limit_up,
        "ladder": ladder,
        "hot": hot,
        "dragon_tiger": dragon_tiger,
        "daily_picks": demo_picks,
        "demo_holdings": _build_demo_holdings(stocks, now_iso),
        "demo_sim_account": _build_demo_sim_account(stocks, now_iso),
        "demo_sim_perf": {
            "sample_days": 30,
            "metrics": {
                "total_return_pct": 4.82,
                "benchmark_return_pct": 1.35,
                "excess_return_pct": 3.47,
                "sharpe": 1.42,
                "sortino": 1.88,
                "calmar": 2.15,
                "max_drawdown_pct": -3.12,
                "win_rate_pct": 66.7,
            },
            "monthly_returns": [{"month": now_iso[:7], "return_pct": 4.82}],
        },
        "demo_daily_brief": {
            "title": f"A股每日决策简报（在线演示 · {now_iso[:10]}）",
            "markdown": f"### 在线演示简报\n- 本页基于公开脱敏市场快照生成，仅供体验界面交互。\n- 克隆到本地运行 `python3 -B dashboard/server.py` 即可接入实时行情与飞书定时推送。",
            "feishu_text": "在线演示模式不推送飞书。",
        },
        "demo_review": {"score": 78, "dimensions": {"picks": 76, "sim": 80, "backtest": 74, "factors": 82}, "note": "演示模式示例复盘分"},
        "demo_qlib": {"status": "ready", "mode": "reversal", "rank_ic": 0.048, "icir": 0.42, "annual_return_pct": 11.4, "note": "演示模式示例指标"},
    }

    raw_json = json.dumps(demo_data, ensure_ascii=False, separators=(",", ":"))
    lowered = raw_json.lower()
    hits = [pat for pat in FORBIDDEN_PATTERNS if pat.lower() in lowered]
    # 针对脱敏账户模块严格拦截所有私人持仓代码（含 002685）
    private_blob = json.dumps(
        {
            "demo_holdings": demo_data["demo_holdings"],
            "demo_sim_account": demo_data["demo_sim_account"],
            "daily_picks": demo_data["daily_picks"],
        },
        ensure_ascii=False,
    )
    priv_hits = [code for code in PRIVATE_ONLY_CODES if code in private_blob]
    # 仅允许公网热股榜/连板榜自然出现公开股票代码，但绝不允许飞书 webhook / 密钥出现
    secret_hits = [pat for pat in ("feishu.cn", "open.feishu", "larksuite", "webhook") if pat in lowered]
    if secret_hits or priv_hits:
        raise RuntimeError(f"敏感信息扫描未通过，发现禁止内容: secrets={secret_hits}, priv_codes={priv_hits}")
    if hits:
        print(f"[info] 公开榜单中自然出现了市场股票代码 {hits}（非持仓数据，已确认无 webhook/凭据）", file=sys.stderr)

    (DOCS_DIR / "demo-data.json").write_text(raw_json, encoding="utf-8")
    (DOCS_DIR / "demo-shim.js").write_text(DEMO_SHIM_JS, encoding="utf-8")
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")

    html = SRC_HTML.read_text(encoding="utf-8")
    shim_tag = '<script src="demo-shim.js"></script>\n  '
    if "demo-shim.js" not in html:
        html = re.sub(r"(<script>)", shim_tag + r"\1", html, count=1)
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
    # 扫描 docs/index.html 确认未残留私人持仓代码
    for code in ("002195", "002685", "000981", "159327"):
        if code in html:
            print(f"[warn] docs/index.html 仍包含代码 {code}（如为注释或历史常量请留意）", file=sys.stderr)

    (DOCS_DIR / "index.html").write_text(html, encoding="utf-8")

    size_kb = len(raw_json.encode("utf-8")) / 1024
    print(f"OK: 生成 docs/index.html, docs/demo-shim.js, docs/demo-data.json ({size_kb:.1f} KB), docs/.nojekyll")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
