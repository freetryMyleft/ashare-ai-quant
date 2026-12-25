/* GitHub Pages 在线 Demo 拦截层：纯静态读取 demo-data.json，零真实账户数据 */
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
