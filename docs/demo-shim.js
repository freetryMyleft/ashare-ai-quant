/* GitHub Pages 在线 Demo 拦截层：纯静态读取 demo-data.json，零真实账户数据 */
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
