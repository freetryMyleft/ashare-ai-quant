/* eslint-disable */
// 从原单文件 dashboard/index.html (L4500-L15616) 迁移而来，保持旧有业务逻辑零回归。
export function initDashboardCore() {
  const REVIEW_MODE_EARLY = new URLSearchParams(location.search).get("review") === "1";
  let activeImpl = null;

  const bridge = {
    isReviewMode() {
      return activeImpl ? activeImpl.isReviewMode() : REVIEW_MODE_EARLY;
    },
    getCurrentCode() {
      return activeImpl ? activeImpl.getCurrentCode() : "";
    },
    getPositions() {
      return activeImpl ? activeImpl.getPositions() : [];
    },
    getWatchlist() {
      return activeImpl ? activeImpl.getWatchlist() : [];
    },
    getRiskPlans() {
      return activeImpl ? activeImpl.getRiskPlans() : {};
    },
    mergePositions(items) {
      return activeImpl ? activeImpl.mergePositions(items) : 0;
    },
    mergeWatchlist(codes) {
      return activeImpl ? activeImpl.mergeWatchlist(codes) : 0;
    },
    applySettings(settings) {
      return activeImpl ? activeImpl.applySettings(settings) : [];
    },
    openAlertSettings() {
      if (activeImpl) {
        activeImpl.openAlertSettings();
      } else {
        document.getElementById("openAlertSettingsBtn")?.click();
      }
    },
  };

  window.__ASHARE_BRIDGE__ = bridge;

  if (location.protocol !== "file:") {
    (async function startDashboard() {
    const REVIEW_MODE = new URLSearchParams(location.search).get("review") === "1";
    if (REVIEW_MODE) {
      document.documentElement.dataset.reviewMode = "1";
      document.getElementById("reviewModeBanner").hidden = false;
    }

    const WATCHLIST_KEY = "hithink_dashboard_watchlist_v1";
    const POSITIONS_KEY = "hithink_dashboard_positions_v1";
    const POSITIONS_ARCHIVE_SIG_KEY = "hithink_dashboard_positions_archive_sig_v1";
    const RISK_PLANS_KEY = "hithink_dashboard_risk_plans_v1";
    const RISK_STATE_KEY = "hithink_dashboard_risk_state_v1";
    // SAG 最多 8 秒，Neon CLI 最多 60 秒，另留进程清理和响应时间。
    const EXPLANATION_TIMEOUT_MS = 75000;
    const WATCHLIST_SEEDS = [
      ["hithink_dashboard_watchlist_seed_20261217_v1", ["601727.SH", "600930.SH", "002039.SZ"]],
      ["hithink_dashboard_watchlist_seed_20261225_v1", ["000888.SZ", "159327.SZ", "603228.SH", "600693.SH"]],
    ];
    const DEFAULT_WATCHLIST = Array.from(new Set([
      "518850.SH", "002195.SZ", "002685.SZ", "000981.SZ", "600519.SH", "300033.SZ",
      ...WATCHLIST_SEEDS.flatMap(([, codes]) => codes),
    ]));
    let archive = null;
    if (!REVIEW_MODE) {
      try {
        const r = await fetch("/api/local-holdings", {headers:{"X-Dashboard-View":"private"},cache:"no-store"});
        const body = await r.json();
        if (r.ok && body.ok && Array.isArray(body.data?.positions)) archive = body.data;
      } catch { /* 本机档案不可用时仍可用浏览器记录 */ }
    }
    const broker = archive?.snapshot;
    const archiveTime = broker?.as_of?.slice(0,16).replace("T"," ") || archive?.date;
    const archiveUpdatedMs = Math.max(Date.parse(archive?.date || "") || 0, Date.parse(broker?.as_of || "") || 0);
    const archiveSig = archive
      ? `${archive.date || ""}::${(archive.positions || []).map((x) => `${x.thscode}:${x.shares}:${x.cost}`).join("|")}`
      : "";
    const DEFAULT_POSITIONS = (archive?.positions || []).map(x=>({
      thscode:x.thscode, name:x.name, shares:x.shares, cost:x.cost, note:"可用 "+x.available + (x.note ? " · " + x.note : ""),
      updatedAt: archiveUpdatedMs || Date.now()
    }));
    const LOCAL_BOOK_REFERENCES = [
      {
        book: "《笑傲牛熊》",
        locator: "第 231 至 232 页",
        point: "买入前先明确防守止损位并遵守纪律，价格触及或跌破关键位时应客观面对风险，避免抱有侥幸心理。",
      },
      {
        book: "《以交易为生II》",
        locator: "单元 66 至 74",
        point: "交易前先量化单笔最大可承受亏损额并控制仓位，用可核对的价格与金额约束风险，而非凭情绪临时决定。",
      },
    ];

    const state = {
      activeTab: REVIEW_MODE ? "stock" : "home",
      currentCode: "600519.SH",
      currentName: "贵州茅台",
      currentDays: 120,
      stockData: null,
      kronosForecast: null,
      kronosLoading: false,
      kronosBatchMap: {},
      kronosBatchMeta: null,
      kronosBatchErrors: {},
      kronosBatchLoading: false,
      hoverIdx: -1,
      limitupItems: [],
      limitupMeta: null,
      dtBoardType: "all",
      dtDate: "",
      loadedTabs: new Set(),
      lastPrices: {},
      watchlist: REVIEW_MODE ? [] : loadWatchlistFromStorage(),
      lastWatchlistData: null,
      positions: REVIEW_MODE ? [] : loadPositionsFromStorage(),
      riskPlans: REVIEW_MODE ? {} : loadRiskPlansFromStorage(),
      riskStates: REVIEW_MODE ? {} : loadRiskStatesFromStorage(),
      editingPosCode: null,
      posLoadSeq: 0,
      posSnapMap: {},
      posNames: {},
      posRiskMap: {},
      posRiskError: null,
      posRiskLoading: false,
      openEvidenceCode: null,
      expReqSeq: 0,
      expState: null,
      expAbortController: null,
      simSide: "buy",
      simPortfolio: null,
      simProposals: null,
      simSearchTimer: null,
      pickSectorFilter: "ALL",
      pickSmartFilters: { excludeHeld: false, highScore: false, hotTheme: false },
      lastVisiblePickItems: [],
      marketHotThemes: [],
      lastPicksData: null,
      lastPicksFetchedAt: null,
      lastPicksEnvelopeAsOf: null,
      pickExpandedCode: null,
      pickInsightCache: {},
      posExpandedCode: null,
      reviewSubTab: "portfolio",
      warehouseStatus: null,
      warehouseLoading: false,
      reviewPortData: null,
      reviewWatchScores: {},
      reviewWatchScoring: false,
      reviewData: null,
      reviewFetchedAt: null,
      reviewTrackFilter: { q: "", status: "ALL", strategy: "ALL" },
      reviewEventFilter: { q: "", kind: "ALL" },
      reviewOpenNoteRef: null,
      reviewBtYears: "0",
      reviewBtStrategy: "all",
      reviewBtCache: {},
      reviewBtData: null,
      reviewBtFetchedAt: null,
      reviewBtFilter: { q: "", strategy: "ALL", exitReason: "ALL" },
      reviewBtPage: 1,
      reviewBtPageSize: 15,
      reviewBtExpandedKey: null,
      reviewAiData: null,
      reviewAiFetchedAt: null,
      reviewRollingData: null,
      reviewRollingFetchedAt: null,
    };

    function pickRandomHolding(excludeCode = "") {
      const held = (Array.isArray(state.positions) ? state.positions : [])
        .filter((p) => p && String(p.thscode || "").trim() && Number(p.shares) > 0);
      if (!held.length) return null;
      const ex = String(excludeCode || "").trim().toUpperCase();
      const pool = ex && held.length > 1
        ? held.filter((p) => String(p.thscode || "").trim().toUpperCase() !== ex)
        : held;
      const pick = pool[Math.floor(Math.random() * pool.length)];
      return pick ? { thscode: String(pick.thscode).trim().toUpperCase(), name: String(pick.name || pick.thscode).trim() } : null;
    }

    if (!REVIEW_MODE) {
      const initHolding = pickRandomHolding();
      if (initHolding) {
        state.currentCode = initHolding.thscode;
        state.currentName = initHolding.name;
      }
    }

    const randomHoldingBtn = document.getElementById("randomHoldingStockBtn");
    if (randomHoldingBtn) {
      if (REVIEW_MODE) {
        randomHoldingBtn.hidden = true;
      } else {
        randomHoldingBtn.addEventListener("click", () => {
          const next = pickRandomHolding(state.currentCode);
          if (next) openStock(next.thscode, next.name);
        });
      }
    }

    function loadWatchlistFromStorage() {
      let list = [...DEFAULT_WATCHLIST];
      try {
        const raw = localStorage.getItem(WATCHLIST_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed) && parsed.length > 0) {
            list = parsed;
          }
        }
        if (!REVIEW_MODE) {
          for (const [seedKey, seedCodes] of WATCHLIST_SEEDS) {
            if (localStorage.getItem(seedKey)) continue;
            let changed = false;
            for (const code of seedCodes) {
              if (!list.includes(code)) {
                list.push(code);
                changed = true;
              }
            }
            if (changed || !raw) {
              localStorage.setItem(WATCHLIST_KEY, JSON.stringify(list));
            }
            localStorage.setItem(seedKey, "1");
          }
        }
      } catch {}
      return list;
    }

    function saveWatchlist() {
      if (REVIEW_MODE) return;
      localStorage.setItem(WATCHLIST_KEY, JSON.stringify(state.watchlist));
      updateWatchBtn();
    }


    function loadPositionsFromStorage() {
      try {
        // 项目快照只供预览，不能在后台覆盖浏览器持仓。
        const raw = localStorage.getItem(POSITIONS_KEY);
        if (!raw) return DEFAULT_POSITIONS.map((x) => ({ ...x }));
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {
          return parsed;
        }
      } catch {}
      return DEFAULT_POSITIONS.map((x) => ({ ...x }));
    }

    function savePositions() {
      if (REVIEW_MODE) return;
      localStorage.setItem(POSITIONS_KEY, JSON.stringify(state.positions));
      syncMonitor(true);
    }

    function loadRiskPlansFromStorage() {
      try {
        const raw = localStorage.getItem(RISK_PLANS_KEY);
        if (!raw) return {};
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          const clean = {};
          for (const [code, plan] of Object.entries(parsed)) {
            const normCode = normalizeSingleCode(code);
            const defVal = plan && typeof plan === "object" ? Number(plan.defense) : Number(plan);
            if (normCode && Number.isFinite(defVal) && defVal > 0) {
              clean[normCode] = {
                defense: defVal,
                updatedAt: Number((plan && plan.updatedAt) || Date.now()),
              };
            }
          }
          return clean;
        }
      } catch {}
      return {};
    }

    function saveRiskPlans() {
      if (REVIEW_MODE) return;
      localStorage.setItem(RISK_PLANS_KEY, JSON.stringify(state.riskPlans));
      syncMonitor(true);
    }

    function loadRiskStatesFromStorage() {
      try {
        const raw = localStorage.getItem(RISK_STATE_KEY);
        if (!raw) return {};
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          return parsed;
        }
      } catch {}
      return {};
    }

    function saveRiskStates() {
      if (REVIEW_MODE) return;
      localStorage.setItem(RISK_STATE_KEY, JSON.stringify(state.riskStates));
    }

    function makePlanKey(code, defense) {
      return `${code}::${Number(defense)}`;
    }

    function getRiskDefense(code) {
      const plan = state.riskPlans[code];
      if (!plan) return null;
      const val = Number(plan.defense);
      return Number.isFinite(val) && val > 0 ? val : null;
    }

    function setRiskPlan(code, defense) {
      if (defense === null || defense === undefined) {
        removeRiskPlan(code);
        return;
      }
      const nextVal = Number(defense);
      if (!Number.isFinite(nextVal) || nextVal <= 0) return;
      const prevVal = getRiskDefense(code);
      state.riskPlans[code] = { defense: nextVal, updatedAt: Date.now() };
      saveRiskPlans();
      if (prevVal !== nextVal) {
        delete state.riskStates[code];
        saveRiskStates();
        if (state.openEvidenceCode === code) {
          state.expState = null;
        }
      }
    }

    function removeRiskPlan(code) {
      let changedPlan = false;
      let changedState = false;
      if (Object.prototype.hasOwnProperty.call(state.riskPlans, code)) {
        delete state.riskPlans[code];
        changedPlan = true;
      }
      if (Object.prototype.hasOwnProperty.call(state.riskStates, code)) {
        delete state.riskStates[code];
        changedState = true;
      }
      if (changedPlan) saveRiskPlans();
      if (changedState) saveRiskStates();
      if (state.openEvidenceCode === code) {
        state.openEvidenceCode = null;
        state.expState = null;
      }
    }

    function inferSuffix(digits) {
      if (digits.startsWith("6") || digits.startsWith("5")) return ".SH";
      if (digits.startsWith("0") || digits.startsWith("3") || digits.startsWith("15") || digits.startsWith("16") || digits.startsWith("18")) return ".SZ";
      if (digits.startsWith("4") || digits.startsWith("8") || digits.startsWith("92")) return ".BJ";
      return null;
    }

    function isEtfCode(code) {
      const s = String(code || "").toUpperCase();
      if (!s.includes(".")) return false;
      const [digits, exch] = s.split(".");
      if (exch === "SH" && digits.startsWith("5")) return true;
      if (exch === "SZ" && (digits.startsWith("15") || digits.startsWith("16") || digits.startsWith("18"))) return true;
      return false;
    }

    function normalizeSingleCode(raw) {
      const s = String(raw || "").trim().toUpperCase();
      if (!s) return null;
      let m = s.match(/^(\d{6})\.(SH|SZ|BJ)$/);
      if (m) return `${m[1]}.${m[2]}`;
      m = s.match(/^(SH|SZ|BJ)[\s._-]*(\d{6})$/);
      if (m) return `${m[2]}.${m[1]}`;
      m = s.match(/^(\d{6})$/);
      if (m) {
        const suffix = inferSuffix(m[1]);
        return suffix ? `${m[1]}${suffix}` : null;
      }
      return null;
    }

    function normalizeAshareCodes(text) {
      const s = String(text || "").toUpperCase();
      const pattern = /(?:(SH|SZ|BJ)[\s._-]*(\d{6})|(\d{6})\.(SH|SZ|BJ)|(?<!\d)(\d{6})(?!\d))/g;
      const result = [];
      const seen = new Set();
      let match;
      while ((match = pattern.exec(s)) !== null) {
        let code = null;
        if (match[1] && match[2]) {
          code = `${match[2]}.${match[1]}`;
        } else if (match[3] && match[4]) {
          code = `${match[3]}.${match[4]}`;
        } else if (match[5]) {
          const suf = inferSuffix(match[5]);
          if (suf) code = `${match[5]}${suf}`;
        }
        if (code && !seen.has(code)) {
          seen.add(code);
          result.push(code);
        }
      }
      return result;
    }

    function esc(str) {
      if (str === null || str === undefined) return "";
      return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function fmtNum(v, digits = 2) {
      if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
      return Number(v).toFixed(digits);
    }

    function fmtPrice(v, code = state.currentCode) {
      return fmtNum(v, isEtfCode(code) ? 3 : 2);
    }

    function fmtMoney(v) {
      if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
      const n = Number(v);
      const abs = Math.abs(n);
      if (abs >= 1e8) return (n / 1e8).toFixed(2) + " 亿";
      if (abs >= 1e4) return (n / 1e4).toFixed(2) + " 万";
      return n.toFixed(2);
    }

    function fmtVol(v) {
      if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
      const n = Number(v);
      const abs = Math.abs(n);
      if (abs >= 1e8) return (n / 1e8).toFixed(2) + " 亿股";
      if (abs >= 1e4) return (n / 1e4).toFixed(2) + " 万股";
      return String(Math.round(n));
    }

    function fmtTs(ms) {
      if (!ms) return "--";
      const d = new Date(Number(ms));
      if (Number.isNaN(d.getTime())) return "--";
      return d.toLocaleString("zh-CN", {
        timeZone: "Asia/Shanghai",
        hour12: false,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    }

    function fmtDateOnly(ms) {
      if (!ms) return "--";
      const d = new Date(Number(ms));
      if (Number.isNaN(d.getTime())) return "--";
      return d.toLocaleDateString("zh-CN", {
        timeZone: "Asia/Shanghai",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      });
    }

    function colorClass(val) {
      if (val === null || val === undefined || Number.isNaN(Number(val))) return "flat";
      const n = Number(val);
      if (n > 0) return "up";
      if (n < 0) return "down";
      return "flat";
    }

    function signPrefix(val) {
      const n = Number(val);
      if (Number.isNaN(n) || n <= 0) return "";
      return "+";
    }

    function pctArrow(val) {
      const n = Number(val);
      if (val === null || val === undefined || val === "" || Number.isNaN(n) || !Number.isFinite(n)) return "";
      if (n > 0) return "▲ ";
      if (n < 0) return "▼ ";
      return "";
    }

    function fmtPctArrow(val, digits = 2, withWord = false) {
      if (val === null || val === undefined || val === "" || Number.isNaN(Number(val)) || !Number.isFinite(Number(val))) return "—";
      const n = Number(val);
      const word = withWord ? (n > 0 ? "涨 " : n < 0 ? "跌 " : "平 ") : "";
      return `${pctArrow(n)}${word}${signPrefix(n)}${n.toFixed(digits)}%`;
    }

    function shanghaiDateStr(ms = Date.now()) {
      try {
        const parts = new Intl.DateTimeFormat("en-CA", {
          timeZone: "Asia/Shanghai",
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
        }).formatToParts(new Date(ms));
        const y = parts.find((p) => p.type === "year")?.value;
        const m = parts.find((p) => p.type === "month")?.value;
        const d = parts.find((p) => p.type === "day")?.value;
        if (y && m && d) return `${y}-${m}-${d}`;
      } catch {}
      return "";
    }

    function extractDateYmd(raw) {
      if (!raw) return "";
      const s = String(raw).trim();
      const m = s.match(/(\d{4})[-/](\d{2})[-/](\d{2})/);
      return m ? `${m[1]}-${m[2]}-${m[3]}` : "";
    }

    function resolveAsOf(data, envelopeAsOf) {
      const d = data && typeof data === "object" ? data : {};
      const ymd = extractDateYmd(d.as_of_date) || extractDateYmd(d.as_of) || extractDateYmd(d.trade_date) || extractDateYmd(d.date) || extractDateYmd(envelopeAsOf);
      const label = String(d.as_of || d.as_of_date || envelopeAsOf || d.date || "").trim();
      return { ymd, label };
    }

    function isDateStale(ymd, session) {
      if (!ymd) return false;
      const today = shanghaiDateStr();
      if (!today) return false;
      if (ymd >= today) return false;
      // 盘前/休市时仅在非今日且已有明确交易日期时标记为“非当日行情”
      return true;
    }

    function getTickFlashClass(key, price) {
      const p = Number(price);
      if (!key || !(p > 0)) return "";
      const prev = state.lastPrices[key];
      state.lastPrices[key] = p;
      if (!(prev > 0) || Math.abs(p - prev) < 1e-6) return "";
      return p > prev ? "tick-up" : "tick-down";
    }

    async function apiGet(url, opts = {}) {
      const silent = Boolean(opts && opts.silent);
      const pill = document.getElementById("statusPill");
      if (silent) {
        pill.classList.add("syncing");
      } else {
        pill.classList.remove("syncing");
        pill.textContent = "加载中...";
      }
      try {
        const res = await fetch(url);
        const body = await res.json();
        if (!res.ok || !body.ok) {
          throw new Error(body.error || `HTTP ${res.status}`);
        }
        pill.classList.remove("syncing");
        const hhmmss = body.fetched_at ? body.fetched_at.slice(11, 19) : "";
        pill.innerHTML = `<span class="live-dot"></span>已同步 ${esc(hhmmss)}`;
        return body.data;
      } catch (err) {
        pill.classList.remove("syncing");
        if (!silent) pill.textContent = "请求异常";
        throw err;
      }
    }

    async function privateApiGet(url, opts = {}) {
      const silent = Boolean(opts && opts.silent);
      const pill = document.getElementById("statusPill");
      if (silent) {
        pill.classList.add("syncing");
      } else {
        pill.classList.remove("syncing");
        pill.textContent = "加载中...";
      }
      try {
        const res = await fetch(url, {
          headers: { "X-Dashboard-View": "private" },
          cache: "no-store",
        });
        const body = await res.json();
        if (!res.ok || !body.ok) {
          throw new Error(body.error || `HTTP ${res.status}`);
        }
        pill.classList.remove("syncing");
        const hhmmss = body.fetched_at ? body.fetched_at.slice(11, 19) : "";
        pill.innerHTML = `<span class="live-dot"></span>已同步 ${esc(hhmmss)}`;
        return body.data;
      } catch (err) {
        pill.classList.remove("syncing");
        if (!silent) pill.textContent = "请求异常";
        throw err;
      }
    }

    async function privateApiPostJson(url, bodyObj) {
      const pill = document.getElementById("statusPill");
      pill.textContent = "提交中...";
      try {
        const res = await fetch(url, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Dashboard-View": "private",
          },
          body: JSON.stringify(bodyObj || {}),
        });
        const body = await res.json();
        if (!res.ok || !body.ok) {
          throw new Error(body.error || `HTTP ${res.status}`);
        }
        pill.textContent = `已同步 ${body.fetched_at ? body.fetched_at.slice(11, 19) : ""}`;
        return body.data;
      } catch (err) {
        pill.textContent = "请求异常";
        throw err;
      }
    }

    function showError(containerId, err) {
      const el = document.getElementById(containerId);
      if (!el) return;
      el.innerHTML = err
        ? `<div class="error-box">加载失败：${esc(err.message || err)}</div>`
        : "";
    }

    function updateWatchBtn() {
      const btn = document.getElementById("toggleWatchBtn");
      const exists = state.watchlist.includes(state.currentCode);
      btn.textContent = exists ? "✓ 已在自选（点击移出）" : "+ 加入自选";
      btn.classList.toggle("active", exists);
    }

    function openStock(code, name = "") {
      const nextCode = String(code || "").trim().toUpperCase();
      state.currentCode = code;
      if (name) state.currentName = name;
      if (state.kronosForecast && String(state.kronosForecast.thscode || "").toUpperCase() !== nextCode) {
        state.kronosForecast = null;
      }
      window.dispatchEvent(
        new CustomEvent("ashare:stock-changed", {
          detail: { code: nextCode, name: name || "" },
        })
      );
      switchTab("stock", false);
      loadStock(false);
    }

    // ---------- 1. 个股与 K 线 ----------
    async function loadStock(refresh = false, opts = {}) {
      const silent = Boolean(opts && opts.silent);
      if (!silent) showError("stockError", null);
      updateWatchBtn();
      try {
        const q = `/api/stock?thscode=${encodeURIComponent(state.currentCode)}&days=${state.currentDays}${refresh ? "&refresh=1" : ""}`;
        const data = await apiGet(q, { silent });
        state.stockData = data;
        state.loadedTabs.add("stock");
        if (silent) showError("stockError", null);
        renderStock(data);
      } catch (err) {
        if (!silent) showError("stockError", err);
      }
    }

    function renderStock(data) {
      const snap = data.snapshot || {};
      const val = data.valuation || {};
      const displayName = val.name || state.currentName || data.thscode;
      state.currentName = displayName;

      document.getElementById("stockName").textContent = displayName;
      document.getElementById("stockCode").textContent = data.thscode;
      document.getElementById("stockSnapTime").textContent = `数据时间: ${fmtTs(data.snapshot_timestamp)}`;

      const priceEl = document.getElementById("stockPrice");
      const pillEl = document.getElementById("stockChangePill");
      const cls = colorClass(snap.price_change);
      const tickCls = getTickFlashClass(`stock:${data.thscode}`, snap.last_price);
      priceEl.className = `stock-price-big num ${cls} ${tickCls}`.trim();
      priceEl.textContent = fmtPrice(snap.last_price, data.thscode);

      pillEl.className = `stock-change-pill num ${cls}`;
      if (snap.price_change !== undefined && snap.price_change !== null) {
        const chg = `${signPrefix(snap.price_change)}${fmtPrice(snap.price_change, data.thscode)}`;
        const pct = fmtPctArrow(snap.price_change_ratio_pct, 2, true);
        pillEl.textContent = `${chg} (${pct})`;
      } else {
        pillEl.textContent = "--";
      }

      const metrics = [
        ["今开", fmtPrice(snap.open_price, data.thscode), colorClass((snap.open_price ?? 0) - (snap.prev_price ?? 0))],
        ["最高", fmtPrice(snap.high_price, data.thscode), colorClass((snap.high_price ?? 0) - (snap.prev_price ?? 0))],
        ["最低", fmtPrice(snap.low_price, data.thscode), colorClass((snap.low_price ?? 0) - (snap.prev_price ?? 0))],
        ["昨收", fmtPrice(snap.prev_price, data.thscode), ""],
        ["成交量", fmtVol(snap.volume), ""],
        ["成交额", fmtMoney(snap.turnover), ""],
        ["市盈率 PE(TTM)", fmtNum(val.pe_ttm), ""],
        ["市净率 PB(MRQ)", fmtNum(val.pb_mrq), ""],
        ["市销率 PS(TTM)", fmtNum(val.ps_ttm), ""],
      ];

      document.getElementById("stockMetrics").innerHTML = metrics
        .map(
          ([label, v, c]) =>
            `<div class="metric-box"><div class="metric-label">${esc(label)}</div><div class="metric-val num ${c}">${esc(v)}</div></div>`
        )
        .join("");

      if (state.kronosForecast && state.kronosForecast.thscode !== String(data.thscode || "").toUpperCase()) {
        state.kronosForecast = null;
      }
      window.dispatchEvent(
        new CustomEvent("ashare:stock-changed", {
          detail: {
            code: String(data.thscode || "").trim().toUpperCase(),
            name: displayName || "",
          },
        })
      );
      renderKronosSummary();
      state.hoverIdx = -1;
      drawKline();
      loadStockIntel(data.thscode, false);
    }

    let stockIntelSeq = 0;
    function fmtIntelPct(val) {
      if (val === null || val === undefined || !Number.isFinite(Number(val))) return { text: "--", cls: "" };
      const n = Number(val);
      return { text: `${n > 0 ? "+" : ""}${n.toFixed(2)}%`, cls: n > 0 ? "up" : n < 0 ? "down" : "" };
    }
    async function loadStockIntel(code, refresh = false) {
      const finBox = document.getElementById("stockIntelFinancials");
      const tlBox = document.getElementById("stockIntelTimeline");
      const periodEl = document.getElementById("stockIntelPeriod");
      const flagsEl = document.getElementById("stockIntelFlags");
      if (!finBox || !tlBox) return;
      const mySeq = ++stockIntelSeq;
      if (periodEl) periodEl.textContent = "报告期: 读取中...";
      if (flagsEl) flagsEl.innerHTML = "";
      try {
        const res = await fetch(`/api/intel/stock?thscode=${encodeURIComponent(code)}${refresh ? "&refresh=1" : ""}`, { cache: "no-store" });
        const body = await res.json();
        if (mySeq !== stockIntelSeq) return;
        if (!res.ok || !body.ok) throw new Error((body && body.error) || `HTTP ${res.status}`);
        const d = body.data || {};
        const fin = d.financials || {};
        if (periodEl) periodEl.textContent = d.report_period ? `报告期: ${d.report_period}` : "报告期: 暂无（ETF或新股）";
        if (flagsEl) {
          flagsEl.innerHTML = (d.risk_flags || [])
            .map((f) => `<span class="intel-flag ${esc(f.tone)}">${esc(f.label)}</span>`)
            .join("");
        }
        if (Object.keys(fin).length) {
          const cards = [
            ["营收同比", fmtIntelPct(fin.revenue_yoy)],
            ["净利同比", fmtIntelPct(fin.profit_yoy)],
            ["加权 ROE", { text: fin.roe != null ? `${Number(fin.roe).toFixed(2)}%` : "--", cls: (fin.roe || 0) >= 15 ? "up" : "" }],
            ["销售毛利率", { text: fin.gross_margin != null ? `${Number(fin.gross_margin).toFixed(2)}%` : "--", cls: "" }],
            ["资产负债率", { text: fin.debt_ratio != null ? `${Number(fin.debt_ratio).toFixed(2)}%` : "--", cls: (fin.debt_ratio || 0) >= 70 ? "up" : "" }],
            ["净利含金量", { text: fin.cash_content != null ? `${Number(fin.cash_content).toFixed(1)}%` : "--", cls: (fin.cash_content || 0) < 50 ? "flat" : "" }],
          ];
          finBox.innerHTML = cards
            .map(([lbl, obj]) => `<div class="metric-box"><div class="metric-label">${esc(lbl)}</div><div class="metric-val num ${obj.cls}">${esc(obj.text)}</div></div>`)
            .join("");
        } else {
          finBox.innerHTML = `<div class="brand-sub" style="grid-column:1 / -1;">当前标的暂无财报指标（场内 ETF 基金不适用个股财务指标）。</div>`;
        }
        const tl = d.timeline || [];
        tlBox.innerHTML = tl.length
          ? tl.map((it) => {
              const titleHtml = it.url
                ? `<a class="intel-feed-title" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">${esc(it.title)}</a>`
                : `<div class="intel-feed-title">${esc(it.title)}</div>`;
              return `<div class="intel-feed-item">${titleHtml}<div class="intel-feed-meta num"><span>${esc(it.publish_time || "--")}</span>${it.source ? `<span>· ${esc(it.source)}</span>` : ""}</div>${it.summary ? `<div class="intel-feed-sum">${esc(it.summary)}</div>` : ""}</div>`;
            }).join("")
          : `<div class="brand-sub">暂无个股近期资讯记录。</div>`;
      } catch (err) {
        if (mySeq !== stockIntelSeq) return;
        finBox.innerHTML = "";
        tlBox.innerHTML = `<div class="brand-sub">资讯与财报加载失败：${esc((err && err.message) || err)}</div>`;
      }
    }
    document.getElementById("stockIntelReloadBtn")?.addEventListener("click", () => {
      if (state.currentCode) loadStockIntel(state.currentCode, true);
    });

    function calcMA(bars, period) {
      const out = new Array(bars.length).fill(null);
      let sum = 0;
      for (let i = 0; i < bars.length; i++) {
        sum += Number(bars[i].close_price);
        if (i >= period) sum -= Number(bars[i - period].close_price);
        if (i >= period - 1) out[i] = sum / period;
      }
      return out;
    }

    function updateCrosshairBar(idx) {
      const bar = document.getElementById("crosshairBar");
      const bars = (state.stockData && state.stockData.history) || [];
      if (!bars.length) {
        bar.textContent = "暂无日 K 线历史数据";
        return;
      }
      const i = idx >= 0 && idx < bars.length ? idx : bars.length - 1;
      const b = bars[i];
      const prevClose = i > 0 ? Number(bars[i - 1].close_price) : Number(b.open_price);
      const pct = prevClose ? ((Number(b.close_price) - prevClose) / prevClose) * 100 : 0;
      const cls = colorClass(pct);
      const ma5 = calcMA(bars, 5)[i];
      const ma10 = calcMA(bars, 10)[i];
      const ma20 = calcMA(bars, 20)[i];
      const ma60 = calcMA(bars, 60)[i];

      bar.innerHTML = `
        <span>日期 <strong>${esc(fmtDateOnly(b.date_ms))}</strong></span>
        <span>开 <strong>${fmtPrice(b.open_price)}</strong></span>
        <span>高 <strong class="up">${fmtPrice(b.high_price)}</strong></span>
        <span>低 <strong class="down">${fmtPrice(b.low_price)}</strong></span>
        <span>收 <strong class="${cls}">${fmtPrice(b.close_price)}</strong></span>
        <span>涨跌 <strong class="${cls}">${esc(fmtPctArrow(pct, 2, false))}</strong></span>
        <span>成交量 <strong>${fmtVol(b.volume)}</strong></span>
        <span>成交额 <strong>${fmtMoney(b.turnover)}</strong></span>
        <span style="color:var(--ma5)">MA5 ${fmtPrice(ma5)}</span>
        <span style="color:var(--ma10)">MA10 ${fmtPrice(ma10)}</span>
        <span style="color:var(--ma20)">MA20 ${fmtPrice(ma20)}</span>
        <span style="color:var(--ma60)">MA60 ${fmtPrice(ma60)}</span>
      `;
    }

    let lwChart = null;
    let lwCandleSeries = null;
    let lwVolSeries = null;
    let lwMaSeries = [];
    let lwKronosMidSeries = null;
    let lwKronosUpperSeries = null;
    let lwKronosLowerSeries = null;
    let lwPriceLines = [];
    let lwTimeToIdx = new Map();
    let lwLastKey = "";
    let lwLastBarsRef = null;
    let lwLastBarsLen = 0;

    function toIsoDateShanghai(ms) {
      if (!ms) return "";
      const d = new Date(Number(ms));
      if (Number.isNaN(d.getTime())) return "";
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Asia/Shanghai",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).formatToParts(d);
      const y = parts.find((p) => p.type === "year")?.value;
      const m = parts.find((p) => p.type === "month")?.value;
      const day = parts.find((p) => p.type === "day")?.value;
      return y && m && day ? `${y}-${m}-${day}` : "";
    }

    function readThemeVar(name, fallback) {
      try {
        const val = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        return val || fallback;
      } catch {
        return fallback;
      }
    }

    function parseTradeDateStr(raw) {
      const s = String(raw || "").trim();
      const m = s.match(/^(\d{4}-\d{2}-\d{2})/);
      return m ? m[1] : "";
    }

    function drawKlineWithLightweight(wrapEl, canvasEl, bars) {
      if (!window.LightweightCharts || typeof window.LightweightCharts.createChart !== "function") {
        return false;
      }
      const rect = wrapEl.parentElement.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return true;

      const LWC = window.LightweightCharts;
      const bgCard = readThemeVar("--bg-card", "#1B0F12");
      const textDim = readThemeVar("--text-dim", "#BFA89A");
      const borderCol = readThemeVar("--border", "rgba(242,201,107,0.26)");
      const accentCol = readThemeVar("--accent", "#F2C96B");
      const upCol = readThemeVar("--up", "#FF5A4E");
      const downCol = readThemeVar("--down", "#36B37E");
      const warnCol = readThemeVar("--warn", "#F2C96B");
      const ma5Col = readThemeVar("--ma5", "#F2C96B");
      const ma10Col = readThemeVar("--ma10", "#38BDF8");
      const ma20Col = readThemeVar("--ma20", "#D946EF");
      const ma60Col = readThemeVar("--ma60", "#FB923C");
      const monoFont = readThemeVar("--font-mono", "ui-monospace, monospace");
      const gridCol = "rgba(148, 163, 184, 0.12)";
      const priceDigits = isEtfCode(state.currentCode) ? 3 : 2;
      const minMove = priceDigits === 3 ? 0.001 : 0.01;

      wrapEl.style.display = "block";
      canvasEl.style.display = "none";

      if (!lwChart) {
        lwChart = LWC.createChart(wrapEl, {
          width: Math.floor(rect.width),
          height: Math.floor(rect.height),
          layout: {
            background: { type: LWC.ColorType ? LWC.ColorType.Solid : "solid", color: bgCard },
            textColor: textDim,
            fontFamily: monoFont,
            fontSize: 11,
          },
          grid: {
            vertLines: { color: gridCol },
            horzLines: { color: gridCol },
          },
          crosshair: {
            mode: LWC.CrosshairMode ? LWC.CrosshairMode.Normal : 0,
          },
          rightPriceScale: {
            borderColor: borderCol,
            scaleMargins: { top: 0.08, bottom: 0.28 },
          },
          timeScale: {
            borderColor: borderCol,
            timeVisible: false,
            rightOffset: 4,
          },
        });

        lwCandleSeries = lwChart.addCandlestickSeries({
          upColor: upCol,
          downColor: downCol,
          borderUpColor: upCol,
          borderDownColor: downCol,
          wickUpColor: upCol,
          wickDownColor: downCol,
          priceFormat: { type: "price", precision: priceDigits, minMove },
        });

        lwVolSeries = lwChart.addHistogramSeries({
          priceFormat: { type: "volume" },
          priceScaleId: "",
          lastValueVisible: false,
          priceLineVisible: false,
        });
        lwVolSeries.priceScale().applyOptions({
          scaleMargins: { top: 0.76, bottom: 0 },
        });

        lwMaSeries = [ma5Col, ma10Col, ma20Col, ma60Col].map((color) =>
          lwChart.addLineSeries({
            color,
            lineWidth: 1,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          })
        );

        const kronosDash = LWC.LineStyle ? LWC.LineStyle.Dashed : 2;
        const kronosDot = LWC.LineStyle ? LWC.LineStyle.Dotted : 1;
        lwKronosMidSeries = lwChart.addLineSeries({
          color: accentCol,
          lineWidth: 2,
          lineStyle: kronosDash,
          priceLineVisible: false,
          lastValueVisible: true,
          title: "Kronos",
        });
        lwKronosUpperSeries = lwChart.addLineSeries({
          color: upCol,
          lineWidth: 1,
          lineStyle: kronosDot,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
        lwKronosLowerSeries = lwChart.addLineSeries({
          color: downCol,
          lineWidth: 1,
          lineStyle: kronosDot,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        });

        lwChart.subscribeCrosshairMove((param) => {
          if (!param || !param.time) {
            state.hoverIdx = -1;
            updateCrosshairBar(-1);
            return;
          }
          const tKey = typeof param.time === "string"
            ? param.time
            : `${param.time.year}-${String(param.time.month).padStart(2, "0")}-${String(param.time.day).padStart(2, "0")}`;
          const mapped = lwTimeToIdx.get(tKey);
          const nextIdx = mapped !== undefined ? mapped : -1;
          if (nextIdx !== state.hoverIdx) {
            state.hoverIdx = nextIdx;
            updateCrosshairBar(nextIdx);
          }
        });
      } else {
        lwChart.applyOptions({
          width: Math.floor(rect.width),
          height: Math.floor(rect.height),
          layout: {
            background: { type: LWC.ColorType ? LWC.ColorType.Solid : "solid", color: bgCard },
            textColor: textDim,
            fontFamily: monoFont,
          },
          grid: {
            vertLines: { color: gridCol },
            horzLines: { color: gridCol },
          },
          rightPriceScale: { borderColor: borderCol },
          timeScale: { borderColor: borderCol },
        });
        lwCandleSeries.applyOptions({
          upColor: upCol,
          downColor: downCol,
          borderUpColor: upCol,
          borderDownColor: downCol,
          wickUpColor: upCol,
          wickDownColor: downCol,
          priceFormat: { type: "price", precision: priceDigits, minMove },
        });
        const maCols = [ma5Col, ma10Col, ma20Col, ma60Col];
        lwMaSeries.forEach((s, idx) => s.applyOptions({ color: maCols[idx] }));
        if (lwKronosMidSeries) lwKronosMidSeries.applyOptions({ color: accentCol });
        if (lwKronosUpperSeries) lwKronosUpperSeries.applyOptions({ color: upCol });
        if (lwKronosLowerSeries) lwKronosLowerSeries.applyOptions({ color: downCol });
      }

      // 构建按时间升序且去重的数据
      const byDate = new Map();
      for (let i = 0; i < bars.length; i++) {
        const b = bars[i];
        const t = toIsoDateShanghai(b.date_ms);
        if (!t) continue;
        byDate.set(t, { bar: b, idx: i, time: t });
      }
      const rows = Array.from(byDate.values()).sort((a, b) => a.time.localeCompare(b.time));
      if (!rows.length) return false;

      lwTimeToIdx = new Map();
      const candleData = [];
      const volData = [];
      const ma5 = calcMA(bars, 5);
      const ma10 = calcMA(bars, 10);
      const ma20 = calcMA(bars, 20);
      const ma60 = calcMA(bars, 60);
      const maData = [[], [], [], []];
      const upVolCol = `${upCol}88`;
      const downVolCol = `${downCol}88`;

      for (const r of rows) {
        const b = r.bar;
        const o = Number(b.open_price);
        const h = Number(b.high_price);
        const l = Number(b.low_price);
        const c = Number(b.close_price);
        const v = Number(b.volume || 0);
        if (![o, h, l, c].every(Number.isFinite)) continue;
        lwTimeToIdx.set(r.time, r.idx);
        candleData.push({ time: r.time, open: o, high: h, low: l, close: c });
        const volColor = c >= o
          ? (/^#[0-9a-fA-F]{6}$/.test(upCol) ? upVolCol : "rgba(239, 68, 68, 0.52)")
          : (/^#[0-9a-fA-F]{6}$/.test(downCol) ? downVolCol : "rgba(34, 197, 94, 0.52)");
        volData.push({ time: r.time, value: v, color: volColor });
        [ma5, ma10, ma20, ma60].forEach((arr, mIdx) => {
          const mv = arr[r.idx];
          if (mv !== null && Number.isFinite(mv)) {
            maData[mIdx].push({ time: r.time, value: mv });
          }
        });
      }
      if (!candleData.length) return false;

      lwCandleSeries.setData(candleData);
      lwVolSeries.setData(volData);
      lwMaSeries.forEach((s, mIdx) => s.setData(maData[mIdx]));

      // 清理旧价格线，叠加当前股票的成本/止损/止盈参考线
      for (const pl of lwPriceLines) {
        try { lwCandleSeries.removePriceLine(pl); } catch {}
      }
      lwPriceLines = [];

      const activeCode = String(state.currentCode || "").toUpperCase();
      const dashed = LWC.LineStyle ? LWC.LineStyle.Dashed : 2;
      const dotted = LWC.LineStyle ? LWC.LineStyle.Dotted : 1;
      const addLine = (price, title, color, lineStyle) => {
        const n = Number(price);
        if (!Number.isFinite(n) || n <= 0) return;
        lwPriceLines.push(lwCandleSeries.createPriceLine({
          price: n,
          color,
          lineWidth: 1,
          lineStyle,
          axisLabelVisible: true,
          title,
        }));
      };

      const simPositions = (state.simPortfolio && state.simPortfolio.positions) || [];
      const simPos = simPositions.find((p) => String(p.thscode || "").toUpperCase() === activeCode);
      if (simPos) {
        addLine(simPos.avg_cost, "模拟成本", accentCol, dotted);
        addLine(simPos.stop_price, "模拟止损", warnCol, dashed);
        addLine(simPos.target_price, "模拟止盈", downCol, dashed);
      }

      const realPositions = Array.isArray(state.positions) ? state.positions : [];
      const realPos = realPositions.find((p) => String(p.thscode || "").toUpperCase() === activeCode && Number(p.shares) > 0);
      if (realPos) {
        addLine(realPos.cost, "持仓成本", accentCol, dotted);
      }
      const defense = typeof getRiskDefense === "function" ? getRiskDefense(activeCode) : null;
      if (defense && defense > 0) {
        addLine(defense, "防守位", "#f97316", dashed);
      }

      // 叠加 AI 模拟仓 B/S 成交标记
      const simTrades = (state.simPortfolio && state.simPortfolio.trades) || [];
      const markers = [];
      for (const t of simTrades) {
        if (String(t.thscode || "").toUpperCase() !== activeCode) continue;
        const dt = parseTradeDateStr(t.time);
        if (!dt || !lwTimeToIdx.has(dt)) continue;
        const isBuy = t.side === "buy";
        markers.push({
          time: dt,
          position: isBuy ? "belowBar" : "aboveBar",
          color: isBuy ? upCol : downCol,
          shape: isBuy ? "arrowUp" : "arrowDown",
          text: isBuy ? "B" : "S",
        });
      }
      markers.sort((a, b) => a.time.localeCompare(b.time));
      lwCandleSeries.setMarkers(markers);

      // 叠加 Kronos AI 预测中枢与上下波动区间
      const kf = state.kronosForecast;
      let kfKey = "none";
      if (
        kf &&
        String(kf.thscode || "").toUpperCase() === activeCode &&
        Array.isArray(kf.forecast) &&
        kf.forecast.length &&
        candleData.length
      ) {
        if (kf.plan) {
          addLine(kf.plan.take_profit_price, "Kronos止盈", downCol, dotted);
          addLine(kf.plan.defense_price, "Kronos防守", "#f97316", dotted);
          addLine(kf.plan.stop_loss_price, "Kronos止损", warnCol, dotted);
        }
        const lastC = candleData[candleData.length - 1];
        const midData = [{ time: lastC.time, value: lastC.close }];
        const upData = [{ time: lastC.time, value: lastC.close }];
        const loData = [{ time: lastC.time, value: lastC.close }];
        for (const p of kf.forecast) {
          if (!p || !p.date || p.date <= lastC.time) continue;
          midData.push({ time: p.date, value: Number(p.close) });
          upData.push({ time: p.date, value: Number(p.upper) });
          loData.push({ time: p.date, value: Number(p.lower) });
        }
        if (lwKronosMidSeries) lwKronosMidSeries.setData(midData);
        if (lwKronosUpperSeries) lwKronosUpperSeries.setData(upData);
        if (lwKronosLowerSeries) lwKronosLowerSeries.setData(loData);
        kfKey = `${kf.engine}:${kf.model}:${kf.pred_len}:${kf.forecast[kf.forecast.length - 1].date}:${kf.elapsed_ms}`;
      } else {
        if (lwKronosMidSeries) lwKronosMidSeries.setData([]);
        if (lwKronosUpperSeries) lwKronosUpperSeries.setData([]);
        if (lwKronosLowerSeries) lwKronosLowerSeries.setData([]);
      }

      const viewKey = `${activeCode}:${bars.length}:${rows[0].time}:${rows[rows.length - 1].time}:${kfKey}`;
      if (viewKey !== lwLastKey || bars !== lwLastBarsRef || bars.length !== lwLastBarsLen) {
        lwChart.timeScale().fitContent();
        lwLastKey = viewKey;
        lwLastBarsRef = bars;
        lwLastBarsLen = bars.length;
      }
      return true;
    }

    function drawKline() {
      const canvas = document.getElementById("klineCanvas");
      if (!canvas) return;
      const lwWrap = document.getElementById("klineLwWrap");
      const bars = (state.stockData && state.stockData.history) || [];
      updateCrosshairBar(state.hoverIdx);

      if (bars.length && lwWrap && window.LightweightCharts) {
        try {
          if (drawKlineWithLightweight(lwWrap, canvas, bars)) return;
        } catch (err) {
          console.warn("LightweightCharts render failed, falling back to canvas:", err);
        }
      }

      if (lwWrap) lwWrap.style.display = "none";
      canvas.style.display = "block";
      const rect = canvas.parentElement.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;

      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.floor(rect.width * dpr);
      canvas.height = Math.floor(rect.height * dpr);
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const W = rect.width;
      const H = rect.height;
      ctx.clearRect(0, 0, W, H);

      if (!bars.length) {
        ctx.fillStyle = "#8ea0b8";
        ctx.font = "14px sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("暂无 K 线历史数据", W / 2, H / 2);
        return;
      }

      const padL = 12;
      const padR = 64;
      const padT = 14;
      const padB = 26;
      const gap = 18;
      const plotW = W - padL - padR;
      const priceH = (H - padT - padB - gap) * 0.72;
      const volTop = padT + priceH + gap;
      const volH = (H - padT - padB - gap) * 0.28;

      const ma5 = calcMA(bars, 5);
      const ma10 = calcMA(bars, 10);
      const ma20 = calcMA(bars, 20);
      const ma60 = calcMA(bars, 60);

      let minP = Infinity;
      let maxP = -Infinity;
      let maxV = 0;
      for (let i = 0; i < bars.length; i++) {
        const b = bars[i];
        minP = Math.min(minP, Number(b.low_price));
        maxP = Math.max(maxP, Number(b.high_price));
        for (const m of [ma5[i], ma10[i], ma20[i], ma60[i]]) {
          if (m !== null) {
            minP = Math.min(minP, m);
            maxP = Math.max(maxP, m);
          }
        }
        maxV = Math.max(maxV, Number(b.volume || 0));
      }
      if (maxP === minP) { maxP += 1; minP -= 1; }
      const pPad = (maxP - minP) * 0.06;
      minP -= pPad;
      maxP += pPad;
      if (maxV <= 0) maxV = 1;

      const yOfP = (p) => padT + ((maxP - p) / (maxP - minP)) * priceH;
      const yOfV = (v) => volTop + volH - (v / maxV) * volH;
      const step = plotW / bars.length;
      const candleW = Math.max(1.5, Math.min(10, step * 0.66));

      // 网格线与右侧价格刻度
      ctx.strokeStyle = "rgba(37, 52, 79, 0.6)";
      ctx.lineWidth = 1;
      ctx.fillStyle = "#8ea0b8";
      ctx.font = "11px ui-monospace, monospace";
      ctx.textAlign = "left";
      const priceDigits = isEtfCode(state.currentCode) ? 3 : 2;
      for (let g = 0; g <= 4; g++) {
        const py = padT + (priceH * g) / 4;
        const pVal = maxP - ((maxP - minP) * g) / 4;
        ctx.beginPath();
        ctx.moveTo(padL, py);
        ctx.lineTo(W - padR, py);
        ctx.stroke();
        ctx.fillText(pVal.toFixed(priceDigits), W - padR + 6, py + 4);
      }

      // 成交量顶线
      ctx.beginPath();
      ctx.moveTo(padL, volTop);
      ctx.lineTo(W - padR, volTop);
      ctx.stroke();

      // K 线与成交量柱
      for (let i = 0; i < bars.length; i++) {
        const b = bars[i];
        const o = Number(b.open_price);
        const c = Number(b.close_price);
        const h = Number(b.high_price);
        const l = Number(b.low_price);
        const v = Number(b.volume || 0);
        const x = padL + i * step + step / 2;
        const isUp = c >= o;
        const color = isUp ? "#ef4444" : "#22c55e";

        // 影线
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, yOfP(h));
        ctx.lineTo(x, yOfP(l));
        ctx.stroke();

        // 实体
        const yO = yOfP(o);
        const yC = yOfP(c);
        const top = Math.min(yO, yC);
        const height = Math.max(1, Math.abs(yC - yO));
        ctx.fillStyle = color;
        ctx.fillRect(x - candleW / 2, top, candleW, height);

        // 成交量
        const vy = yOfV(v);
        ctx.fillStyle = isUp ? "rgba(239, 68, 68, 0.55)" : "rgba(34, 197, 94, 0.55)";
        ctx.fillRect(x - candleW / 2, vy, candleW, Math.max(1, volTop + volH - vy));
      }

      // 均线
      const maSeries = [
        [ma5, "#facc15"],
        [ma10, "#38bdf8"],
        [ma20, "#c084fc"],
        [ma60, "#fb923c"],
      ];
      for (const [arr, color] of maSeries) {
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.3;
        ctx.beginPath();
        let started = false;
        for (let i = 0; i < bars.length; i++) {
          if (arr[i] === null) continue;
          const x = padL + i * step + step / 2;
          const y = yOfP(arr[i]);
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
      }

      // 底部日期刻度
      ctx.fillStyle = "#8ea0b8";
      ctx.textAlign = "center";
      const tickCount = Math.min(5, bars.length);
      for (let t = 0; t < tickCount; t++) {
        const idx = Math.floor((t * (bars.length - 1)) / Math.max(1, tickCount - 1));
        const x = padL + idx * step + step / 2;
        ctx.fillText(fmtDateOnly(bars[idx].date_ms), x, H - 6);
      }

      // 十字光标
      if (state.hoverIdx >= 0 && state.hoverIdx < bars.length) {
        const b = bars[state.hoverIdx];
        const hx = padL + state.hoverIdx * step + step / 2;
        const hy = yOfP(Number(b.close_price));
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "rgba(226, 232, 240, 0.55)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hx, padT);
        ctx.lineTo(hx, volTop + volH);
        ctx.moveTo(padL, hy);
        ctx.lineTo(W - padR, hy);
        ctx.stroke();
        ctx.restore();
      }
    }

    // ---------- 2. 涨停池 ----------
    async function loadLimitUp(refresh = false, opts = {}) {
      const silent = Boolean(opts && opts.silent);
      if (!silent) showError("limitupError", null);
      try {
        const data = await apiGet(`/api/limit-up?size=200${refresh ? "&refresh=1" : ""}`, { silent });
        state.limitupMeta = data || null;
        state.limitupItems = Array.isArray(data && data.item)
          ? data.item
          : Array.isArray(data && data.items)
            ? data.items
            : [];
        updateMarketMoodPill(data);
        state.loadedTabs.add("limitup");
        const mood = analyzeMarketMood(data);
        const timeEl = document.getElementById("limitupTime");
        if (timeEl) {
          const parts = [];
          if (mood.tradeDate) parts.push(`交易日 ${mood.tradeDate}`);
          if (mood.sessionLabel) parts.push(mood.sessionLabel);
          parts.push(`更新 ${fmtTs(data && data.timestamp)}`);
          timeEl.textContent = parts.join(" · ");
        }
        if (silent) showError("limitupError", null);
        renderLimitUp();
      } catch (err) {
        state.limitupMeta = null;
        state.limitupItems = [];
        updateMarketMoodPill(null);
        document.getElementById("limitupTime").textContent = "更新失败";
        renderLimitUp();
        showError("limitupError", err);
      }
    }

    function renderLimitUp() {
      const items = state.limitupItems;
      const mood = analyzeMarketMood(state.limitupMeta);
      const kw = (document.getElementById("limitupFilter").value || "").trim().toLowerCase();
      const filtered = kw
        ? items.filter(
            (x) =>
              String(x.name || "").toLowerCase().includes(kw) ||
              String(x.thscode || "").toLowerCase().includes(kw) ||
              String(x.limit_up_reason || "").toLowerCase().includes(kw)
          )
        : items;

      const noticeEl = document.getElementById("limitupNotice");
      if (noticeEl) {
        noticeEl.innerHTML = mood.noticeText
          ? `<div class="review-warning-bar" style="margin-bottom:10px;">${esc(mood.noticeText)}</div>`
          : "";
      }

      const hasListData = items.length > 0;
      const sampleScopeTag = mood.isTruncated ? "（样本内）" : "";
      const firstBoard = items.filter((x) => Number(x.continue_day_cnt) === 1).length;
      const multiBoard = items.filter((x) => Number(x.continue_day_cnt) > 1).length;
      const maxSeal = items.reduce((m, x) => Math.max(m, Number(x.seal_money || 0)), 0);

      let totalLabel = "全市场涨停总数";
      let totalVal = mood.countNumText;
      let totalSub = "";
      let totalCls = mood.isLiveValid && mood.hasCount ? "value num up" : "value num";
      if (!mood.hasCount) {
        totalVal = "--";
        totalSub = mood.shortStatusLabel || "暂无数据";
      } else if (mood.poolTruncated && mood.poolTotal === null) {
        totalSub = `列表已截断，未返回全市场总数`;
      } else if (mood.isTruncated && mood.poolTotal !== null) {
        totalSub = `当前列表展示前 ${mood.sampleCount} 只`;
      } else if (mood.status === "closed" || mood.status === "preopen" || mood.status === "stale") {
        totalLabel = mood.status === "stale" ? "涨停总数（过期）" : "上日涨停总数";
        totalSub = mood.tradeDate ? `交易日 ${mood.tradeDate}` : mood.shortStatusLabel;
      }

      document.getElementById("limitupSummary").innerHTML = `
        <div class="summary-card">
          <div class="label">${esc(totalLabel)}</div>
          <div class="${totalCls}">${esc(totalVal)}</div>
          ${totalSub ? `<div class="stock-code" style="margin-top:4px;">${esc(totalSub)}</div>` : ""}
        </div>
        <div class="summary-card">
          <div class="label">首板数量${sampleScopeTag}</div>
          <div class="value num">${hasListData ? firstBoard : "--"}</div>
        </div>
        <div class="summary-card">
          <div class="label">连板数量${sampleScopeTag}</div>
          <div class="value num ${hasListData && mood.isLiveValid ? "up" : ""}">${hasListData ? multiBoard : "--"}</div>
        </div>
        <div class="summary-card">
          <div class="label">最高封单${sampleScopeTag}</div>
          <div class="value num">${hasListData ? fmtMoney(maxSeal) : "--"}</div>
        </div>
      `;

      const tbody = document.getElementById("limitupBody");
      if (!filtered.length) {
        let emptyMsg = "暂无匹配的涨停股票";
        if (!kw) {
          if (mood.status === "closed") emptyMsg = "当前休市/非交易日，暂无实时涨停池数据";
          else if (mood.status === "preopen") emptyMsg = "当前处于盘前阶段，尚未开盘";
          else if (mood.status === "stale") emptyMsg = "当前涨停池行情已过期，请稍后刷新";
          else if (mood.status === "empty" || mood.status === "unavailable") emptyMsg = "暂无涨停池数据（缺数据不判定为冰点）";
          else if (mood.poolTotal === 0) emptyMsg = "当前全市场暂无涨停股票（0 家）";
          else emptyMsg = "暂无涨停股票数据";
        }
        tbody.innerHTML = `<tr><td colspan="8" class="empty-box">${esc(emptyMsg)}</td></tr>`;
        return;
      }

      tbody.innerHTML = filtered
        .map(
          (x) => `
        <tr class="clickable" data-code="${esc(x.thscode)}" data-name="${esc(x.name)}">
          <td><strong>${esc(x.name)}</strong> <span class="stock-code num">${esc(x.thscode)}</span></td>
          <td class="num up">${fmtNum(x.last_price)}</td>
          <td class="num up">+${fmtNum(x.price_change_ratio_pct)}%</td>
          <td class="num">${esc(x.limit_up_time || "--")}</td>
          <td><span class="badge ${Number(x.continue_day_cnt) > 1 ? "up" : ""}">${esc(x.continue_day_text || x.continue_day_cnt)}</span></td>
          <td class="num">${fmtMoney(x.seal_money)}</td>
          <td class="num">${esc(x.open_times ?? "--")}</td>
          <td class="wrap-cell">${esc(x.limit_up_reason || "--")}</td>
        </tr>`
        )
        .join("");

      tbody.querySelectorAll("tr.clickable").forEach((tr) => {
        tr.addEventListener("click", () => openStock(tr.dataset.code, tr.dataset.name));
      });
    }

    // ---------- 3. 连板天梯 ----------
    async function loadLadder(refresh = false) {
      showError("ladderError", null);
      try {
        const data = await apiGet(`/api/ladder${refresh ? "?refresh=1" : ""}`);
        state.loadedTabs.add("ladder");
        const dayObj = (data.item && data.item[0]) || null;
        document.getElementById("ladderDate").textContent = `交易日: ${dayObj ? dayObj.date : "--"}`;
        renderLadder(dayObj);
      } catch (err) {
        showError("ladderError", err);
      }
    }

    function renderLadder(dayObj) {
      const container = document.getElementById("ladderContainer");
      if (!dayObj || !dayObj.boards) {
        container.innerHTML = `<div class="card empty-box">暂无连板天梯数据</div>`;
        return;
      }
      const tiers = [
        ["seven_over", "7 板及以上"],
        ["six_board", "6 连板"],
        ["five_board", "5 连板"],
        ["four_board", "4 连板"],
        ["three_board", "3 连板"],
        ["two_board", "2 连板"],
      ];

      const html = tiers
        .map(([key, title]) => {
          const list = dayObj.boards[key] || [];
          if (!list.length) return "";
          const chips = list
            .map(
              (s) => `
            <div class="ladder-chip" data-code="${esc(s.thscode)}" data-name="${esc(s.name)}">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                <strong>${esc(s.name)}</strong>
                <span class="badge up num">${esc(s.board_num)}板</span>
              </div>
              <span class="stock-code num">${esc(s.thscode)}</span>
            </div>`
            )
            .join("");
          return `
            <div class="ladder-tier">
              <div class="ladder-tier-title">
                <span>${esc(title)}</span>
                <span class="badge num">${list.length} 只</span>
              </div>
              <div class="ladder-grid">${chips}</div>
            </div>`;
        })
        .join("");

      container.innerHTML = html || `<div class="card empty-box">当日无连板股</div>`;
      container.querySelectorAll(".ladder-chip").forEach((chip) => {
        chip.addEventListener("click", () => openStock(chip.dataset.code, chip.dataset.name));
      });
    }

    // ---------- 4. 热股榜（热力值 + 明盘主力流 + 暗盘中单代理流） ----------
    let hotItemsCache = [];
    let hotSortMode = "rank";
    let hotSignalFilter = "ALL";

    function fmtSignedFlow(val) {
      if (val === null || val === undefined || !Number.isFinite(Number(val))) return { text: "--", cls: "" };
      const n = Number(val);
      const abs = Math.abs(n);
      const sign = n > 0 ? "+" : n < 0 ? "-" : "";
      const cls = n > 0 ? "up" : n < 0 ? "down" : "";
      if (abs >= 1e8) return { text: `${sign}${(abs / 1e8).toFixed(2)}亿`, cls };
      if (abs >= 1e4) return { text: `${sign}${(abs / 1e4).toFixed(0)}万`, cls };
      return { text: `${sign}${abs.toFixed(0)}`, cls };
    }

    function renderHotTable() {
      const tbody = document.getElementById("hotBody");
      if (!tbody) return;
      const kw = (document.getElementById("hotFilterInput")?.value || "").trim().toLowerCase();
      let list = hotItemsCache.slice();
      if (kw) {
        list = list.filter((x) =>
          String(x.name || "").toLowerCase().includes(kw) ||
          String(x.thscode || "").toLowerCase().includes(kw)
        );
      }
      if (hotSignalFilter !== "ALL") {
        list = list.filter((x) => x.flow_signal === hotSignalFilter);
      }
      const numOr = (v, fallback) => (v !== null && v !== undefined && Number.isFinite(Number(v)) ? Number(v) : fallback);
      if (hotSortMode === "main_in") list.sort((a, b) => numOr(b.main_net, -1e18) - numOr(a.main_net, -1e18));
      else if (hotSortMode === "main_out") list.sort((a, b) => numOr(a.main_net, 1e18) - numOr(b.main_net, 1e18));
      else if (hotSortMode === "dark_in") list.sort((a, b) => numOr(b.dark_net, -1e18) - numOr(a.dark_net, -1e18));
      else if (hotSortMode === "dark_out") list.sort((a, b) => numOr(a.dark_net, 1e18) - numOr(b.dark_net, 1e18));
      else list.sort((a, b) => numOr(a.rank, 9999) - numOr(b.rank, 9999));

      if (!list.length) {
        tbody.innerHTML = `<tr><td colspan="8" class="empty-box">当前筛选条件下暂无热点股票</td></tr>`;
        return;
      }
      const maxHeat = Math.max(1, ...hotItemsCache.map((x) => Number(x.heat || 0) || 0));
      tbody.innerHTML = list
        .map((x) => {
          let trend = `<span class="badge">持平</span>`;
          if (x.rank_trend === "up" || Number(x.rank_change) > 0) {
            trend = `<span class="badge up num">↑ ${esc(Math.abs(Number(x.rank_change || 0)))}</span>`;
          } else if (x.rank_trend === "down" || Number(x.rank_change) < 0) {
            trend = `<span class="badge down num">↓ ${esc(Math.abs(Number(x.rank_change || 0)))}</span>`;
          }
          const heatVal = Number(x.heat || 0);
          const heatPct = heatVal > 0 ? Math.max(4, Math.min(100, (heatVal / maxHeat) * 100)) : 0;
          const heatText = heatVal >= 10000 ? `${(heatVal / 10000).toFixed(1)}万` : (x.heat || "--");
          const pxCls = colorClass(x.pct_change);
          const mainF = fmtSignedFlow(x.main_net);
          const darkF = fmtSignedFlow(x.dark_net);
          const mainPct = x.main_net_pct !== null && x.main_net_pct !== undefined ? `${Number(x.main_net_pct) > 0 ? "+" : ""}${Number(x.main_net_pct).toFixed(1)}%` : "--";
          const darkPct = x.dark_net_pct !== null && x.dark_net_pct !== undefined ? `${Number(x.dark_net_pct) > 0 ? "+" : ""}${Number(x.dark_net_pct).toFixed(1)}%` : "--";
          const tone = x.flow_tone || "flat";
          const sigCls = tone === "bull" ? "bull" : tone === "bear" ? "bear" : "neutral";
          const superText = x.super_net !== null && x.super_net !== undefined ? `超大 ${fmtSignedFlow(x.super_net).text}` : "";
          const bigText = x.big_net !== null && x.big_net !== undefined ? `大 ${fmtSignedFlow(x.big_net).text}` : "";
          const subMain = [superText, bigText].filter(Boolean).join(" / ");
          return `
            <tr class="clickable" data-code="${esc(x.thscode)}" data-name="${esc(x.name)}">
              <td class="num"><strong>#${esc(x.rank)}</strong></td>
              <td>${trend}</td>
              <td><strong>${esc(x.name)}</strong> <span class="stock-code num">${esc(x.thscode)}</span></td>
              <td class="num" style="min-width:118px;">
                <div>${esc(heatText)}</div>
                <div style="height:4px;background:var(--bg-elev);border-radius:99px;overflow:hidden;margin-top:4px;">
                  <div style="width:${heatPct.toFixed(1)}%;height:100%;background:linear-gradient(90deg,var(--accent),var(--up));"></div>
                </div>
              </td>
              <td class="num">
                <div>${x.last_price !== undefined && x.last_price !== null ? fmtPrice(x.last_price, x.thscode) : "--"}</div>
                <div class="${pxCls}" style="font-size:11.5px;">${x.pct_change !== undefined && x.pct_change !== null ? fmtPctArrow(x.pct_change, 2, false) : "—"}</div>
              </td>
              <td class="num">
                <div class="${mainF.cls}"><strong>${esc(mainF.text)}</strong> <span style="font-size:11px;opacity:0.85;">(${esc(mainPct)})</span></div>
                ${subMain ? `<div class="brand-sub" style="font-size:10.5px;">${esc(subMain)}</div>` : ""}
              </td>
              <td class="num">
                <div class="${darkF.cls}"><strong>${esc(darkF.text)}</strong> <span style="font-size:11px;opacity:0.85;">(${esc(darkPct)})</span></div>
                <div class="brand-sub" style="font-size:10.5px;">中单拆单代理</div>
              </td>
              <td><span class="kronos-action-pill ${sigCls}">${esc(x.flow_signal || "待刷新")}</span></td>
            </tr>`;
        })
        .join("");
      tbody.querySelectorAll("tr.clickable").forEach((tr) => {
        tr.addEventListener("click", () => openStock(tr.dataset.code, tr.dataset.name));
      });
    }

    document.getElementById("hotFilterInput")?.addEventListener("input", renderHotTable);
    document.getElementById("hotSortSelect")?.addEventListener("change", (e) => {
      hotSortMode = e.target.value || "rank";
      renderHotTable();
    });
    document.querySelectorAll(".hot-sig-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".hot-sig-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        hotSignalFilter = btn.dataset.hotSig || "ALL";
        renderHotTable();
      });
    });

    async function loadHot(refresh = false, opts = {}) {
      const silent = Boolean(opts && opts.silent);
      if (!silent) showError("hotError", null);
      try {
        const data = await apiGet(`/api/hot?limit=50${refresh ? "&refresh=1" : ""}`, { silent });
        state.loadedTabs.add("hot");
        document.getElementById("hotTime").textContent = `时间: ${fmtTs(data.timestamp)}`;
        if (data.dark_flow_note) {
          const noteEl = document.getElementById("hotFlowNote");
          if (noteEl) noteEl.textContent = data.dark_flow_note;
        }
        const fs = data.flow_summary || {};
        const mainTot = fmtSignedFlow(fs.main_net_total);
        const darkTot = fmtSignedFlow(fs.dark_net_total);
        const sumEl = document.getElementById("hotSummary");
        if (sumEl) {
          sumEl.innerHTML = `
            <div class="summary-card"><div class="label">热股明盘主力净流（${fs.matched_count ?? 0} 只）</div><div class="value num ${mainTot.cls}">${esc(mainTot.text)}</div></div>
            <div class="summary-card"><div class="label">热股暗盘/中单净流</div><div class="value num ${darkTot.cls}">${esc(darkTot.text)}</div></div>
            <div class="summary-card"><div class="label">明暗共振流入</div><div class="value num up">${fs.both_in_count ?? 0} 家</div></div>
            <div class="summary-card"><div class="label">明出暗吸（留意异动）</div><div class="value num" style="color:var(--warn);">${fs.dark_absorb_count ?? 0} 家</div></div>
          `;
        }
        hotItemsCache = Array.isArray(data.item) ? data.item : [];
        renderHotTable();
      } catch (err) {
        showError("hotError", err);
      }
    }

    // ---------- 5. 龙虎榜 ----------
    async function loadDragonTiger(refresh = false) {
      showError("dtError", null);
      document.getElementById("dtFallbackNote").innerHTML = "";
      try {
        const params = new URLSearchParams({ board_type: state.dtBoardType });
        if (state.dtDate) params.set("date", state.dtDate);
        if (refresh) params.set("refresh", "1");
        const data = await apiGet(`/api/dragon-tiger?${params.toString()}`);
        state.loadedTabs.add("dragontiger");

        if (data.fallback_note) {
          document.getElementById("dtFallbackNote").innerHTML = `<div class="notice-banner">${esc(data.fallback_note)}</div>`;
        }
        document.getElementById("dtMeta").textContent = `交易日: ${data.trade_date || "--"} · 上榜 ${data.stock_count ?? 0} 只`;

        const items = data.stock_items || [];
        const tbody = document.getElementById("dtBody");
        if (!items.length) {
          tbody.innerHTML = `<tr><td colspan="7" class="empty-box">该日期暂无龙虎榜记录</td></tr>`;
          return;
        }
        tbody.innerHTML = items
          .map((x) => {
            const pct = x.change !== null && x.change !== undefined ? Number(x.change) * 100 : null;
            const pctCls = colorClass(pct);
            const netCls = colorClass(x.net_value);
            const hmCls = colorClass(x.hot_money_net_value);
            const concepts = (x.concept_list || [])
              .slice(0, 4)
              .map((c) => `<span class="badge">${esc(c.name)}</span>`)
              .join("");
            return `
              <tr class="clickable" data-code="${esc(x.thscode)}" data-name="${esc(x.name)}">
                <td><strong>${esc(x.name)}</strong> <span class="stock-code num">${esc(x.thscode)}</span></td>
                <td class="num ${pctCls}">${pct === null ? "—" : esc(fmtPctArrow(pct, 2, false))}</td>
                <td class="num ${netCls}">${fmtMoney(x.net_value)}</td>
                <td class="num up">${fmtMoney(x.buy_value)}</td>
                <td class="num down">${fmtMoney(x.sell_value)}</td>
                <td class="num ${hmCls}">${fmtMoney(x.hot_money_net_value)}</td>
                <td class="wrap-cell">${concepts || "--"}</td>
              </tr>`;
          })
          .join("");
        tbody.querySelectorAll("tr.clickable").forEach((tr) => {
          tr.addEventListener("click", () => openStock(tr.dataset.code, tr.dataset.name));
        });
      } catch (err) {
        showError("dtError", err);
      }
    }

    // ---------- 6. 自选股 ----------
    function renderWatchlistTable() {
      const tbody = document.getElementById("watchBody");
      if (!tbody) return;
      if (!state.watchlist.length) {
        tbody.innerHTML = `<tr><td colspan="10" class="empty-box">自选列表为空，可在上方搜索或个股页点击「+ 加入自选」</td></tr>`;
        return;
      }
      const data = state.lastWatchlistData;
      if (!data) return;
      const names = data.names || {};
      const items = data.item || [];
      if (!items.length) {
        tbody.innerHTML = `<tr><td colspan="10" class="empty-box">暂无行情数据</td></tr>`;
        return;
      }
      tbody.innerHTML = items
        .map((x) => {
          const name = names[x.thscode] || x.ticker || x.thscode;
          const cls = colorClass(x.price_change);
          const tickCls = getTickFlashClass(`watch:${x.thscode}`, x.last_price);
          return `
            <tr class="clickable" data-code="${esc(x.thscode)}" data-name="${esc(name)}">
              <td><strong>${esc(name)}</strong> <span class="stock-code num">${esc(x.thscode)}</span></td>
              <td class="num ${cls} ${tickCls}">${fmtPrice(x.last_price, x.thscode)}</td>
              <td class="num ${cls}">${signPrefix(x.price_change)}${fmtPrice(x.price_change, x.thscode)}</td>
              <td class="num ${cls}">${esc(fmtPctArrow(x.price_change_ratio_pct, 2, false))}</td>
              <td class="num">${fmtPrice(x.open_price, x.thscode)}</td>
              <td class="num">${fmtPrice(x.high_price, x.thscode)}</td>
              <td class="num">${fmtPrice(x.low_price, x.thscode)}</td>
              <td class="num">${fmtMoney(x.turnover)}</td>
              <td>${renderKronosCellHtml(x.thscode, name, "watchlist")}</td>
              <td><button class="btn sm remove-watch-btn" data-code="${esc(x.thscode)}" type="button">移出</button></td>
            </tr>`;
        })
        .join("");

      tbody.querySelectorAll("tr.pos-main-row").forEach((tr) => {
        tr.addEventListener("click", (e) => {
          if (e.target.closest("button")) return;
          const code = tr.dataset.code;
          state.posExpandedCode = state.posExpandedCode === code ? null : code;
          renderPositionsTableOnly();
        });
      });

      tbody.querySelectorAll(".kline-pos-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          openStock(btn.dataset.code, btn.dataset.name);
        });
      });
      tbody.querySelectorAll(".remove-watch-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          state.watchlist = state.watchlist.filter((c) => c !== btn.dataset.code);
          saveWatchlist();
          loadWatchlist(false);
        });
      });
      bindKronosCellClicks(tbody);
    }

    async function loadWatchlist(refresh = false, opts = {}) {
      const silent = Boolean(opts && opts.silent);
      if (!silent) showError("watchError", null);
      const tbody = document.getElementById("watchBody");
      if (!state.watchlist.length) {
        state.lastWatchlistData = null;
        tbody.innerHTML = `<tr><td colspan="10" class="empty-box">自选列表为空，可在上方搜索或个股页点击「+ 加入自选」</td></tr>`;
        renderKronosBatchBar("watchlist");
        return;
      }
      try {
        const q = `/api/watchlist?thscodes=${encodeURIComponent(state.watchlist.join(","))}${refresh ? "&refresh=1" : ""}`;
        const data = await apiGet(q, { silent });
        state.lastWatchlistData = data;
        state.loadedTabs.add("watchlist");
        document.getElementById("watchTime").textContent = `时间: ${fmtTs(data.timestamp)}`;
        const items = data.item || [];
        if (!items.length) {
          if (!silent) tbody.innerHTML = `<tr><td colspan="10" class="empty-box">暂无行情数据</td></tr>`;
          return;
        }
        if (silent) showError("watchError", null);
        renderWatchlistTable();
        renderKronosBatchBar("watchlist");
      } catch (err) {
        showError("watchError", err);
      }
    }

    // ---------- 7. 本地持仓 ----------
    function getRiskStatusMeta(status) {
      switch (status) {
        case "above":
          return { label: "高于防守位", cls: "risk-above" };
        case "touch":
          return { label: "已触及防守位", cls: "risk-touch" };
        case "below":
          return { label: "已跌破防守位", cls: "risk-below" };
        case "stale":
          return { label: "行情已过期", cls: "risk-stale" };
        case "unknown":
          return { label: "数据缺失", cls: "risk-unknown" };
        case "unset":
        default:
          return { label: "未设防守位", cls: "risk-unset" };
      }
    }

    function formatRiskAmountHtml(riskItem) {
      if (!riskItem) return `<span class="flat">--</span>`;
      const { status, amount } = riskItem;
      if (status === "unset" || status === "unknown" || status === "stale" || amount === null || amount === undefined) {
        return `<span class="flat">--</span>`;
      }
      const numAmt = Number(amount);
      if (!Number.isFinite(numAmt)) return `<span class="flat">--</span>`;
      if (status === "below") {
        const excess = Math.abs(numAmt);
        return `<span class="risk-amount-below">已跌破超额 ${fmtNum(excess)} 元（-${fmtNum(excess)}）</span>`;
      }
      if (status === "touch") {
        return `<span class="risk-amount-touch">已触及防守位</span>`;
      }
      return `<span class="risk-amount-above">安全空间 +${fmtNum(numAmt)} 元</span>`;
    }

    function updateRiskStateMachine(pos, snap, riskItem) {
      const code = pos.thscode;
      const defense = getRiskDefense(code);
      if (defense === null || !riskItem || riskItem.status === "unset") {
        return;
      }
      const status = riskItem.status;
      const planKey = makePlanKey(code, defense);
      let rec = state.riskStates[code];
      if (!rec || rec.planKey !== planKey) {
        rec = {
          planKey,
          defense,
          lastKnownStatus: null,
          history: { touch: null, below: null, recovered: null },
          alert: null,
        };
        state.riskStates[code] = rec;
      }

      // 未知或过期仅显示数据状态，绝不重置已知状态，也不发风险或恢复通知
      if (status === "unknown" || status === "stale") {
        return;
      }

      const rawTs = snap && typeof snap.quote_ts === "number" && Number.isInteger(snap.quote_ts) && snap.quote_ts > 0
        ? snap.quote_ts
        : null;
      const rawPrice = snap && snap.last_price !== undefined && snap.last_price !== null ? Number(snap.last_price) : null;
      const nowMs = Date.now();
      const prevStatus = rec.lastKnownStatus;

      if (status === "touch" || status === "below") {
        if (prevStatus !== status) {
          const prevHist = rec.history[status];
          rec.history[status] = {
            firstAt: prevHist ? prevHist.firstAt : nowMs,
            lastAt: nowMs,
            quoteTs: rawTs,
            lastPrice: rawPrice,
            defense,
            distance: riskItem.distance,
            amount: riskItem.amount,
          };
          rec.alert = {
            event: status,
            planKey,
            quoteTs: rawTs,
            lastPrice: rawPrice,
            defense,
            distance: riskItem.distance,
            amount: riskItem.amount,
            at: nowMs,
            dismissed: false,
          };
          rec.lastKnownStatus = status;
        }
      } else if (status === "above") {
        if (prevStatus === "touch" || prevStatus === "below") {
          const prevHist = rec.history.recovered;
          rec.history.recovered = {
            firstAt: prevHist ? prevHist.firstAt : nowMs,
            lastAt: nowMs,
            quoteTs: rawTs,
            lastPrice: rawPrice,
            defense,
            distance: riskItem.distance,
            amount: riskItem.amount,
          };
          rec.alert = {
            event: "recovered",
            planKey,
            quoteTs: rawTs,
            lastPrice: rawPrice,
            defense,
            distance: riskItem.distance,
            amount: riskItem.amount,
            at: nowMs,
            dismissed: false,
          };
        }
        rec.lastKnownStatus = "above";
      }
    }

    function renderRiskErrorBar() {
      const el = document.getElementById("posRiskError");
      if (!el) return;
      if (!state.posRiskError) {
        el.innerHTML = "";
        return;
      }
      el.innerHTML = `
        <div class="risk-error-bar">
          <span>风控评估暂不可用：${esc(state.posRiskError)}（原有持仓盈亏已保留）</span>
          <button id="retryRiskBtn" class="btn sm" type="button">重试风控评估</button>
        </div>
      `;
      const retryBtn = document.getElementById("retryRiskBtn");
      if (retryBtn) {
        retryBtn.addEventListener("click", () => {
          evaluatePositionsRisk(state.posLoadSeq);
        });
      }
    }

    function renderRiskAlerts() {
      renderHomeRiskBar();
      const container = document.getElementById("posRiskAlerts");
      if (!container) return;

      const activeAlerts = [];
      for (const pos of state.positions) {
        const code = pos.thscode;
        const defense = getRiskDefense(code);
        if (defense === null) continue;
        const rec = state.riskStates[code];
        const planKey = makePlanKey(code, defense);
        if (!rec || rec.planKey !== planKey || !rec.alert || rec.alert.dismissed) continue;

        const riskItem = state.posRiskMap[code];
        // 行情过期或缺失时，不展示新的风险/恢复提醒，避免误导
        if (!riskItem || !["touch", "below", "above"].includes(riskItem.status)) continue;

        const name = state.posNames[code] || pos.name || code;
        activeAlerts.push({ code, name, alert: rec.alert });
      }

      if (!activeAlerts.length) {
        container.innerHTML = "";
        return;
      }

      const itemsHtml = activeAlerts
        .map(({ code, name, alert }) => {
          let label = "";
          let detail = "";
          if (alert.event === "below") {
            label = "跌破防守位";
            const excess = Math.abs(Number(alert.amount || 0));
            detail = `现价 ${fmtPrice(alert.lastPrice, code)} 低于防守位 ${fmtPrice(alert.defense, code)}，已跌破超额 ${fmtNum(excess)} 元`;
          } else if (alert.event === "touch") {
            label = "触及防守位";
            detail = `现价 ${fmtPrice(alert.lastPrice, code)} 等于防守位 ${fmtPrice(alert.defense, code)}，已触及防守位`;
          } else {
            label = "收复防守位";
            detail = `现价 ${fmtPrice(alert.lastPrice, code)} 回到防守位 ${fmtPrice(alert.defense, code)} 上方（空间 +${fmtNum(alert.amount)} 元）`;
          }
          const evCls = alert.event === "below" ? "alert-below" : alert.event === "touch" ? "alert-touch" : "alert-recovered";
          const badgeCls = alert.event === "below" ? "risk-below" : alert.event === "touch" ? "risk-touch" : "risk-above";
          return `
            <div class="risk-alert-item ${evCls}">
              <div>
                <span class="badge ${badgeCls}">${esc(label)}</span>
                <strong>${esc(name)}</strong> <span class="stock-code num">${esc(code)}</span>
                <span> · ${esc(detail)}</span>
                <span class="stock-code num">（行情时间 ${esc(fmtTs(alert.quoteTs))}）</span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button class="btn sm open-evidence-from-alert" data-code="${esc(code)}" type="button">查看依据</button>
                <button class="btn sm dismiss-alert-btn" data-code="${esc(code)}" type="button">知道了</button>
              </div>
            </div>`;
        })
        .join("");

      container.innerHTML = `
        <div class="risk-alerts-box">
          <div class="risk-alerts-header">
            <strong>持仓风控提醒（相同计划同状态仅提示一次，不自动下单）</strong>
            <span class="brand-sub">共 ${activeAlerts.length} 条</span>
          </div>
          <div class="risk-alert-list">${itemsHtml}</div>
        </div>
      `;

      container.querySelectorAll(".open-evidence-from-alert").forEach((btn) => {
        btn.addEventListener("click", () => openEvidencePanel(btn.dataset.code));
      });
      container.querySelectorAll(".dismiss-alert-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rec = state.riskStates[btn.dataset.code];
          if (rec && rec.alert) {
            rec.alert.dismissed = true;
            saveRiskStates();
            renderRiskAlerts();
          }
        });
      });
    }

    function resolveExplanationEvent(code, riskItem) {
      if (!riskItem) return null;
      if (riskItem.status === "touch") return "touch";
      if (riskItem.status === "below") return "below";
      if (riskItem.status === "above") {
        const defense = getRiskDefense(code);
        if (defense !== null) {
          const rec = state.riskStates[code];
          if (rec && rec.planKey === makePlanKey(code, defense) && rec.history && rec.history.recovered) {
            return "recovered";
          }
        }
      }
      return null;
    }

    function validateExplanationPayload(data) {
      if (!data || typeof data !== "object" || Array.isArray(data)) {
        return { ok: false, error: "返回数据结构无效" };
      }
      const allowedSources = ["static", "sag2"];
      const allowedModes = ["rules", "neon"];
      if (!allowedSources.includes(data.source) || !allowedModes.includes(data.mode)) {
        return { ok: false, error: "来源或模式字段不在约定范围内" };
      }
      if (typeof data.summary !== "string") {
        return { ok: false, error: "缺少有效解读摘要" };
      }
      if (!Array.isArray(data.evidence)) {
        return { ok: false, error: "证据列表格式无效" };
      }
      const cleanEvidence = [];
      for (const item of data.evidence) {
        if (!item || typeof item !== "object" || Array.isArray(item)) continue;
        if (typeof item.book === "string" && typeof item.locator === "string" && typeof item.point === "string") {
          cleanEvidence.push({
            book: item.book,
            locator: item.locator,
            point: item.point,
          });
        }
      }
      const warning = typeof data.warning === "string" ? data.warning : "";
      return {
        ok: true,
        data: {
          source: data.source,
          mode: data.mode,
          summary: data.summary,
          evidence: cleanEvidence,
          warning,
        },
      };
    }

    function abortExplanationRequest() {
      if (state.expAbortController) {
        try {
          state.expAbortController.abort();
        } catch {}
        state.expAbortController = null;
      }
    }

    function describeExplanationOrigin(source, mode) {
      const sourceBadge = source === "sag2"
        ? "检索来源：SAG 本地快速检索"
        : source === "static"
          ? "检索来源：本地静态依据"
          : `检索来源：${source}`;
      const modeBadge = mode === "neon"
        ? "规则/模型状态：Neon 模型解读"
        : mode === "rules"
          ? "规则/模型状态：仅规则整理（未使用模型）"
          : `规则/模型状态：${mode}`;
      return {
        sourceBadge,
        modeBadge,
        isModel: mode === "neon",
      };
    }

    async function fetchRiskExplanation(code) {
      const pos = state.positions.find((p) => p.thscode === code);
      if (!pos) return;
      const riskItem = state.posRiskMap[code];
      const snap = state.posSnapMap[code] || {};
      const defense = getRiskDefense(code);
      const event = resolveExplanationEvent(code, riskItem);

      if (!riskItem || defense === null || riskItem.status === "stale" || riskItem.status === "unknown" || !event) {
        abortExplanationRequest();
        state.expState = null;
        renderEvidencePanel();
        return;
      }

      abortExplanationRequest();
      const reqId = ++state.expReqSeq;
      const planKey = makePlanKey(code, defense);
      const quoteTs = typeof snap.quote_ts === "number" ? snap.quote_ts : null;
      const posLoadSeq = state.posLoadSeq;
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      state.expAbortController = controller;
      let timedOut = false;
      const timeoutId = controller
        ? setTimeout(() => {
            timedOut = true;
            try {
              controller.abort();
            } catch {}
          }, EXPLANATION_TIMEOUT_MS)
        : null;

      state.expState = {
        code,
        planKey,
        event,
        quoteTs,
        posLoadSeq,
        status: "loading",
        data: null,
        fetchedAt: null,
        error: null,
      };
      renderEvidencePanel();

      const isStillValid = () => {
        if (reqId !== state.expReqSeq) return false;
        if (state.openEvidenceCode !== code) return false;
        if (state.posLoadSeq !== posLoadSeq) return false;
        const latestDefense = getRiskDefense(code);
        if (latestDefense === null || makePlanKey(code, latestDefense) !== planKey) return false;
        const latestRisk = state.posRiskMap[code];
        if (!latestRisk || latestRisk.status === "stale" || latestRisk.status === "unknown") return false;
        if (resolveExplanationEvent(code, latestRisk) !== event) return false;
        const latestSnap = state.posSnapMap[code] || {};
        const latestTs = typeof latestSnap.quote_ts === "number" ? latestSnap.quote_ts : null;
        if (latestTs !== quoteTs) return false;
        return true;
      };

      try {
        // 共同接口：请求 JSON 仅有 event 与 period，禁止传标的、价格、数量和持仓
        const res = await fetch("/api/risk-explanation", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ event, period: "snapshot" }),
          signal: controller ? controller.signal : undefined,
        });
        let body = null;
        try {
          body = await res.json();
        } catch {
          body = null;
        }
        if (!isStillValid()) return;

        if (!res.ok || !body || !body.ok) {
          const errMsg = res.status === 404
            ? "可选解读接口尚未就绪（HTTP 404）"
            : (body && body.error) || `请求失败（HTTP ${res.status}）`;
          state.expState = {
            code,
            planKey,
            event,
            quoteTs,
            posLoadSeq,
            status: "fallback",
            data: null,
            fetchedAt: body && body.fetched_at ? String(body.fetched_at) : null,
            error: errMsg,
          };
          renderEvidencePanel();
          return;
        }

        const validated = validateExplanationPayload(body.data);
        if (!validated.ok) {
          state.expState = {
            code,
            planKey,
            event,
            quoteTs,
            posLoadSeq,
            status: "fallback",
            data: null,
            fetchedAt: body.fetched_at ? String(body.fetched_at) : null,
            error: validated.error,
          };
          renderEvidencePanel();
          return;
        }

        state.expState = {
          code,
          planKey,
          event,
          quoteTs,
          posLoadSeq,
          status: "loaded",
          data: validated.data,
          fetchedAt: body.fetched_at ? String(body.fetched_at) : null,
          error: null,
        };
        renderEvidencePanel();
      } catch (err) {
        if (!isStillValid()) return;
        const errMsg = timedOut
          ? `可选解读请求超时（超过 ${Math.round(EXPLANATION_TIMEOUT_MS / 1000)} 秒），已自动回落`
          : (err && err.message) || "网络连接失败";
        state.expState = {
          code,
          planKey,
          event,
          quoteTs,
          posLoadSeq,
          status: "fallback",
          data: null,
          fetchedAt: null,
          error: errMsg,
        };
        renderEvidencePanel();
      } finally {
        if (timeoutId !== null) clearTimeout(timeoutId);
        if (state.expAbortController === controller) {
          state.expAbortController = null;
        }
      }
    }

    function openEvidencePanel(code) {
      if (state.openEvidenceCode === code) {
        abortExplanationRequest();
        state.openEvidenceCode = null;
        state.expReqSeq += 1;
        state.expState = null;
        renderPositionsTableOnly();
        renderEvidencePanel();
        return;
      }
      abortExplanationRequest();
      state.openEvidenceCode = code;
      state.expState = null;
      renderPositionsTableOnly();
      renderEvidencePanel();

      const riskItem = state.posRiskMap[code];
      const event = resolveExplanationEvent(code, riskItem);
      if (event) {
        fetchRiskExplanation(code);
      }
    }

    function renderEvidencePanel() {
      const panel = document.getElementById("posEvidencePanel");
      if (!panel) return;
      const code = state.openEvidenceCode;
      if (!code) {
        panel.hidden = true;
        panel.innerHTML = "";
        return;
      }
      const pos = state.positions.find((p) => p.thscode === code);
      if (!pos) {
        state.openEvidenceCode = null;
        panel.hidden = true;
        panel.innerHTML = "";
        return;
      }

      const name = state.posNames[code] || pos.name || code;
      const snap = state.posSnapMap[code] || {};
      const defense = getRiskDefense(code);
      const riskItem = state.posRiskMap[code] || (defense === null ? { thscode: code, status: "unset", distance: null, amount: null } : null);
      const statusMeta = riskItem ? getRiskStatusMeta(riskItem.status) : { label: state.posRiskLoading ? "评估中..." : "待评估", cls: "risk-unknown" };

      const lastPrice = snap.last_price !== undefined && snap.last_price !== null ? Number(snap.last_price) : null;
      const quoteTs = typeof snap.quote_ts === "number" && snap.quote_ts > 0 ? snap.quote_ts : null;
      const distText = riskItem && riskItem.distance !== null && riskItem.distance !== undefined
        ? `${signPrefix(riskItem.distance)}${fmtPrice(riskItem.distance, code)} 元/股`
        : "--";

      const rec = defense !== null && state.riskStates[code] && state.riskStates[code].planKey === makePlanKey(code, defense)
        ? state.riskStates[code]
        : null;

      const histLines = [];
      if (rec && rec.history) {
        if (rec.history.touch) {
          const h = rec.history.touch;
          histLines.push(`首次触及：${fmtTs(h.quoteTs || h.firstAt)}（现价 ${fmtPrice(h.lastPrice, code)}）`);
        }
        if (rec.history.below) {
          const h = rec.history.below;
          histLines.push(`首次跌破：${fmtTs(h.quoteTs || h.firstAt)}（现价 ${fmtPrice(h.lastPrice, code)}，超额 ${fmtNum(Math.abs(Number(h.amount || 0)))} 元）`);
        }
        if (rec.history.recovered) {
          const h = rec.history.recovered;
          histLines.push(`收复防守位：${fmtTs(h.quoteTs || h.lastAt)}（现价 ${fmtPrice(h.lastPrice, code)}）`);
        }
      }

      const localBooksHtml = LOCAL_BOOK_REFERENCES.map(
        (b) => `<li><span class="evidence-book-meta">${esc(b.book)} ${esc(b.locator)}</span>：${esc(b.point)}</li>`
      ).join("");

      const event = resolveExplanationEvent(code, riskItem);
      const eventLabelMap = { touch: "触及防守位（touch）", below: "跌破防守位（below）", recovered: "收复防守位（recovered）" };
      const notRequestedBadgesHtml = `
        <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:8px;">
          <span class="badge risk-unknown">检索来源：尚未请求</span>
          <span class="badge risk-unknown">规则/模型状态：仅本地规则（未使用模型）</span>
        </div>
      `;
      let extHtml = "";

      if (defense === null) {
        extHtml = `
          ${notRequestedBadgesHtml}
          <div class="evidence-note">尚未为该持仓设置手填防守位。请先在上方表单编辑并填写防守位，再查看对应的规则比较与可选解读。</div>
        `;
      } else if (!riskItem) {
        extHtml = `
          ${notRequestedBadgesHtml}
          <div class="evidence-note">风控评估结果尚未返回，请稍候或点击重试风控评估。</div>
        `;
      } else if (riskItem.status === "stale") {
        extHtml = `
          ${notRequestedBadgesHtml}
          <div class="evidence-warn">当前行情快照已过期或时间异常（行情时间：${esc(fmtTs(quoteTs))}）。已拒绝使用过期数据请求可选解读，请点击顶部「刷新当前页」获取最新行情。</div>
        `;
      } else if (riskItem.status === "unknown") {
        extHtml = `
          ${notRequestedBadgesHtml}
          <div class="evidence-warn">缺少有效现价或行情时间戳，无法触发事件解读，仅保留本地静态依据。</div>
        `;
      } else if (!event) {
        extHtml = `
          ${notRequestedBadgesHtml}
          <div class="evidence-note">当前价格高于防守位且无新近收复事件，暂无需加载触发解读。已保留首期本地静态书目依据与实时比较值。</div>
          <div class="evidence-note">可选解读接口：仅在触及、跌破或收复事件展开时按需调用，且仅发送事件类型与快照周期，不发送标的、价格、数量与持仓。</div>
        `;
      } else {
        const exp = state.expState;
        const planKey = makePlanKey(code, defense);
        const matchesCurrent = exp
          && exp.code === code
          && exp.planKey === planKey
          && exp.event === event
          && exp.quoteTs === quoteTs
          && exp.posLoadSeq === state.posLoadSeq;

        if (!matchesCurrent) {
          extHtml = `
            ${notRequestedBadgesHtml}
            <div class="evidence-note">检测到行情或状态已更新，已丢弃旧快照解读。当前事件：<strong>${esc(eventLabelMap[event])}</strong>。</div>
            <div style="margin-top:8px;">
              <button id="reloadExpBtn" class="btn sm" type="button">按需加载可选解读</button>
            </div>
          `;
        } else if (exp.status === "loading") {
          extHtml = `
            <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:8px;">
              <span class="badge source-tag">检索来源：请求中（按需加载）</span>
              <span class="badge risk-unknown">规则/模型状态：等待响应（当前仅显示本地规则）</span>
            </div>
            <div class="evidence-note">正在按需请求可选解读（仅发送 event=${esc(event)}, period=snapshot，不传持仓与价格；超时将自动回落并保留本地静态依据）...</div>
          `;
        } else if (exp.status === "loaded" && exp.data) {
          const origin = describeExplanationOrigin(exp.data.source, exp.data.mode);
          const evListHtml = exp.data.evidence.length
            ? `<ul class="evidence-book-list">${exp.data.evidence
                .map(
                  (e) =>
                    `<li><span class="evidence-book-meta">${esc(e.book)} ${esc(e.locator)}</span>：${esc(e.point)}</li>`
                )
                .join("")}</ul>`
            : `<div class="evidence-note">本次可选解读未返回额外书目定位条目（仍保留上方一期本地静态书目依据）。</div>`;
          extHtml = `
            <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:8px;">
              <span class="badge source-tag">${esc(origin.sourceBadge)}</span>
              <span class="badge ${origin.isModel ? "source-tag" : "risk-unknown"}">${esc(origin.modeBadge)}</span>
              <span class="badge">事件：${esc(eventLabelMap[event])}</span>
              ${exp.fetchedAt ? `<span class="stock-code num">更新：${esc(exp.fetchedAt)}</span>` : ""}
            </div>
            <div style="font-size:13px;margin-bottom:8px;line-height:1.6;">${esc(exp.data.summary || "暂无摘要")}</div>
            ${evListHtml}
            ${exp.data.warning ? `<div class="evidence-warn">${esc(exp.data.warning)}</div>` : ""}
            <div class="evidence-note">隐私说明：本次请求仅发送 event 与 period=snapshot，未发送标的代码、价格、股数或账户信息。</div>
          `;
        } else {
          extHtml = `
            <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:8px;">
              <span class="badge risk-unknown">检索来源：已回落为本地静态依据（未获取到 SAG 本地快速检索）</span>
              <span class="badge risk-unknown">规则/模型状态：仅本地规则（未使用模型）</span>
              <span class="badge">事件：${esc(eventLabelMap[event])}</span>
            </div>
            <div class="evidence-warn">可选解读暂不可用：${esc((exp && exp.error) || "服务未就绪")}。已保留首期本地风控结果与静态书目依据，不伪装模型结论。</div>
            <div style="margin-top:8px;">
              <button id="reloadExpBtn" class="btn sm" type="button">重试可选解读</button>
            </div>
          `;
        }
      }

      panel.hidden = autoCollapsed;
      const kBtn = document.getElementById("marketKronosBtn");
      if (kBtn && !marketKronosLoading) kBtn.textContent = panel.hidden ? "大盘预测 ▾" : "收起大盘预测";
      panel.innerHTML = `
        <div class="evidence-header">
          <div>
            <strong>风控依据面板 · ${esc(name)}</strong>
            <span class="stock-code num" style="margin-left:6px;">${esc(code)}</span>
            <span class="badge ${statusMeta.cls}" style="margin-left:8px;">${esc(statusMeta.label)}</span>
          </div>
          <button id="closeEvidenceBtn" class="btn sm" type="button">收起依据</button>
        </div>

        <div class="evidence-grid">
          <div class="evidence-section">
            <h4>
              <span>一、用户手填防守位与实时比较</span>
              <span class="badge">本地规则计算</span>
            </h4>
            <div class="evidence-kv">
              <span class="k">计划来源</span>
              <span class="v">用户手填防守位（保存在本机浏览器，非系统推荐）</span>
              <span class="k">手填防守位</span>
              <span class="v num">${defense === null ? "未设置" : fmtPrice(defense, code) + " 元"}</span>
              <span class="k">最新现价</span>
              <span class="v num">${lastPrice === null ? "缺失" : fmtPrice(lastPrice, code) + " 元"}</span>
              <span class="k">价格差额</span>
              <span class="v num">${esc(distText)}</span>
              <span class="k">距防守位金额</span>
              <span class="v num">${formatRiskAmountHtml(riskItem)}</span>
              <span class="k">实际行情时间</span>
              <span class="v num">${esc(fmtTs(quoteTs))}${riskItem && riskItem.status === "stale" ? "（已过期/超前，不触发提醒）" : ""}</span>
            </div>
            ${
              histLines.length
                ? `<div class="evidence-note"><strong>本计划状态记录：</strong><br />${histLines.map((l) => esc(l)).join("<br />")}</div>`
                : `<div class="evidence-note">本计划暂无触及、跌破或收复记录。</div>`
            }
          </div>

          <div class="evidence-section">
            <h4>
              <span>二、首期书中观点（本地参考依据）</span>
              <span class="badge">书目定位</span>
            </h4>
            <ul class="evidence-book-list">${localBooksHtml}</ul>
            <div class="evidence-note">说明：以上为书籍风控纪律摘要，与用户手填防守位相互独立；提醒仅供观察复盘，绝不自动下单。</div>
          </div>

          <div class="evidence-section">
            <h4>
              <span>三、可选扩展解读与笔记检索</span>
              <span class="badge">POST /api/risk-explanation</span>
            </h4>
            ${extHtml}
          </div>
        </div>
      `;

      const closeBtn = document.getElementById("closeEvidenceBtn");
      if (closeBtn) {
        closeBtn.addEventListener("click", () => {
          abortExplanationRequest();
          state.openEvidenceCode = null;
          state.expReqSeq += 1;
          state.expState = null;
          renderPositionsTableOnly();
          renderEvidencePanel();
        });
      }
      const reloadBtn = document.getElementById("reloadExpBtn");
      if (reloadBtn) {
        reloadBtn.addEventListener("click", () => fetchRiskExplanation(code));
      }
    }

    function setPosFormOpen(open) {
      const drawer = document.getElementById("posFormDrawer");
      const btn = document.getElementById("posFormToggleBtn");
      if (!drawer) return;
      drawer.hidden = !open;
      if (btn) {
        btn.setAttribute("aria-expanded", open ? "true" : "false");
        btn.textContent = open ? "收起记账表单" : "+ 记一笔持仓";
      }
    }

    function updateTopRiskBadge(belowCount, unsetCount) {
      const badge = document.getElementById("topRiskBadge");
      const btn = document.getElementById("topRiskBtn");
      if (!badge || !btn) return;
      const total = belowCount + unsetCount;
      if (total > 0) {
        badge.hidden = false;
        badge.textContent = String(belowCount > 0 ? belowCount : unsetCount);
        btn.classList.toggle("is-alert", belowCount > 0);
        btn.classList.toggle("is-warn", belowCount === 0 && unsetCount > 0);
      } else {
        badge.hidden = true;
        btn.classList.remove("is-alert", "is-warn");
      }
    }

    function renderHomeRiskBar() {
      const bar = document.getElementById("homeRiskBar");
      const txt = document.getElementById("homeRiskText");
      if (!bar || !txt) return;
      if (REVIEW_MODE) {
        bar.className = "risk-notice-bar is-neutral";
        txt.textContent = "只读看盘模式：不读取本地持仓与风控计划。";
        updateTopRiskBadge(0, 0);
        return;
      }
      const list = Array.isArray(state.positions) ? state.positions : [];
      if (!list.length) {
        bar.className = "risk-notice-bar is-neutral";
        txt.textContent = "暂无本地持仓记录。可在「持仓风险」中添加持仓并设定防守位。";
        updateTopRiskBadge(0, 0);
        return;
      }
      const belowNames = [];
      let unsetCount = 0;
      let staleCount = 0;
      let touchCount = 0;
      for (const pos of list) {
        const def = getRiskDefense(pos.thscode);
        const name = (state.posNames && state.posNames[pos.thscode]) || pos.name || pos.thscode;
        if (def === null) { unsetCount += 1; continue; }
        const rk = state.posRiskMap && state.posRiskMap[pos.thscode];
        if (!rk) continue;
        if (rk.status === "below") belowNames.push(`${name}（防守 ${fmtPrice(def, pos.thscode)}）`);
        else if (rk.status === "touch") touchCount += 1;
        else if (rk.status === "stale") staleCount += 1;
      }
      updateTopRiskBadge(belowNames.length, unsetCount);
      const parts = [];
      if (belowNames.length) parts.push(`${belowNames.length} 只已跌破防守位：${belowNames.slice(0, 2).join("、")}${belowNames.length > 2 ? "等" : ""}`);
      if (touchCount) parts.push(`${touchCount} 只触及防守位`);
      if (unsetCount) parts.push(`${unsetCount} 只未设防守位`);
      if (staleCount) parts.push(`${staleCount} 只行情已过期`);
      if (belowNames.length) {
        bar.className = "risk-notice-bar is-danger";
        txt.textContent = parts.join(" · ");
      } else if (touchCount || unsetCount || staleCount) {
        bar.className = "risk-notice-bar is-warn";
        txt.textContent = parts.join(" · ");
      } else {
        bar.className = "risk-notice-bar is-ok";
        txt.textContent = `${list.length} 只持仓均高于防守位，暂未触发预警。`;
      }
    }

    function renderHomePicks() {
      const listEl = document.getElementById("homePickList");
      const metaEl = document.getElementById("homePicksMeta");
      const statusEl = document.getElementById("homePicksStatus");
      if (!listEl) return;
      const data = state.lastPicksData;
      if (!data) {
        if (statusEl) { statusEl.className = "badge pick-closed"; statusEl.textContent = "加载中…"; }
        if (metaEl) metaEl.textContent = "正在读取今日候选股简表…";
        listEl.innerHTML = `<div class="cand-empty">正在加载候选股数据…</div>`;
        return;
      }
      const status = typeof data.status === "string" ? data.status : "error";
      const meta = getPickStatusMeta(status);
      if (statusEl) { statusEl.className = `badge ${meta.cls}`; statusEl.textContent = meta.label; }
      const { ymd: asOfYmd, label: asOfLabel } = resolveAsOf(data, state.lastPicksEnvelopeAsOf);
      const stale = isDateStale(asOfYmd, "after");
      if (metaEl) {
        const itemsCnt = Array.isArray(data.items) ? data.items.length : 0;
        metaEl.innerHTML = `数据日期：<span class="num">${esc(asOfLabel || asOfYmd || "—")}</span> · 共 ${itemsCnt} 只跨板块精选` +
          (stale ? ` <span class="stale-badge">⚠ 非当日快照（${esc(asOfYmd)}）</span>` : "");
      }
      const items = Array.isArray(data.items) ? data.items.slice(0, 5) : [];
      if (!items.length) {
        listEl.innerHTML = `<div class="cand-empty">${esc(data.message || "暂无符合条件的候选股。")}</div>`;
        return;
      }
      renderCandidateList(listEl, items, data, status, { scope: "home" });
    }

    let homePicksPending = false;
    async function loadHomeBrief(refresh = false) {
      if (REVIEW_MODE) return;
      renderHomeRiskBar();
      renderHomePicks();
      if (state.positions.length && (refresh || !Object.keys(state.posSnapMap).length)) {
        loadPositionsView(refresh, { silent: true }).then(() => renderHomeRiskBar()).catch(() => {});
      }
      if (homePicksPending) return;
      if (!refresh && state.lastPicksData) return;
      homePicksPending = true;
      try {
        const res = await fetch(`/api/daily-picks${refresh ? "?refresh=1" : ""}`, { cache: "no-store" });
        let body = null;
        try { body = await res.json(); } catch { body = null; }
        if (!res.ok || !body || !body.ok || !body.data) throw new Error((body && body.error) || `HTTP ${res.status}`);
        state.lastPicksData = body.data;
        state.lastPicksFetchedAt = body.fetched_at || null;
        state.lastPicksEnvelopeAsOf = body.as_of || null;
        state.loadedTabs.add("home");
        renderHomePicks();
      } catch (err) {
        const listEl = document.getElementById("homePickList");
        const statusEl = document.getElementById("homePicksStatus");
        if (statusEl) { statusEl.className = "badge pick-error"; statusEl.textContent = "加载失败"; }
        if (listEl && !state.lastPicksData) {
          listEl.innerHTML = `<div class="cand-empty">候选股暂未获取：${esc((err && err.message) || err)} <button class="btn sm" type="button" id="homePicksRetryBtn">重试</button></div>`;
          document.getElementById("homePicksRetryBtn")?.addEventListener("click", () => loadHomeBrief(true));
        }
      } finally {
        homePicksPending = false;
      }
    }

    function isAShareTradingNow() {
      try {
        const parts = new Intl.DateTimeFormat("en-US", {
          timeZone: "Asia/Shanghai",
          weekday: "short",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        }).formatToParts(new Date());
        const wd = parts.find((p) => p.type === "weekday")?.value || "";
        if (wd === "Sat" || wd === "Sun") return false;
        const hh = Number(parts.find((p) => p.type === "hour")?.value);
        const mm = Number(parts.find((p) => p.type === "minute")?.value);
        if (!Number.isFinite(hh) || !Number.isFinite(mm)) return true;
        const mins = hh * 60 + mm;
        return (mins >= 570 && mins <= 690) || (mins >= 780 && mins <= 900);
      } catch {
        return true;
      }
    }

    function positionAdvice(pos, risk, defense, price) {
      if (state.posRiskLoading) return "正在核对最新行情";
      if (!(price > 0) || !risk || ["stale","unknown"].includes(risk.status)) return "先刷新行情，暂不判断方向。";
      const shares = Number(pos.shares) || 0;
      const halfSell = shares >= 200 ? Math.floor(shares / 2 / 100) * 100 : shares;
      const cost = Number(pos.cost) || 0;
      const gainPct = cost > 0 ? ((price - cost) / cost * 100) : 0;
      const sellHint = shares >= 200 ? `${halfSell}～${shares} 股（50%～100%）` : `${shares} 股（清仓）`;

      if (defense === null) {
        const snap = state.posSnapMap[pos.thscode];
        const ts = Number(snap?.quote_ts);
        const age = Date.now() - ts;
        const tradingNow = isAShareTradingNow();
        const maxAge = tradingNow ? 300000 : 4 * 86400000;
        const tsValid = Number.isFinite(ts) && ts > 0 && age >= -60000;
        if (!tsValid) return "行情未更新，请先刷新。";
        const isStale = age > maxAge;
        const prev = Number(snap.prev_price);
        if (!(prev > 0)) return isStale ? "行情未更新，请先刷新。" : "先在编辑中设置防守位，再评估风险。";
        const weakHint = price < prev * 0.96 && shares > 0
          ? `若继续走弱建议先减仓 ${halfSell} 股（半仓）控回撤；`
          : "";
        const ageHint = isStale
          ? (tradingNow ? "（行情超 5 分钟未刷新，按上次报价）" : "（已休市，按上次收盘价）")
          : (tradingNow ? "" : "（已休市，按最新收盘价）");
        return (price < prev ? "弱于昨收，先观察能否收回 " : "暂未跌破昨收，留意能否守住 ") +
          fmtPrice(prev,pos.thscode) + " 元。" + weakHint + "请另设防守位。" + ageHint;
      }
      const gap = fmtPrice(Math.abs(price - defense), pos.thscode);
      if (risk.status === "below") {
        return `低于防守位 ${gap} 元，建议减仓/止损 ${sellHint}；若重新站回 ${defense} 元再评估。`;
      }
      if (risk.status === "touch") {
        return `暂缓加仓，现价触及 ${defense} 元；若跌破建议先减仓 ${halfSell} 股（半仓）。`;
      }
      if (gainPct >= 10 && shares > 0) {
        return `浮盈 ${gainPct.toFixed(1)}%，可逢高分批止盈 ${halfSell} 股（半仓）并上移防守位；距防守位 ${gap} 元。`;
      }
      return `继续持有当前 ${shares} 股观察。距防守位还有 ${gap} 元，回落至 ${defense} 元时重新评估。`;
    }

    function renderPositionsTableOnly() {
      const origin = document.getElementById("posOrigin");
      origin.hidden = false;
      try {
        const raw = localStorage.getItem(POSITIONS_KEY);
        if (raw && !Array.isArray(JSON.parse(raw))) throw new Error();
        origin.textContent = raw ? "当前浏览器记录 · " + state.positions.length + " 笔" :
          archive ? "当前预览 "+archiveTime+" 本机持仓。下方盈亏按最新行情估算。" : "未能读取本机持仓档案，请检查服务。";
        if (broker) {
          const snapshot = document.createElement("details");
          const title = document.createElement("summary");
          title.textContent = archiveTime+" 券商快照 · 仓位 "+broker.position_pct+"% · 可用现金 "+fmtNum(broker.cash)+" 元";
          snapshot.append(title, "总资产 "+fmtNum(broker.total_assets)+" 元 · 市值 "+fmtNum(broker.market_value)+
            " 元 · 浮动盈亏 "+fmtNum(broker.floating_pnl)+" 元 · 当日盈亏 "+fmtNum(broker.daily_pnl)+" 元。");
          if (broker.market_value_difference) snapshot.append("汇总市值与明细合计相差 "+fmtNum(broker.market_value_difference)+" 元，保留截图原值。");
          origin.append(snapshot);
        }
        if (raw && !state.positions.length && DEFAULT_POSITIONS.length) {
          const restore = document.createElement("button");
          restore.className = "btn sm";
          restore.textContent = "恢复 "+archiveTime+" 的 "+DEFAULT_POSITIONS.length+" 笔快照";
          restore.onclick = () => {
            if (localStorage.getItem(POSITIONS_KEY) !== raw) return location.reload();
            if (!confirm("将历史快照写入当前空持仓，请先核对是否仍持有。\n" +
              DEFAULT_POSITIONS.map(p=>p.name+" "+p.shares+" 股，成本 "+p.cost).join("\n"))) return;
            state.positions = DEFAULT_POSITIONS.map(p=>({...p}));
            savePositions();
            loadPositionsView(true);
          };
          origin.append(restore);
        }
        if (raw && archive && state.positions.some(x => !DEFAULT_POSITIONS.some(p =>
          p.thscode===x.thscode && p.cost===Number(x.cost) && p.shares===Number(x.shares))))
          origin.append(" · 本地数据与快照不同，保留浏览器值，请核对。");
      } catch {
        origin.textContent = "浏览器记录读取异常，正在预览历史快照，请勿覆盖原记录。";
      }
      if (location.port !== "8787" || location.hostname !== "127.0.0.1") {
        const link = document.createElement("a");
        link.href = "http://127.0.0.1:8787/?tab=positions";
        link.className = "origin-link";
        link.textContent = "返回原地址查看持仓";
        origin.append(link);
      }
      const tbody = document.getElementById("posBody");
      const summaryEl = document.getElementById("posSummary");
      if (!state.positions.length) {
        summaryEl.innerHTML = `
          <div class="summary-card"><div class="label">总持仓市值</div><div class="value num flat">—</div></div>
          <div class="summary-card"><div class="label">总持仓成本</div><div class="value num flat">—</div></div>
          <div class="summary-card"><div class="label">累计浮动盈亏</div><div class="value num flat">—</div></div>
          <div class="summary-card"><div class="label">当日参考盈亏（按昨收估算）</div><div class="value num flat">—（暂无）</div></div>
        `;
        document.getElementById("posTime").textContent = "时间: --";
        tbody.innerHTML = `<tr><td colspan="7" class="empty-box">暂无持仓记录，点击上方「+ 记一笔持仓」填写代码、股数和成本价保存</td></tr>`;
        return;
      }

      const snapMap = state.posSnapMap || {};
      const names = state.posNames || {};

      let totalMarketVal = 0;
      let totalCostVal = 0;
      let totalDayPnl = 0;
      let hasPriceCount = 0;
      let dailyCount = 0;

      const rowsHtml = state.positions
        .map((pos) => {
          const snap = snapMap[pos.thscode] || {};
          const name = names[pos.thscode] || pos.name || pos.thscode;
          if (names[pos.thscode] && pos.name !== names[pos.thscode]) {
            pos.name = names[pos.thscode];
          }
          const shares = Number(pos.shares);
          const cost = Number(pos.cost);
          const costTotal = shares * cost;
          totalCostVal += costTotal;

          const lastPrice = Number(snap.last_price) > 0 && Number.isFinite(+snap.last_price) ? +snap.last_price : null;
          const prevPrice = Number(snap.prev_price) > 0 && Number.isFinite(+snap.prev_price) ? +snap.prev_price : null;
          const inactiveQuote = lastPrice !== null && prevPrice !== null && Math.abs(lastPrice - prevPrice) < 1e-6 && Number(snap.open_price || 0) === 0 && Number(snap.volume || 0) === 0;
          const pct = (!inactiveQuote && snap.price_change_ratio_pct !== undefined && snap.price_change_ratio_pct !== null) ? Number(snap.price_change_ratio_pct) : null;

          let mktVal = null;
          let totalPnl = null;
          let totalPnlPct = null;
          let dayPnl = null;

          if (lastPrice !== null) {
            hasPriceCount += 1;
            mktVal = shares * lastPrice;
            totalPnl = mktVal - costTotal;
            totalPnlPct = costTotal > 0 ? (totalPnl / costTotal) * 100 : null;
            totalMarketVal += mktVal;
            if (prevPrice !== null && !inactiveQuote) {
              dailyCount++;
              dayPnl = shares * (lastPrice - prevPrice);
              totalDayPnl += dayPnl;
            }
          }

          const pctCls = colorClass(pct);
          const pnlCls = colorClass(totalPnl);
          const dayCls = colorClass(dayPnl);

          const defense = getRiskDefense(pos.thscode);
          const riskItem = state.posRiskMap[pos.thscode] || null;
          let statusBadgeHtml = "";
          if (defense === null) {
            statusBadgeHtml = `<span class="badge risk-unset">未设防守位</span>`;
          } else if (riskItem) {
            const meta = getRiskStatusMeta(riskItem.status);
            statusBadgeHtml = `<span class="badge ${meta.cls}">${esc(meta.label)}</span>`;
          } else if (state.posRiskLoading) {
            statusBadgeHtml = `<span class="badge risk-unknown">评估中...</span>`;
          } else if (state.posRiskError) {
            statusBadgeHtml = `<span class="badge risk-unknown">评估失败</span>`;
          } else {
            statusBadgeHtml = `<span class="badge risk-unknown">待评估</span>`;
          }

          const isRowOpen = state.posExpandedCode === pos.thscode;
          const isEvidenceOpen = state.openEvidenceCode === pos.thscode;
          const tickCls = getTickFlashClass(`pos:${pos.thscode}`, lastPrice);
          const rowRiskCls = riskItem && riskItem.status === "below" ? " pos-row-alert" : "";
          const quoteTsText = snap.quote_ts ? fmtTs(snap.quote_ts) : "—";

          const detailRow = isRowOpen
            ? `<tr class="pos-detail-row" data-detail-for="${esc(pos.thscode)}"><td colspan="7">
                <div class="pos-detail-box">
                  <div class="pos-detail-item"><span class="k">当日参考盈亏</span><span class="v num ${dayCls}">${dayPnl === null ? "—（盘前/缺昨收）" : signPrefix(dayPnl) + fmtNum(dayPnl) + " 元"}</span></div>
                  <div class="pos-detail-item"><span class="k">行情时间</span><span class="v num">${esc(quoteTsText)}</span></div>
                  <div class="pos-detail-item"><span class="k">备注</span><span class="v">${esc(pos.note || "—")}</span></div>
                  <div class="pos-detail-item pos-detail-kronos"><span class="k">Kronos 5日预测</span><span class="v">${renderKronosCellHtml(pos.thscode, name, "positions")}</span></div>
                </div>
              </td></tr>`
            : "";

          return `
            <tr class="clickable pos-main-row${rowRiskCls}${isRowOpen ? " is-expanded" : ""}" data-code="${esc(pos.thscode)}" data-name="${esc(name)}">
              <td data-label="股票 / 股数">
                <div class="pos-cell-main"><span class="row-caret">${isRowOpen ? "▾" : "▸"}</span><strong>${esc(name)}</strong> <span class="stock-code num">${esc(pos.thscode)}</span></div>
                <div class="pos-cell-sub num">${esc(shares)} 股</div>
              </td>
              <td data-label="现价 / 成本" class="num">
                <div class="pos-cell-main ${pctCls} ${tickCls}">${lastPrice === null ? "—" : fmtPrice(lastPrice, pos.thscode)} <span class="pos-pct">${pct === null ? "— 暂无" : esc(fmtPctArrow(pct, 2, false))}</span></div>
                <div class="pos-cell-sub">成本 ${fmtNum(cost, 3)}</div>
              </td>
              <td data-label="累计盈亏 / 市值" class="num">
                <div class="pos-cell-main ${pnlCls}">${totalPnl === null ? "—" : pctArrow(totalPnl) + signPrefix(totalPnl) + fmtNum(totalPnl)}${totalPnlPct === null ? "" : ` (${signPrefix(totalPnlPct)}${fmtNum(totalPnlPct)}%)`}</div>
                <div class="pos-cell-sub">市值 ${mktVal === null ? "—" : fmtNum(mktVal)}</div>
              </td>
              <td data-label="防守位" class="num pos-col-key">
                <div class="pos-cell-main">${defense === null ? "—（未设置）" : fmtPrice(defense, pos.thscode)}</div>
                <div class="pos-cell-sub">${formatRiskAmountHtml(riskItem)}</div>
              </td>
              <td data-label="风控状态" class="pos-col-key">${statusBadgeHtml}</td>
              <td data-label="持仓建议" class="wrap-cell pos-advice-cell">${esc(positionAdvice(pos, riskItem, defense, lastPrice))}</td>
              <td data-label="操作" class="pos-ops-cell">
                <button class="btn sm evidence-pos-btn ${isEvidenceOpen ? "active" : ""}" data-code="${esc(pos.thscode)}" type="button">${isEvidenceOpen ? "收起依据" : "依据"}</button>
                <button class="btn sm edit-pos-btn" data-code="${esc(pos.thscode)}" type="button">${defense === null ? "设防守" : "编辑"}</button>
                <button class="btn sm kline-pos-btn" data-code="${esc(pos.thscode)}" data-name="${esc(name)}" type="button">K线</button>
                <button class="btn sm del-pos-btn" data-code="${esc(pos.thscode)}" type="button">删除</button>
              </td>
            </tr>${detailRow}`;
        })
        .join("");

      const complete = hasPriceCount === state.positions.length;
      const totalPnl = complete ? totalMarketVal - totalCostVal : null;
      if (!complete && !state.posRiskLoading) origin.append(" · 行情不全，缺 " + (state.positions.length-hasPriceCount) + " 只报价");
      const totalPnlPct = totalPnl !== null && totalCostVal > 0 ? (totalPnl / totalCostVal) * 100 : null;
      const totalPnlCls = colorClass(totalPnl);
      const dayPnlComplete = dailyCount === state.positions.length;
      const dayPnlCls = dayPnlComplete ? colorClass(totalDayPnl) : "flat";

      summaryEl.innerHTML = `
        <div class="summary-card"><div class="label">总持仓市值（元）</div><div class="value num">${complete ? fmtNum(totalMarketVal) : "—"}</div></div>
        <div class="summary-card"><div class="label">总持仓成本（元）</div><div class="value num">${fmtNum(totalCostVal)}</div></div>
        <div class="summary-card"><div class="label">累计浮动盈亏</div><div class="value num ${totalPnlCls}">${totalPnl === null ? "—" : pctArrow(totalPnl) + signPrefix(totalPnl) + fmtNum(totalPnl)}${totalPnlPct === null ? "" : ` (${signPrefix(totalPnlPct)}${fmtNum(totalPnlPct)}%)`}</div></div>
        <div class="summary-card"><div class="label">当日参考盈亏（按昨收估算）</div><div class="value num ${dayPnlCls}">${dayPnlComplete ? pctArrow(totalDayPnl) + signPrefix(totalDayPnl) + fmtNum(totalDayPnl) : "—（暂无）"}</div></div>
      `;

      tbody.innerHTML = rowsHtml;

      tbody.querySelectorAll("tr.clickable").forEach((tr) => {
        tr.addEventListener("click", (e) => {
          if (e.target.closest("button")) return;
          openStock(tr.dataset.code, tr.dataset.name);
        });
      });

      tbody.querySelectorAll(".evidence-pos-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          openEvidencePanel(btn.dataset.code);
        });
      });

      bindKronosCellClicks(tbody);

      tbody.querySelectorAll(".edit-pos-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const p = state.positions.find((x) => x.thscode === btn.dataset.code);
          if (!p) return;
          state.editingPosCode = p.thscode;
          const defense = getRiskDefense(p.thscode);
          document.getElementById("posCodeInput").value = p.thscode;
          document.getElementById("posSharesInput").value = p.shares;
          document.getElementById("posCostInput").value = p.cost;
          document.getElementById("posDefenseInput").value = defense === null ? "" : defense;
          document.getElementById("posNoteInput").value = p.note || "";
          document.getElementById("posSaveBtn").textContent = "更新持仓";
          document.getElementById("posCancelEditBtn").style.display = "inline-block";
          setPosFormOpen(true);
          document.getElementById("posSharesInput").focus();
        });
      });

      tbody.querySelectorAll(".del-pos-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const code = btn.dataset.code;
          state.positions = state.positions.filter((x) => x.thscode !== code);
          removeRiskPlan(code);
          delete state.posRiskMap[code];
          savePositions();
          loadPositionsView(false);
        });
      });
    }

    async function evaluatePositionsRisk(seq, opts = {}) {
      const silent = Boolean(opts && opts.silent);
      if (!state.positions.length) {
        state.posRiskMap = {};
        state.posRiskError = null;
        state.posRiskLoading = false;
        renderRiskErrorBar();
        renderRiskAlerts();
        renderEvidencePanel();
        return;
      }

      if (!silent) {
        state.posRiskLoading = true;
        state.posRiskError = null;
        renderRiskErrorBar();
        renderPositionsTableOnly();
      }

      const snapMap = state.posSnapMap || {};
      const payloadItems = state.positions.map((pos) => {
        const snap = snapMap[pos.thscode] || {};
        const rawLast = snap.last_price;
        const lastPrice = rawLast !== undefined && rawLast !== null && Number.isFinite(Number(rawLast)) && Number(rawLast) > 0
          ? Number(rawLast)
          : null;
        const rawTs = snap.quote_ts;
        const quoteTs = typeof rawTs === "number" && Number.isInteger(rawTs) && rawTs > 0 ? rawTs : null;
        const defense = getRiskDefense(pos.thscode);
        return {
          thscode: pos.thscode,
          shares: Number(pos.shares),
          last_price: lastPrice,
          defense,
          quote_ts: quoteTs,
        };
      });

      try {
        const res = await fetch("/api/position-risk", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: payloadItems }),
        });
        let body = null;
        try {
          body = await res.json();
        } catch {
          body = null;
        }
        if (seq !== state.posLoadSeq) return;

        if (!res.ok || !body || !body.ok || !body.data || !Array.isArray(body.data.items)) {
          throw new Error((body && body.error) || `HTTP ${res.status}`);
        }

        const nextRiskMap = {};
        for (const item of body.data.items) {
          if (item && item.thscode) {
            nextRiskMap[item.thscode] = item;
          }
        }
        state.posRiskMap = nextRiskMap;
        state.posRiskLoading = false;
        state.posRiskError = null;

        for (const pos of state.positions) {
          updateRiskStateMachine(pos, snapMap[pos.thscode] || {}, nextRiskMap[pos.thscode] || null);
        }
        saveRiskStates();

        const posAlertEvents = [];
        for (const pos of state.positions) {
          const rk = nextRiskMap[pos.thscode];
          if (!rk || (rk.status !== "below" && rk.status !== "touch")) continue;
          const snap = snapMap[pos.thscode] || {};
          const name = (state.posNames && state.posNames[pos.thscode]) || pos.name || pos.thscode;
          const pxTxt = snap.last_price ? `现价 ${snap.last_price}` : "";
          posAlertEvents.push({
            scope: "positions",
            code: pos.thscode,
            name,
            kind: "risk",
            message: rk.status === "below"
              ? `${pxTxt} 已跌破防守位 ${rk.defense ?? ""}`
              : `${pxTxt} 临近防守位 ${rk.defense ?? ""}`,
          });
        }
        if (posAlertEvents.length && localStorage.getItem(POSITIONS_KEY)) checkAndTriggerAlerts(posAlertEvents);

        renderRiskErrorBar();
        renderPositionsTableOnly();
        renderRiskAlerts();
        renderEvidencePanel();
      } catch (err) {
        if (seq !== state.posLoadSeq) return;
        state.posRiskLoading = false;
        state.posRiskError = (err && err.message) || String(err);
        renderRiskErrorBar();
        renderPositionsTableOnly();
        renderEvidencePanel();
      }
    }

    async function loadPositionsView(refresh = false, opts = {}) {
      const silent = Boolean(opts && opts.silent) && state.positions.length > 0 && Object.keys(state.posSnapMap).length > 0;
      if (!silent) showError("posError", null);
      const seq = ++state.posLoadSeq;
      if (!silent) {
        abortExplanationRequest();
        state.expReqSeq += 1;
        state.expState = null;
        state.posRiskMap = {};
        state.posRiskLoading = true;
        state.posRiskError = null;
        renderRiskErrorBar();
        renderRiskAlerts();
        renderPositionsTableOnly();
        renderEvidencePanel();
      }

      if (!state.positions.length) {
        state.posSnapMap = {};
        state.posNames = {};
        state.posRiskMap = {};
        state.posRiskLoading = false;
        state.openEvidenceCode = null;
        state.expState = null;
        renderRiskErrorBar();
        renderRiskAlerts();
        renderPositionsTableOnly();
        renderEvidencePanel();
        return;
      }

      try {
        const codes = state.positions.map((p) => p.thscode);
        const q = `/api/watchlist?thscodes=${encodeURIComponent(codes.join(","))}${refresh ? "&refresh=1" : ""}`;
        const data = await apiGet(q, { silent });
        if (seq !== state.posLoadSeq) return;

        state.loadedTabs.add("positions");
        document.getElementById("posTime").textContent = `时间: ${fmtTs(data.timestamp)}`;

        const snapMap = {};
        for (const item of data.item || []) {
          snapMap[item.thscode] = item;
        }
        state.posSnapMap = snapMap;
        state.posNames = data.names || {};
        if (!silent) {
          state.posRiskMap = {};
          renderPositionsTableOnly();
        } else {
          showError("posError", null);
        }
        await evaluatePositionsRisk(seq, { silent });
      } catch (err) {
        if (seq !== state.posLoadSeq) return;
        if (!silent) {
          state.posRiskLoading = false;
          state.posSnapMap = {};
          document.getElementById("posTime").textContent = "行情未更新";
          renderPositionsTableOnly();
          renderRiskAlerts();
          renderEvidencePanel();
          showError("posError", err);
        }
      }
    }

    const PICKS_POLL_INTERVAL_MS = 5000;
    let pickSeq = 0;
    let picksPollTimer = null;
    let picksAbortController = null;
    let picksLastStatus = null;
    let strongPickSeq = 0;
    let strongLabOpen = false;
    let strongPicksHasLoaded = false;

    function fmtStrongPct(v, signed = false) {
      if (v === null || v === undefined || v === "" || !Number.isFinite(Number(v))) return "--";
      const n = Number(v);
      const prefix = signed && n > 0 ? "+" : "";
      return `${prefix}${n.toFixed(2)}%`;
    }

    function fmtStrongTrades(v) {
      if (v === null || v === undefined || v === "" || !Number.isFinite(Number(v))) return "--";
      return `${Math.round(Number(v))} 笔`;
    }

    function getStrongStrategyName(strategy) {
      if (strategy === "breakout") return "突破策略";
      if (strategy === "pullback") return "回踩策略";
      return strategy ? String(strategy) : "量化策略";
    }

    function syncStrongLabVisibility() {
      const wrap = document.getElementById("strongLabWrap");
      const btn = document.getElementById("strongLabToggleBtn");
      if (wrap) wrap.hidden = !strongLabOpen;
      if (btn) btn.setAttribute("aria-expanded", strongLabOpen ? "true" : "false");
    }

    function renderStrongPicks(data) {
      const badgeEl = document.getElementById("strongPicksStatusBadge");
      const metaEl = document.getElementById("strongPicksMeta");
      const bodyEl = document.getElementById("strongPicksBody");
      const watchEl = document.getElementById("strongWatchWrap");
      const labEl = document.getElementById("strongLabWrap");
      const labTextEl = document.getElementById("strongLabToggleText");
      if (!badgeEl || !metaEl || !bodyEl || !watchEl || !labEl) return;

      const payload = data && typeof data === "object" ? data : {};
      const asOf = payload.as_of ? String(payload.as_of) : "--";
      const msg = payload.message ? String(payload.message) : "";
      const strategies = Array.isArray(payload.strategies) ? payload.strategies : [];
      const items = (Array.isArray(payload.items) ? payload.items : []).slice(0, 2);
      const watch = Array.isArray(payload.watch) ? payload.watch : [];
      const passedCount = strategies.filter((s) => Boolean(s && s.passed)).length;

      if (items.length > 0) {
        badgeEl.className = "badge strong-pass";
        badgeEl.textContent = `命中 ${items.length} 只`;
      } else {
        badgeEl.className = "badge pick-closed";
        badgeEl.textContent = "今日空榜";
      }

      metaEl.textContent = `回测截至 ${asOf} · 后两年平仓至少 30 笔，扣费和加压后均盈利，最大回撤不超过 25%`;
      if (labTextEl) {
        labTextEl.textContent = strategies.length
          ? `量化实验室（${passedCount}/${strategies.length} 达标）`
          : "量化实验室";
      }

      if (items.length > 0) {
        const cardsHtml = items.map((item) => {
          const code = item && item.code ? String(item.code) : "";
          const name = item && item.name ? String(item.name) : code || "--";
          const stratName = getStrongStrategyName(item && item.strategy);
          const stratCls = item && item.strategy === "breakout" ? "up" : "down";
          const entry = fmtPrice(item && item.entry, code);
          const stop = fmtPrice(item && item.stop, code);
          const target = fmtPrice(item && item.target, code);
          const reason = item && item.reason ? String(item.reason) : "满足样本外与压力测试筛选条件";
          return `
            <article class="strong-pick-card">
              <div class="strong-pick-card-top">
                <button class="strong-pick-stock" type="button" data-strong-code="${esc(code)}" data-strong-name="${esc(name)}">
                  <span class="strong-pick-name">${esc(name)}</span>
                  <span class="strong-pick-code num">${esc(code)}</span>
                </button>
                <span class="badge ${stratCls}">${esc(stratName)}</span>
              </div>
              <div class="strong-pick-levels">
                <div class="strong-level-item">
                  <div class="k">参考入场</div>
                  <div class="v num">${esc(entry)}</div>
                </div>
                <div class="strong-level-item">
                  <div class="k">止损防守</div>
                  <div class="v num down">${esc(stop)}</div>
                </div>
                <div class="strong-level-item">
                  <div class="k">目标参考</div>
                  <div class="v num up">${esc(target)}</div>
                </div>
              </div>
              <div class="strong-pick-reason">${esc(reason)}</div>
            </article>
          `;
        }).join("");
        bodyEl.innerHTML = `<div class="strong-picks-grid">${cardsHtml}</div>`;
      } else {
        const failReasons = strategies
          .filter((s) => s && !s.passed && s.reason)
          .map((s) => `${getStrongStrategyName(s.strategy)}：${s.reason}`);
        const emptyReason = msg || failReasons.join("；") || "当前无标的通过五年全样本、后两年样本外及双边额外各 10bp 压力测试。";
        bodyEl.innerHTML = `
          <div class="strong-empty-box">
            <span class="strong-empty-title">本期强推荐空榜</span>
            <span class="strong-empty-reason">${esc(emptyReason)}</span>
          </div>
        `;
      }

      if (watch.length > 0) {
        watchEl.hidden = false;
        watchEl.innerHTML = `
          <div class="strong-watch-head">
            <span class="strong-watch-label">普通观察（${watch.length}）</span>
            <span>仅跟踪观察，未进入强推荐席位；下方另附每日分板块观察计划</span>
          </div>
          <div class="strong-watch-list">
            ${watch.map((w) => {
              const code = w && w.code ? String(w.code) : "";
              const name = w && w.name ? String(w.name) : code || "--";
              const reason = w && w.reason ? String(w.reason) : "";
              return `
                <button class="strong-watch-chip" type="button" data-strong-code="${esc(code)}" data-strong-name="${esc(name)}">
                  <strong>${esc(name)}</strong>
                  <span class="num" style="color:var(--text-dim)">${esc(code)}</span>
                  ${reason ? `<span class="strong-watch-reason">· ${esc(reason)}</span>` : ""}
                </button>
              `;
            }).join("")}
          </div>
        `;
      } else {
        watchEl.hidden = true;
        watchEl.replaceChildren();
      }

      const windows = [
        { key: "full", label: "五年全样本" },
        { key: "train", label: "前三年开发期" },
        { key: "oos", label: "后两年样本外" },
        { key: "stress", label: "后两年买卖各加 0.1% 成本" },
      ];

      if (strategies.length > 0) {
        labEl.innerHTML = strategies.map((s) => {
          const stratName = getStrongStrategyName(s && s.strategy);
          const passed = Boolean(s && s.passed);
          const reason = s && s.reason ? String(s.reason) : "";
          const rowsHtml = windows.map((w) => {
            const m = s && s[w.key] && typeof s[w.key] === "object" ? s[w.key] : {};
            const retVal = Number(m.return_pct);
            const retCls = Number.isFinite(retVal) ? (retVal > 0 ? "up" : retVal < 0 ? "down" : "flat") : "flat";
            return `
              <tr>
                <td>${esc(w.label)}</td>
                <td class="num">${esc(fmtStrongTrades(m.trades))}</td>
                <td class="num ${retCls}">${esc(fmtStrongPct(m.return_pct, true))}</td>
                <td class="num">${esc(fmtStrongPct(m.max_drawdown, false))}</td>
                <td class="num">${esc(fmtStrongPct(m.win_rate, false))}</td>
              </tr>
            `;
          }).join("");
          return `
            <div class="strong-lab-card">
              <div class="strong-lab-card-head">
                <div class="strong-lab-strategy">
                  <span>${esc(stratName)}</span>
                  <span class="num" style="font-size:12px;color:var(--text-dim);font-weight:500;">${esc(s && s.strategy ? s.strategy : "")}</span>
                </div>
                <span class="badge ${passed ? "strong-pass" : "strong-fail"}">${passed ? "通过严选" : "未通过"}</span>
              </div>
              ${reason ? `<div class="strong-lab-reason">${esc(reason)}</div>` : ""}
              <div class="strong-lab-table-wrap">
                <table class="strong-lab-table">
                  <thead>
                    <tr>
                      <th>验证窗口</th>
                      <th>交易笔数</th>
                      <th>收益率</th>
                      <th>最大回撤</th>
                      <th>胜率</th>
                    </tr>
                  </thead>
                  <tbody>${rowsHtml}</tbody>
                </table>
              </div>
            </div>
          `;
        }).join("");
      } else {
        labEl.innerHTML = `<div class="strong-empty-box"><span class="strong-empty-reason">暂无量化回测策略明细。</span></div>`;
      }

      for (const btn of document.querySelectorAll("#strongPicksPanel [data-strong-code]")) {
        btn.addEventListener("click", () => {
          const code = btn.dataset.strongCode;
          const name = btn.dataset.strongName || code;
          if (code) openStock(code, name);
        });
      }

      syncStrongLabVisibility();
    }

    function renderStrongPicksError(err) {
      const badgeEl = document.getElementById("strongPicksStatusBadge");
      const metaEl = document.getElementById("strongPicksMeta");
      const bodyEl = document.getElementById("strongPicksBody");
      const watchEl = document.getElementById("strongWatchWrap");
      if (!badgeEl || !metaEl || !bodyEl || !watchEl) return;
      badgeEl.className = "badge pick-error";
      badgeEl.textContent = "加载失败";
      metaEl.textContent = "强推荐数据暂不可用，不影响下方每日推荐观察。";
      bodyEl.innerHTML = `
        <div class="strong-empty-box">
          <span class="strong-empty-title">强推荐获取失败</span>
          <span class="strong-empty-reason">${esc((err && err.message) || String(err))}</span>
        </div>
      `;
      watchEl.hidden = true;
      watchEl.replaceChildren();
      document.getElementById("strongLabWrap").replaceChildren();
      document.getElementById("strongLabToggleText").textContent = "量化实验室";
    }

    async function loadStrongPicks() {
      if (REVIEW_MODE) return;
      const seq = ++strongPickSeq;
      const badgeEl = document.getElementById("strongPicksStatusBadge");
      const metaEl = document.getElementById("strongPicksMeta");
      if (!strongPicksHasLoaded && badgeEl && metaEl) {
        badgeEl.className = "badge pick-running";
        badgeEl.textContent = "加载中...";
        metaEl.textContent = "正在拉取强推荐与样本外压力测试结果...";
      }
      try {
        const data = await apiGet("/api/strong-picks", { silent: true });
        if (seq !== strongPickSeq || REVIEW_MODE) return;
        strongPicksHasLoaded = true;
        renderStrongPicks(data);
      } catch (err) {
        if (seq !== strongPickSeq || REVIEW_MODE) return;
        renderStrongPicksError(err);
      }
    }

    const strongLabToggleBtn = document.getElementById("strongLabToggleBtn");
    if (strongLabToggleBtn) {
      strongLabToggleBtn.addEventListener("click", () => {
        strongLabOpen = !strongLabOpen;
        syncStrongLabVisibility();
      });
    }

    function stopPicksPolling(abortInFlight = false) {
      if (picksPollTimer !== null) {
        clearTimeout(picksPollTimer);
        picksPollTimer = null;
      }
      if (abortInFlight && picksAbortController) {
        try {
          picksAbortController.abort();
        } catch {}
        picksAbortController = null;
      }
    }

    function getPickStatusMeta(status) {
      switch (status) {
        case "running":
          return { label: "生成中（每 5 秒轮询）", cls: "pick-running" };
        case "ready":
          return { label: "已就绪", cls: "pick-ready" };
        case "partial":
          return { label: "部分完成", cls: "pick-partial" };
        case "error":
          return { label: "生成失败", cls: "pick-error" };
        case "closed":
          return { label: "未到收盘生成时段", cls: "pick-closed" };
        default:
          return { label: status ? String(status) : "未知状态", cls: "pick-closed" };
      }
    }

    function getPickStrategyLabel(strategy) {
      if (strategy === "breakout") return { label: "突破策略（breakout）", cls: "up" };
      if (strategy === "pullback") return { label: "回踩策略（pullback）", cls: "source-tag" };
      return { label: strategy ? String(strategy) : "规则策略", cls: "" };
    }

    function formatPickCount(val) {
      const n = Number(val);
      return Number.isFinite(n) ? String(n) : "--";
    }

    function calcSuggestedBuyPosition(price, stop) {
      const refEquity = Number(state.simPortfolio?.summary?.total_equity || archive?.snapshot?.total_assets || 20000);
      const px = Number(price);
      const st = Number(stop);
      if (!(refEquity > 0) || !(px > 0)) {
        return { shares: 0, text: "--", sub: "缺少参考价，按 100 股试仓" };
      }
      const capAmt = refEquity * 0.25;
      const sharesByCap = Math.floor(capAmt / (px * 100)) * 100;
      let sharesByRisk = sharesByCap;
      if (st > 0 && px > st) {
        const riskBudget = refEquity * 0.02;
        sharesByRisk = Math.floor((riskBudget / (px - st)) / 100) * 100;
      }
      const shares = Math.min(sharesByCap, sharesByRisk);
      if (shares < 100) {
        const oneLotCost = px * 100;
        if (oneLotCost <= refEquity * 0.5) {
          const pct = (oneLotCost / refEquity * 100).toFixed(1);
          return { shares: 100, text: `100 股（约 ${pct}% 仓）`, sub: `约 ${fmtNum(oneLotCost, 0)} 元 · 最低 1 手试仓（按 ${fmtNum(refEquity, 0)} 资金计）` };
        }
        return { shares: 0, text: "暂观望（1手超仓位上限）", sub: `1手需约 ${fmtNum(oneLotCost, 0)} 元` };
      }
      const amt = shares * px;
      const pct = (amt / refEquity * 100).toFixed(1);
      return {
        shares,
        text: `${shares} 股（约 ${pct}% 仓）`,
        sub: `约 ${fmtNum(amt, 0)} 元 · 2%止损预算/25%上限（总资金 ${fmtNum(refEquity, 0)}）`,
      };
    }

    function describePickPlan(item, { daily = false } = {}) {
      const entry = Number(item.entry);
      const stop = Number(item.stop);
      const target = Number(item.target);
      const live = !daily && Number(item.live_price) > 0 ? Number(item.live_price) : null;
      const ref = live ?? Number(item.price);
      const fmt = (n) => fmtPrice(n, item.code);
      const refLabel = live === null ? "参考收盘" : "报价";
      const priceText = ref > 0 ? `${refLabel} ${fmt(ref)} 元` : "暂无报价";
      if (item.qualified === false || !(entry > stop && stop > 0)) {
        return { title: "不入场 · 未形成有效计划", priceText, valid: false };
      }
      const trigger = fmt(entry);
      const floor = fmt(stop);
      const risk = ((entry - stop) / entry * 100).toFixed(1);
      let title = `等下一交易日确认 · 触发价 ${trigger} 元`;
      if (!daily && live !== null) {
        if (live <= stop) title = `不入场 · 报价已到或低于 ${floor} 元`;
        else if (live < entry) title = `先等 · 到 ${trigger} 元还差 ${((entry / live - 1) * 100).toFixed(1)}%`;
        else title = `已到价格区间 · 先核对开盘是否高于 ${trigger} 元`;
      }
      return {
        title, priceText, valid: true,
        trigger: `开盘不高于 ${trigger} 元，盘中向上触及 ${trigger} 元才触发。`,
        cancel: `开盘高于 ${trigger} 元就跳过。入场前跌到 ${floor} 元也取消计划。`,
        risk: `按触发价计算，止损 ${floor} 元（价差 ${risk}%）${target > entry ? `，参考目标 ${fmt(target)} 元` : ""}。`,
      };
    }

    function pickReasonSummary(item) {
      if (item.qualified === false && Array.isArray(item.reasons) && item.reasons.length) {
        return item.reasons[0];
      }
      return String(item.reason || "").split(/[；。]/, 1)[0];
    }

    function renderPickPlanSummary(plan, reason) {
      return `<div class="pick-reason">
        <div><strong>${esc(plan.title)}</strong> <span class="brand-sub num">· ${esc(plan.priceText)}</span></div>
        ${plan.valid ? `<div>${esc(plan.trigger)}</div><div>${esc(plan.cancel)}${esc(plan.risk)}</div>` : ""}
        ${reason ? `<div class="brand-sub">${esc(reason)}</div>` : ""}
      </div>`;
    }

    function renderPicksView(data, fetchedAt) {
      state.lastPicksData = data;
      state.lastPicksFetchedAt = fetchedAt;
      const badgeEl = document.getElementById("pickStatusBadge");
      const progressEl = document.getElementById("pickProgress");
      const errEl = document.getElementById("pickError");
      const statsEl = document.getElementById("pickStats");
      const sectorsEl = document.getElementById("pickSectors");
      const listEl = document.getElementById("pickList");

      const status = data && typeof data.status === "string" ? data.status : "error";
      const meta = getPickStatusMeta(status);
      badgeEl.className = `badge ${meta.cls}`;
      badgeEl.textContent = meta.label;

      const { ymd: asOfYmd, label: asOfLabel } = resolveAsOf(data, state.lastPicksEnvelopeAsOf);
      const asOf = asOfLabel || asOfYmd || "—";
      const pickIsStale = isDateStale(asOfYmd, "after");
      const msg = data && data.message ? String(data.message) : "";
      const syncHint = fetchedAt ? ` · 最近同步 ${String(fetchedAt).slice(11, 19)}` : "";
      progressEl.innerHTML = `
        <span>数据日期：<strong class="num" style="color:var(--text)">${esc(asOf)}</strong></span>
        ${pickIsStale ? `<span class="stale-badge">⚠ 非当日快照（${esc(asOfYmd)}）</span>` : ""}
        ${msg ? `<span>· ${esc(msg)}</span>` : ""}
        ${syncHint ? `<span class="num">${esc(syncHint)}</span>` : ""}
      `;

      if (data?.coverage) {
        const c = data.coverage;
        const rows = data.items || [];
        const info = document.createElement("div");
        info.textContent = "行业成分 " + c.mapped + "/" + c.expected + " · 估值 " + c.valuations + "/" + data.qualified +
          " · 热榜" + (c.hot ? "已查" : "未获取") + "（" + c.snapshot + "） · Neon 解读 " +
          rows.filter(x => x.model_note).length + "/" + rows.length;
        progressEl.append(info);
      }
      if (data?.ai_selection && data.ai_selection.used_model) {
        const selInfo = document.createElement("div");
        selInfo.style.color = "var(--accent)";
        const reviewed = (data.items || []).filter(item => item.ai_review?.mode === "neon").length;
        selInfo.textContent = `AI 复审保留 ${reviewed} 只 · 候选池 ${data.ai_selection.pool_size ?? "--"} 只` +
          (data.ai_selection.eliminated_note ? `（${data.ai_selection.eliminated_note}）` : "");
        progressEl.append(selInfo);
      } else if (data?.items?.length) {
        const selectionNote = document.createElement("div");
        selectionNote.textContent = "当前为规则观察名单";
        if (data.ai_selection?.eliminated_note) {
          selectionNote.textContent += ` · ${data.ai_selection.eliminated_note}`;
        }
        progressEl.append(selectionNote);
      }
      if (status === "error") {
        errEl.innerHTML = `
          <div class="risk-error-bar">
            <span>推荐股生成异常：${esc(msg || "后端返回错误状态")}</span>
            <button id="pickRetryBtn" class="btn sm" type="button">重新获取</button>
          </div>
        `;
        const retryBtn = document.getElementById("pickRetryBtn");
        if (retryBtn) retryBtn.addEventListener("click", () => loadPicks(true));
      } else {
        errEl.innerHTML = "";
      }

      statsEl.innerHTML = `
        <div class="picks-stat-item"><div class="k">股票总数</div><div class="v num">${esc(formatPickCount(data && data.universe))}</div></div>
        <div class="picks-stat-item"><div class="k">已检查成功</div><div class="v num">${esc(formatPickCount(data && data.checked))}</div></div>
        <div class="picks-stat-item"><div class="k">数据缺失</div><div class="v num">${esc(formatPickCount(data && data.missing))}</div></div>
        <div class="picks-stat-item"><div class="k">合格池 / 跨板块精选（最多 5 只）</div><div class="v num">${esc(formatPickCount(data && data.qualified))}</div></div>
      `;

      const sectorsList = Array.isArray(data && data.sectors) ? data.sectors : [];
      if (!sectorsList.some(s => s.code === state.pickSectorFilter)) state.pickSectorFilter = "ALL";
      if (sectorsList.length) {
        sectorsEl.hidden = false;
        const activeFilter = state.pickSectorFilter || "ALL";
        const filterBtns = [
          `<button class="btn sm ${activeFilter === "ALL" ? "primary" : ""}" data-sec-filter="ALL" type="button">全部跨板块精选</button>`,
          ...sectorsList.map((sec) => {
            const sc = String(sec.code || "");
            const active = activeFilter === sc ? "primary" : "";
            return `<button class="btn sm ${active}" data-sec-filter="${esc(sc)}" type="button">${esc(sec.name)} (${sec.qualified_count || 0})</button>`;
          }),
        ].join("");

        const sectorCards = sectorsList
          .map((sec) => {
            const sc = String(sec.code || "");
            const isAct = activeFilter === sc;
            const r5 = Number(sec.ret_5d);
            const r20 = Number(sec.ret_20d);
            const secPicks = Array.isArray(sec.picks) ? sec.picks : [];
            const pickLinks = secPicks.length
              ? secPicks
                  .map(
                    (sp) =>
                      `<span class="link-code" data-sec-open="${esc(sp.code)}" data-sec-name="${esc(sp.name)}" style="margin-right:8px;">${esc(sp.name)} (${Number(sp.score).toFixed(1)}分)</span>`
                  )
                  .join("")
              : `<span class="brand-sub">暂无命中触发条件个股</span>`;
            return `
              <div class="pick-sector-card ${isAct ? "active" : ""}">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px;">
                  <strong>${esc(sec.name)}</strong>
                  <span class="badge ${sec.score >= 72 ? "pick-ready" : "source-tag"} num">强度 ${Number(sec.score).toFixed(1)} · ${esc(sec.trend_label || "")}</span>
                </div>
                <div class="num" style="color:var(--text-dim);margin-bottom:5px;">
                  5日 <span class="${colorClass(r5)}">${signPrefix(r5)}${fmtNum(r5, 2)}%</span> ·
                  20日 <span class="${colorClass(r20)}">${signPrefix(r20)}${fmtNum(r20, 2)}%</span> ·
                  合格股 ${sec.qualified_count || 0} 只
                </div>
                <div>${pickLinks}</div>
              </div>
            `;
          })
          .join("");

        sectorsEl.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
            <div>
              <strong>强势行业板块推荐（Top ${sectorsList.length}）</strong>
              <span class="brand-sub" style="margin-left:8px;">先看行业强弱，再从不同强势板块分散选股</span>
            </div>
          </div>
          <div class="pick-sector-filters">${filterBtns}</div>
          <div class="pick-sectors-grid">${sectorCards}</div>
        `;
        sectorsEl.querySelectorAll("[data-sec-filter]").forEach((btn) => {
          btn.addEventListener("click", () => {
            state.pickSectorFilter = btn.dataset.secFilter || "ALL";
            renderPicksView(state.lastPicksData, state.lastPicksFetchedAt);
          });
        });
        sectorsEl.querySelectorAll("[data-sec-open]").forEach((el) => {
          el.addEventListener("click", () => openStock(el.dataset.secOpen, el.dataset.secName));
        });
      } else {
        sectorsEl.hidden = true;
        sectorsEl.innerHTML = "";
      }

      const allRawItems = Array.isArray(data && data.items) ? data.items.slice(0, 5) : [];
      const activeSecFilter = state.pickSectorFilter || "ALL";
      const sectorFilteredItems =
        activeSecFilter === "ALL"
          ? allRawItems
          : allRawItems.filter((it) => String((it && it.sector_code) || "") === activeSecFilter);
      const sf = state.pickSmartFilters || {};
      const hasSmartFilter = Boolean(sf.excludeHeld || sf.highScore || sf.hotTheme);
      const hotThemes = (Array.isArray(state.marketHotThemes) ? state.marketHotThemes : [])
        .map((t) => String(t || "").trim())
        .filter((t) => t.length >= 2);
      const matchHotTheme = (it) => {
        if (!hotThemes.length) return false;
        const hay = `${it?.sector_name || ""} ${it?.name || ""} ${it?.reason || ""}`.toLowerCase();
        return hotThemes.some((th) => {
          const tl = th.toLowerCase();
          return hay.includes(tl) || (it?.sector_name && String(it.sector_name).length >= 2 && tl.includes(String(it.sector_name).toLowerCase()));
        });
      };
      let rawItems = sectorFilteredItems.slice();
      if (sf.excludeHeld && !REVIEW_MODE) {
        rawItems = rawItems.filter((it) => !state.positions.some((p) => p.thscode === String((it && it.code) || "").trim()));
      }
      if (sf.highScore) {
        rawItems = rawItems
          .filter((it) => Number(it && it.score) >= 70)
          .sort((a, b) => Number((b && b.score) || 0) - Number((a && a.score) || 0));
      }
      if (sf.hotTheme) {
        rawItems = rawItems.filter(matchHotTheme);
      }
      state.lastVisiblePickItems = rawItems.slice();
      const smartHintEl = document.getElementById("pickSmartHint");
      if (smartHintEl) {
        if (!allRawItems.length) {
          smartHintEl.textContent = "";
        } else if (sf.hotTheme && !hotThemes.length) {
          smartHintEl.textContent = `显示 ${rawItems.length}/${sectorFilteredItems.length} 只（今日热门主线数据尚未加载）`;
        } else if (hasSmartFilter) {
          smartHintEl.textContent = `筛选后显示 ${rawItems.length} / ${sectorFilteredItems.length} 只`;
        } else {
          smartHintEl.textContent = `当前 ${rawItems.length} 只`;
        }
      }
      listEl.replaceChildren();

      if (!rawItems.length && hasSmartFilter && sectorFilteredItems.length > 0) {
        const reasonHint = sf.hotTheme && !hotThemes.length
          ? "今日热门主线数据尚未加载，暂时无法匹配共振主线。"
          : "当前智能筛选条件下暂无匹配标的，可取消部分勾选查看全部。";
        listEl.innerHTML = `<div class="empty-box" style="background:var(--bg-elev);border:1px solid var(--border);border-radius:8px;">${esc(reasonHint)}</div>`;
        return;
      }

      if (!rawItems.length && activeSecFilter !== "ALL") {
        const pickedSec = sectorsList.find((s) => String(s.code || "") === activeSecFilter);
        const secTitle = pickedSec ? pickedSec.name : activeSecFilter;
        const secCandidates = (pickedSec && Array.isArray(pickedSec.picks) ? pickedSec.picks : []);
        const secLinks = secCandidates.length
          ? secCandidates
              .map(
                (sp) =>
                  `<button class="btn sm" type="button" data-sec-jump="${esc(sp.code)}" data-sec-jname="${esc(sp.name)}">${esc(sp.name)} (${esc(sp.code)}) · ${Number(sp.score).toFixed(1)}分</button>`
              )
              .join(" ")
          : "当前跨板块 Top 5 精选里暂无该板块标的，且该板块今日暂无命中突破/回踩触发条件的候选股。";
        listEl.innerHTML = `
          <div class="empty-box" style="background:var(--bg-elev);border:1px solid var(--border);border-radius:8px;">
            <div style="margin-bottom:8px;"><strong>${esc(secTitle)}</strong> 板块未进入跨板块 Top 5 或当前筛选下无精选卡片：</div>
            <div>${secLinks}</div>
          </div>
        `;
        listEl.querySelectorAll("[data-sec-jump]").forEach((b) => {
          b.addEventListener("click", () => openStock(b.dataset.secJump, b.dataset.secJname));
        });
        return;
      }

      if (!rawItems.length) {
        let emptyText = "暂无符合条件的次日观察股。";
        if (status === "running") {
          emptyText = "后台正在扫描当日收盘数据，页面将每 5 秒自动刷新进度，请稍候...";
        } else if (status === "closed") {
          emptyText = msg || "当前尚未到每日收盘后生成时段，收盘后将生成用于下一交易日的观察列表。";
        } else if (status === "error") {
          emptyText = msg || "推荐股生成失败，请稍后点击右上角「刷新推荐」重试。";
        } else if (data?.ai_selection?.used_model && data.ai_selection.selected_count === 0) {
          emptyText = "这次复审未保留标的。";
        } else if (msg) {
          emptyText = msg;
        }
        listEl.innerHTML = `<div class="empty-box" style="background:var(--bg-elev);border:1px solid var(--border);border-radius:8px;">${esc(emptyText)}</div>`;
        return;
      }

      renderCandidateList(listEl, rawItems, data, status, { scope: "picks" });
    }

    function fetchPickInsightCached(code) {
      const key = String(code || "").trim().toUpperCase();
      if (!key) return Promise.resolve(null);
      const cached = state.pickInsightCache[key];
      if (cached && cached.status === "loaded") return Promise.resolve(cached.data);
      if (cached && cached.status === "loading" && cached.promise) return cached.promise;
      const promise = apiGet(`/api/stock-insight?code=${encodeURIComponent(key)}`, { silent: true })
        .then((data) => {
          state.pickInsightCache[key] = { status: "loaded", data };
          return data;
        })
        .catch((err) => {
          state.pickInsightCache[key] = { status: "error", error: (err && err.message) || String(err) };
          return null;
        });
      state.pickInsightCache[key] = { status: "loading", promise };
      return promise;
    }

    function renderInsightSlotHtml(code) {
      const key = String(code || "").trim().toUpperCase();
      const entry = state.pickInsightCache[key];
      if (!entry || entry.status === "loading") {
        return `<div class="cand-insight-line">四层入场门控：正在按需加载…</div>`;
      }
      if (entry.status === "error" || !entry.data) {
        return `<div class="cand-insight-line">四层入场门控：暂未获取（点击「看 K 线」可重试）</div>`;
      }
      const d = entry.data;
      const layers = Array.isArray(d.layers) ? d.layers : (Array.isArray(d.gates) ? d.gates : []);
      const gateHtml = layers.length
        ? layers.slice(0, 4).map((l) => {
            const label = l.label || l.name || "门控";
            const st = String(l.status || l.tone || "").toLowerCase();
            const txt = st === "pass" || st === "green" || st === "ok" ? "绿" : st === "fail" || st === "red" || st === "block" ? "红" : "黄";
            const cls = txt === "绿" ? "gate-ok" : txt === "红" ? "gate-block" : "gate-warn";
            return `<span class="cand-gate-pill ${cls}">${esc(label)}[${txt}]</span>`;
          }).join("")
        : "";
      const total = d.total_score !== undefined && d.total_score !== null && Number.isFinite(Number(d.total_score)) ? Number(d.total_score).toFixed(1) : null;
      const verdict = d.verdict || d.summary || d.action_label || "";
      if (!gateHtml && total === null && !verdict) {
        return `<div class="cand-insight-line">四层入场门控：暂无扩展评分</div>`;
      }
      return `<div class="cand-insight-line">
        ${total !== null ? `<span class="num">诊断总分 <strong>${total}</strong></span>` : ""}
        ${verdict ? `<span>${esc(verdict)}</span>` : ""}
        ${gateHtml ? `<div class="cand-gates">${gateHtml}</div>` : ""}
      </div>`;
    }

    function renderCandidateList(listEl, rawItems, data, status, { scope = "picks" } = {}) {
      if (!listEl) return;
      listEl.replaceChildren();
      const { ymd: asOfYmd, label: asOfLabel } = resolveAsOf(data, state.lastPicksEnvelopeAsOf);
      const staleNonToday = isDateStale(asOfYmd, "after");
      const updateText = asOfLabel || asOfYmd || "—";

      const rerender = () => {
        if (scope === "home") renderHomePicks();
        else renderCandidateList(listEl, rawItems, data, status, { scope });
      };

      const header = document.createElement("div");
      header.className = "cand-head";
      header.innerHTML = `<span>标的 / 现价涨跌</span><span>入选理由（策略 + 板块）</span><span>主要风险 / 止损防守</span><span>更新时间</span><span>快捷操作</span>`;
      listEl.append(header);

      let rankIdx = 0;
      for (const item of rawItems) {
        rankIdx += 1;
        const code = String((item && item.code) || "").trim();
        const codeKey = code.toUpperCase();
        const name = String((item && item.name) || code || "—").trim();
        const strat = getPickStrategyLabel(item && item.strategy);
        const priceNum = item && item.price !== undefined && item.price !== null && Number.isFinite(Number(item.price)) ? Number(item.price) : null;
        const pctRaw = item && (item.pct_change ?? item.change_pct ?? item.pct);
        const pctNum = pctRaw !== undefined && pctRaw !== null && Number.isFinite(Number(pctRaw)) ? Number(pctRaw) : null;
        const entryNum = item && item.entry !== undefined && item.entry !== null ? Number(item.entry) : null;
        const stopNum = item && item.stop !== undefined && item.stop !== null ? Number(item.stop) : null;
        let targetNum = item && item.target !== undefined && item.target !== null ? Number(item.target) : null;
        if ((targetNum === null || !Number.isFinite(targetNum)) && entryNum && stopNum && entryNum > stopNum) {
          targetNum = Math.round((entryNum + 2 * (entryNum - stopNum)) * 100) / 100;
        }
        const buyPos = calcSuggestedBuyPosition(entryNum || priceNum, stopNum);
        const plan = describePickPlan({ ...item, target: targetNum }, { daily: true });
        const scoreNum = item && item.score !== undefined && item.score !== null && Number.isFinite(Number(item.score)) ? Number(item.score) : null;
        const secName = item && item.sector_name ? String(item.sector_name) : "";
        const secScoreNum = item && item.sector_score !== null && item.sector_score !== undefined && Number.isFinite(Number(item.sector_score)) ? Number(item.sector_score) : null;
        const hotRank = item && item.hot_rank ? Number(item.hot_rank) : null;
        const isHeld = !REVIEW_MODE && state.positions.some((p) => p.thscode === code);
        const isExpanded = state.pickExpandedCode === codeKey;

        const stopPct = stopNum && (entryNum || priceNum) && stopNum > 0
          ? (((stopNum - (entryNum || priceNum)) / (entryNum || priceNum)) * 100).toFixed(1)
          : null;
        const riskLine = item?.ai_review?.risk
          ? String(item.ai_review.risk)
          : stopNum
          ? `跌破止损位 ${fmtPrice(stopNum, code)} 退出`
          : "暂未设定止损位";
        const defenseLine = stopNum
          ? `防守止损 ${fmtPrice(stopNum, code)}${stopPct !== null ? ` (${stopPct}%)` : ""}${targetNum ? ` · 目标 ${fmtPrice(targetNum, code)}` : ""}`
          : "防守位：—（点击行查看）";

        const bd = item && item.score_breakdown && typeof item.score_breakdown === "object" ? item.score_breakdown : null;
        const peStr = item && item.pe_ttm !== null && item.pe_ttm !== undefined ? `PE(TTM) ${Number(item.pe_ttm).toFixed(1)}` : "";
        const pbStr = item && item.pb_mrq !== null && item.pb_mrq !== undefined ? `PB ${Number(item.pb_mrq).toFixed(2)}` : "";
        const valText = [peStr, pbStr].filter(Boolean).join(" / ");
        const graph = item && item.graph && typeof item.graph === "object" ? item.graph : null;
        const graphEvidence = graph && Array.isArray(graph.evidence) ? graph.evidence.filter((e) => e && typeof e === "object") : [];
        const evidenceListHtml = graphEvidence.length
          ? `<ul class="evidence-book-list">${graphEvidence.map((ev) => `<li><span class="evidence-book-meta">${esc(ev.book || "未知书目")}${ev.locator ? " " + esc(ev.locator) : ""}</span>${ev.point ? "：" + esc(ev.point) : ""}</li>`).join("")}</ul>`
          : `<div class="cand-muted">暂无具体书籍段落定位条目。</div>`;

        const aiRev = item && item.ai_review && typeof item.ai_review === "object" && item.ai_review.mode === "neon" ? item.ai_review : null;
        const proHtml = aiRev
          ? `<div class="cand-kv"><strong>AI 复审入选逻辑：</strong>${esc(aiRev.thesis || "—")}</div>
             <div class="cand-kv"><strong>次日确认：</strong>${esc(aiRev.confirm || "—")}</div>`
          : `<div class="cand-kv">${esc(item.reason || "—")}</div>`;
        const conHtml = aiRev
          ? `<div class="cand-kv cand-risk-text">⚠ 反例风险：${esc(aiRev.risk || "—")}</div>`
          : `<div class="cand-kv cand-risk-text">⚠ ${esc(riskLine)}</div>`;

        const kfPick = state.kronosBatchMap && state.kronosBatchMap[codeKey];
        const kfText = kfPick && kfPick.summary
          ? `5日预期 ${fmtPctArrow(kfPick.summary.expected_return_pct, 2, false)} · 看涨概率 ${Number(kfPick.summary.up_prob_pct || 0).toFixed(0)}%`
          : "暂无（进入 K 线或高级区可按需测算）";

        const wrap = document.createElement("article");
        wrap.className = `cand-item${isExpanded ? " is-expanded" : ""}`;
        wrap.innerHTML = `
          <div class="cand-row" role="button" tabindex="0" aria-expanded="${isExpanded ? "true" : "false"}">
            <div class="cand-col cand-col-name">
              <div class="cand-name-line">
                <span class="row-caret">${isExpanded ? "▾" : "▸"}</span>
                <strong>${esc(name)}</strong>
                <span class="stock-code num">${esc(code)}</span>
                ${isHeld ? `<span class="badge pick-held">已持仓</span>` : ""}
              </div>
              <div class="cand-price-line num ${colorClass(pctNum)}">
                ${priceNum === null ? "—" : fmtPrice(priceNum, code)}
                <span class="cand-pct">${pctNum === null ? "— 暂无涨跌" : esc(fmtPctArrow(pctNum, 2, true))}</span>
              </div>
            </div>
            <div class="cand-col cand-col-reason">
              <div class="cand-reason-main">${esc(pickReasonSummary(item) || "—")}</div>
              <div class="cand-reason-sub">
                <span>${esc(strat.label)}</span>
                ${secName ? ` · ${esc(secName)}${secScoreNum !== null ? ` (${secScoreNum.toFixed(1)})` : ""}` : ""}
                ${scoreNum !== null ? ` · 综合分 <strong class="num">${scoreNum.toFixed(1)}</strong>` : ""}
                ${hotRank ? ` · 热股 #${hotRank}` : ""}
              </div>
            </div>
            <div class="cand-col cand-col-risk">
              <div class="cand-risk-main">${esc(riskLine)}</div>
              <div class="cand-risk-sub num">${esc(defenseLine)}</div>
            </div>
            <div class="cand-col cand-col-time num">
              <div>${esc(updateText)}</div>
              ${staleNonToday ? `<div class="cand-stale">⚠ 非当日行情</div>` : `<div class="cand-muted">${esc(getPickStatusMeta(status).label)}</div>`}
            </div>
            <div class="cand-col cand-col-ops">
              <button class="btn sm cand-chart-btn" type="button">看 K 线</button>
              ${REVIEW_MODE ? "" : (status === "ready" && plan.valid && buyPos.shares >= 100
                ? `<button class="btn sm primary cand-sim-btn" type="button">模拟买</button>`
                : `<button class="btn sm cand-watch-btn" type="button">加自选</button>`)}
            </div>
          </div>
          ${isExpanded ? `
          <div class="cand-drawer">
            <div class="cand-drawer-head">
              <strong>展开证据 · ${esc(name)}（${esc(code)}）</strong>
              <span class="brand-sub">左栏正方依据 · 右栏反方风险与执行</span>
            </div>
            <div class="cand-drawer-grid">
              <div class="cand-drawer-col">
                <h4>正方理由 · 子分与策略出处</h4>
                ${proHtml}
                <div class="cand-breakdown num">
                  <span>量价 ${bd ? fmtNum(bd.tech, 1) : "—"}</span>
                  <span>板块 ${bd && secScoreNum !== null ? fmtNum(bd.sector_bonus, 1) : "—"}</span>
                  <span>估值 ${bd && valText ? fmtNum(bd.valuation_bonus, 1) : "—"}</span>
                  <span>热榜 ${bd && hotRank ? fmtNum(bd.heat_bonus, 1) : "—"}</span>
                </div>
                ${valText ? `<div class="cand-muted num">${esc(valText)}</div>` : ""}
                <div class="cand-insight-slot" data-insight-code="${esc(codeKey)}">${renderInsightSlotHtml(codeKey)}</div>
                <div class="cand-books">
                  <div class="cand-books-title">策略出处（读书笔记）</div>
                  ${evidenceListHtml}
                </div>
              </div>
              <div class="cand-drawer-col">
                <h4>反方风险 · 止损计划与操作</h4>
                ${conHtml}
                ${plan.valid ? `<div class="cand-kv">${esc(plan.trigger)}</div><div class="cand-kv">${esc(plan.cancel)}</div><div class="cand-kv num">${esc(plan.risk)}</div>` : `<div class="cand-kv">${esc(plan.title)}</div>`}
                <div class="cand-kv num">建议仓位：${esc(buyPos.text)}（${esc(buyPos.sub)}）</div>
                <div class="cand-kv">Kronos 5日预演：${esc(kfText)}</div>
                <div class="cand-drawer-actions">
                  <button class="btn sm cand-chart-btn2" type="button">打开 K 线与完整诊断</button>
                  ${REVIEW_MODE ? "" : `<button class="btn sm cand-watch-btn2" type="button">加入自选</button>`}
                  ${REVIEW_MODE || !(status === "ready" && plan.valid && buyPos.shares >= 100) ? "" : `<button class="btn sm primary cand-sim-btn2" type="button">一键转入模拟买入</button>`}
                  <button class="btn sm cand-collapse-btn" type="button">收起依据</button>
                </div>
              </div>
            </div>
          </div>` : ""}
        `;

        const openPickWithKronos = () => {
          const kf = state.kronosBatchMap && state.kronosBatchMap[codeKey];
          if (kf) state.kronosForecast = kf;
          openStock(code, name);
        };
        const toggleExpand = () => {
          state.pickExpandedCode = state.pickExpandedCode === codeKey ? null : codeKey;
          rerender();
          if (state.pickExpandedCode === codeKey) {
            const cached = state.pickInsightCache[codeKey];
            if (!cached || cached.status === "error") {
              fetchPickInsightCached(codeKey).then(() => {
                if (state.pickExpandedCode !== codeKey) return;
                const slot = listEl.querySelector(`.cand-insight-slot[data-insight-code="${CSS.escape(codeKey)}"]`);
                if (slot) slot.innerHTML = renderInsightSlotHtml(codeKey);
              });
            }
          }
        };

        const rowEl = wrap.querySelector(".cand-row");
        rowEl.addEventListener("click", (e) => {
          if (e.target.closest("button")) return;
          toggleExpand();
        });
        rowEl.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            if (e.target.closest("button")) return;
            e.preventDefault();
            toggleExpand();
          }
        });
        wrap.querySelector(".cand-chart-btn")?.addEventListener("click", (e) => { e.stopPropagation(); openPickWithKronos(); });
        wrap.querySelector(".cand-chart-btn2")?.addEventListener("click", openPickWithKronos);
        wrap.querySelector(".cand-collapse-btn")?.addEventListener("click", () => { state.pickExpandedCode = null; rerender(); });

        const bindWatch = (btn) => {
          if (!btn) return;
          const sync = () => {
            const exists = state.watchlist.includes(code);
            btn.disabled = exists;
            btn.textContent = exists ? "已在自选" : "+ 加自选";
          };
          sync();
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            if (code && !state.watchlist.includes(code)) {
              state.watchlist.push(code);
              saveWatchlist();
            }
            sync();
          });
        };
        bindWatch(wrap.querySelector(".cand-watch-btn"));
        bindWatch(wrap.querySelector(".cand-watch-btn2"));

        const doSim = (e) => {
          e.stopPropagation();
          openSimTradePrefill({
            side: "buy",
            thscode: code,
            name,
            price: entryNum,
            shares: buyPos.shares,
            review_id: item.review_id,
            strategy: item.strategy,
            stop_price: item && item.stop,
            target_price: targetNum,
            reason: `推荐股（${strat.label}，推荐分 ${scoreNum !== null ? scoreNum.toFixed(1) : "—"}，建议${buyPos.text}）转入模拟`,
          });
        };
        wrap.querySelector(".cand-sim-btn")?.addEventListener("click", doSim);
        wrap.querySelector(".cand-sim-btn2")?.addEventListener("click", doSim);

        listEl.append(wrap);
      }
    }

    function syncPickSmartFilterPills() {
      const mapping = [
        ["pickFilterExcludeHeld", "excludeHeld"],
        ["pickFilterHighScore", "highScore"],
        ["pickFilterHotTheme", "hotTheme"],
      ];
      for (const [id, key] of mapping) {
        const input = document.getElementById(id);
        if (!input) continue;
        input.checked = Boolean(state.pickSmartFilters && state.pickSmartFilters[key]);
        input.closest(".pick-filter-pill")?.classList.toggle("active", input.checked);
      }
    }

    [
      ["pickFilterExcludeHeld", "excludeHeld"],
      ["pickFilterHighScore", "highScore"],
      ["pickFilterHotTheme", "hotTheme"],
    ].forEach(([id, key]) => {
      document.getElementById(id)?.addEventListener("change", (e) => {
        if (!state.pickSmartFilters) state.pickSmartFilters = {};
        state.pickSmartFilters[key] = Boolean(e.target.checked);
        syncPickSmartFilterPills();
        if (state.lastPicksData) {
          renderPicksView(state.lastPicksData, state.lastPicksFetchedAt);
        }
      });
    });

    async function ensureSimTotalEquity() {
      const cached = Number(state.simPortfolio?.summary?.total_equity);
      if (Number.isFinite(cached) && cached > 0) return { budget: cached, source: "模拟仓总资产" };
      try {
        const acc = await privateApiGet("/api/sim/account", { silent: true });
        state.simPortfolio = acc;
        const eq = Number(acc?.summary?.total_equity);
        if (Number.isFinite(eq) && eq > 0) return { budget: eq, source: "模拟仓总资产" };
      } catch { /* ignore and fall back */ }
      return { budget: 100000, source: "默认预算 10 万" };
    }

    function fmtHrpNum(v, digits = 2) {
      const n = Number(v);
      return Number.isFinite(n) ? n.toFixed(digits) : "--";
    }

    async function runPickHrpOptimize() {
      if (REVIEW_MODE) return;
      const btn = document.getElementById("pickHrpBtn");
      const box = document.getElementById("pickHrpResult");
      if (!box) return;
      const items = (state.lastVisiblePickItems || []).filter((it) => it && String(it.code || "").trim());
      if (!items.length) {
        box.hidden = false;
        box.innerHTML = `<div class="empty-box" style="padding:10px;">当前筛选结果为空，没有可用于 HRP 配权的推荐标的。</div>`;
        return;
      }
      const codes = items.map((it) => String(it.code).trim());
      const names = {};
      const prices = {};
      const itemMap = {};
      for (const it of items) {
        const c = String(it.code).trim();
        names[c] = String(it.name || c).trim();
        const px = Number(it.entry || it.price);
        if (Number.isFinite(px) && px > 0) prices[c] = px;
        itemMap[c] = it;
      }
      if (btn) {
        btn.disabled = true;
        btn.textContent = "HRP 计算中...";
      }
      box.hidden = false;
      box.innerHTML = `<div class="brand-sub">正在拉取历史收益并运行 HRP 层次风险平价配权...</div>`;
      try {
        const { budget, source } = await ensureSimTotalEquity();
        const res = await privateApiPostJson("/api/portfolio/optimize", {
          codes,
          names,
          prices,
          total_budget: Math.round(budget * 100) / 100,
          max_weight: 0.25,
        });
        const allocs = Array.isArray(res?.allocations) ? res.allocations : [];
        const volRed = Number(res?.vol_reduction_pct);
        const volRedCls = Number.isFinite(volRed) && volRed > 0 ? "hrp-diff-under" : "";
        const rowsHtml = allocs.map((a) => {
          const code = String(a.thscode || "");
          const it = itemMap[code] || {};
          const name = names[code] || a.name || code;
          const shares = Math.max(0, Math.floor(Number(a.suggested_shares || 0)));
          const canBuy = shares >= 100;
          return `<tr>
            <td><strong>${esc(name)}</strong> <span class="stock-code num">${esc(code)}</span></td>
            <td class="num"><strong>${fmtHrpNum(a.weight_pct, 2)}%</strong></td>
            <td class="num">${fmtNum(a.target_amount, 0)} 元</td>
            <td class="num">${shares} 股</td>
            <td class="num">${fmtNum(a.est_cost, 0)} 元</td>
            <td class="num">${fmtHrpNum(a.annualized_vol_pct, 1)}%</td>
            <td>${canBuy
              ? `<button class="btn sm primary pick-hrp-buy-btn" type="button" data-code="${esc(code)}" data-shares="${shares}">按 HRP 股数模拟买入</button>`
              : `<span class="brand-sub">不足1手</span>`}</td>
          </tr>`;
        }).join("") || `<tr><td colspan="7" class="brand-sub">未返回配权明细</td></tr>`;
        box.innerHTML = `
          <div class="hrp-panel-head">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <strong>HRP 风险平价智能配权方案</strong>
              <span class="badge pick-ready">${esc(res?.engine || "numpy-hrp")}</span>
              <span class="brand-sub">${esc(source)} ${fmtNum(res?.total_budget ?? budget, 0)} 元 · 单票上限 ${fmtHrpNum((res?.max_weight ?? 0.25) * 100, 0)}%</span>
            </div>
            <button id="pickHrpCloseBtn" class="btn sm" type="button">收起</button>
          </div>
          <div class="hrp-kpi-row num">
            <span class="hrp-kpi-chip">HRP 组合年化波动 <strong>${fmtHrpNum(res?.portfolio_vol_pct, 2)}%</strong></span>
            <span class="hrp-kpi-chip">等权组合年化波动 <strong>${fmtHrpNum(res?.equal_weight_vol_pct, 2)}%</strong></span>
            <span class="hrp-kpi-chip">相对等权降波 <strong class="${volRedCls}">${Number.isFinite(volRed) ? (volRed > 0 ? "-" : "") + Math.abs(volRed).toFixed(2) + "%" : "--"}</strong></span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>标的</th>
                  <th>HRP 权重</th>
                  <th>目标金额</th>
                  <th>建议股数</th>
                  <th>预估成本</th>
                  <th>年化波动率</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
          ${res?.note ? `<div class="hrp-note">${esc(res.note)}</div>` : ""}
        `;
        document.getElementById("pickHrpCloseBtn")?.addEventListener("click", () => {
          box.hidden = true;
        });
        box.querySelectorAll(".pick-hrp-buy-btn").forEach((b) => {
          b.addEventListener("click", () => {
            const c = b.dataset.code || "";
            const sh = Number(b.dataset.shares || 0);
            const it = itemMap[c] || {};
            const a = allocs.find((x) => String(x.thscode || "") === c) || {};
            const entryPx = Number(it.entry || it.price || prices[c] || 0) || undefined;
            openSimTradePrefill({
              side: "buy",
              thscode: c,
              name: names[c] || c,
              price: entryPx,
              shares: sh,
              review_id: it.review_id,
              strategy: it.strategy,
              stop_price: it.stop,
              target_price: it.target,
              reason: `HRP 风险平价智能配权（权重 ${fmtHrpNum(a.weight_pct, 1)}%，建议 ${sh} 股）买入`,
            });
          });
        });
      } catch (err) {
        box.innerHTML = `<div class="error-box">HRP 配权失败：${esc((err && err.message) || err)}</div>`;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "HRP 风险平价智能配权";
        }
      }
    }

    document.getElementById("pickHrpBtn")?.addEventListener("click", runPickHrpOptimize);

    async function loadPicks(refresh = false, options = {}) {
      if (REVIEW_MODE) return;
      const isPoll = Boolean(options && options.isPoll);
      stopPicksPolling(true);
      const seq = ++pickSeq;
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      picksAbortController = controller;

      const badgeEl = document.getElementById("pickStatusBadge");
      const progressEl = document.getElementById("pickProgress");
      const errEl = document.getElementById("pickError");
      const refreshBtn = document.getElementById("pickRefreshBtn");

      if (!isPoll) {
        if (refreshBtn) {
          refreshBtn.disabled = true;
          refreshBtn.textContent = refresh ? "刷新中..." : "加载中...";
        }
        badgeEl.className = "badge pick-running";
        badgeEl.textContent = refresh ? "刷新中..." : "加载中...";
        progressEl.textContent = refresh ? "正在触发重新核查每日推荐股..." : "正在读取每日收盘后推荐股数据...";
        errEl.innerHTML = "";
      }

      const pill = document.getElementById("statusPill");
      if (!isPoll) pill.textContent = "加载中...";

      try {
        const url = `/api/daily-picks${refresh ? "?refresh=1" : ""}`;
        const res = await fetch(url, {
          signal: controller ? controller.signal : undefined,
        });
        let body = null;
        try {
          body = await res.json();
        } catch {
          body = null;
        }
        if (seq !== pickSeq || state.activeTab !== "picks" || REVIEW_MODE) return;

        if (!res.ok || !body || !body.ok || !body.data || typeof body.data !== "object") {
          throw new Error((body && body.error) || `HTTP ${res.status}`);
        }

        state.loadedTabs.add("picks");
        picksLastStatus = body.data.status || null;
        pill.textContent = `已同步 ${body.fetched_at ? String(body.fetched_at).slice(11, 19) : ""}`;
        state.lastPicksEnvelopeAsOf = body.as_of || null;
        renderPicksView(body.data, body.fetched_at || null);
        if (state.activeTab === "home") renderHomePicks();
        loadStrongPicks();

        if (body.data.status === "running" && state.activeTab === "picks" && !document.hidden) {
          picksPollTimer = setTimeout(() => {
            if (seq === pickSeq && state.activeTab === "picks" && !document.hidden && !REVIEW_MODE) {
              loadPicks(false, { isPoll: true });
            }
          }, PICKS_POLL_INTERVAL_MS);
        }
      } catch (err) {
        if (seq !== pickSeq || state.activeTab !== "picks" || REVIEW_MODE) return;
        if (err && err.name === "AbortError") return;
        picksLastStatus = "error";
        document.getElementById("pickSectors").replaceChildren();
        state.lastPicksData = null;
        document.getElementById("pickList").replaceChildren();
        document.getElementById("pickStats").replaceChildren();
        pill.textContent = "请求异常";
        badgeEl.className = "badge pick-error";
        badgeEl.textContent = "加载失败";
        progressEl.textContent = "无法获取每日推荐股数据，请检查本地服务后重试。";
        errEl.innerHTML = `
          <div class="risk-error-bar">
            <span>加载失败：${esc((err && err.message) || String(err))}</span>
            <button id="pickRetryBtn" class="btn sm" type="button">重试</button>
          </div>
        `;
        const retryBtn = document.getElementById("pickRetryBtn");
        if (retryBtn) retryBtn.addEventListener("click", () => loadPicks(true));
      } finally {
        if (refreshBtn && !isPoll) {
          refreshBtn.disabled = false;
          refreshBtn.textContent = "刷新推荐";
        }
        if (picksAbortController === controller) {
          picksAbortController = null;
        }
      }
    }

    document.getElementById("pickRefreshBtn").addEventListener("click", () => {
      loadPicks(true);
    });

    document.getElementById("pickScoreForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (REVIEW_MODE) return;
      const rawInput = document.getElementById("pickScoreInput").value.trim();
      const normalized = normalizeSingleCode(rawInput);
      const queryTarget = normalized || rawInput;
      const resBox = document.getElementById("pickScoreResult");
      const btn = document.getElementById("pickScoreBtn");
      if (!queryTarget) {
        resBox.hidden = false;
        resBox.innerHTML = `<span style="color:var(--up);">请输入股票代码或名称（如 600519 或 景旺电子）</span>`;
        return;
      }
      btn.disabled = true;
      btn.textContent = "评分中...";
      resBox.hidden = false;
      resBox.textContent = `正在匹配 ${queryTarget} 并读取近 90 日前复权日线计算策略评分...`;
      try {
        const d = await apiGet(`/api/pick-score?thscode=${encodeURIComponent(queryTarget)}`);
        const sVal = d.score !== null && d.score !== undefined ? Number(d.score) : 0;
        const stratTxt = d.strategy ? getPickStrategyLabel(d.strategy).label : "结构诊断";
        const plan = describePickPlan(d);
        const buyPos = calcSuggestedBuyPosition(d.entry, d.stop);
        resBox.innerHTML = `
          <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin-bottom:6px;">
            <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
              <span id="pickScoreOpenTitle" class="link-code" title="点击进入个股与 K 线看板" style="font-weight:700;">${esc(d.name || d.code)} <span class="stock-code num" style="font-weight:400;">${esc(d.code)}</span></span>
              <span class="badge">${esc(stratTxt)}</span>
              <span class="badge source-tag num">${esc(d.as_of || "")} 收盘量价分 ${sVal.toFixed(1)} / 100（不含行业、估值和热度）</span>
            </div>
            <div style="display:flex;gap:6px;align-items:center;">
              <button id="pickScoreChartBtn" class="btn sm" type="button">看 K 线</button>
              <button id="pickScoreAiBtn" class="btn sm" type="button">AI 书本分析</button>
              ${plan.valid ? '<button id="pickScoreSimBtn" class="btn sm" type="button">查看模拟计划</button>' : ""}
            </div>
          </div>
          ${renderPickPlanSummary(plan, pickReasonSummary(d))}
          <details><summary>量价依据</summary>${esc(d.reason || "")}</details>
        `;
        document.getElementById("pickScoreOpenTitle").addEventListener("click", () => openStock(d.code, d.name || d.code));
        document.getElementById("pickScoreChartBtn").addEventListener("click", () => openStock(d.code, d.name || d.code));
        document.getElementById("pickScoreAiBtn").addEventListener("click", () => openAiBookAnalysis(d.code, d.name || d.code));
        document.getElementById("pickScoreSimBtn")?.addEventListener("click", () => {
          openSimTradePrefill({
            side: "buy",
            thscode: d.code,
            name: d.name || d.code,
            price: d.entry,
            shares: buyPos.shares >= 100 ? buyPos.shares : 100,
            stop_price: d.stop,
            target_price: d.target,
            reason: `单股测推荐分 ${sVal.toFixed(1)} 转入模拟（建议${buyPos.text}）`,
          });
        });
      } catch (err) {
        resBox.innerHTML = `<span style="color:var(--up);">评分失败：${esc(err.message || "未知错误")}</span>`;
      } finally {
        btn.disabled = false;
        btn.textContent = "测推荐分";
      }
    });

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        stopPicksPolling(false);
        stopReviewRollingPolling(false);
      } else {
        if (!REVIEW_MODE && state.activeTab === "picks" && picksLastStatus === "running") {
          loadPicks(false, { isPoll: true });
        }
        if (
          !REVIEW_MODE &&
          state.activeTab === "review" &&
          state.reviewSubTab === "rolling" &&
          state.reviewRollingData?.status === "running"
        ) {
          loadReviewRolling({ isPoll: true });
        }
      }
    });

    // ---------- AI 模拟仓 ----------
    async function apiPostJson(url, bodyObj) {
      const pill = document.getElementById("statusPill");
      pill.textContent = "提交中...";
      try {
        const res = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(bodyObj),
        });
        const body = await res.json();
        if (!res.ok || !body.ok) {
          throw new Error(body.error || `HTTP ${res.status}`);
        }
        pill.textContent = `已同步 ${body.fetched_at ? body.fetched_at.slice(11, 19) : ""}`;
        return body.data;
      } catch (err) {
        pill.textContent = "请求异常";
        throw err;
      }
    }

    function showSimMsg(elId, text, isError = false) {
      const el = document.getElementById(elId);
      if (!el) return;
      if (!text) {
        el.style.display = "none";
        el.textContent = "";
        return;
      }
      el.style.display = "block";
      el.className = isError ? "error-box" : "toast-msg";
      el.textContent = text;
    }

    function normalizeSingleCode(raw) {
      const trimmed = String(raw || "").trim().toUpperCase();
      if (!trimmed) return "";
      const list = normalizeAshareCodes(trimmed);
      if (list.length === 1) return list[0];
      return trimmed;
    }

    function setSimSide(side) {
      if (side !== state.simSide) state.simRef = null;
      state.simSide = side === "sell" ? "sell" : "buy";
      document.getElementById("simSideBuyBtn").classList.toggle("active", state.simSide === "buy");
      document.getElementById("simSideSellBtn").classList.toggle("active", state.simSide === "sell");
      document.getElementById("simSubmitBtn").textContent =
        state.simSide === "buy" ? "确认模拟买入" : "确认模拟卖出";
      const sharesInput = document.getElementById("simSharesInput");
      sharesInput.min = state.simSide === "buy" ? "100" : "1";
      sharesInput.step = state.simSide === "buy" ? "100" : "1";
      updateSimFeeEstimate();
    }

    function updateSimFeeEstimate() {
      const box = document.getElementById("simFeeEstimate");
      if (!box) return;
      const price = Number(document.getElementById("simPriceInput").value);
      const shares = Number(document.getElementById("simSharesInput").value);
      if (!(price > 0) || !(shares > 0) || !Number.isInteger(shares)) {
        box.textContent = "预估成交额：-- · 预估手续费：按万 2.5（最低 5 元）+ 卖出万 5 印花税估算";
        return;
      }
      const gross = price * shares;
      const comm = Math.max(5, Math.round(gross * 0.00025 * 100) / 100);
      const tax = state.simSide === "sell" ? Math.round(gross * 0.0005 * 100) / 100 : 0;
      const totalFee = Math.round((comm + tax) * 100) / 100;
      const net = state.simSide === "buy" ? gross + totalFee : Math.max(0, gross - totalFee);
      box.textContent =
        `预估成交额：${gross.toFixed(2)} 元 · 佣金 ${comm.toFixed(2)} 元` +
        (tax > 0 ? ` + 印花税 ${tax.toFixed(2)} 元` : "") +
        ` · ${state.simSide === "buy" ? "合计占用" : "预计净回笼"} ${net.toFixed(2)} 元`;
    }

    function openSimTradePrefill(opts = {}) {
      if (REVIEW_MODE) return;
      switchTab("sim", true);
      setSimSide(opts.side || "buy");
      state.simRef = opts.review_id ? {code:opts.thscode, review_id:opts.review_id, strategy:opts.strategy} : null;
      if (opts.thscode) document.getElementById("simSearchInput").value = opts.thscode;
      if (opts.name) document.getElementById("simNameInput").value = opts.name;
      document.getElementById("simPriceInput").value =
        opts.price !== undefined && opts.price !== null && Number(opts.price) > 0 ? opts.price : "";
      if (opts.shares) document.getElementById("simSharesInput").value = opts.shares;
      document.getElementById("simStopInput").value =
        opts.stop_price !== undefined && opts.stop_price !== null ? opts.stop_price : "";
      document.getElementById("simTargetInput").value =
        opts.target_price !== undefined && opts.target_price !== null ? opts.target_price : "";
      document.getElementById("simReasonInput").value = opts.reason || "";
      updateSimFeeEstimate();
      document.getElementById("simSharesInput").focus();
    }

    function calcSimSellAdvice(p) {
      const shares = Number(p.shares || 0);
      const avail = Number(p.available_shares || 0);
      const px = Number(p.last_price);
      const stop = Number(p.stop_price);
      const target = Number(p.target_price);
      if (p.signal_status === "stop_hit" || (stop > 0 && px > 0 && px <= stop)) {
        return { text: `触发止损，建议清仓 ${shares} 股`, color: "var(--up)", halfShares: 0, highlight: false };
      }
      if (p.signal_status === "target_hit" || (target > 0 && px > 0 && px >= target * 0.99)) {
        const ref = avail > 0 ? avail : shares;
        const half = Math.max(100, Math.floor(ref / 200) * 100);
        return {
          text: `近止盈，减半 ${half} 股 (50%)`,
          color: "var(--accent)",
          halfShares: avail >= 200 ? half : 0,
          highlight: true,
        };
      }
      if (stop > 0) {
        return {
          text: `破 ${fmtPrice(stop, p.thscode)} 清仓 ${shares} 股`,
          color: "var(--text)",
          halfShares: 0,
          highlight: false,
        };
      }
      return { text: "未设止损，建议补防守位", color: "var(--text-dim)", halfShares: 0, highlight: false };
    }

    function renderSimPortfolio(data, fetchedAt) {
      state.simPortfolio = data;
      const s = (data && data.summary) || {};
      const positions = (data && data.positions) || [];
      const trades = (data && data.trades) || [];

      document.getElementById("simSyncTime").textContent =
        `同步: ${fetchedAt ? fetchedAt.slice(11, 19) : "--"}`;
      const resetCashInput = document.getElementById("simResetCashInput");
      if (resetCashInput && document.activeElement !== resetCashInput && s.initial_cash > 0) {
        resetCashInput.value = String(Math.round(Number(s.initial_cash)));
      }

      const pnlCls = colorClass(s.total_pnl);
      const dayCls = colorClass(s.day_pnl);
      const realCls = colorClass(s.realized_pnl);
      document.getElementById("simSummary").innerHTML = `
        <div class="metric-box">
          <div class="metric-label">模拟总资产</div>
          <div class="metric-val num">${fmtNum(s.total_equity, 2)} 元</div>
          <div class="brand-sub num">初始本金 ${fmtNum(s.initial_cash, 0)} 元</div>
        </div>
        <div class="metric-box">
          <div class="metric-label">可用现金 / 仓位占比</div>
          <div class="metric-val num">${fmtNum(s.cash, 2)} 元</div>
          <div class="brand-sub num">持仓市值 ${fmtNum(s.market_value, 2)} 元 (${fmtNum(s.position_ratio, 1)}%)</div>
        </div>
        <div class="metric-box">
          <div class="metric-label">累计总盈亏 / 收益率</div>
          <div class="metric-val num ${pnlCls}">${signPrefix(s.total_pnl)}${fmtNum(s.total_pnl, 2)} 元</div>
          <div class="brand-sub num ${pnlCls}">${signPrefix(s.total_return_pct)}${fmtNum(s.total_return_pct, 2)}%</div>
        </div>
        <div class="metric-box">
          <div class="metric-label">持仓浮盈 / 当日盈亏</div>
          <div class="metric-val num ${colorClass(s.unrealized_pnl)}">${signPrefix(s.unrealized_pnl)}${fmtNum(s.unrealized_pnl, 2)} 元</div>
          <div class="brand-sub num ${dayCls}">当日 ${signPrefix(s.day_pnl)}${fmtNum(s.day_pnl, 2)} 元</div>
        </div>
        <div class="metric-box">
          <div class="metric-label">已实现盈亏 / 胜率</div>
          <div class="metric-val num ${realCls}">${signPrefix(s.realized_pnl)}${fmtNum(s.realized_pnl, 2)} 元</div>
          <div class="brand-sub num">${s.win_rate === null || s.win_rate === undefined ? "尚无平仓" : `胜率 ${fmtNum(s.win_rate, 1)}% (${s.win_trades}/${s.closed_trades})`} · 费用 ${fmtNum(s.total_fees, 2)}</div>
        </div>
      `;

      const posBody = document.getElementById("simPosBody");
      if (!positions.length) {
        posBody.innerHTML = `<tr><td colspan="11"><div class="empty-box">当前模拟仓空仓，可从左侧 AI 选股方案一键建仓，或右侧搜索任意股票模拟买入。</div></td></tr>`;
      } else {
        posBody.innerHTML = positions
          .map((p) => {
            const pCls = colorClass(p.unrealized_pnl);
            const chgCls = colorClass(p.pct_change);
            let sigBadge = `<span class="badge">持有中</span>`;
            if (p.signal_status === "stop_hit") sigBadge = `<span class="badge risk-below">触及止损</span>`;
            else if (p.signal_status === "target_hit") sigBadge = `<span class="badge pick-ready">达到止盈</span>`;
            else if (p.signal_status === "no_quote") sigBadge = `<span class="badge risk-unknown">暂无现价</span>`;

            const lockTag = p.locked_shares > 0 ? `<div class="brand-sub num">T+1 锁定 ${p.locked_shares} 股</div>` : "";
            const stopLockBadge = p.stop_locked
              ? `<span class="badge" style="border-color:var(--accent);color:var(--accent);" title="已锁定止损，仅允许上移，禁止下移或清除">🔒 已锁止损</span>`
              : "";
            const stopReviewBadge = p.stop_review_due
              ? `<span class="badge warn" title="锁定已满 ${Number(p.stop_locked_days || 7)} 个自然日，建议复核并决定是否上移止损">满7日待复核</span>`
              : "";
            const srcTag = p.source === "ai"
              ? `<span class="badge source-tag">AI ${p.strategy === "breakout" ? "突破" : p.strategy === "pullback" ? "回踩" : ""}</span>`
              : `<span class="badge">手动</span>`;

            const advice = calcSimSellAdvice(p);
            const halfBtnHtml = advice.halfShares >= 100
              ? `<button class="btn sm primary sim-row-half" data-code="${esc(p.thscode)}" data-shares="${advice.halfShares}" type="button">减半卖出</button>`
              : "";

            const tickCls = getTickFlashClass(`sim:${p.thscode}`, p.last_price);
            return `
              <tr class="${advice.highlight ? "sim-row-profit-alert" : ""}">
                <td>
                  <span class="link-code" data-sim-open="${esc(p.thscode)}" data-sim-name="${esc(p.name)}">${esc(p.name)}</span>
                  <div class="stock-code num">${esc(p.thscode)}</div>
                </td>
                <td>${srcTag}</td>
                <td class="num">
                  <div>总 ${p.shares} / 可卖 ${p.available_shares}</div>
                  ${lockTag}
                </td>
                <td class="num">${fmtPrice(p.avg_cost, p.thscode)}</td>
                <td class="num ${tickCls}">
                  <div>${p.last_price !== null ? fmtPrice(p.last_price, p.thscode) : "--"}</div>
                  <div class="${chgCls}">${p.pct_change !== null && p.pct_change !== undefined ? signPrefix(p.pct_change) + fmtNum(p.pct_change, 2) + "%" : "--"}</div>
                </td>
                <td class="num">${fmtNum(p.market_value, 2)}</td>
                <td class="num ${pCls}">
                  <div>${p.unrealized_pnl !== null ? signPrefix(p.unrealized_pnl) + fmtNum(p.unrealized_pnl, 2) : "--"}</div>
                  <div>${p.unrealized_pct !== null ? signPrefix(p.unrealized_pct) + fmtNum(p.unrealized_pct, 2) + "%" : "--"}</div>
                </td>
                <td class="num">
                  <div>止损 ${p.stop_price !== null ? fmtPrice(p.stop_price, p.thscode) : "--"} / 止盈 ${p.target_price !== null ? fmtPrice(p.target_price, p.thscode) : "--"}</div>
                  <div style="margin-top:3px;display:flex;gap:4px;flex-wrap:wrap;align-items:center;">${sigBadge}${stopLockBadge}${stopReviewBadge}</div>
                </td>
                <td class="num" style="white-space:nowrap;font-size:12px;color:${advice.color};font-weight:${advice.highlight ? "700" : "500"};">${esc(advice.text)}</td>
                <td>${renderKronosCellHtml(p.thscode, p.name, "sim")}</td>
                <td>
                  <div style="display:flex;gap:6px;flex-wrap:wrap;">
                    ${halfBtnHtml}
                    ${!p.stop_locked && p.stop_price !== null ? `<button class="btn sm sim-row-lock" data-code="${esc(p.thscode)}" type="button" title="锁定止损后仅允许上移，不可下移或清空">锁止损</button>` : ""}
                    <button class="btn sm sim-row-sell" data-code="${esc(p.thscode)}" type="button" ${p.available_shares <= 0 ? "disabled title='今日买入受 T+1 限制不可卖'" : ""}>卖出</button>
                    <button class="btn sm sim-row-plan" data-code="${esc(p.thscode)}" type="button">改计划</button>
                  </div>
                </td>
              </tr>
            `;
          })
          .join("");

        posBody.querySelectorAll("[data-sim-open]").forEach((el) => {
          el.addEventListener("click", () => openStock(el.dataset.simOpen, el.dataset.simName));
        });
        bindKronosCellClicks(posBody);
        posBody.querySelectorAll(".sim-row-half").forEach((btn) => {
          btn.addEventListener("click", () => {
            const p = positions.find((x) => x.thscode === btn.dataset.code);
            if (!p) return;
            openSimTradePrefill({
              side: "sell",
              thscode: p.thscode,
              name: p.name,
              price: p.last_price,
              shares: Number(btn.dataset.shares || 100),
              reason: "近止盈减半锁利润",
            });
          });
        });
        posBody.querySelectorAll(".sim-row-sell").forEach((btn) => {
          btn.addEventListener("click", () => {
            const p = positions.find((x) => x.thscode === btn.dataset.code);
            if (!p) return;
            openSimTradePrefill({
              side: "sell",
              thscode: p.thscode,
              name: p.name,
              price: p.last_price,
              shares: p.available_shares,
              reason: p.signal_status === "stop_hit" ? "触及止损卖出" : p.signal_status === "target_hit" ? "达到止盈卖出" : "手动模拟卖出",
            });
          });
        });
        posBody.querySelectorAll(".sim-row-lock").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const p = positions.find((x) => x.thscode === btn.dataset.code);
            if (!p || p.stop_price === null) return;
            if (!window.confirm(`锁定 ${p.name} (${p.thscode}) 的止损位 ${p.stop_price}？\n锁定后持仓期间仅允许上移止损，不可下移、清空或解锁。`)) return;
            try {
              const res = await apiPostJson("/api/sim/plan", {
                thscode: p.thscode,
                stop_price: p.stop_price,
                target_price: p.target_price,
                lock_stop: true,
                note: p.note || "锁定止损纪律",
              });
              renderSimPortfolio(res.portfolio);
              showSimMsg("simTradeMsg", `已锁定 ${p.name} 止损位 ${p.stop_price}（仅允许上移）`);
            } catch (err) {
              showSimMsg("simTradeMsg", err.message || "锁定止损失败", true);
            }
          });
        });
        posBody.querySelectorAll(".sim-row-plan").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const p = positions.find((x) => x.thscode === btn.dataset.code);
            if (!p) return;
            const stopHint = p.stop_locked
              ? `设置 ${p.name} (${p.thscode}) 止损位（🔒 已锁定，仅允许上移，不可下移或清空）：`
              : `设置 ${p.name} (${p.thscode}) 止损位（留空清除）：`;
            const newStop = window.prompt(stopHint, p.stop_price ?? "");
            if (newStop === null) return;
            const newTarget = window.prompt(`设置 ${p.name} (${p.thscode}) 止盈位（留空清除）：`, p.target_price ?? "");
            if (newTarget === null) return;
            const note = window.prompt("为什么调整计划？留空保留原备注，取消则不修改。", "");
            if (note === null) return;
            try {
              const res = await apiPostJson("/api/sim/plan", {
                thscode: p.thscode,
                stop_price: newStop.trim() ? Number(newStop.trim()) : null,
                note: note.trim() || null,
                target_price: newTarget.trim() ? Number(newTarget.trim()) : null,
              });
              renderSimPortfolio(res.portfolio);
              showSimMsg("simTradeMsg", `已更新 ${p.name} 的止损/止盈计划`);
            } catch (err) {
              showSimMsg("simTradeMsg", err.message || "更新计划失败", true);
            }
          });
        });

        const simAlertEvents = [];
        for (const p of positions) {
          const px = Number(p.last_price);
          const stop = Number(p.stop_price);
          const target = Number(p.target_price);
          if (!(px > 0)) continue;
          if (stop > 0 && px <= stop) {
            simAlertEvents.push({
              scope: "sim",
              code: p.thscode,
              name: p.name || p.thscode,
              kind: "risk",
              message: `现价 ${px} 已触发止损位 ${stop}`,
            });
          } else if (target > 0 && px >= target * 0.99) {
            simAlertEvents.push({
              scope: "sim",
              code: p.thscode,
              name: p.name || p.thscode,
              kind: "profit",
              message: px >= target ? `现价 ${px} 已达到止盈位 ${target}` : `现价 ${px} 临近止盈位 ${target}`,
            });
          }
        }
        if (simAlertEvents.length) checkAndTriggerAlerts(simAlertEvents);
      }

      const tradeBody = document.getElementById("simTradeBody");
      if (!trades.length) {
        tradeBody.innerHTML = `<tr><td colspan="9"><div class="empty-box">暂无模拟成交记录</div></td></tr>`;
      } else {
        tradeBody.innerHTML = trades
          .map((t) => {
            const isBuy = t.side === "buy";
            const sideBadge = isBuy
              ? `<span class="badge" style="color:var(--up);border-color:rgba(239,68,68,0.45);">买入</span>`
              : `<span class="badge" style="color:var(--down);border-color:rgba(34,197,94,0.45);">卖出</span>`;
            const rpHtml = t.realized_pnl === null || t.realized_pnl === undefined
              ? "--"
              : `<span class="${colorClass(t.realized_pnl)}">${signPrefix(t.realized_pnl)}${fmtNum(t.realized_pnl, 2)}</span>`;
            return `
              <tr>
                <td class="num">${esc(String(t.time || "").slice(0, 19))}</td>
                <td>${sideBadge}</td>
                <td>${esc(t.name)} <span class="stock-code num">${esc(t.thscode)}</span></td>
                <td class="num">${fmtPrice(t.price, t.thscode)}</td>
                <td class="num">${t.shares}</td>
                <td class="num">${fmtNum(t.gross, 2)}</td>
                <td class="num">${fmtNum(t.total_fee, 2)}</td>
                <td class="num">${rpHtml}</td>
                <td>${t.source === "ai" ? "[AI] " : "[手动] "}${esc(t.reason || "--")}</td>
              </tr>
            `;
          })
          .join("");
      }
    }

    function renderSimProposals(data) {
      state.simProposals = data;
      const metaEl = document.getElementById("simProposalMeta");
      const sellEl = document.getElementById("simSellProposals");
      const buyEl = document.getElementById("simBuyProposals");
      const asOf = data.as_of ? `基准：${data.as_of}` : "暂无收盘基准";
      const rg = data.risk_guard || null;
      const rgTag = rg
        ? ` · 风控：回撤 ${fmtNum(rg.drawdown_pct, 2)}% · 今日新开 ${rg.daily_buys}/${rg.max_daily_buys} 笔`
          + (rg.market_blocked ? "（大盘红灯禁买）" : rg.risk_level === "blocked" ? "（已熔断）" : rg.risk_level === "caution" ? "（半仓保护）" : "（正常）")
        : "";
      metaEl.textContent = `${asOf} · 状态：${data.picks_status === "partial" ? "选股数据不完整，仅观察" : getPickStatusMeta(data.picks_status).label}${rgTag}`;

      let riskBannerEl = document.getElementById("simRiskBanner");
      if (!riskBannerEl && sellEl && sellEl.parentElement) {
        riskBannerEl = document.createElement("div");
        riskBannerEl.id = "simRiskBanner";
        riskBannerEl.style.marginBottom = "10px";
        sellEl.parentElement.insertBefore(riskBannerEl, sellEl);
      }
      if (riskBannerEl) {
        if (!rg) {
          riskBannerEl.style.display = "none";
          riskBannerEl.innerHTML = "";
        } else {
          const minOrderAmt = Number(rg.min_order_amount) || 2500;
          const minOrderTip = `单笔最低开仓额保护：${esc(fmtNum(minOrderAmt, 0))} 元（防 5 元最低佣金损耗）`;
          if (rg.market_blocked) {
            riskBannerEl.style.display = "block";
            riskBannerEl.innerHTML = `
              <div style="border:1px solid rgba(220,38,38,.45);background:rgba(220,38,38,.08);border-radius:8px;padding:8px 10px;font-size:12px;line-height:1.5;">
                <div style="font-weight:700;color:#b91c1c;">大盘红灯保护已触发：暂停新开仓（仅允许止损/止盈卖出）</div>
                <div style="color:var(--text);margin-top:2px;">${esc(rg.market_block_reason || "大盘或短线情绪门控为红灯")}</div>
                <div style="color:var(--text-dim);margin-top:2px;">${minOrderTip}</div>
              </div>
            `;
          } else {
            riskBannerEl.style.display = "block";
            riskBannerEl.innerHTML = `
              <div style="border:1px solid var(--border);background:var(--bg-elev);border-radius:8px;padding:6px 10px;font-size:12px;color:var(--text-dim);line-height:1.4;">
                ${minOrderTip}
              </div>
            `;
          }
        }
      }

      const sells = data.sell_proposals || [];
      const sellCards = sells
        .map((sp, idx) => `
          <article class="sim-proposal-card sell-alert">
            <div class="sim-proposal-head">
              <div>
                <strong>${esc(sp.name)}</strong>
                <span class="stock-code num">${esc(sp.thscode)}</span>
                <span class="badge ${sp.trigger === "stop_loss" ? "risk-below" : "pick-ready"}">${esc(sp.title)}</span>
              </div>
              <div class="num">现价 ${fmtPrice(sp.price, sp.thscode)} 元</div>
            </div>
            <div style="font-size:12px;color:var(--text-dim);margin-bottom:8px;">
              ${sp.sizing_note ? `<div><strong>卖出仓位建议：</strong>${esc(sp.sizing_note)}</div>` : ""}
              <div>${esc(sp.reason)}</div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
              <button class="btn sm primary sim-exec-sell" data-idx="${idx}" type="button" ${sp.t1_locked ? "disabled" : ""}>
                ${sp.t1_locked ? "今日买入 T+1 锁定" : `一键模拟卖出 ${sp.suggested_shares} 股`}
              </button>
              ${(sp.trigger === "take_profit" && !sp.t1_locked && sp.half_sell_shares >= 100 && sp.half_sell_shares < sp.available_shares)
                ? `<button class="btn sm sim-exec-sell-half" data-idx="${idx}" type="button">一键止盈减半 ${sp.half_sell_shares} 股</button>`
                : ""}
              <button class="btn sm sim-fill-sell" data-idx="${idx}" type="button">填入右侧调整</button>
            </div>
          </article>
        `)
        .join("");
      sellEl.innerHTML = sellCards + '<div class="brand-sub">候选排名变化不触发换仓。持仓按各自的止损、止盈条件检查。</div>';

      sellEl.querySelectorAll(".sim-exec-sell").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const sp = sells[Number(btn.dataset.idx)];
          if (!sp || sp.t1_locked) return;
          btn.disabled = true;
          try {
            const res = await apiPostJson("/api/sim/trade", {
              side: "sell",
              thscode: sp.thscode,
              name: sp.name,
              shares: sp.suggested_shares,
              price: sp.price,
              source: "ai",
              reason: sp.reason,
            });
            renderSimPortfolio(res.portfolio);
            showSimMsg("simProposalMsg", `已按 AI 风控方案模拟卖出 ${sp.name} ${sp.suggested_shares} 股`);
            loadSimProposals(false);
          } catch (err) {
            showSimMsg("simProposalMsg", err.message || "执行模拟卖出失败", true);
          } finally {
            btn.disabled = false;
          }
        });
      });
      sellEl.querySelectorAll(".sim-exec-sell-half").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const sp = sells[Number(btn.dataset.idx)];
          if (!sp || sp.t1_locked || !(sp.half_sell_shares >= 100)) return;
          btn.disabled = true;
          try {
            const res = await apiPostJson("/api/sim/trade", {
              side: "sell",
              thscode: sp.thscode,
              name: sp.name,
              shares: sp.half_sell_shares,
              price: sp.price,
              source: "ai",
              reason: `AI 止盈减半 ${sp.half_sell_shares} 股：${sp.reason}`,
            });
            renderSimPortfolio(res.portfolio);
            showSimMsg("simProposalMsg", `已按 AI 方案止盈减半 ${sp.name} ${sp.half_sell_shares} 股`);
            loadSimProposals(false);
          } catch (err) {
            showSimMsg("simProposalMsg", err.message || "执行止盈减半失败", true);
          } finally {
            btn.disabled = false;
          }
        });
      });
      sellEl.querySelectorAll(".sim-fill-sell").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sp = sells[Number(btn.dataset.idx)];
          if (!sp) return;
          openSimTradePrefill({
            side: "sell",
            thscode: sp.thscode,
            name: sp.name,
            price: sp.price,
            shares: sp.available_shares || sp.held_shares,
            reason: sp.reason,
          });
        });
      });

      const buys = data.buy_proposals || [];
      if (!buys.length) {
        const emptyHint = data.picks_status === "ready"
          ? "暂无新的开仓候选。已持仓标的不会重复列出。"
          : (data.picks_message || "等待完整选股结果。");
        buyEl.innerHTML = `<div class="empty-box" style="background:var(--bg-elev);border:1px solid var(--border);border-radius:8px;">${esc(emptyHint)}</div>`;
        return;
      }

      buyEl.innerHTML = buys
        .map((bp, idx) => {
          const evidence = (bp.graph && Array.isArray(bp.graph.evidence)) ? bp.graph.evidence : [];
          const evHtml = evidence.length
            ? `<details class="sim-evidence-details"><summary>查看策略图谱依据（覆盖 ${(bp.graph && bp.graph.books) || 0} 册书，${evidence.length} 条定位）</summary><ul class="evidence-book-list" style="margin-top:6px;">${evidence.map((e) => `<li><span class="evidence-book-meta">${esc(e.book || "")} ${esc(e.locator || "")}</span>：${esc(e.point || "")}</li>`).join("")}</ul></details>`
            : "";
          return `
            <article class="sim-proposal-card">
              <div class="sim-proposal-head">
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                  <strong class="link-code" data-sim-open="${esc(bp.thscode)}" data-sim-name="${esc(bp.name)}">${esc(bp.name)}</strong>
                  <span class="stock-code num">${esc(bp.thscode)}</span>
                  <span class="badge ${bp.strategy === "breakout" ? "pick-ready" : "source-tag"}">${esc(bp.strategy_label)}</span>
                  <span class="badge num">评分 ${fmtNum(bp.score, 1)}</span>
                </div>
                <div class="num" style="font-weight:700;">${bp.price_source === "live" ? "现价" : "收盘参考"} ${fmtPrice(bp.price, bp.thscode)} 元</div>
              </div>
              <div class="sim-kv-row">
                <div class="sim-kv-box"><div class="k">建议股数 / 仓位</div><div class="num">${bp.affordable ? `${bp.suggested_shares} 股（约 ${fmtNum(bp.position_pct || 0, 1)}% 仓）` : "仅观察"}</div></div>
                <div class="sim-kv-box"><div class="k">预估资金（含佣金）</div><div class="num">${bp.affordable ? fmtNum(bp.estimated_total, 2) + " 元" : "--"}</div></div>
                <div class="sim-kv-box"><div class="k">建议止损位</div><div class="num" style="color:var(--up);">${fmtPrice(bp.stop_price, bp.thscode)} 元</div></div>
                <div class="sim-kv-box"><div class="k">参考止盈位 (2:1)</div><div class="num" style="color:var(--down);">${fmtPrice(bp.target_price, bp.thscode)} 元</div></div>
              </div>
              <div style="font-size:12px;color:var(--text-dim);line-height:1.55;margin-bottom:6px;">
                <div><strong>条件买点：</strong>${fmtPrice(bp.entry_trigger, bp.thscode)} 元 · ${esc(bp.sizing_note || "")}</div>
                <div><strong>策略理由：</strong>${esc(bp.reason || "")}</div>
                ${bp.model_note ? `<div><strong>AI 观察提示：</strong>${esc(bp.model_note)}</div>` : ""}
              </div>
              ${evHtml}
              <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;">
                <button class="btn sm primary sim-exec-buy" data-idx="${idx}" type="button" ${bp.affordable ? "" : "disabled"}>
                  ${bp.affordable ? `一键模拟买入 ${bp.suggested_shares} 股` : "暂不模拟买入"}
                </button>
                <button class="btn sm sim-fill-buy" data-idx="${idx}" type="button" ${bp.affordable ? "" : "disabled"}>填入右侧微调</button>
              </div>
            </article>
          `;
        })
        .join("");

      buyEl.querySelectorAll("[data-sim-open]").forEach((el) => {
        el.addEventListener("click", () => openStock(el.dataset.simOpen, el.dataset.simName));
      });
      buyEl.querySelectorAll(".sim-exec-buy").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const bp = buys[Number(btn.dataset.idx)];
          if (!bp || !bp.affordable) return;
          btn.disabled = true;
          try {
            const res = await apiPostJson("/api/sim/trade", {
              side: "buy",
              thscode: bp.thscode,
              name: bp.name,
              shares: bp.suggested_shares,
              price: bp.price,
              stop_price: bp.stop_price,
              target_price: bp.target_price,
              source: "ai",
              strategy: bp.strategy, review_id: bp.review_id,
              reason: `AI ${bp.strategy_label}方案建仓`,
            });
            renderSimPortfolio(res.portfolio);
            showSimMsg("simProposalMsg", `已完成 AI 模拟建仓：${bp.name} ${bp.suggested_shares} 股 @ ${bp.price}`);
            loadSimProposals(false);
          } catch (err) {
            showSimMsg("simProposalMsg", err.message || "执行模拟建仓失败", true);
          } finally {
            btn.disabled = false;
          }
        });
      });
      buyEl.querySelectorAll(".sim-fill-buy").forEach((btn) => {
        btn.addEventListener("click", () => {
          const bp = buys[Number(btn.dataset.idx)];
          if (!bp || !bp.affordable || !bp.suggested_shares) return;
          openSimTradePrefill({
            side: "buy",
            thscode: bp.thscode,
            name: bp.name,
            price: bp.price,
            shares: bp.suggested_shares,
            strategy: bp.strategy, review_id: bp.review_id,
            stop_price: bp.stop_price,
            target_price: bp.target_price,
            reason: `AI ${bp.strategy_label}方案`,
          });
        });
      });
    }

    async function loadSimProposals(refresh = false) {
      try {
        const data = await apiGet(`/api/sim/proposals${refresh ? "?refresh=1" : ""}`);
        renderSimProposals(data);
      } catch (err) {
        showSimMsg("simProposalMsg", err.message || "加载 AI 选股方案失败", true);
      }
    }

    function renderSimPerfPlaceholder(text) {
      const bodyEl = document.getElementById("simPerfBody");
      const metaEl = document.getElementById("simPerfMeta");
      if (metaEl) metaEl.textContent = "样本: --";
      if (bodyEl) bodyEl.innerHTML = `<div class="brand-sub">${esc(text)}</div>`;
    }

    function fmtMetricVal(val, suffix = "", digits = 2, signed = false) {
      if (val === null || val === undefined || val === "") return "--";
      const n = Number(val);
      if (!Number.isFinite(n)) return "--";
      const pfx = signed && n > 0 ? "+" : "";
      return `${pfx}${n.toFixed(digits)}${suffix}`;
    }

    function renderSimPerformance(data) {
      const bodyEl = document.getElementById("simPerfBody");
      const metaEl = document.getElementById("simPerfMeta");
      if (!bodyEl) return;
      if (!data || typeof data !== "object") {
        renderSimPerfPlaceholder("暂无绩效数据");
        return;
      }
      const pts = Number(data.points_count ?? 0);
      if (metaEl) {
        metaEl.textContent = Number.isFinite(pts) && pts > 0 ? `样本: ${pts} 日` : "样本: --";
      }

      const sharpeCls = colorClass(data.sharpe);
      const sortinoCls = colorClass(data.sortino);
      const calmarCls = colorClass(data.calmar);
      const ddVal = data.max_drawdown_pct;
      const ddSub = data.max_dd_recovery_days !== null && data.max_dd_recovery_days !== undefined
        ? `恢复天数 ${data.max_dd_recovery_days} 天`
        : "尚未恢复或无回撤";
      const winRateText = fmtMetricVal(data.win_rate_pct, "%", 1, false);
      const pfText = fmtMetricVal(data.profit_factor, "", 2, false);
      const excessCls = colorClass(data.excess_return_pct);
      const benchSub = `策略 ${fmtMetricVal(data.total_return_pct, "%", 2, true)} · 沪深300 ${fmtMetricVal(data.benchmark_return_pct, "%", 2, true)}`;
      const annRetSub = data.annual_return_pct !== null && data.annual_return_pct !== undefined
        ? `年化收益 ${fmtMetricVal(data.annual_return_pct, "%", 2, true)}`
        : "样本累积中";

      const months = Array.isArray(data.monthly_returns) ? data.monthly_returns : [];
      const monthsHtml = months.length
        ? `<div class="sim-perf-months">${months.slice(-12).map((m) => {
            const cls = colorClass(m.pct);
            return `<span class="sim-perf-month-chip num">${esc(m.month || "--")} <strong class="${cls}">${fmtMetricVal(m.pct, "%", 2, true)}</strong></span>`;
          }).join("")}</div>`
        : "";
      const noteHtml = data.note
        ? `<div class="brand-sub" style="margin-top:8px;">${esc(data.note)}</div>`
        : "";

      bodyEl.innerHTML = `
        <div class="sim-perf-grid">
          <div class="metric-box">
            <div class="metric-label">夏普比率</div>
            <div class="metric-val num ${sharpeCls}">${fmtMetricVal(data.sharpe, "", 2, false)}</div>
            <div class="brand-sub num">${annRetSub}</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">索提诺比率</div>
            <div class="metric-val num ${sortinoCls}">${fmtMetricVal(data.sortino, "", 2, false)}</div>
            <div class="brand-sub">下行波动调整收益</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">年化波动率</div>
            <div class="metric-val num">${fmtMetricVal(data.annual_volatility_pct, "%", 2, false)}</div>
            <div class="brand-sub">按日收益率年化</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">卡玛比率</div>
            <div class="metric-val num ${calmarCls}">${fmtMetricVal(data.calmar, "", 2, false)}</div>
            <div class="brand-sub">年化收益 / 最大回撤</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">胜率 / 盈亏比</div>
            <div class="metric-val num">${winRateText} / ${pfText}</div>
            <div class="brand-sub">基于已平仓交易</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">最大回撤</div>
            <div class="metric-val num ${ddVal ? colorClass(-Math.abs(Number(ddVal))) : "flat"}">${fmtMetricVal(ddVal, "%", 2, false)}</div>
            <div class="brand-sub num">${esc(ddSub)}</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">沪深300超额收益</div>
            <div class="metric-val num ${excessCls}">${fmtMetricVal(data.excess_return_pct, "%", 2, true)}</div>
            <div class="brand-sub num">${esc(benchSub)}</div>
          </div>
        </div>
        ${monthsHtml}
        ${noteHtml}
      `;
    }

    async function loadSimPerformance(refresh = false) {
      if (REVIEW_MODE) return;
      try {
        const res = await fetch(`/api/sim/performance${refresh ? "?refresh=1" : ""}`);
        if (res.status === 404) {
          renderSimPerfPlaceholder("等待后端接口就绪");
          return;
        }
        const body = await res.json().catch(() => null);
        if (!res.ok || (body && body.ok === false)) {
          renderSimPerfPlaceholder((body && body.error) || `绩效接口异常 (HTTP ${res.status})`);
          return;
        }
        const payload = body && Object.prototype.hasOwnProperty.call(body, "data") ? body.data : body;
        renderSimPerformance(payload);
      } catch {
        renderSimPerfPlaceholder("等待后端接口就绪");
      }
    }

    async function loadSimView(refresh = false, opts = {}) {
      if (REVIEW_MODE) return;
      const silent = Boolean(opts && opts.silent) && Boolean(state.simPortfolio);
      if (!silent) document.getElementById("simError").innerHTML = "";
      try {
        if (silent && state.simProposals) {
          const accountRes = await apiGet(`/api/sim/account${refresh ? "?refresh=1" : ""}`, { silent: true });
          state.loadedTabs.add("sim");
          renderSimPortfolio(accountRes);
          return;
        }
        const [accountRes, proposalRes] = await Promise.all([
          apiGet(`/api/sim/account${refresh ? "?refresh=1" : ""}`, { silent }),
          apiGet(`/api/sim/proposals${refresh ? "?refresh=1" : ""}`, { silent }),
        ]);
        state.loadedTabs.add("sim");
        if (silent) document.getElementById("simError").innerHTML = "";
        renderSimPortfolio(accountRes);
        renderSimProposals(proposalRes);
        loadSimPerformance();
      } catch (err) {
        if (!silent) document.getElementById("simError").innerHTML = `<div class="error-box">加载模拟仓失败：${esc(err.message)}</div>`;
      }
    }

    async function runSimHrpCheck() {
      if (REVIEW_MODE) return;
      const btn = document.getElementById("simHrpBtn");
      const box = document.getElementById("simHrpResult");
      if (!box) return;
      const positions = (state.simPortfolio && Array.isArray(state.simPortfolio.positions))
        ? state.simPortfolio.positions
        : [];
      if (!positions.length) {
        box.hidden = false;
        box.innerHTML = `<div class="empty-box" style="padding:10px;">当前模拟仓空仓，暂无持仓可做 HRP 仓位体检。</div>`;
        return;
      }
      const codes = positions.map((p) => String(p.thscode || "").trim()).filter(Boolean);
      const names = {};
      const prices = {};
      const actualMap = {};
      let heldTotal = 0;
      for (const p of positions) {
        const c = String(p.thscode || "").trim();
        if (!c) continue;
        names[c] = String(p.name || c).trim();
        const px = Number(p.last_price || p.avg_cost);
        if (Number.isFinite(px) && px > 0) prices[c] = px;
        const mv = Number(p.market_value || 0);
        if (Number.isFinite(mv) && mv > 0) heldTotal += mv;
        actualMap[c] = mv;
      }
      const equity = Number(state.simPortfolio?.summary?.total_equity || 0);
      const budget = heldTotal > 0 ? heldTotal : (equity > 0 ? equity : 100000);
      if (btn) {
        btn.disabled = true;
        btn.textContent = "体检中...";
      }
      box.hidden = false;
      box.innerHTML = `<div class="brand-sub">正在计算当前模拟持仓的 HRP 目标权重与降波空间...</div>`;
      try {
        const res = await privateApiPostJson("/api/portfolio/optimize", {
          codes,
          names,
          prices,
          total_budget: Math.round(budget * 100) / 100,
          max_weight: codes.length <= 4 ? 0.5 : 0.35,
        });
        const allocs = Array.isArray(res?.allocations) ? res.allocations : [];
        const volRed = Number(res?.vol_reduction_pct);
        const rowsHtml = allocs.map((a) => {
          const c = String(a.thscode || "");
          const actPct = heldTotal > 0 ? (Number(actualMap[c] || 0) / heldTotal) * 100 : 0;
          const tgtPct = Number(a.weight_pct || 0);
          const diff = actPct - tgtPct;
          const cls = diff > 5 ? "hrp-diff-over" : diff < -5 ? "hrp-diff-under" : "hrp-diff-ok";
          const advice = diff > 5 ? "偏重 / 留意降仓" : diff < -5 ? "偏轻 / 可适度补" : "均衡";
          return `<tr>
            <td><strong>${esc(names[c] || c)}</strong> <span class="stock-code num">${esc(c)}</span></td>
            <td class="num">${actPct.toFixed(1)}%</td>
            <td class="num"><strong>${tgtPct.toFixed(1)}%</strong></td>
            <td class="num ${cls}">${diff > 0 ? "+" : ""}${diff.toFixed(1)}%</td>
            <td class="num">${fmtHrpNum(a.annualized_vol_pct, 1)}%</td>
            <td><span class="${cls}">${advice}</span></td>
          </tr>`;
        }).join("") || `<tr><td colspan="6" class="brand-sub">未返回体检结果</td></tr>`;
        box.innerHTML = `
          <div class="hrp-panel-head">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <strong>HRP 仓位健康体检（按当前持仓市值对比）</strong>
              <span class="badge pick-ready">${esc(res?.engine || "numpy-hrp")}</span>
              <span class="brand-sub">基准市值 ${fmtNum(budget, 0)} 元</span>
            </div>
            <button id="simHrpCloseBtn" class="btn sm" type="button">收起</button>
          </div>
          <div class="hrp-kpi-row num">
            <span class="hrp-kpi-chip">HRP 组合波动 <strong>${fmtHrpNum(res?.portfolio_vol_pct, 2)}%</strong></span>
            <span class="hrp-kpi-chip">等权参考波动 <strong>${fmtHrpNum(res?.equal_weight_vol_pct, 2)}%</strong></span>
            <span class="hrp-kpi-chip">潜在降波 <strong class="${Number.isFinite(volRed) && volRed > 0 ? "hrp-diff-under" : ""}">${Number.isFinite(volRed) ? (volRed > 0 ? "-" : "") + Math.abs(volRed).toFixed(2) + "%" : "--"}</strong></span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>持仓标的</th>
                  <th>实际权重</th>
                  <th>HRP 目标权重</th>
                  <th>偏离度</th>
                  <th>年化波动率</th>
                  <th>诊断建议</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
          ${res?.note ? `<div class="hrp-note">${esc(res.note)}</div>` : ""}
        `;
        document.getElementById("simHrpCloseBtn")?.addEventListener("click", () => {
          box.hidden = true;
        });
      } catch (err) {
        box.innerHTML = `<div class="error-box">HRP 仓位体检失败：${esc((err && err.message) || err)}</div>`;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "HRP 仓位体检";
        }
      }
    }

    document.getElementById("simHrpBtn")?.addEventListener("click", runSimHrpCheck);
    document.getElementById("simPerfRefreshBtn")?.addEventListener("click", () => loadSimPerformance(true));
    document.getElementById("simRefreshProposalsBtn").addEventListener("click", () => loadSimProposals(true));
    document.getElementById("simSideBuyBtn").addEventListener("click", () => setSimSide("buy"));
    document.getElementById("simSideSellBtn").addEventListener("click", () => setSimSide("sell"));
    document.getElementById("simPriceInput").addEventListener("input", updateSimFeeEstimate);
    document.getElementById("simSharesInput").addEventListener("input", updateSimFeeEstimate);

    document.getElementById("simFetchPriceBtn").addEventListener("click", async () => {
      const code = normalizeSingleCode(document.getElementById("simSearchInput").value);
      if (!code) {
        showSimMsg("simTradeMsg", "请先输入或搜索股票代码", true);
        return;
      }
      try {
        const res = await apiGet(`/api/watchlist?thscodes=${encodeURIComponent(code)}&refresh=1`);
        const item = (res.item || [])[0];
        const name = (res.names || {})[code] || (item && item.name) || "";
        const px = item && (item.last_price || item.latest_price || item.close_price || item.price || item.nav);
        if (name) document.getElementById("simNameInput").value = name;
        if (px) {
          document.getElementById("simPriceInput").value = px;
          updateSimFeeEstimate();
          showSimMsg("simTradeMsg", `已获取 ${name || code} 最新价 ${px} 元`);
        } else {
          showSimMsg("simTradeMsg", "暂未获取到最新价，可手动填写价格", true);
        }
      } catch (err) {
        showSimMsg("simTradeMsg", err.message || "获取现价失败", true);
      }
    });

    document.querySelectorAll(".sim-qty-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const frac = Number(btn.dataset.frac);
        if (state.simSide === "buy") {
          const cash = Number((state.simPortfolio && state.simPortfolio.summary && state.simPortfolio.summary.cash) || 0);
          const px = Number(document.getElementById("simPriceInput").value);
          if (!(cash > 0) || !(px > 0)) {
            showSimMsg("simTradeMsg", "请先填写或获取成交价再按仓位计算股数", true);
            return;
          }
          const budget = cash * frac * 0.999;
          const lots = Math.floor(budget / (px * 100));
          document.getElementById("simSharesInput").value = Math.max(100, lots * 100);
        } else {
          const code = normalizeSingleCode(document.getElementById("simSearchInput").value);
          const held = ((state.simPortfolio && state.simPortfolio.positions) || []).find((p) => p.thscode === code);
          if (!held || held.available_shares <= 0) {
            showSimMsg("simTradeMsg", "当前没有可卖出的持仓股数（或受 T+1 限制）", true);
            return;
          }
          if (frac >= 1) {
            document.getElementById("simSharesInput").value = held.available_shares;
          } else {
            const qty = Math.max(100, Math.floor((held.available_shares * frac) / 100) * 100);
            document.getElementById("simSharesInput").value = Math.min(held.available_shares, qty);
          }
        }
        updateSimFeeEstimate();
      });
    });

    const simSearchInput = document.getElementById("simSearchInput");
    const simSearchDropdown = document.getElementById("simSearchDropdown");
    simSearchInput.addEventListener("input", () => {
      state.simRef = null;
      clearTimeout(state.simSearchTimer);
      const q = simSearchInput.value.trim();
      if (!q) {
        simSearchDropdown.classList.remove("open");
        simSearchDropdown.innerHTML = "";
        return;
      }
      state.simSearchTimer = setTimeout(async () => {
        try {
          const data = await apiGet(`/api/search?q=${encodeURIComponent(q)}`);
          const items = data.item || [];
          if (!items.length) {
            simSearchDropdown.classList.remove("open");
            return;
          }
          simSearchDropdown.innerHTML = items
            .map((x) => `
              <div class="search-item" data-code="${esc(x.thscode)}" data-name="${esc(x.name)}">
                <div class="search-item-main">
                  <span class="search-item-name">${esc(x.name)}</span>
                  <span class="search-item-code num">${esc(x.thscode)}</span>
                </div>
              </div>
            `)
            .join("");
          simSearchDropdown.classList.add("open");
          simSearchDropdown.querySelectorAll(".search-item[data-code]").forEach((row) => {
            row.addEventListener("click", () => {
              simSearchInput.value = row.dataset.code;
              document.getElementById("simNameInput").value = row.dataset.name;
              simSearchDropdown.classList.remove("open");
              document.getElementById("simFetchPriceBtn").click();
            });
          });
        } catch {
          simSearchDropdown.classList.remove("open");
        }
      }, 260);
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".sim-search-wrap")) {
        simSearchDropdown.classList.remove("open");
      }
    });

    document.getElementById("simTradeForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      showSimMsg("simTradeMsg", "");
      const code = normalizeSingleCode(document.getElementById("simSearchInput").value);
      const shares = Number(document.getElementById("simSharesInput").value);
      const rawPrice = document.getElementById("simPriceInput").value.trim();
      const rawStop = document.getElementById("simStopInput").value.trim();
      const rawTarget = document.getElementById("simTargetInput").value.trim();
      const name = document.getElementById("simNameInput").value.trim();
      const reason = document.getElementById("simReasonInput").value.trim();

      if (!code) {
        showSimMsg("simTradeMsg", "请输入合法的股票代码", true);
        return;
      }
      if (!Number.isInteger(shares) || shares <= 0) {
        showSimMsg("simTradeMsg", "股数必须为正整数", true);
        return;
      }

      const btn = document.getElementById("simSubmitBtn");
      btn.disabled = true;
      try {
        const res = await apiPostJson("/api/sim/trade", {
          side: state.simSide,
          thscode: code,
          name,
          shares,
          price: rawPrice ? Number(rawPrice) : null,
          stop_price: rawStop ? Number(rawStop) : null,
          target_price: rawTarget ? Number(rawTarget) : null,
          source: "manual",
          ...(state.simSide === "buy" && state.simRef?.code === code ?
            {review_id:state.simRef.review_id, strategy:state.simRef.strategy} : {}),
          reason: reason || (state.simSide === "buy" ? "手动模拟买入" : "手动模拟卖出"),
        });
        renderSimPortfolio(res.portfolio);
        state.simRef = null;
        const tr = res.trade;
        showSimMsg(
          "simTradeMsg",
          `模拟${tr.side === "buy" ? "买入" : "卖出"}成交：${tr.name} ${tr.shares} 股 @ ${tr.price} 元（费用 ${tr.total_fee} 元）`
        );
        loadSimProposals(false);
      } catch (err) {
        showSimMsg("simTradeMsg", err.message || "模拟下单失败", true);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("simResetBtn").addEventListener("click", async () => {
      const cashVal = Number(document.getElementById("simResetCashInput").value);
      if (!(cashVal >= 10000)) {
        showSimMsg("simTradeMsg", "初始资金至少为 10000 元", true);
        return;
      }
      if (!window.confirm(`确定重置模拟仓账户？将清空当前持仓与流水，保留复盘记录，并将初始资金设为 ${cashVal} 元。`)) {
        return;
      }
      try {
        const res = await apiPostJson("/api/sim/reset", { initial_cash: cashVal });
        renderSimPortfolio(res.portfolio);
        showSimMsg("simTradeMsg", `模拟仓已重置，初始资金 ${cashVal} 元`);
        loadSimProposals(false);
      } catch (err) {
        showSimMsg("simTradeMsg", err.message || "重置失败", true);
      }
    });

    // ---------- 复盘中心 ----------
    const REVIEW_BT_YEARS_LABELS = { "0": "近20信号日", "3": "近3年", "5": "近5年" };
    const REVIEW_BT_STRATEGY_LABELS = { all: "综合", breakout: "突破", pullback: "回踩" };
    let reviewBacktestTimer = null;
    let reviewBacktestSeq = 0;
    let reviewBacktestAbortController = null;
    let reviewBacktestInFlightKey = null;

    let reviewAiTimer = null;
    let reviewAiSeq = 0;
    let reviewAiAbortController = null;
    let reviewAiInFlight = false;

    let reviewRollingTimer = null;
    let reviewRollingSeq = 0;
    let reviewRollingAbortController = null;
    let reviewRollingInFlight = false;

    function getReviewBtKey(years = state.reviewBtYears, strategy = state.reviewBtStrategy) {
      return `${String(years)}:${String(strategy)}`;
    }

    function stopReviewBacktestPolling(abortInFlight = false) {
      if (reviewBacktestTimer) {
        clearTimeout(reviewBacktestTimer);
        reviewBacktestTimer = null;
      }
      if (abortInFlight) {
        reviewBacktestInFlightKey = null;
        const btn = document.getElementById("reviewBtRunBtn");
        if (btn) {
          btn.disabled = false;
          btn.textContent = "运行历史回测";
        }
      }
      if (abortInFlight && reviewBacktestAbortController) {
        try {
          reviewBacktestAbortController.abort();
        } catch {}
        reviewBacktestAbortController = null;
      }
    }

    function stopReviewAiPolling(abortInFlight = false) {
      if (reviewAiTimer) {
        clearTimeout(reviewAiTimer);
        reviewAiTimer = null;
      }
      if (abortInFlight) {
        reviewAiInFlight = false;
        const btn = document.getElementById("reviewAiRefreshBtn");
        if (btn) {
          btn.disabled = false;
          btn.textContent = "重新生成 AI 复盘";
        }
      }
      if (abortInFlight && reviewAiAbortController) {
        try {
          reviewAiAbortController.abort();
        } catch {}
        reviewAiAbortController = null;
      }
    }

    function stopReviewRollingPolling(abortInFlight = false) {
      if (reviewRollingTimer) {
        clearTimeout(reviewRollingTimer);
        reviewRollingTimer = null;
      }
      if (abortInFlight) {
        reviewRollingInFlight = false;
        const btn = document.getElementById("reviewRollingRefreshBtn");
        if (btn) {
          btn.disabled = false;
          btn.textContent = "刷新验证";
        }
      }
      if (abortInFlight && reviewRollingAbortController) {
        try {
          reviewRollingAbortController.abort();
        } catch {}
        reviewRollingAbortController = null;
      }
    }

    function isValidReviewNum(v) {
      return v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
    }

    function fmtReviewPct(v, emptyText = "--", showPlus = true) {
      if (!isValidReviewNum(v)) return emptyText;
      const n = Number(v);
      return `${showPlus && n > 0 ? "+" : ""}${n.toFixed(2)}%`;
    }

    function fmtReviewPrice(v, code = "") {
      if (!isValidReviewNum(v)) return "--";
      return fmtPrice(Number(v), code);
    }

    function fmtReviewTime(v) {
      if (v === null || v === undefined || v === "") return "--";
      if (typeof v === "number" || (/^\d{10,13}$/.test(String(v).trim()))) {
        const ms = String(v).trim().length === 10 ? Number(v) * 1000 : Number(v);
        return fmtTs(ms);
      }
      const s = String(v).trim().replace("T", " ");
      return s.length > 19 ? s.slice(0, 19) : s;
    }

    function getReviewStatusCls(status) {
      const s = String(status || "");
      if (/止盈|盈利|达标|完成|成功|ready/i.test(s)) return "pick-ready";
      if (/止损|亏损|失效|放弃|失败|error/i.test(s)) return "risk-stop";
      if (/跟踪|持有|等待|触发|观察|运行|running/i.test(s)) return "pick-running";
      return "source-tag";
    }

    function getReviewKindLabel(kind) {
      const k = String(kind || "").trim();
      const map = {
        note: "反思心得",
        reflection: "反思心得",
        review_note: "反思心得",
        pick: "推荐生成",
        buy: "买入",
        sell: "卖出",
        sim_buy: "模拟买入",
        sim_sell: "模拟卖出",
        stop: "触发止损",
        target: "触发止盈",
        trigger: "触发买点",
        exit: "平仓退出",
        cancel: "放弃/取消",
      };
      return map[k.toLowerCase()] || k || "事件";
    }

    async function reviewApiGet(url, signal) {
      if (REVIEW_MODE) {
        throw new Error("只读模式下不可访问私人复盘接口");
      }
      const pill = document.getElementById("statusPill");
      pill.textContent = "加载复盘...";
      try {
        const res = await fetch(url, {
          headers: { "X-Dashboard-View": "private" },
          cache: "no-store",
          signal,
        });
        const body = await res.json();
        if (!res.ok || !body.ok) {
          throw new Error(body.error || `HTTP ${res.status}`);
        }
        pill.textContent = `已同步 ${body.fetched_at ? String(body.fetched_at).slice(11, 19) : ""}`;
        return { data: body.data || {}, fetchedAt: body.fetched_at || null };
      } catch (err) {
        if (!err || err.name !== "AbortError") {
          pill.textContent = "请求异常";
        }
        throw err;
      }
    }

    async function reviewApiPost(url, payload) {
      const pill = document.getElementById("statusPill");
      pill.textContent = "提交复盘笔记...";
      try {
        const res = await fetch(url, {
          method: "POST",
          headers: {
            "X-Dashboard-View": "private",
            "Content-Type": "application/json",
          },
          body: JSON.stringify(payload),
        });
        const body = await res.json();
        if (!res.ok || !body.ok) {
          throw new Error(body.error || `HTTP ${res.status}`);
        }
        pill.textContent = `已同步 ${body.fetched_at ? String(body.fetched_at).slice(11, 19) : ""}`;
        return { data: body.data || {}, fetchedAt: body.fetched_at || null };
      } catch (err) {
        pill.textContent = "请求异常";
        throw err;
      }
    }

    function showReviewGlobalMsg(text, isError = false) {
      const el = document.getElementById("reviewGlobalMsg");
      if (!el) return;
      if (!text) {
        el.style.display = "none";
        el.textContent = "";
        return;
      }
      el.style.display = "block";
      el.style.borderColor = isError ? "rgba(239, 68, 68, 0.55)" : "var(--accent-border)";
      el.style.color = isError ? "#fca5a5" : "var(--text)";
      el.textContent = text;
    }

    function buildReviewNoteFormHtml(refId, labelText) {
      const isOpen = state.reviewOpenNoteRef === refId;
      if (!isOpen) return "";
      return `
        <form class="review-note-form" data-note-ref="${esc(refId)}">
          <div style="font-size:12px;color:var(--text-dim);margin-bottom:5px;">为「${esc(labelText)}」添加反思/心得（1-800 字）：</div>
          <textarea class="review-note-textarea" maxlength="800" placeholder="记录当时的判断偏差、纪律执行情况或改进点..."></textarea>
          <div class="review-note-footer">
            <span class="review-note-counter num">0 / 800</span>
            <div style="display:flex;gap:6px;align-items:center;">
              <span class="review-note-err" style="color:#fca5a5;"></span>
              <button class="btn sm review-note-cancel" type="button">取消</button>
              <button class="btn sm primary review-note-submit" type="submit">保存反思</button>
            </div>
          </div>
        </form>
      `;
    }

    function bindReviewNoteForms(container) {
      if (!container) return;
      container.querySelectorAll(".review-note-toggle").forEach((btn) => {
        btn.addEventListener("click", () => {
          const refId = btn.dataset.ref || "";
          state.reviewOpenNoteRef = state.reviewOpenNoteRef === refId ? null : refId;
          renderReviewTracking();
          renderReviewEvents();
        });
      });
      container.querySelectorAll(".review-note-form").forEach((form) => {
        const textarea = form.querySelector(".review-note-textarea");
        const counter = form.querySelector(".review-note-counter");
        const errEl = form.querySelector(".review-note-err");
        const submitBtn = form.querySelector(".review-note-submit");
        const cancelBtn = form.querySelector(".review-note-cancel");
        const refId = form.dataset.noteRef || "";

        if (textarea && counter) {
          textarea.addEventListener("input", () => {
            counter.textContent = `${textarea.value.trim().length} / 800`;
          });
          textarea.focus();
        }
        if (cancelBtn) {
          cancelBtn.addEventListener("click", () => {
            state.reviewOpenNoteRef = null;
            renderReviewTracking();
            renderReviewEvents();
          });
        }
        form.addEventListener("submit", async (e) => {
          e.preventDefault();
          if (REVIEW_MODE) return;
          const reason = textarea ? textarea.value.trim() : "";
          if (reason.length < 1 || reason.length > 800) {
            if (errEl) errEl.textContent = "请填写 1 至 800 字的反思/心得";
            return;
          }
          if (!refId) {
            if (errEl) errEl.textContent = "缺少关联记录 ID";
            return;
          }
          if (errEl) errEl.textContent = "";
          if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.textContent = "保存中...";
          }
          try {
            await reviewApiPost("/api/review/note", { ref: refId, reason });
            state.reviewOpenNoteRef = null;
            showReviewGlobalMsg("反思/心得已保存，正在刷新复盘数据...");
            await loadReviewCenter(true);
            showReviewGlobalMsg("反思/心得已保存并同步最新复盘记录。");
            setTimeout(() => showReviewGlobalMsg(""), 3000);
          } catch (err) {
            if (errEl) errEl.textContent = err && err.message ? err.message : "保存失败";
            if (submitBtn) {
              submitBtn.disabled = false;
              submitBtn.textContent = "保存反思";
            }
          }
        });
      });
    }

    function renderReviewItemEvidenceHtml(item) {
      if (!item || typeof item !== "object") {
        return `<div class="brand-sub">暂无原始推荐依据</div>`;
      }
      const parts = [];
      if (item.reason) {
        parts.push(`<div><strong>推荐理由：</strong>${esc(item.reason)}</div>`);
      }
      const timingBits = [];
      if (item.timing) timingBits.push(`介入时机：${esc(item.timing)}`);
      if (item.invalidation) timingBits.push(`放弃条件：${esc(item.invalidation)}`);
      if (timingBits.length) {
        parts.push(`<div>${timingBits.join(" · ")}</div>`);
      }

      const bd = item.score_breakdown && typeof item.score_breakdown === "object" ? item.score_breakdown : null;
      const peStr = isValidReviewNum(item.pe_ttm) ? `PE(TTM) ${Number(item.pe_ttm).toFixed(1)}` : "";
      const pbStr = isValidReviewNum(item.pb_mrq) ? `PB ${Number(item.pb_mrq).toFixed(2)}` : "";
      const valText = [peStr, pbStr].filter(Boolean).join(" / ");
      if (bd || valText) {
        const bdItems = [];
        if (bd) {
          if (isValidReviewNum(bd.tech)) bdItems.push(`量价 ${Number(bd.tech).toFixed(1)}`);
          if (isValidReviewNum(bd.sector_bonus)) bdItems.push(`板块 ${Number(bd.sector_bonus).toFixed(1)}`);
          if (isValidReviewNum(bd.valuation_bonus)) bdItems.push(`估值 ${Number(bd.valuation_bonus).toFixed(1)}`);
          if (isValidReviewNum(bd.heat_bonus)) bdItems.push(`热榜 ${Number(bd.heat_bonus).toFixed(1)}`);
        }
        if (valText) bdItems.push(valText);
        if (bdItems.length) {
          parts.push(`<div class="num"><strong>评分与估值：</strong>${esc(bdItems.join(" · "))}</div>`);
        }
      }

      const modelName = item.model || item.model_name || item.llm_model || "";
      const modelNote = typeof item.model_note === "string" ? item.model_note.trim() : "";
      if (modelName || modelNote) {
        parts.push(
          `<div><strong>模型依据${modelName ? `（${esc(modelName)}）` : ""}：</strong>${esc(modelNote || "已记录模型标识")}</div>`
        );
      } else {
        parts.push(`<div style="color:var(--text-dim);"><strong>模型依据：</strong>规则与多维数据生成（无大模型解读）</div>`);
      }

      const graph = item.graph && typeof item.graph === "object" ? item.graph : null;
      const graphEvidence = graph && Array.isArray(graph.evidence)
        ? graph.evidence.filter((e) => e && typeof e === "object")
        : (Array.isArray(item.evidence) ? item.evidence.filter((e) => e && typeof e === "object") : []);
      const booksMeta = [];
      if (graph && graph.mode) booksMeta.push(`检索模式：${graph.mode}`);
      if (graph && Number.isInteger(graph.books)) booksMeta.push(`覆盖 ${graph.books} 册`);
      if (Array.isArray(item.books) && item.books.length) {
        booksMeta.push(`书目：${item.books.map((b) => String(b)).join("、")}`);
      }
      if (graphEvidence.length) {
        const lis = graphEvidence
          .map((ev) => {
            const book = ev.book ? String(ev.book) : "未知书目";
            const loc = ev.locator ? ` ${String(ev.locator)}` : "";
            const pt = ev.point ? `：${String(ev.point)}` : "";
            return `<li><span class="evidence-book-meta">${esc(book + loc)}</span>${esc(pt)}</li>`;
          })
          .join("");
        parts.push(
          `<div><strong>书目出处${booksMeta.length ? `（${esc(booksMeta.join(" · "))}）` : ""}：</strong><ul class="evidence-book-list" style="margin-top:4px;">${lis}</ul></div>`
        );
      } else if (booksMeta.length) {
        parts.push(`<div><strong>书目出处：</strong>${esc(booksMeta.join(" · "))}</div>`);
      } else {
        parts.push(`<div style="color:var(--text-dim);"><strong>书目出处：</strong>暂无具体书目定位条目</div>`);
      }

      return parts.join("");
    }

    function renderReviewTracking() {
      const summaryEl = document.getElementById("reviewTrackingSummary");
      const listEl = document.getElementById("reviewTrackingList");
      const statusSel = document.getElementById("reviewTrackStatus");
      const stratSel = document.getElementById("reviewTrackStrategy");
      if (!summaryEl || !listEl) return;

      const data = state.reviewData;
      const tracking = Array.isArray(data && data.tracking) ? data.tracking : [];
      const events = Array.isArray(data && data.events) ? data.events : [];

      const notesByRef = new Map();
      for (const ev of events) {
        if (!ev || !ev.ref) continue;
        const key = String(ev.ref);
        if (!notesByRef.has(key)) notesByRef.set(key, []);
        notesByRef.get(key).push(ev);
      }

      const statuses = [...new Set(tracking.map((r) => String((r && r.status) || "").trim()).filter(Boolean))];
      const strategies = [...new Set(tracking.map((r) => String((r && r.item && r.item.strategy) || "").trim()).filter(Boolean))];

      if (statusSel) {
        const prev = state.reviewTrackFilter.status;
        statusSel.innerHTML = `<option value="ALL">全部状态（${tracking.length}）</option>` +
          statuses.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
        statusSel.value = statuses.includes(prev) ? prev : "ALL";
        state.reviewTrackFilter.status = statusSel.value;
      }
      if (stratSel) {
        const prev = state.reviewTrackFilter.strategy;
        stratSel.innerHTML = `<option value="ALL">全部策略</option>` +
          strategies.map((s) => `<option value="${esc(s)}">${esc(getPickStrategyLabel(s).label || s)}</option>`).join("");
        stratSel.value = strategies.includes(prev) ? prev : "ALL";
        state.reviewTrackFilter.strategy = stratSel.value;
      }

      const avgMetric = (getter) => {
        const vals = tracking.map(getter).filter(isValidReviewNum).map(Number);
        if (!vals.length) return null;
        return vals.reduce((a, b) => a + b, 0) / vals.length;
      };
      const avg5 = avgMetric((r) => r && r.returns && (r.returns["5"] ?? r.returns[5]));
      const avg10 = avgMetric((r) => r && r.returns && (r.returns["10"] ?? r.returns[10]));
      const avgMfe = avgMetric((r) => r && r.mfe);

      const q = (state.reviewTrackFilter.q || "").trim().toLowerCase();
      const filtered = tracking.filter((r) => {
        if (!r || typeof r !== "object") return false;
        const item = r.item && typeof r.item === "object" ? r.item : {};
        if (state.reviewTrackFilter.status !== "ALL" && String(r.status || "") !== state.reviewTrackFilter.status) {
          return false;
        }
        if (state.reviewTrackFilter.strategy !== "ALL" && String(item.strategy || "") !== state.reviewTrackFilter.strategy) {
          return false;
        }
        if (q) {
          const hay = [
            r.id, r.status, r.as_of,
            item.code, item.name, item.sector_name, item.strategy, item.reason, item.model_note,
          ].filter(Boolean).join(" ").toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      const trackTimeMs = (r) => {
        const raw = r && r.created_at;
        if (typeof raw === "number" && Number.isFinite(raw)) return raw < 1e12 ? raw * 1000 : raw;
        if (raw !== null && raw !== undefined && String(raw).trim() !== "") {
          const s = String(raw).trim();
          if (/^\d{10,13}$/.test(s)) return s.length === 10 ? Number(s) * 1000 : Number(s);
          const ms = Date.parse(s);
          if (Number.isFinite(ms)) return ms;
        }
        if (r && r.as_of) {
          const ms = Date.parse(String(r.as_of));
          if (Number.isFinite(ms)) return ms;
        }
        return -Infinity;
      };
      filtered.sort((a, b) => {
        const ta = trackTimeMs(a);
        const tb = trackTimeMs(b);
        if (ta !== tb) return tb - ta;
        const sa = String((a && (a.created_at ?? a.as_of)) || "");
        const sb = String((b && (b.created_at ?? b.as_of)) || "");
        if (sa !== sb) return sb.localeCompare(sa);
        const ra = isValidReviewNum(a && a.rank) ? Number(a.rank) : Number.POSITIVE_INFINITY;
        const rb = isValidReviewNum(b && b.rank) ? Number(b.rank) : Number.POSITIVE_INFINITY;
        if (ra !== rb) return ra - rb;
        return 0;
      });

      summaryEl.innerHTML = `
        <div class="review-stat-box"><div class="k">跟踪总数 / 当前筛选</div><div class="v num">${tracking.length} / ${filtered.length}</div></div>
        <div class="review-stat-box"><div class="k">5 日均值（已到期）</div><div class="v num ${avg5 === null ? "flat" : colorClass(avg5)}">${esc(fmtReviewPct(avg5, "--"))}</div></div>
        <div class="review-stat-box"><div class="k">10 日均值（已到期）</div><div class="v num ${avg10 === null ? "flat" : colorClass(avg10)}">${esc(fmtReviewPct(avg10, "--"))}</div></div>
        <div class="review-stat-box"><div class="k">平均最高价涨跌 MFE</div><div class="v num ${avgMfe === null ? "flat" : colorClass(avgMfe)}">${esc(fmtReviewPct(avgMfe, "--"))}</div></div>
      `;

      if (!filtered.length) {
        listEl.innerHTML = `<div class="empty-box">${tracking.length ? "当前筛选条件下没有匹配的推荐跟踪记录。" : "暂无推荐跟踪记录。"}</div>`;
        return;
      }

      listEl.innerHTML = filtered.map((rec) => {
        const item = rec.item && typeof rec.item === "object" ? rec.item : {};
        const code = String(item.code || "").trim();
        const name = String(item.name || code || "--").trim();
        const stratMeta = item.strategy ? getPickStrategyLabel(item.strategy) : null;
        const returns = rec.returns && typeof rec.returns === "object" ? rec.returns : {};
        const r1 = returns["1"] ?? returns[1];
        const r3 = returns["3"] ?? returns[3];
        const r5 = returns["5"] ?? returns[5];
        const r10 = returns["10"] ?? returns[10];
        const mfe = rec.mfe;
        const mae = rec.mae;

        const linkedEvents = notesByRef.get(String(rec.id || "")) || [];

        const retCell = (label, val, missingText) => {
          const has = isValidReviewNum(val);
          const cls = has ? colorClass(val) : "flat";
          const txt = has ? fmtReviewPct(val, missingText) : missingText;
          return `<div class="review-kv-cell"><div class="k">${esc(label)}</div><div class="v num ${cls}">${esc(txt)}</div></div>`;
        };

        const linkedHtml = linkedEvents.length
          ? `<div class="review-linked-notes">
              <div style="font-size:11px;color:var(--text-dim);">关联复盘与反思（${linkedEvents.length} 条）</div>
              ${linkedEvents.map((ev) => `
                <div class="review-linked-note-item">
                  <div style="font-size:11px;color:var(--text-dim);margin-bottom:2px;">
                    <span class="badge source-tag">${esc(getReviewKindLabel(ev.kind))}</span>
                    <span class="num" style="margin-left:6px;">${esc(fmtReviewTime(ev.time))}</span>
                  </div>
                  <div>${esc(ev.reason || "--")}</div>
                </div>
              `).join("")}
            </div>`
          : "";

        return `
          <article class="review-card">
            <div class="review-card-head">
              <div class="review-card-title">
                ${code
                  ? `<span class="link-code review-open-stock" data-code="${esc(code)}" data-name="${esc(name)}" style="font-size:15px;font-weight:700;">${esc(name)} <span class="stock-code num" style="font-weight:400;">${esc(code)}</span></span>`
                  : `<strong style="font-size:15px;">${esc(name)}</strong>`}
                <span class="badge ${getReviewStatusCls(rec.status)}">${esc(rec.status || "未知状态")}</span>
                ${stratMeta ? `<span class="badge ${esc(stratMeta.cls)}">${esc(stratMeta.label)}</span>` : ""}
                ${item.sector_name ? `<span class="badge source-tag">${esc(item.sector_name)}</span>` : ""}
                ${isValidReviewNum(item.score) ? `<span class="badge num">评分 ${esc(Number(item.score).toFixed(1))}</span>` : ""}
              </div>
              <div class="num" style="font-size:12px;color:var(--text-dim);">
                行情日 ${esc(rec.as_of)} · ${esc(rec.timestamp_source || "生成时间")} ${esc(fmtReviewTime(rec.created_at))} · 第 ${esc(rec.rank || "--")} 名
              </div>
            </div>

            <div class="review-meta-line num">
              <span>首日：${esc(rec.first_date || "--")}</span>
              <span>触发日：${esc(rec.trigger_date || "--")}</span>
              <span>退出日：${esc(rec.exit_date || "--")}</span>

            </div>

            <div class="review-plan-grid">
              <div class="review-kv-cell"><div class="k">推荐参考价</div><div class="v num">${esc(fmtReviewPrice(item.price, code))}</div></div>
              <div class="review-kv-cell"><div class="k">条件买点</div><div class="v num">${esc(item.entry !== null && item.entry !== undefined && item.entry !== "" ? String(item.entry) : "--")}</div></div>
              <div class="review-kv-cell"><div class="k">止损位</div><div class="v num up">${esc(item.stop !== null && item.stop !== undefined && item.stop !== "" ? String(item.stop) : "--")}</div></div>
              <div class="review-kv-cell"><div class="k">目标位</div><div class="v num down">${esc(item.target !== null && item.target !== undefined && item.target !== "" ? String(item.target) : "--")}</div></div>
            </div>

            <div class="review-returns-grid">
              ${retCell("1 日收益", r1, "待满期或缺行情")}
              ${retCell("3 日收益", r3, "待满期或缺行情")}
              ${retCell("5 日收益", r5, "待满期或缺行情")}
              ${retCell("10 日收益", r10, "待满期或缺行情")}
              ${retCell("最高价涨跌 MFE", mfe, "--")}
              ${retCell("最低价涨跌 MAE", mae, "--")}
            </div>

            <details class="review-details-box">
              <summary>展开原始依据（推荐理由 / 模型 / 书目出处）</summary>
              <div class="review-details-body">
                ${renderReviewItemEvidenceHtml(item)}
              </div>
            </details>

            ${linkedHtml}

            <div class="review-card-actions">
              ${code ? `<button class="btn sm review-open-stock" data-code="${esc(code)}" data-name="${esc(name)}" type="button">看 K 线</button>` : ""}
              ${rec.id ? `<button class="btn sm review-note-toggle" data-ref="${esc(rec.id)}" type="button">${state.reviewOpenNoteRef === rec.id ? "收起反思框" : "+ 添加反思/心得"}</button>` : ""}
              ${rec.id ? `<span class="stock-code num" style="margin-left:auto;">ID: ${esc(rec.id)}</span>` : ""}
            </div>
            ${rec.id ? buildReviewNoteFormHtml(String(rec.id), `${name}${code ? " " + code : ""}`) : ""}
          </article>
        `;
      }).join("");

      listEl.querySelectorAll(".review-open-stock").forEach((el) => {
        el.addEventListener("click", () => {
          if (el.dataset.code) openStock(el.dataset.code, el.dataset.name || "");
        });
      });
      bindReviewNoteForms(listEl);
    }

    const reviewLabels = {shares:"股数",price:"成交价",gross:"成交额",commission:"佣金",stamp_tax:"印花税",total_fee:"费用",net_amount:"净收支",realized_pnl:"已实现盈亏",source:"来源",strategy:"策略",before:"操作前",after:"操作后",cash_after:"剩余现金",avg_cost:"平均成本",stop_price:"止损",target_price:"目标",note:"备注",buy_date:"买入日",sold_lots:"卖出批次"};
    const exitLabels = {gap_stop:"跳空止损",stop_loss:"止损",take_profit:"止盈",time_exit:"到期退出"};
    function reviewValue(v) {
      if (Array.isArray(v)) return v.map(reviewValue).join(" / ");
      if (v && typeof v === "object") return Object.entries(v).filter(([k])=>k!=="review_id").map(([k,x])=>(reviewLabels[k] || k)+" "+reviewValue(x)).join(" · ");
      return ({ai:"AI 方案",manual:"手动",breakout:"突破",pullback:"回踩"})[v] || String(v ?? "—");
    }
    function renderReviewEvents() {
      const summaryEl = document.getElementById("reviewEventsSummary");
      const listEl = document.getElementById("reviewEventsList");
      const kindSel = document.getElementById("reviewEventKind");
      if (!summaryEl || !listEl) return;

      const data = state.reviewData;
      const events = Array.isArray(data && data.events) ? data.events : [];
      const tracking = Array.isArray(data && data.tracking) ? data.tracking : [];
      const trackingMap = new Map(tracking.filter((t) => t && t.id).map((t) => [String(t.id), t]));
      const childNotesByRef = new Map();
      for (const ev of events) {
        if (!ev || !ev.ref) continue;
        const k = String(ev.ref);
        if (!childNotesByRef.has(k)) childNotesByRef.set(k, []);
        childNotesByRef.get(k).push(ev);
      }

      const kinds = [...new Set(events.map((e) => String((e && e.kind) || "").trim()).filter(Boolean))];
      if (kindSel) {
        const prev = state.reviewEventFilter.kind;
        kindSel.innerHTML = `<option value="ALL">全部类型（${events.length}）</option>` +
          kinds.map((k) => `<option value="${esc(k)}">${esc(getReviewKindLabel(k))}</option>`).join("");
        kindSel.value = kinds.includes(prev) ? prev : "ALL";
        state.reviewEventFilter.kind = kindSel.value;
      }

      const q = (state.reviewEventFilter.q || "").trim().toLowerCase();
      const filtered = events.filter((ev) => {
        if (!ev || typeof ev !== "object") return false;
        if (state.reviewEventFilter.kind !== "ALL" && String(ev.kind || "") !== state.reviewEventFilter.kind) {
          return false;
        }
        if (q) {
          const detailsStr = ev.details && typeof ev.details === "object" ? JSON.stringify(ev.details) : "";
          const hay = [
            ev.id, ev.time, ev.kind, getReviewKindLabel(ev.kind),
            ev.code, ev.name, ev.reason, ev.ref, detailsStr,
          ].filter(Boolean).join(" ").toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      const noteCount = events.filter((e) => e && /note|reflection|反思/i.test(String(e.kind || ""))).length;
      const uniqueCodes = new Set(events.map((e) => String((e && e.code) || "").trim()).filter(Boolean)).size;
      summaryEl.innerHTML = `
        <div class="review-stat-box"><div class="k">事件总数 / 当前筛选</div><div class="v num">${events.length} / ${filtered.length}</div></div>
        <div class="review-stat-box"><div class="k">反思心得条数</div><div class="v num">${noteCount}</div></div>
        <div class="review-stat-box"><div class="k">涉及标的数</div><div class="v num">${uniqueCodes}</div></div>
      `;

      if (!filtered.length) {
        listEl.innerHTML = `<div class="empty-box">${events.length ? "当前筛选条件下没有匹配的操作复盘事件。" : "暂无操作复盘事件。"}</div>`;
        return;
      }

      listEl.innerHTML = filtered.map((ev) => {
        const code = String(ev.code || "").trim();
        const name = String(ev.name || "").trim();
        const titleLabel = name || code || "系统/通用记录";
        const refId = ev.ref ? String(ev.ref) : "";
        const refTrack = refId ? trackingMap.get(refId) : null;
        const refTrackLabel = refTrack && refTrack.item
          ? `${refTrack.item.name || refTrack.item.code || refId}（${fmtReviewTime(refTrack.created_at)}）`
          : refId;
        const detailsObj = ev.details && typeof ev.details === "object" && !Array.isArray(ev.details) ? ev.details : null;
        const detailEntries = detailsObj
          ? Object.entries(detailsObj).filter(([key, val]) => !["review_id","time","id","name","reason","date","side","thscode"].includes(key) && (!Array.isArray(val)||val.length) && val !== null && val !== undefined && val !== "")
          : [];
        const detailsHtml = detailEntries.length
          ? `<div class="review-kv-chips">${detailEntries.map(([k, v]) => {
              const valStr = reviewValue(v);
              return `<span class="review-kv-chip"><strong>${esc(reviewLabels[k] || k)}</strong>：${esc(valStr)}</span>`;
            }).join("")}</div>`
          : "";
        const childNotes = ev.id ? (childNotesByRef.get(String(ev.id)) || []) : [];
        const childHtml = childNotes.length
          ? `<div class="review-linked-notes">
              <div style="font-size:11px;color:var(--text-dim);">追记反思（${childNotes.length} 条）</div>
              ${childNotes.map((cn) => `
                <div class="review-linked-note-item">
                  <div class="num" style="font-size:11px;color:var(--text-dim);margin-bottom:2px;">${esc(fmtReviewTime(cn.time))}</div>
                  <div>${esc(cn.reason || "--")}</div>
                </div>
              `).join("")}
            </div>`
          : "";

        return `
          <article class="review-card">
            <div class="review-card-head">
              <div class="review-card-title">
                <span class="badge ${getReviewStatusCls(ev.kind)}">${esc(getReviewKindLabel(ev.kind))}</span>
                ${code
                  ? `<span class="link-code review-open-stock" data-code="${esc(code)}" data-name="${esc(name || code)}" style="font-weight:700;">${esc(name || code)} <span class="stock-code num" style="font-weight:400;">${esc(code)}</span></span>`
                  : `<strong>${esc(titleLabel)}</strong>`}
                ${refId ? `<span class="badge">关联：${esc(refTrackLabel)}</span>` : ""}
              </div>
              <span class="num" style="font-size:12px;color:var(--text-dim);">${esc(fmtReviewTime(ev.time))}</span>
            </div>

            <div class="review-event-reason">${esc(ev.reason || "暂无说明")}</div>
            ${detailsHtml}
            ${[...new Set([refTrack, ...(detailsObj?.sold_lots || []).map(l=>trackingMap.get(l.review_id))].filter(Boolean))].map(r=>`<details class="review-details-box"><summary>查看当时的推荐依据 · ${esc(fmtReviewTime(r.created_at))}</summary><div class="review-details-body">买点 ${esc(r.item.entry)} · 止损 ${esc(r.item.stop)} · 目标 ${esc(r.item.target)}${renderReviewItemEvidenceHtml(r.item)}</div></details>`).join("")}
            ${detailsObj?.side && !refId && !detailsObj?.sold_lots?.some(l=>l.review_id) ? '<div class="brand-sub">未关联推荐快照，保留原操作理由</div>' : ""}
            ${childHtml}

            <div class="review-card-actions">
              ${code ? `<button class="btn sm review-open-stock" data-code="${esc(code)}" data-name="${esc(name || code)}" type="button">看 K 线</button>` : ""}
              ${ev.id ? `<button class="btn sm review-note-toggle" data-ref="${esc(ev.id)}" type="button">${state.reviewOpenNoteRef === ev.id ? "收起反思框" : "+ 添加反思/心得"}</button>` : ""}
              ${ev.id ? `<span class="stock-code num" style="margin-left:auto;">ID: ${esc(ev.id)}</span>` : ""}
            </div>
            ${ev.id ? buildReviewNoteFormHtml(String(ev.id), `${getReviewKindLabel(ev.kind)} · ${titleLabel}`) : ""}
          </article>
        `;
      }).join("");

      listEl.querySelectorAll(".review-open-stock").forEach((el) => {
        el.addEventListener("click", () => {
          if (el.dataset.code) openStock(el.dataset.code, el.dataset.name || "");
        });
      });
      bindReviewNoteForms(listEl);
    }

    function renderReviewBacktest() {
      const badgeEl = document.getElementById("reviewBtStatusBadge");
      const msgEl = document.getElementById("reviewBtMessage");
      const errEl = document.getElementById("reviewBtError");
      const summaryEl = document.getElementById("reviewBtSummary");
      const compareEl = document.getElementById("reviewBtCompareWrap");
      const annualEl = document.getElementById("reviewBtAnnualWrap");
      const assumptionsEl = document.getElementById("reviewBtAssumptions");
      const filtersEl = document.getElementById("reviewBtFilters");
      const tableWrapEl = document.getElementById("reviewBtTableWrap");
      const tbodyEl = document.getElementById("reviewBtBody");
      const paginationEl = document.getElementById("reviewBtPagination");
      const emptyEl = document.getElementById("reviewBtEmpty");
      const runBtn = document.getElementById("reviewBtRunBtn");
      const yearsSel = document.getElementById("reviewBtParamYears");
      const stratParamSel = document.getElementById("reviewBtParamStrategy");
      if (!badgeEl || !summaryEl || !tbodyEl) return;

      if (yearsSel && yearsSel.value !== String(state.reviewBtYears)) {
        yearsSel.value = String(state.reviewBtYears);
      }
      if (stratParamSel && stratParamSel.value !== String(state.reviewBtStrategy)) {
        stratParamSel.value = String(state.reviewBtStrategy);
      }

      const periodLabel = REVIEW_BT_YEARS_LABELS[String(state.reviewBtYears)] || String(state.reviewBtYears);
      const strategyLabel = REVIEW_BT_STRATEGY_LABELS[String(state.reviewBtStrategy)] || String(state.reviewBtStrategy);

      const data = state.reviewBtData;
      if (!data) {
        badgeEl.className = "badge";
        badgeEl.textContent = "未运行";
        if (msgEl) msgEl.textContent = `当前组合：${periodLabel} · ${strategyLabel}，点击右侧按钮运行历史回测`;
        if (runBtn && !reviewBacktestInFlightKey) {
          runBtn.disabled = false;
          runBtn.textContent = "运行历史回测";
        }
        if (summaryEl) summaryEl.innerHTML = "";
        if (compareEl) compareEl.innerHTML = "";
        if (annualEl) annualEl.innerHTML = "";
        if (assumptionsEl) assumptionsEl.innerHTML = "";
        if (filtersEl) filtersEl.hidden = true;
        if (tableWrapEl) tableWrapEl.hidden = true;
        if (paginationEl) paginationEl.hidden = true;
        if (emptyEl) {
          emptyEl.hidden = false;
          emptyEl.textContent = `尚未获取「${periodLabel} · ${strategyLabel}」的历史回测，点击「运行历史回测」查看结果。`;
        }
        return;
      }

      const status = String(data.status || "ready");
      const statusMap = {
        running: { label: "运行中", cls: "pick-running" },
        ready: { label: "已完成", cls: "pick-ready" },
        error: { label: "异常", cls: "risk-stop" },
      };
      const stMeta = statusMap[status] || { label: status, cls: "source-tag" };
      badgeEl.className = `badge ${stMeta.cls}`;
      badgeEl.textContent = stMeta.label;
      if (msgEl) {
        const defaultMsg = status === "running"
          ? `后台回测计算中（${periodLabel} · ${strategyLabel}），每 4 秒自动刷新（离开当前页面自动停止）...`
          : (status === "ready" ? `${periodLabel} · ${strategyLabel} 历史回测结果已就绪` : "历史回测执行异常");
        msgEl.textContent = data.message ? String(data.message) : defaultMsg;
      }
      if (runBtn) {
        runBtn.disabled = status === "running";
        runBtn.textContent = status === "running" ? "回测运行中..." : "重新运行回测";
      }
      if (errEl) {
        errEl.innerHTML = status === "error"
          ? `<div class="error-box">回测异常：${esc(data.message || "后端返回错误状态")}</div>`
          : "";
      }

      const sm = data.summary && typeof data.summary === "object" ? data.summary : null;
      if (sm) {
        const sigText = isValidReviewNum(sm.signals) ? String(sm.signals) : "--";
        const trdText = isValidReviewNum(sm.trades) ? String(sm.trades) : "--";
        const winText = fmtReviewPct(sm.win_rate, "--", false);
        const retText = fmtReviewPct(sm.return_pct, "--", true);
        const ddText = fmtReviewPct(sm.max_drawdown, "--", false);
        summaryEl.innerHTML = `
          <div class="review-stat-box"><div class="k">入选信号数</div><div class="v num">${esc(sigText)}</div></div>
          <div class="review-stat-box"><div class="k">成交笔数</div><div class="v num">${esc(trdText)}</div></div>
          <div class="review-stat-box"><div class="k">胜率</div><div class="v num">${esc(winText)}</div></div>
          <div class="review-stat-box"><div class="k">累计收益率</div><div class="v num ${isValidReviewNum(sm.return_pct) ? colorClass(sm.return_pct) : "flat"}">${esc(retText)}</div></div>
          <div class="review-stat-box"><div class="k">最大回撤</div><div class="v num ${isValidReviewNum(sm.max_drawdown) ? "down" : "flat"}">${esc(ddText)}</div></div>
        `;
      } else {
        summaryEl.innerHTML = "";
      }

      if (compareEl) {
        const strategiesObj = data.strategies && typeof data.strategies === "object" && !Array.isArray(data.strategies)
          ? data.strategies
          : null;
        const baseKeys = ["all", "breakout", "pullback"];
        const extraKeys = strategiesObj
          ? Object.keys(strategiesObj).filter((k) => !baseKeys.includes(k))
          : [];
        const stratRows = strategiesObj
          ? [...baseKeys, ...extraKeys].filter((k) => strategiesObj[k] && typeof strategiesObj[k] === "object")
          : [];
        if (stratRows.length) {
          compareEl.innerHTML = `
            <div class="review-section-box">
              <div class="review-section-title">
                <span>策略独立对比表（${esc(periodLabel)}）</span>
                <span class="brand-sub" style="font-weight:400;">当前选中：${esc(strategyLabel)}</span>
              </div>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>策略</th>
                      <th class="right">入选信号数</th>
                      <th class="right">成交笔数</th>
                      <th class="right">胜率</th>
                      <th class="right">累计收益率</th>
                      <th class="right">最大回撤</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${stratRows.map((k) => {
                      const s = strategiesObj[k] || {};
                      const isCur = k === String(state.reviewBtStrategy);
                      const label = REVIEW_BT_STRATEGY_LABELS[k] || getPickStrategyLabel(k).label || k;
                      const retCls = isValidReviewNum(s.return_pct) ? colorClass(s.return_pct) : "flat";
                      const ddCls = isValidReviewNum(s.max_drawdown) ? "down" : "flat";
                      return `
                        <tr class="${isCur ? "review-bt-compare-active" : ""}">
                          <td>
                            <strong>${esc(label)}</strong>
                            ${isCur ? `<span class="badge pick-ready" style="margin-left:6px;">当前</span>` : ""}
                          </td>
                          <td class="right num">${esc(isValidReviewNum(s.signals) ? String(s.signals) : "--")}</td>
                          <td class="right num">${esc(isValidReviewNum(s.trades) ? String(s.trades) : "--")}</td>
                          <td class="right num">${esc(fmtReviewPct(s.win_rate, "--", false))}</td>
                          <td class="right num ${retCls}" style="font-weight:700;">${esc(fmtReviewPct(s.return_pct, "--", true))}</td>
                          <td class="right num ${ddCls}">${esc(fmtReviewPct(s.max_drawdown, "--", false))}</td>
                        </tr>
                      `;
                    }).join("")}
                  </tbody>
                </table>
              </div>
            </div>
          `;
        } else {
          compareEl.innerHTML = "";
        }
      }

      if (annualEl) {
        const annual = Array.isArray(data.annual)
          ? data.annual.filter((row) => row && typeof row === "object")
          : [];
        if (annual.length) {
          annualEl.innerHTML = `
            <div class="review-section-box">
              <div class="review-section-title">
                <span>逐年回测结果（${esc(periodLabel)} · ${esc(strategyLabel)}）</span>
                <span class="brand-sub" style="font-weight:400;">共 ${annual.length} 个年度</span>
              </div>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>年份</th>
                      <th class="right">成交笔数</th>
                      <th class="right">年度收益率</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${annual.map((row) => {
                      const retCls = isValidReviewNum(row.return_pct) ? colorClass(row.return_pct) : "flat";
                      return `
                        <tr>
                          <td class="num"><strong>${esc(row.year !== null && row.year !== undefined ? String(row.year) : "--")}</strong></td>
                          <td class="right num">${esc(isValidReviewNum(row.trades) ? String(row.trades) : "--")}</td>
                          <td class="right num ${retCls}" style="font-weight:700;">${esc(fmtReviewPct(row.return_pct, "--", true))}</td>
                        </tr>
                      `;
                    }).join("")}
                  </tbody>
                </table>
              </div>
            </div>
          `;
        } else {
          annualEl.innerHTML = "";
        }
      }

      const assumptions = Array.isArray(data.assumptions) ? data.assumptions.filter((x) => x !== null && x !== undefined && String(x).trim() !== "") : [];
      if (assumptionsEl) {
        assumptionsEl.innerHTML = assumptions.length
          ? `<div class="review-assumptions"><strong>回测假设与口径说明</strong><ul>${assumptions.map((a) => `<li>${esc(a)}</li>`).join("")}</ul></div>`
          : "";
      }

      const trades = Array.isArray(data.trades) ? data.trades : [];
      if (!trades.length) {
        if (filtersEl) filtersEl.hidden = true;
        if (tableWrapEl) tableWrapEl.hidden = true;
        if (paginationEl) paginationEl.hidden = true;
        if (emptyEl) {
          emptyEl.hidden = false;
          emptyEl.textContent = status === "running"
            ? (data.message ? `${data.message}（每 4 秒自动刷新）` : "回测计算中，每 4 秒自动刷新进度，请稍候...")
            : (data.message || "暂无回测成交明细。");
        }
        return;
      }

      if (filtersEl) filtersEl.hidden = false;
      if (emptyEl) emptyEl.hidden = true;

      const stratSel = document.getElementById("reviewBtStrategy");
      const exitSel = document.getElementById("reviewBtExitReason");
      const btStrategies = [...new Set(trades.map((t) => String((t && t.strategy) || "").trim()).filter(Boolean))];
      const btExits = [...new Set(trades.map((t) => String((t && t.exit_reason) || "").trim()).filter(Boolean))];

      if (stratSel) {
        const prev = state.reviewBtFilter.strategy;
        stratSel.innerHTML = `<option value="ALL">全部策略</option>` +
          btStrategies.map((s) => `<option value="${esc(s)}">${esc(getPickStrategyLabel(s).label || s)}</option>`).join("");
        stratSel.value = btStrategies.includes(prev) ? prev : "ALL";
        state.reviewBtFilter.strategy = stratSel.value;
      }
      if (exitSel) {
        const prev = state.reviewBtFilter.exitReason;
        exitSel.innerHTML = `<option value="ALL">全部退出原因</option>` +
          btExits.map((s) => `<option value="${esc(s)}">${esc(exitLabels[s] || s)}</option>`).join("");
        exitSel.value = btExits.includes(prev) ? prev : "ALL";
        state.reviewBtFilter.exitReason = exitSel.value;
      }

      const q = (state.reviewBtFilter.q || "").trim().toLowerCase();
      const filtered = trades.filter((t) => {
        if (!t || typeof t !== "object") return false;
        if (state.reviewBtFilter.strategy !== "ALL" && String(t.strategy || "") !== state.reviewBtFilter.strategy) return false;
        if (state.reviewBtFilter.exitReason !== "ALL" && String(t.exit_reason || "") !== state.reviewBtFilter.exitReason) return false;
        if (q) {
          const hay = [t.code, t.name, t.strategy, t.exit_reason, t.reason, t.signal_date, t.entry_date, t.exit_date]
            .filter(Boolean).join(" ").toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      if (!filtered.length) {
        if (tableWrapEl) tableWrapEl.hidden = true;
        if (paginationEl) paginationEl.hidden = true;
        if (emptyEl) {
          emptyEl.hidden = false;
          emptyEl.textContent = "当前筛选条件下没有匹配的回测交易记录。";
        }
        return;
      }

      const pageSize = Math.max(1, Number(state.reviewBtPageSize) || 15);
      const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
      state.reviewBtPage = Math.max(1, Math.min(totalPages, state.reviewBtPage));
      const startIdx = (state.reviewBtPage - 1) * pageSize;
      const pageItems = filtered.slice(startIdx, startIdx + pageSize);

      if (tableWrapEl) tableWrapEl.hidden = false;
      tbodyEl.innerHTML = pageItems.map((t, idx) => {
        const rowKey = `${startIdx + idx}:${t.code || ""}:${t.signal_date || ""}:${t.entry_date || ""}`;
        const code = String(t.code || "").trim();
        const name = String(t.name || code || "--").trim();
        const stratLabel = t.strategy ? (getPickStrategyLabel(t.strategy).label || t.strategy) : "--";
        const retHas = isValidReviewNum(t.return_pct);
        const retCls = retHas ? colorClass(t.return_pct) : "flat";
        const retText = fmtReviewPct(t.return_pct, "--", true);
        const isExpanded = state.reviewBtExpandedKey === rowKey;
        const hasReason = Boolean(t.reason && String(t.reason).trim());

        return `
          <tr>
            <td>
              ${code
                ? `<span class="link-code review-open-stock" data-code="${esc(code)}" data-name="${esc(name)}">${esc(name)}</span><div class="stock-code num">${esc(code)}</div>`
                : esc(name)}
            </td>
            <td><span class="badge source-tag">${esc(stratLabel)}</span></td>
            <td class="num" style="font-size:12px;">
              <div>信 ${esc(t.signal_date || "--")}</div>
              <div>买 ${esc(t.entry_date || "--")} · 出 ${esc(t.exit_date || "--")}</div>
            </td>
            <td class="num" style="font-size:12px;">
              <div>买 ${esc(fmtReviewPrice(t.entry, code))}</div>
              <div><span class="up">止 ${esc(fmtReviewPrice(t.stop, code))}</span> / <span class="down">目 ${esc(fmtReviewPrice(t.target, code))}</span></div>
            </td>
            <td class="num" style="font-size:12px;">
              <div>${esc(fmtReviewPrice(t.exit, code))}</div>
              <div style="color:var(--text-dim);">${esc(exitLabels[t.exit_reason] || t.exit_reason || "--")}</div>
            </td>
            <td class="right num ${retCls}" style="font-weight:700;">${esc(retText)}</td>
            <td>
              ${hasReason
                ? `<button class="btn sm review-bt-reason-btn" data-row-key="${esc(rowKey)}" type="button">${isExpanded ? "收起理由" : "查看理由"}</button>`
                : `<span class="brand-sub">--</span>`}
            </td>
          </tr>
          ${isExpanded && hasReason
            ? `<tr class="review-bt-reason-row"><td colspan="7"><strong>交易理由（${esc(name)} ${esc(code)}）：</strong>${esc(t.reason)}<br>${esc(t.shares)} 股 · 买卖费用 ${esc(t.fees)} 元 · 净盈亏 ${esc(t.net_pnl)} 元</td></tr>`
            : ""}
        `;
      }).join("");

      tbodyEl.querySelectorAll(".review-open-stock").forEach((el) => {
        el.addEventListener("click", () => {
          if (el.dataset.code) openStock(el.dataset.code, el.dataset.name || "");
        });
      });
      tbodyEl.querySelectorAll(".review-bt-reason-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rk = btn.dataset.rowKey || "";
          state.reviewBtExpandedKey = state.reviewBtExpandedKey === rk ? null : rk;
          renderReviewBacktest();
        });
      });

      if (paginationEl) {
        paginationEl.hidden = false;
        paginationEl.innerHTML = `
          <span class="num">共 ${filtered.length} 笔成交 · 第 ${state.reviewBtPage} / ${totalPages} 页</span>
          <div style="display:flex;gap:6px;align-items:center;">
            <button id="reviewBtPrevBtn" class="btn sm" type="button" ${state.reviewBtPage <= 1 ? "disabled" : ""}>上一页</button>
            <button id="reviewBtNextBtn" class="btn sm" type="button" ${state.reviewBtPage >= totalPages ? "disabled" : ""}>下一页</button>
          </div>
        `;
        const prevBtn = document.getElementById("reviewBtPrevBtn");
        const nextBtn = document.getElementById("reviewBtNextBtn");
        if (prevBtn) {
          prevBtn.addEventListener("click", () => {
            if (state.reviewBtPage > 1) {
              state.reviewBtPage -= 1;
              state.reviewBtExpandedKey = null;
              renderReviewBacktest();
            }
          });
        }
        if (nextBtn) {
          nextBtn.addEventListener("click", () => {
            if (state.reviewBtPage < totalPages) {
              state.reviewBtPage += 1;
              state.reviewBtExpandedKey = null;
              renderReviewBacktest();
            }
          });
        }
      }
    }

    async function loadReviewBacktest(options = {}) {
      if (REVIEW_MODE) return;
      const isPoll = Boolean(options && options.isPoll);
      const rawYears = options && options.years !== undefined ? String(options.years) : String(state.reviewBtYears);
      const rawStrategy = options && options.strategy !== undefined ? String(options.strategy) : String(state.reviewBtStrategy);
      const years = ["0", "3", "5"].includes(rawYears) ? rawYears : "0";
      const strategy = ["all", "breakout", "pullback"].includes(rawStrategy) ? rawStrategy : "all";
      const reqKey = getReviewBtKey(years, strategy);

      if (!isPoll && reviewBacktestInFlightKey === reqKey) {
        return;
      }

      stopReviewBacktestPolling(true);
      const seq = ++reviewBacktestSeq;
      reviewBacktestInFlightKey = reqKey;
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      reviewBacktestAbortController = controller;

      const runBtn = document.getElementById("reviewBtRunBtn");
      const errEl = document.getElementById("reviewBtError");
      if (!isPoll) {
        if (errEl) errEl.innerHTML = "";
        if (runBtn) {
          runBtn.disabled = true;
          runBtn.textContent = "请求中...";
        }
      }

      try {
        const url = `/api/review/backtest?years=${encodeURIComponent(years)}&strategy=${encodeURIComponent(strategy)}`;
        const { data, fetchedAt } = await reviewApiGet(url, controller ? controller.signal : undefined);
        if (seq !== reviewBacktestSeq) {
          return;
        }
        state.reviewBtCache[reqKey] = { data, fetchedAt };
        if (state.activeTab !== "review" || state.reviewSubTab !== "backtest" || getReviewBtKey() !== reqKey) {
          return;
        }
        state.reviewBtData = data;
        state.reviewBtFetchedAt = fetchedAt;
        if (!isPoll) {
          state.reviewBtPage = 1;
          state.reviewBtExpandedKey = null;
        }
        renderReviewBacktest();
        if (data && data.status === "running") {
          reviewBacktestTimer = setTimeout(() => {
            if (
              seq === reviewBacktestSeq &&
              state.activeTab === "review" &&
              state.reviewSubTab === "backtest" &&
              getReviewBtKey() === reqKey
            ) {
              loadReviewBacktest({ isPoll: true, years, strategy });
            }
          }, 4000);
        }
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (seq !== reviewBacktestSeq || getReviewBtKey() !== reqKey) return;
        showError("reviewBtError", err);
        if (runBtn) {
          runBtn.disabled = false;
          runBtn.textContent = "重新运行回测";
        }
      } finally {
        if (reviewBacktestAbortController === controller) {
          reviewBacktestAbortController = null;
        }
        if (seq === reviewBacktestSeq) {
          reviewBacktestInFlightKey = null;
        }
      }
    }

    function handleReviewBtParamsChange() {
      if (REVIEW_MODE) return;
      const yearsSel = document.getElementById("reviewBtParamYears");
      const stratSel = document.getElementById("reviewBtParamStrategy");
      const nextYears = yearsSel && ["0", "3", "5"].includes(yearsSel.value) ? yearsSel.value : "0";
      const nextStrategy = stratSel && ["all", "breakout", "pullback"].includes(stratSel.value) ? stratSel.value : "all";
      if (nextYears === state.reviewBtYears && nextStrategy === state.reviewBtStrategy) return;

      reviewBacktestSeq++;
      stopReviewBacktestPolling(true);
      state.reviewBtYears = nextYears;
      state.reviewBtStrategy = nextStrategy;
      state.reviewBtFilter = { q: "", strategy: "ALL", exitReason: "ALL" };
      state.reviewBtPage = 1;
      state.reviewBtExpandedKey = null;

      const btSearch = document.getElementById("reviewBtSearch");
      if (btSearch) btSearch.value = "";
      const errEl = document.getElementById("reviewBtError");
      if (errEl) errEl.innerHTML = "";

      const cached = state.reviewBtCache[getReviewBtKey()];
      state.reviewBtData = cached ? cached.data : null;
      state.reviewBtFetchedAt = cached ? cached.fetchedAt : null;
      renderReviewBacktest();

      if (cached && cached.data && cached.data.status === "running") {
        loadReviewBacktest({ isPoll: true, years: nextYears, strategy: nextStrategy });
      }
    }

    const REVIEW_AI_METRIC_LABELS = {
      tracking_count: "去重推荐数",
      mature_count: "满 10 日样本",
      matched_buys: "关联买点的模拟买入",
      closed_count: "有盈亏的模拟卖出",
      sim_win_rate: "模拟卖出盈利占比",
      replay_return_pct: "综合回测收益",
      tracked_count: "跟踪记录数",
      events_count: "操作事件数",
      notes_count: "反思笔记数",
      signals: "入选信号数",
      trades: "成交笔数",
      win_rate: "胜率",
      return_pct: "收益率",
      avg_return_1d: "1日均收益",
      avg_return_3d: "3日均收益",
      avg_return_5d: "5日均收益",
      avg_return_10d: "10日均收益",
      avg_mfe: "平均最高涨跌 MFE",
      avg_mae: "平均最低涨跌 MAE",
      max_drawdown: "最大回撤",
      realized_pnl: "已实现盈亏",
      total_pnl: "总盈亏",
      trigger_rate: "触发率",
      stop_rate: "止损率",
      target_rate: "止盈率",
    };

    function formatReviewAiMetricValue(key, val) {
      if (val === null || val === undefined || val === "") return { text: "--", cls: "flat" };
      if (typeof val === "boolean") return { text: val ? "是" : "否", cls: "flat" };
      if (typeof val === "number" && Number.isFinite(val)) {
        if (/rate|pct|return|drawdown|mfe|mae/i.test(String(key))) {
          const isRateOnly = /rate|drawdown/i.test(String(key)) && !/return/i.test(String(key));
          const cls = /drawdown/i.test(String(key)) ? "down" : (isRateOnly ? "flat" : colorClass(val));
          return { text: fmtReviewPct(val, "--", !isRateOnly), cls };
        }
        if (/pnl/i.test(String(key))) {
          return { text: `${val > 0 ? "+" : ""}${val.toFixed(2)}`, cls: colorClass(val) };
        }
        return { text: Number.isInteger(val) ? String(val) : val.toFixed(2), cls: "flat" };
      }
      if (typeof val === "object") {
        return { text: reviewValue(val), cls: "flat" };
      }
      return { text: String(val), cls: "flat" };
    }

    function renderReviewAiMetricsHtml(metrics, compact = false) {
      if (!metrics || typeof metrics !== "object" || Array.isArray(metrics)) return "";
      const comp = metrics.composite_review_score && typeof metrics.composite_review_score === "object" ? metrics.composite_review_score : null;
      const qh = metrics.qlib_factor_health && typeof metrics.qlib_factor_health === "object" ? metrics.qlib_factor_health : null;
      const entries = Object.entries(metrics.tracking ? {
        tracking_count:metrics.tracking.total,
        mature_count:metrics.tracking.matured?.["10d"]?.count,
        avg_return_10d:metrics.tracking.matured?.["10d"]?.avg_return_pct,
        matched_buys:metrics.execution_deviation?.matched_buys,
        closed_count:metrics.sim_closed?.closed_count,
        sim_win_rate:metrics.sim_closed?.win_rate_pct,
        notes_count:metrics.notes?.total,
        replay_return_pct:metrics.replay?.overall?.return_pct
      } : metrics).filter(([, v]) => v !== undefined);
      if (!entries.length && !comp) return "";
      if (compact) {
        const compChip = comp ? `<span class="review-kv-chip">系统综合分：<strong class="num">${esc(String(comp.overall))} (${esc(comp.grade || "")})</strong></span>` : "";
        return `
          <div class="review-kv-chips">
            ${compChip}
            ${entries.map(([k, v]) => {
              const label = REVIEW_AI_METRIC_LABELS[k] || reviewLabels[k] || k;
              const formatted = formatReviewAiMetricValue(k, v);
              return `<span class="review-kv-chip">${esc(label)}：<strong class="num ${esc(formatted.cls)}">${esc(formatted.text)}</strong></span>`;
            }).join("")}
          </div>
        `;
      }
      const compBox = comp ? `
        <div class="review-stat-box" style="grid-column:1 / -1;border-color:rgba(56,189,248,0.45);background:rgba(56,189,248,0.08);">
          <div class="k">系统综合复盘分（推荐跟踪 + 模拟执行 + 历史回测 + Qlib 因子健康度）</div>
          <div class="v num" style="font-size:18px;color:var(--accent);">${esc(String(comp.overall))} / 100 · ${esc(comp.grade || "")}</div>
          <div class="brand-sub num" style="margin-top:4px;">
            推荐跟踪 ${comp.tracking_score ?? "--"} · 模拟执行 ${comp.execution_score ?? "--"} · 历史回测 ${comp.backtest_score ?? "--"} · Qlib因子 ${comp.factor_score ?? "--"}
            ${qh ? ` · [Qlib ${qh.years ? qh.years + "年" : "短期"} Alpha5日IC ${qh.alpha_ic_5d ?? "--"} / Q5-Q1 ${qh.q5_minus_q1_5d ?? "--"}%]` : " ·（尚未运行 Qlib 因子体检，可先去「Qlib 因子实验室」跑一次）"}
          </div>
        </div>
      ` : "";
      return compBox + entries.map(([k, v]) => {
        const label = REVIEW_AI_METRIC_LABELS[k] || reviewLabels[k] || k;
        const formatted = formatReviewAiMetricValue(k, v);
        return `
          <div class="review-stat-box">
            <div class="k">${esc(label)}</div>
            <div class="v num ${esc(formatted.cls)}" style="font-size:15px;">${esc(formatted.text)}</div>
          </div>
        `;
      }).join("");
    }

    function renderReviewAiBodyHtml(item, emptyFallback) {
      const summary = item && item.summary ? String(item.summary).trim() : "";
      const findings = Array.isArray(item && item.findings)
        ? item.findings.map((x) => String(x ?? "").trim()).filter(Boolean)
        : [];
      const lessons = Array.isArray(item && item.lessons)
        ? item.lessons.map((x) => String(x ?? "").trim()).filter(Boolean)
        : [];

      if (!summary && !findings.length && !lessons.length) {
        return `<div class="empty-box">${esc(emptyFallback || "暂无 AI 复盘内容。")}</div>`;
      }

      const summaryHtml = summary
        ? `
          <div class="review-ai-block">
            <h4>复盘总结</h4>
            <div class="review-ai-summary-text">${esc(summary)}</div>
          </div>
        `
        : "";

      const findingsHtml = findings.length
        ? `
          <div class="review-ai-block">
            <h4>关键发现（${findings.length}）</h4>
            <ul class="review-ai-list">${findings.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
          </div>
        `
        : "";

      const lessonsHtml = lessons.length
        ? `
          <div class="review-ai-block">
            <h4>经验与改进（${lessons.length}）</h4>
            <ul class="review-ai-list">${lessons.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>
          </div>
        `
        : "";

      const gridHtml = (findingsHtml || lessonsHtml)
        ? `<div class="review-ai-grid">${findingsHtml}${lessonsHtml}</div>`
        : "";

      return summaryHtml + gridHtml;
    }

    function getReviewAiStatusMeta(status) {
      const s = String(status || "ready");
      const map = {
        running: { label: "分析中", cls: "pick-running" },
        ready: { label: "已完成", cls: "pick-ready" },
        fallback: { label: "规则兜底", cls: "ai-fallback" },
        error: { label: "异常", cls: "risk-stop" },
      };
      return map[s] || { label: s, cls: "source-tag" };
    }

    function renderReviewAi() {
      const badgeEl = document.getElementById("reviewAiStatusBadge");
      const msgEl = document.getElementById("reviewAiMessage");
      const metaEl = document.getElementById("reviewAiMeta");
      const noticeEl = document.getElementById("reviewAiNotice");
      const errEl = document.getElementById("reviewAiError");
      const metricsEl = document.getElementById("reviewAiMetrics");
      const contentEl = document.getElementById("reviewAiContent");
      const historyEl = document.getElementById("reviewAiHistory");
      const refreshBtn = document.getElementById("reviewAiRefreshBtn");
      if (!badgeEl || !contentEl) return;

      const data = state.reviewAiData;
      if (!data) {
        badgeEl.className = "badge";
        badgeEl.textContent = reviewAiInFlight ? "加载中" : "未加载";
        if (msgEl) msgEl.textContent = reviewAiInFlight ? "正在获取 AI 自动复盘结果..." : "切入本页后自动拉取最新 AI 复盘";
        if (metaEl) metaEl.textContent = "";
        if (noticeEl) noticeEl.innerHTML = "";
        if (errEl) errEl.innerHTML = "";
        if (metricsEl) metricsEl.innerHTML = "";
        contentEl.innerHTML = `<div class="empty-box">${reviewAiInFlight ? "正在加载 AI 自动复盘..." : "尚未获取 AI 自动复盘，点击「重新生成 AI 复盘」开始。"}</div>`;
        if (historyEl) historyEl.innerHTML = "";
        if (refreshBtn) {
          refreshBtn.disabled = reviewAiInFlight;
          refreshBtn.textContent = reviewAiInFlight ? "请求中..." : "重新生成 AI 复盘";
        }
        return;
      }

      const status = String(data.status || "ready");
      const stMeta = getReviewAiStatusMeta(status);
      badgeEl.className = `badge ${stMeta.cls}`;
      badgeEl.textContent = stMeta.label;

      if (msgEl) {
        const defaultMsg = status === "running"
          ? "AI 正在生成复盘报告，每 4 秒自动刷新（离开本页自动停止）..."
          : (status === "fallback" ? "已返回规则兜底复盘结果" : (status === "error" ? "AI 复盘生成异常" : "AI 复盘结果已就绪"));
        msgEl.textContent = data.message ? String(data.message) : defaultMsg;
      }
      if (metaEl) {
        const parts = [];
        if (data.scope) parts.push(data.scope);
        if (data.generated_at) parts.push(`生成于 ${fmtReviewTime(data.generated_at)}`);
        if (data.model) parts.push(`模型 ${String(data.model)}`);
        metaEl.textContent = parts.join(" · ");
      }
      if (refreshBtn) {
        refreshBtn.disabled = status === "running" || reviewAiInFlight;
        refreshBtn.textContent = status === "running" ? "AI 分析中..." : "重新生成 AI 复盘";
      }
      if (noticeEl) {
        noticeEl.innerHTML = data.warning ? `<div class="review-warning-bar">${esc(data.warning)}</div>` : status === "fallback"
          ? `<div class="review-warning-bar">规则兜底提示：${esc(data.message || "模型暂不可用，已使用本地规则生成复盘要点。")}</div>`
          : "";
      }
      if (errEl) {
        errEl.innerHTML = status === "error"
          ? `<div class="error-box">AI 复盘异常：${esc(data.message || "后端返回错误状态")}</div>`
          : "";
      }
      if (metricsEl) {
        metricsEl.innerHTML = renderReviewAiMetricsHtml(data.metrics, false);
      }

      const emptyFallback = status === "running"
        ? (data.message ? `${data.message}（每 4 秒自动刷新）` : "AI 正在分析近期跟踪与交易记录，每 4 秒自动刷新，请稍候...")
        : (data.message || "暂无 AI 复盘总结内容。");
      contentEl.innerHTML = renderReviewAiBodyHtml(data, emptyFallback);

      if (historyEl) {
        const history = Array.isArray(data.history)
          ? data.history.filter((h) => h && typeof h === "object")
          : [];
        if (history.length) {
          historyEl.innerHTML = `
            <div class="review-section-box" style="margin-top:12px;margin-bottom:0;">
              <div class="review-section-title">
                <span>历史归档（最近 ${history.length} 条）</span>
              </div>
              <div class="review-ai-history-list">
                ${history.map((h) => {
                  const hMeta = getReviewAiStatusMeta(h.status || "ready");
                  const hSummary = h.summary ? String(h.summary).trim() : "";
                  const preview = hSummary.length > 60 ? `${hSummary.slice(0, 60)}...` : (hSummary || h.message || "点击展开详情");
                  const hMetricsHtml = renderReviewAiMetricsHtml(h.metrics, true);
                  return `
                    <details class="review-details-box">
                      <summary>
                        <span class="review-ai-history-head">
                          <span class="badge ${esc(hMeta.cls)}">${esc(hMeta.label)}</span>
                          <span class="num" style="color:var(--text-dim);font-weight:400;">${esc(fmtReviewTime(h.generated_at))}</span>
                          ${h.model ? `<span class="badge source-tag">${esc(String(h.model))}</span>` : ""}
                          <span style="color:var(--text);font-weight:500;">${esc(preview)}</span>
                        </span>
                      </summary>
                      <div class="review-details-body">
                        ${h.message ? `<div style="font-size:12px;color:var(--text-dim);">${esc(String(h.message))}</div>` : ""}
                        <div>${esc(h.scope || "")}</div>
                        ${hMetricsHtml}
                        ${renderReviewAiBodyHtml(h, "该条归档暂无正文内容。")}
                      </div>
                    </details>
                  `;
                }).join("")}
              </div>
            </div>
          `;
        } else {
          historyEl.innerHTML = "";
        }
      }
    }

    async function loadReviewAi(options = {}) {
      if (REVIEW_MODE) return;
      const isPoll = Boolean(options && options.isPoll);
      const refresh = Boolean(options && options.refresh);
      if (reviewAiInFlight && !refresh && isPoll) return;

      stopReviewAiPolling(true);
      const seq = ++reviewAiSeq;
      reviewAiInFlight = true;
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      reviewAiAbortController = controller;

      const refreshBtn = document.getElementById("reviewAiRefreshBtn");
      const errEl = document.getElementById("reviewAiError");
      if (!isPoll) {
        if (errEl) errEl.innerHTML = "";
        if (refreshBtn) {
          refreshBtn.disabled = true;
          refreshBtn.textContent = refresh ? "重跑中..." : "加载中...";
        }
        if (!state.reviewAiData) {
          renderReviewAi();
        }
      }

      try {
        const url = refresh ? "/api/review/ai?refresh=1" : "/api/review/ai";
        const { data, fetchedAt } = await reviewApiGet(url, controller ? controller.signal : undefined);
        if (seq !== reviewAiSeq || state.activeTab !== "review" || state.reviewSubTab !== "ai") {
          return;
        }
        reviewAiInFlight = false;
        state.reviewAiData = data;
        state.reviewAiFetchedAt = fetchedAt;
        renderReviewAi();
        if (data && data.status === "running") {
          reviewAiTimer = setTimeout(() => {
            if (seq === reviewAiSeq && state.activeTab === "review" && state.reviewSubTab === "ai") {
              loadReviewAi({ isPoll: true, refresh: false });
            }
          }, 4000);
        }
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (seq !== reviewAiSeq) return;
        reviewAiInFlight = false;
        showError("reviewAiError", err);
        if (refreshBtn) {
          refreshBtn.disabled = false;
          refreshBtn.textContent = "重新生成 AI 复盘";
        }
      } finally {
        if (reviewAiAbortController === controller) {
          reviewAiAbortController = null;
        }
        if (seq === reviewAiSeq) {
          reviewAiInFlight = false;
        }
      }
    }

    function rollingEl(tag, className = "", text = null) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== null && text !== undefined) node.textContent = String(text);
      return node;
    }

    function renderRollingError(err) {
      const errEl = document.getElementById("reviewRollingError");
      if (!errEl) return;
      errEl.replaceChildren();
      if (!err) return;
      const box = rollingEl("div", "error-box");
      const msg = typeof err === "string" ? err : (err.message || String(err));
      box.textContent = `加载滚动验证失败：${msg}`;
      errEl.appendChild(box);
    }

    function fmtRollingPct(v, showPlus = true) {
      if (!isValidReviewNum(v)) return "--";
      const n = Number(v);
      return `${showPlus && n > 0 ? "+" : ""}${n.toFixed(2)}%`;
    }

    function fmtRollingUnitRatio(v) {
      if (!isValidReviewNum(v)) return "--";
      return `${(Number(v) * 100).toFixed(1)}%`;
    }

    function fmtRollingPositive(v, total) {
      if (!isValidReviewNum(v)) return "--";
      const pos = Math.round(Number(v));
      if (Number.isInteger(total) && total > 0) {
        return `${pos}/${total} 组`;
      }
      return `${pos} 组`;
    }

    function fmtRollingOffset(offset) {
      if (offset === null || offset === undefined || offset === "") return "--";
      if (typeof offset === "number" || /^-?\d+(\.\d+)?$/.test(String(offset).trim())) {
        const n = Number(offset);
        return `起点 ${n >= 0 ? "+" : ""}${n}`;
      }
      return String(offset);
    }

    function getRollingRegimeMeta(rawState) {
      const s = String(rawState || "").trim().toLowerCase();
      if (s === "bull") return { label: "牛市偏多 (bull)", cls: "rolling-regime-bull" };
      if (s === "bear") return { label: "熊市防守 (bear)", cls: "rolling-regime-bear" };
      if (s === "neutral") return { label: "震荡中性 (neutral)", cls: "rolling-regime-neutral" };
      return { label: rawState ? String(rawState) : "未知状态", cls: "source-tag" };
    }

    function isRollingOosWindow(label) {
      return /样本外|oos|out[\s_-]*of[\s_-]*sample/i.test(String(label || ""));
    }

    function buildRollingSideCard(title, summary, rowCount, isDynamic) {
      const card = rollingEl("div", `review-rolling-side-card${isDynamic ? " is-dynamic" : ""}`);
      const head = rollingEl("div", "review-rolling-side-head");
      head.appendChild(rollingEl("span", "", title));
      head.appendChild(
        rollingEl(
          "span",
          `badge ${isDynamic ? "rolling-oos-badge" : "source-tag"}`,
          isDynamic ? "动态调仓" : "固定仓位"
        )
      );
      card.appendChild(head);

      const s = summary && typeof summary === "object" ? summary : {};
      const metrics = [
        { k: "中位收益", v: fmtRollingPct(s.median, true), cls: isValidReviewNum(s.median) ? colorClass(Number(s.median)) : "" },
        { k: "最好收益", v: fmtRollingPct(s.best, true), cls: isValidReviewNum(s.best) ? colorClass(Number(s.best)) : "" },
        { k: "最差收益", v: fmtRollingPct(s.worst, true), cls: isValidReviewNum(s.worst) ? colorClass(Number(s.worst)) : "" },
        { k: "盈利组数", v: fmtRollingPositive(s.positive, rowCount), cls: "" },
        { k: "最差回撤", v: fmtRollingPct(s.drawdown, false), cls: isValidReviewNum(s.drawdown) ? "down" : "" },
        { k: "平均仓位", v: fmtRollingPct(s.exposure, false), cls: "" },
      ];
      const grid = rollingEl("div", "review-rolling-metrics");
      for (const m of metrics) {
        const item = rollingEl("div", "review-rolling-metric-item");
        item.appendChild(rollingEl("span", "review-rolling-metric-k", m.k));
        item.appendChild(rollingEl("span", `review-rolling-metric-v num${m.cls ? " " + m.cls : ""}`, m.v));
        grid.appendChild(item);
      }
      card.appendChild(grid);
      return card;
    }

    function renderReviewRolling() {
      if (REVIEW_MODE) return;
      const data = state.reviewRollingData;
      const badgeEl = document.getElementById("reviewRollingStatusBadge");
      const msgEl = document.getElementById("reviewRollingMessage");
      const metaEl = document.getElementById("reviewRollingMeta");
      const regimeEl = document.getElementById("reviewRollingRegime");
      const overviewEl = document.getElementById("reviewRollingOverview");
      const windowsEl = document.getElementById("reviewRollingWindows");
      const assumptionsEl = document.getElementById("reviewRollingAssumptions");
      const refreshBtn = document.getElementById("reviewRollingRefreshBtn");
      if (!badgeEl || !msgEl || !regimeEl || !overviewEl || !windowsEl || !assumptionsEl) return;

      regimeEl.replaceChildren();
      overviewEl.replaceChildren();
      windowsEl.replaceChildren();
      assumptionsEl.replaceChildren();

      if (!data) {
        badgeEl.className = "badge";
        badgeEl.textContent = reviewRollingInFlight ? "加载中" : "未加载";
        msgEl.textContent = reviewRollingInFlight ? "正在拉取滚动验证数据..." : "切入本页后自动拉取只读滚动验证结果";
        if (metaEl) metaEl.textContent = "";
        windowsEl.appendChild(
          rollingEl("div", "empty-box", reviewRollingInFlight ? "正在加载滚动验证结果..." : "暂无滚动验证数据，点击右上角「刷新验证」获取。")
        );
        return;
      }

      const status = String(data.status || "ready").toLowerCase();
      const statusTextMap = {
        running: "计算中",
        ready: "已完成",
        error: "异常",
      };
      badgeEl.className = `badge ${getReviewStatusCls(status)}`;
      badgeEl.textContent = statusTextMap[status] || status;

      if (status === "running") {
        msgEl.textContent = data.message
          ? `${String(data.message)}（每 5 秒自动刷新，离开本页停止）`
          : "滚动验证运行中，每 5 秒自动刷新，离开本页自动停止";
      } else if (status === "error") {
        msgEl.textContent = data.message ? String(data.message) : "滚动验证执行异常";
      } else {
        msgEl.textContent = data.message ? String(data.message) : "只读对照视图：固定仓位 vs 动态市场状态仓位";
      }

      if (metaEl) {
        const parts = [];
        if (data.as_of) parts.push(`基准 ${fmtReviewTime(data.as_of)}`);
        if (state.reviewRollingFetchedAt) parts.push(`同步 ${String(state.reviewRollingFetchedAt).slice(11, 19)}`);
        metaEl.textContent = parts.join(" · ");
      }

      if (refreshBtn) {
        refreshBtn.disabled = reviewRollingInFlight;
        refreshBtn.textContent = reviewRollingInFlight ? "刷新中..." : "刷新验证";
      }

      if (status === "error") {
        renderRollingError(data.message || "后端返回异常状态");
      }

      // 1. 市场状态与仓位上限（regime）
      const regime = data.regime && typeof data.regime === "object" ? data.regime : null;
      if (regime) {
        const regimeGrid = rollingEl("div", "review-rolling-regime");
        const meta = getRollingRegimeMeta(regime.state);

        const stateCard = rollingEl("div", "review-rolling-stat");
        stateCard.appendChild(rollingEl("div", "review-rolling-stat-label", "当前市场状态"));
        const stateVal = rollingEl("div", "review-rolling-stat-val");
        stateVal.appendChild(rollingEl("span", `badge ${meta.cls}`, meta.label));
        stateCard.appendChild(stateVal);
        regimeGrid.appendChild(stateCard);

        const expCard = rollingEl("div", "review-rolling-stat");
        expCard.appendChild(rollingEl("div", "review-rolling-stat-label", "动态仓位上限"));
        expCard.appendChild(rollingEl("div", "review-rolling-stat-val num", fmtRollingUnitRatio(regime.exposure)));
        const expMeter = rollingEl("div", "review-rolling-meter");
        const expFill = rollingEl("div", "review-rolling-meter-fill");
        const expPct = isValidReviewNum(regime.exposure) ? Math.max(0, Math.min(100, Number(regime.exposure) * 100)) : 0;
        expFill.style.width = `${expPct}%`;
        expMeter.appendChild(expFill);
        expCard.appendChild(expMeter);
        regimeGrid.appendChild(expCard);

        const breadthCard = rollingEl("div", "review-rolling-stat");
        breadthCard.appendChild(rollingEl("div", "review-rolling-stat-label", "市场广度"));
        breadthCard.appendChild(rollingEl("div", "review-rolling-stat-val num", fmtRollingUnitRatio(regime.breadth)));
        const brMeter = rollingEl("div", "review-rolling-meter");
        const brFill = rollingEl("div", "review-rolling-meter-fill");
        const brPct = isValidReviewNum(regime.breadth) ? Math.max(0, Math.min(100, Number(regime.breadth) * 100)) : 0;
        brFill.style.width = `${brPct}%`;
        brMeter.appendChild(brFill);
        breadthCard.appendChild(brMeter);
        regimeGrid.appendChild(breadthCard);

        const asOfCard = rollingEl("div", "review-rolling-stat");
        asOfCard.appendChild(rollingEl("div", "review-rolling-stat-label", "验证窗口数 / 基准时间"));
        const winCount = Array.isArray(data.windows) ? data.windows.length : 0;
        asOfCard.appendChild(
          rollingEl(
            "div",
            "review-rolling-stat-val num",
            `${winCount} 个窗口${data.as_of ? ` · ${fmtDateOnly(data.as_of)}` : ""}`
          )
        );
        regimeGrid.appendChild(asOfCard);

        regimeEl.appendChild(regimeGrid);
      }

      // 2. 各窗口（含样本外）固定 vs 动态对照总览表
      const windows = Array.isArray(data.windows) ? data.windows : [];
      if (windows.length) {
        const sec = rollingEl("div", "review-section-box");
        const titleRow = rollingEl("div", "review-section-title");
        titleRow.appendChild(rollingEl("span", "", "多窗口固定 vs 动态对照总览（含样本外）"));
        titleRow.appendChild(rollingEl("span", "brand-sub", "除市场状态外，所有百分数直接按原值加 %；盈利组数为正收益起点数"));
        sec.appendChild(titleRow);

        const wrap = rollingEl("div", "table-wrap");
        const table = rollingEl("table");
        const thead = rollingEl("thead");
        const headTr = rollingEl("tr");
        const cols = [
          { text: "验证窗口", cls: "" },
          { text: "区间", cls: "" },
          { text: "固定中位 / 最差回撤", cls: "right" },
          { text: "动态中位 / 最差回撤", cls: "right" },
          { text: "中位收益差 (动态-固定)", cls: "right" },
          { text: "盈利组数 (固定→动态)", cls: "right" },
          { text: "平均仓位 (固定→动态)", cls: "right" },
        ];
        for (const c of cols) {
          headTr.appendChild(rollingEl("th", c.cls, c.text));
        }
        thead.appendChild(headTr);
        table.appendChild(thead);

        const tbody = rollingEl("tbody");
        for (const win of windows) {
          const b = win && win.baseline ? win.baseline : {};
          const d = win && win.dynamic ? win.dynamic : {};
          const rows = Array.isArray(win?.rows) ? win.rows : [];
          const isOos = isRollingOosWindow(win?.label);
          const tr = rollingEl("tr", isOos ? "review-bt-compare-active" : "");

          const tdLabel = rollingEl("td");
          tdLabel.appendChild(rollingEl("strong", "", win?.label || "未命名窗口"));
          if (isOos) {
            tdLabel.appendChild(document.createTextNode(" "));
            tdLabel.appendChild(rollingEl("span", "badge rolling-oos-badge", "样本外"));
          }
          tr.appendChild(tdLabel);

          const rangeText = [win?.start || "--", win?.end || "--"].join(" ~ ");
          tr.appendChild(rollingEl("td", "num", rangeText));

          const tdBase = rollingEl("td", "right num");
          tdBase.appendChild(
            rollingEl("span", isValidReviewNum(b.median) ? colorClass(Number(b.median)) : "", fmtRollingPct(b.median, true))
          );
          tdBase.appendChild(rollingEl("span", "brand-sub", ` / ${fmtRollingPct(b.drawdown, false)}`));
          tr.appendChild(tdBase);

          const tdDyn = rollingEl("td", "right num");
          tdDyn.appendChild(
            rollingEl("span", isValidReviewNum(d.median) ? colorClass(Number(d.median)) : "", fmtRollingPct(d.median, true))
          );
          tdDyn.appendChild(rollingEl("span", "brand-sub", ` / ${fmtRollingPct(d.drawdown, false)}`));
          tr.appendChild(tdDyn);

          const diffVal = isValidReviewNum(d.median) && isValidReviewNum(b.median) ? Number(d.median) - Number(b.median) : null;
          tr.appendChild(
            rollingEl(
              "td",
              `right num${diffVal !== null ? " " + colorClass(diffVal) : ""}`,
              diffVal !== null ? fmtRollingPct(diffVal, true) : "--"
            )
          );

          tr.appendChild(
            rollingEl(
              "td",
              "right num",
              `${fmtRollingPositive(b.positive, rows.length)} → ${fmtRollingPositive(d.positive, rows.length)}`
            )
          );

          tr.appendChild(
            rollingEl(
              "td",
              "right num",
              `${fmtRollingPct(b.exposure, false)} → ${fmtRollingPct(d.exposure, false)}`
            )
          );

          tbody.appendChild(tr);
        }
        table.appendChild(tbody);
        wrap.appendChild(table);
        sec.appendChild(wrap);
        overviewEl.appendChild(sec);

        // 3. 每个窗口详情（固定 vs 动态汇总 + 各起点 rows 明细）
        for (const win of windows) {
          const isOos = isRollingOosWindow(win?.label);
          const rows = Array.isArray(win?.rows) ? win.rows : [];
          const box = rollingEl("div", `review-rolling-window${isOos ? " is-oos" : ""}`);

          const head = rollingEl("div", "review-rolling-window-head");
          const titleWrap = rollingEl("div", "review-rolling-window-title");
          titleWrap.appendChild(rollingEl("span", "", win?.label || "未命名窗口"));
          if (isOos) {
            titleWrap.appendChild(rollingEl("span", "badge rolling-oos-badge", "样本外"));
          }
          head.appendChild(titleWrap);
          head.appendChild(
            rollingEl(
              "span",
              "brand-sub num",
              `区间：${win?.start || "--"} ~ ${win?.end || "--"} · 共 ${rows.length} 个起点`
            )
          );
          box.appendChild(head);

          const compareGrid = rollingEl("div", "review-rolling-compare-grid");
          compareGrid.appendChild(buildRollingSideCard("固定策略 (Baseline)", win?.baseline, rows.length, false));
          compareGrid.appendChild(buildRollingSideCard("动态策略 (Dynamic)", win?.dynamic, rows.length, true));
          box.appendChild(compareGrid);

          if (rows.length) {
            const rWrap = rollingEl("div", "table-wrap");
            const rTable = rollingEl("table");
            const rHead = rollingEl("thead");
            const rTr = rollingEl("tr");
            const rCols = [
              { text: "起点 (offset)", cls: "" },
              { text: "固定收益", cls: "right" },
              { text: "固定最大回撤", cls: "right" },
              { text: "固定仓位", cls: "right" },
              { text: "固定交易数", cls: "right" },
              { text: "动态收益", cls: "right" },
              { text: "动态最大回撤", cls: "right" },
              { text: "动态仓位", cls: "right" },
              { text: "动态交易数", cls: "right" },
              { text: "收益差 (动-固)", cls: "right" },
            ];
            for (const c of rCols) {
              rTr.appendChild(rollingEl("th", c.cls, c.text));
            }
            rHead.appendChild(rTr);
            rTable.appendChild(rHead);

            const rBody = rollingEl("tbody");
            for (const row of rows) {
              const rb = row && row.baseline ? row.baseline : {};
              const rd = row && row.dynamic ? row.dynamic : {};
              const tr = rollingEl("tr");

              tr.appendChild(rollingEl("td", "num", fmtRollingOffset(row?.offset)));
              tr.appendChild(
                rollingEl(
                  "td",
                  `right num${isValidReviewNum(rb.return_pct) ? " " + colorClass(Number(rb.return_pct)) : ""}`,
                  fmtRollingPct(rb.return_pct, true)
                )
              );
              tr.appendChild(rollingEl("td", "right num", fmtRollingPct(rb.max_drawdown, false)));
              tr.appendChild(rollingEl("td", "right num", fmtRollingPct(rb.avg_exposure_pct, false)));
              tr.appendChild(
                rollingEl(
                  "td",
                  "right num",
                  isValidReviewNum(rb.trade_count) ? String(Math.round(Number(rb.trade_count))) : "--"
                )
              );

              tr.appendChild(
                rollingEl(
                  "td",
                  `right num${isValidReviewNum(rd.return_pct) ? " " + colorClass(Number(rd.return_pct)) : ""}`,
                  fmtRollingPct(rd.return_pct, true)
                )
              );
              tr.appendChild(rollingEl("td", "right num", fmtRollingPct(rd.max_drawdown, false)));
              tr.appendChild(rollingEl("td", "right num", fmtRollingPct(rd.avg_exposure_pct, false)));
              tr.appendChild(
                rollingEl(
                  "td",
                  "right num",
                  isValidReviewNum(rd.trade_count) ? String(Math.round(Number(rd.trade_count))) : "--"
                )
              );

              const rowDiff =
                isValidReviewNum(rd.return_pct) && isValidReviewNum(rb.return_pct)
                  ? Number(rd.return_pct) - Number(rb.return_pct)
                  : null;
              tr.appendChild(
                rollingEl(
                  "td",
                  `right num${rowDiff !== null ? " " + colorClass(rowDiff) : ""}`,
                  rowDiff !== null ? fmtRollingPct(rowDiff, true) : "--"
                )
              );

              rBody.appendChild(tr);
            }
            rTable.appendChild(rBody);
            rWrap.appendChild(rTable);
            box.appendChild(rWrap);
          } else {
            box.appendChild(rollingEl("div", "empty-box", "该窗口暂无起点明细数据。"));
          }

          windowsEl.appendChild(box);
        }
      } else {
        const emptyText =
          status === "running"
            ? "滚动验证正在计算中，请稍候（每 5 秒自动刷新）..."
            : status === "error"
              ? "滚动验证未能生成窗口结果，请检查后端日志后重试。"
              : "暂无滚动验证窗口数据。";
        windowsEl.appendChild(rollingEl("div", "empty-box", emptyText));
      }

      // 4. 验证假设说明（assumptions）
      const assumptions = Array.isArray(data.assumptions) ? data.assumptions.filter((x) => x !== null && x !== undefined && String(x).trim() !== "") : [];
      if (assumptions.length) {
        const aBox = rollingEl("div", "review-assumptions");
        aBox.appendChild(rollingEl("strong", "", "验证口径与假设说明"));
        const ul = rollingEl("ul");
        for (const item of assumptions) {
          ul.appendChild(rollingEl("li", "", String(item)));
        }
        aBox.appendChild(ul);
        assumptionsEl.appendChild(aBox);
      }
    }

    async function loadReviewRolling(options = {}) {
      if (REVIEW_MODE) return;
      const isPoll = Boolean(options && options.isPoll);
      if (reviewRollingInFlight && isPoll) return;

      stopReviewRollingPolling(true);
      const seq = ++reviewRollingSeq;
      reviewRollingInFlight = true;
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      reviewRollingAbortController = controller;

      const refreshBtn = document.getElementById("reviewRollingRefreshBtn");
      if (!isPoll) {
        renderRollingError(null);
        if (refreshBtn) {
          refreshBtn.disabled = true;
          refreshBtn.textContent = "加载中...";
        }
        if (!state.reviewRollingData) {
          renderReviewRolling();
        }
      }

      try {
        const { data, fetchedAt } = await reviewApiGet(
          "/api/review/rolling",
          controller ? controller.signal : undefined
        );
        if (seq !== reviewRollingSeq || state.activeTab !== "review" || state.reviewSubTab !== "rolling" || REVIEW_MODE) {
          return;
        }
        reviewRollingInFlight = false;
        state.reviewRollingData = data;
        state.reviewRollingFetchedAt = fetchedAt;
        if (String(data?.status || "").toLowerCase() !== "error") {
          renderRollingError(null);
        }
        renderReviewRolling();
        if (String(data?.status || "").toLowerCase() === "running" && !document.hidden) {
          reviewRollingTimer = setTimeout(() => {
            if (
              seq === reviewRollingSeq &&
              state.activeTab === "review" &&
              state.reviewSubTab === "rolling" &&
              !document.hidden &&
              !REVIEW_MODE
            ) {
              loadReviewRolling({ isPoll: true });
            }
          }, 5000);
        }
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (seq !== reviewRollingSeq) return;
        reviewRollingInFlight = false;
        renderRollingError(err);
        if (refreshBtn) {
          refreshBtn.disabled = false;
          refreshBtn.textContent = "刷新验证";
        }
      } finally {
        if (reviewRollingAbortController === controller) {
          reviewRollingAbortController = null;
        }
        if (seq === reviewRollingSeq) {
          reviewRollingInFlight = false;
          if (refreshBtn) {
            refreshBtn.disabled = false;
            refreshBtn.textContent = "刷新验证";
          }
        }
      }
    }

    async function loadReviewPortfolio(refresh = false) {
      if (REVIEW_MODE) return;
      const codes = [...new Set([
        ...state.positions.map((p) => String(p.thscode || "").trim().toUpperCase()),
        ...state.watchlist.map((c) => String(c || "").trim().toUpperCase()),
      ].filter(Boolean))];
      const qSuffix = refresh ? "?refresh=1" : "";
      const simPromise = apiGet(`/api/sim/account${qSuffix}`).catch((err) => ({ _error: err.message || "加载失败" }));
      const quotePromise = codes.length
        ? apiGet(`/api/watchlist?thscodes=${encodeURIComponent(codes.join(","))}${refresh ? "&refresh=1" : ""}`).catch(() => ({ item: [], names: {} }))
        : Promise.resolve({ item: [], names: {} });
      const limitUpPromise = apiGet(`/api/limit-up?size=200${refresh ? "&refresh=1" : ""}`).catch(() => null);

      const [simData, quoteData, limitUpData] = await Promise.all([simPromise, quotePromise, limitUpPromise]);
      state.reviewPortData = {
        sim: simData,
        quotes: quoteData || { item: [], names: {} },
        limitUp: limitUpData,
        fetchedAt: new Date().toISOString(),
      };
      renderReviewPortfolio();
    }

    function renderReviewPortfolio() {
      const moodEl = document.getElementById("reviewPortMood");
      const summaryEl = document.getElementById("reviewPortSummary");
      const simBody = document.getElementById("reviewSimPosBody");
      const realBody = document.getElementById("reviewRealPosBody");
      const watchBody = document.getElementById("reviewWatchBody");
      if (!moodEl || !summaryEl || !simBody || !realBody || !watchBody) return;

      const port = state.reviewPortData;
      if (!port) {
        moodEl.textContent = "正在读取持仓、模拟仓、自选与市场情绪...";
        return;
      }

      const quoteMap = {};
      const quoteNames = (port.quotes && port.quotes.names) || {};
      for (const q of (port.quotes && port.quotes.item) || []) {
        if (q && q.thscode) quoteMap[String(q.thscode).toUpperCase()] = q;
      }

      // 1. 市场涨停情绪
      const mood = analyzeMarketMood(port.limitUp);
      if (mood.isLiveValid && mood.hasCount) {
        const boardPart = mood.maxBoard > 0
          ? ` · ${mood.isTruncated ? "样本最高连板" : "最高连板"} <span class="num">${mood.maxBoard}</span> 板`
          : "";
        const phasePart = mood.phase ? ` · 情绪阶段：<strong>${esc(mood.phase)}</strong>` : "";
        const truncPart = mood.isTruncated ? "（列表已截断，非全市场完整明细）" : "";
        moodEl.innerHTML = `<strong>今日市场情绪参考：</strong>全市场涨停 <span class="num">${esc(mood.countText)}</span>${boardPart}${phasePart}${truncPart}`;
      } else if (mood.status === "closed") {
        const refText = mood.hasCount
          ? `（最近交易日${mood.tradeDate ? ` ${esc(mood.tradeDate)}` : ""} 参考：涨停 <span class="num">${esc(mood.countText)}</span>${mood.maxBoard > 0 ? ` · ${mood.isTruncated ? "样本最高" : "最高"} <span class="num">${mood.maxBoard}</span> 板` : ""}）`
          : "，暂无实时涨停池数据";
        moodEl.innerHTML = `<strong>市场休市/非交易日：</strong>当前不判定实时情绪${refText}`;
      } else if (mood.status === "preopen") {
        const refText = mood.hasCount
          ? `（上日${mood.tradeDate ? ` ${esc(mood.tradeDate)}` : ""} 参考：涨停 <span class="num">${esc(mood.countText)}</span>）`
          : "，待开盘后更新";
        moodEl.innerHTML = `<strong>盘前未开盘：</strong>当前不判定当日情绪${refText}`;
      } else if (mood.status === "stale") {
        moodEl.innerHTML = `<strong>涨停池行情已过期：</strong>${esc(mood.noticeText || "非当日最新数据，暂不据此判定当日市场情绪")}`;
      } else {
        moodEl.textContent = "暂无有效涨停池数据（缺数据不判定为冰点），可先对照止损/防守位与策略分做复盘。";
      }

      // 2. 本地持仓逐只计算
      let realMv = 0;
      let realCostTotal = 0;
      let realDayPnl = 0;
      let realAlertCount = 0;
      const realRows = state.positions.map((pos) => {
        const code = String(pos.thscode || "").toUpperCase();
        const q = quoteMap[code] || {};
        const last = q.last_price !== undefined && q.last_price !== null ? Number(q.last_price) : null;
        const prev = q.prev_price !== undefined && q.prev_price !== null ? Number(q.prev_price) : null;
        const pct = q.price_change_ratio_pct !== undefined && q.price_change_ratio_pct !== null
          ? Number(q.price_change_ratio_pct)
          : (last && prev ? ((last - prev) / prev) * 100 : null);
        const shares = Number(pos.shares || 0);
        const cost = Number(pos.cost || 0);
        const usePrice = last !== null && Number.isFinite(last) ? last : cost;
        const mv = usePrice * shares;
        const costVal = cost * shares;
        const totalPnl = last !== null ? (last - cost) * shares : null;
        const totalPct = last !== null && cost > 0 ? ((last - cost) / cost) * 100 : null;
        const dayPnl = last !== null && prev !== null ? (last - prev) * shares : null;
        realMv += mv;
        realCostTotal += costVal;
        if (dayPnl !== null) realDayPnl += dayPnl;

        const defense = typeof getRiskDefense === "function" ? getRiskDefense(pos.thscode) : null;
        let riskState = "未设防守位";
        let riskCls = "risk-unset";
        if (defense !== null && last !== null) {
          if (last < defense) {
            riskState = `跌破 ${fmtPrice(defense, code)}`;
            riskCls = "risk-below";
            realAlertCount++;
          } else if (last === defense) {
            riskState = `触及 ${fmtPrice(defense, code)}`;
            riskCls = "risk-touch";
            realAlertCount++;
          } else {
            const bufPct = ((last - defense) / last) * 100;
            riskState = `高于 ${fmtPrice(defense, code)} (+${bufPct.toFixed(1)}%)`;
            riskCls = "risk-above";
          }
        } else if (defense !== null) {
          riskState = `防守 ${fmtPrice(defense, code)} (待现价)`;
          riskCls = "risk-unknown";
        }
        return {
          code,
          name: quoteNames[code] || pos.name || code,
          shares,
          cost,
          last,
          pct,
          mv,
          dayPnl,
          totalPnl,
          totalPct,
          riskState,
          riskCls,
        };
      });
      realRows.sort((a, b) => b.mv - a.mv);
      const realTotalPnl = realMv - realCostTotal;
      const realTotalPct = realCostTotal > 0 ? (realTotalPnl / realCostTotal) * 100 : 0;

      // 3. AI 模拟仓数据
      const sim = port.sim && !port.sim._error ? port.sim : null;
      const simSum = (sim && sim.summary) || {};
      const simPos = Array.isArray(sim && sim.positions) ? sim.positions : [];
      const simAlerts = simPos.filter((p) => p.signal_status === "stop_hit" || p.signal_status === "target_hit").length;

      // 4. 自选股涨跌统计
      let watchUp = 0;
      let watchDown = 0;
      const watchRows = state.watchlist.map((rawCode) => {
        const code = String(rawCode || "").toUpperCase();
        const q = quoteMap[code] || {};
        const last = q.last_price !== undefined && q.last_price !== null ? Number(q.last_price) : null;
        const pct = q.price_change_ratio_pct !== undefined && q.price_change_ratio_pct !== null ? Number(q.price_change_ratio_pct) : null;
        if (pct !== null) {
          if (pct > 0) watchUp++;
          else if (pct < 0) watchDown++;
        }
        return {
          code,
          name: quoteNames[code] || q.name || code,
          last,
          pct,
          turnover: q.turnover !== undefined && q.turnover !== null ? Number(q.turnover) : null,
          scored: state.reviewWatchScores[code] || null,
        };
      });
      watchRows.sort((a, b) => (b.pct ?? -999) - (a.pct ?? -999));

      summaryEl.innerHTML = `
        <div class="metric-box">
          <div class="metric-label">AI 模拟仓总资产 / 盈亏</div>
          <div class="metric-val num">${sim ? fmtNum(simSum.total_equity, 2) + " 元" : "--"}</div>
          <div class="brand-sub num ${colorClass(simSum.total_pnl)}">${sim ? `累计 ${signPrefix(simSum.total_pnl)}${fmtNum(simSum.total_pnl, 2)} (${signPrefix(simSum.total_return_pct)}${fmtNum(simSum.total_return_pct, 2)}%) · 当日 ${signPrefix(simSum.day_pnl)}${fmtNum(simSum.day_pnl, 2)}` : "加载失败"}</div>
        </div>
        <div class="metric-box">
          <div class="metric-label">AI 模拟仓仓位 / 止损止盈触发</div>
          <div class="metric-val num">${sim ? `${simPos.length} 只 (${fmtNum(simSum.position_ratio, 1)}%)` : "--"}</div>
          <div class="brand-sub">${simAlerts > 0 ? `<span style="color:var(--up);font-weight:600;">${simAlerts} 只已触及止损或止盈</span>` : "暂未触及预设止损/止盈"}</div>
        </div>
        <div class="metric-box">
          <div class="metric-label">本地真实持仓市值 / 盈亏</div>
          <div class="metric-val num">${fmtNum(realMv, 2)} 元</div>
          <div class="brand-sub num ${colorClass(realTotalPnl)}">累计 ${signPrefix(realTotalPnl)}${fmtNum(realTotalPnl, 2)} (${signPrefix(realTotalPct)}${fmtNum(realTotalPct, 2)}%) · 当日 ${signPrefix(realDayPnl)}${fmtNum(realDayPnl, 2)}</div>
        </div>
        <div class="metric-box">
          <div class="metric-label">防守位触发 / 自选强弱</div>
          <div class="metric-val num">${realAlertCount} 只触发</div>
          <div class="brand-sub num">自选 ${watchRows.length} 只：红 ${watchUp} / 绿 ${watchDown}</div>
        </div>
      `;

      // 渲染 AI 模拟仓持仓复盘表
      if (!simPos.length) {
        simBody.innerHTML = `<tr><td colspan="8"><div class="empty-box">${sim ? "AI 模拟仓当前空仓" : "AI 模拟仓读取异常"}</div></td></tr>`;
      } else {
        simBody.innerHTML = simPos
          .map((p) => {
            let sigBadge = `<span class="badge">持有中</span>`;
            if (p.signal_status === "stop_hit") sigBadge = `<span class="badge risk-below">触及止损</span>`;
            else if (p.signal_status === "target_hit") sigBadge = `<span class="badge pick-ready">达到止盈</span>`;
            else if (p.signal_status === "no_quote") sigBadge = `<span class="badge risk-unknown">暂无现价</span>`;
            const lockNote = p.locked_shares > 0 ? `<div class="brand-sub num">T+1 锁定 ${p.locked_shares}</div>` : "";
            return `
              <tr>
                <td>
                  <span class="link-code" data-rev-open="${esc(p.thscode)}" data-rev-name="${esc(p.name)}">${esc(p.name)}</span>
                  <div class="stock-code num">${esc(p.thscode)}</div>
                </td>
                <td><span class="badge source-tag">${p.source === "ai" ? "AI " + (p.strategy === "breakout" ? "突破" : "回踩") : "手动"}</span></td>
                <td class="num"><div>${p.shares} / ${p.available_shares}</div>${lockNote}</td>
                <td class="num">${fmtPrice(p.avg_cost, p.thscode)} / ${p.last_price !== null ? fmtPrice(p.last_price, p.thscode) : "--"}</td>
                <td class="num ${colorClass(p.pct_change)}">${p.pct_change !== null && p.pct_change !== undefined ? signPrefix(p.pct_change) + fmtNum(p.pct_change, 2) + "%" : "--"}</td>
                <td class="num ${colorClass(p.unrealized_pnl)}">${p.unrealized_pnl !== null ? `${signPrefix(p.unrealized_pnl)}${fmtNum(p.unrealized_pnl, 2)} (${signPrefix(p.unrealized_pct)}${fmtNum(p.unrealized_pct, 2)}%)` : "--"}</td>
                <td class="num"><div>止损 ${p.stop_price ?? "--"} / 止盈 ${p.target_price ?? "--"}</div><div style="margin-top:2px;">${sigBadge}</div></td>
                <td>
                  <div style="display:flex;gap:6px;flex-wrap:wrap;">
                    <button class="btn sm rev-ai-book" data-code="${esc(p.thscode)}" data-name="${esc(p.name)}" type="button">AI 书本分析</button>
                    <button class="btn sm rev-sim-sell" data-code="${esc(p.thscode)}" type="button" ${p.available_shares <= 0 ? "disabled title='T+1 锁定中'" : ""}>去卖出</button>
                  </div>
                </td>
              </tr>
            `;
          })
          .join("");
      }

      // 渲染本地持仓复盘表
      if (!realRows.length) {
        realBody.innerHTML = `<tr><td colspan="8"><div class="empty-box">暂无本地持仓记录</div></td></tr>`;
      } else {
        realBody.innerHTML = realRows
          .map((r) => {
            const weight = realMv > 0 ? (r.mv / realMv) * 100 : 0;
            return `
              <tr>
                <td>
                  <span class="link-code" data-rev-open="${esc(r.code)}" data-rev-name="${esc(r.name)}">${esc(r.name)}</span>
                  <div class="stock-code num">${esc(r.code)}</div>
                </td>
                <td class="num">${r.shares} 股 (${weight.toFixed(1)}%)</td>
                <td class="num">${fmtPrice(r.cost, r.code)} / ${r.last !== null ? fmtPrice(r.last, r.code) : "--"}</td>
                <td class="num ${colorClass(r.pct)}">${r.pct !== null ? signPrefix(r.pct) + fmtNum(r.pct, 2) + "%" : "--"}</td>
                <td class="num ${colorClass(r.dayPnl)}">${r.dayPnl !== null ? signPrefix(r.dayPnl) + fmtNum(r.dayPnl, 2) : "--"}</td>
                <td class="num ${colorClass(r.totalPnl)}">${r.totalPnl !== null ? `${signPrefix(r.totalPnl)}${fmtNum(r.totalPnl, 2)} (${signPrefix(r.totalPct)}${fmtNum(r.totalPct, 2)}%)` : "--"}</td>
                <td><span class="badge ${r.riskCls} num">${esc(r.riskState)}</span></td>
                <td>
                  <div style="display:flex;gap:6px;flex-wrap:wrap;">
                    <button class="btn sm rev-ai-book" data-code="${esc(r.code)}" data-name="${esc(r.name)}" type="button">AI 书本分析</button>
                    <button class="btn sm rev-go-pos" type="button">调持仓</button>
                  </div>
                </td>
              </tr>
            `;
          })
          .join("");
      }

      // 渲染自选股复盘与策略打分表
      if (!watchRows.length) {
        watchBody.innerHTML = `<tr><td colspan="7"><div class="empty-box">暂无自选股</div></td></tr>`;
      } else {
        watchBody.innerHTML = watchRows
          .map((w) => {
            const sc = w.scored;
            let scoreCell = `<span class="brand-sub">未评分（点击上方按钮）</span>`;
            let planCell = `<span class="brand-sub">--</span>`;
            if (sc && sc._error) {
              scoreCell = `<span class="brand-sub" style="color:var(--up);">评分失败</span><div class="brand-sub">${esc(sc._error)}</div>`;
            } else if (sc) {
              const sVal = Number(sc.score || 0);
              const badgeCls = sc.qualified ? "pick-ready" : sVal >= 45 ? "source-tag" : "pick-closed";
              scoreCell = `<span class="badge ${badgeCls} num">${sVal.toFixed(1)} 分 · ${sc.qualified ? "命中条件" : "未命中"}</span>`;
              planCell = `<span class="num">买点 ${sc.entry ? fmtPrice(sc.entry, w.code) : "--"} / 止损 ${sc.stop ? fmtPrice(sc.stop, w.code) : "--"} / 止盈 ${sc.target ? fmtPrice(sc.target, w.code) : "--"}</span>`;
            }
            return `
              <tr>
                <td>
                  <span class="link-code" data-rev-open="${esc(w.code)}" data-rev-name="${esc(w.name)}">${esc(w.name)}</span>
                  <div class="stock-code num">${esc(w.code)}</div>
                </td>
                <td class="num">${w.last !== null ? fmtPrice(w.last, w.code) : "--"}</td>
                <td class="num ${colorClass(w.pct)}">${w.pct !== null ? signPrefix(w.pct) + fmtNum(w.pct, 2) + "%" : "--"}</td>
                <td class="num">${w.turnover !== null ? fmtMoney(w.turnover) : "--"}</td>
                <td>${scoreCell}</td>
                <td>${planCell}</td>
                <td>
                  <div style="display:flex;gap:6px;flex-wrap:wrap;">
                    <button class="btn sm rev-ai-book" data-code="${esc(w.code)}" data-name="${esc(w.name)}" type="button">AI 书本分析</button>
                    <button class="btn sm rev-watch-sim" data-code="${esc(w.code)}" type="button">模拟买</button>
                  </div>
                </td>
              </tr>
            `;
          })
          .join("");
      }

      const container = document.getElementById("review-sub-portfolio");
      container.querySelectorAll(".rev-ai-book").forEach((btn) => {
        btn.addEventListener("click", () => openAiBookAnalysis(btn.dataset.code, btn.dataset.name));
      });
      container.querySelectorAll("[data-rev-open]").forEach((el) => {
        el.addEventListener("click", () => openStock(el.dataset.revOpen, el.dataset.revName));
      });
      container.querySelectorAll(".rev-go-pos").forEach((btn) => {
        btn.addEventListener("click", () => switchTab("positions", true));
      });
      container.querySelectorAll(".rev-sim-sell").forEach((btn) => {
        btn.addEventListener("click", () => {
          const p = simPos.find((x) => x.thscode === btn.dataset.code);
          if (!p) return;
          openSimTradePrefill({
            side: "sell",
            thscode: p.thscode,
            name: p.name,
            price: p.last_price,
            shares: p.available_shares,
            reason: "复盘中心转入模拟卖出",
          });
        });
      });
      container.querySelectorAll(".rev-watch-sim").forEach((btn) => {
        btn.addEventListener("click", () => {
          const w = watchRows.find((x) => x.code === btn.dataset.code);
          if (!w) return;
          const sc = w.scored && !sc_err(w.scored) ? w.scored : null;
          openSimTradePrefill({
            side: "buy",
            thscode: w.code,
            name: w.name,
            price: w.last,
            stop_price: sc ? sc.stop : null,
            target_price: sc ? sc.target : null,
            reason: sc ? `自选复盘（策略分 ${Number(sc.score).toFixed(1)}）转入` : "自选复盘转入模拟",
          });
        });
      });
    }

    function sc_err(sc) {
      return !sc || Boolean(sc._error);
    }

    async function openAiBookAnalysis(code, name = "") {
      if (REVIEW_MODE || !code) return;
      const modal = document.getElementById("aiBookModal");
      const titleEl = document.getElementById("aiBookModalTitle");
      const subEl = document.getElementById("aiBookModalSub");
      const bodyEl = document.getElementById("aiBookModalBody");
      if (!modal || !bodyEl) return;

      titleEl.textContent = `AI 结合 23 册书深度分析 · ${name || code}`;
      subEl.textContent = code;
      bodyEl.innerHTML = `<div class="empty-box">正在提取近 90 日量价结构、匹配 23 册读书笔记策略图并调用本机 AI 复核，请稍候...</div>`;
      modal.hidden = false;

      try {
        const d = await apiGet(`/api/pick-ai-analysis?thscode=${encodeURIComponent(code)}`);
        const s = d.score_info || {};
        const a = d.analysis || {};
        const ev = Array.isArray(d.evidence) ? d.evidence : [];
        const isModel = a.mode === "neon";
        const usePrice = s.live_price || s.price;
        const booksTags = Array.isArray(a.cited_books) && a.cited_books.length
          ? a.cited_books.map((b) => `<span class="badge">${esc(b)}</span>`).join("")
          : "";
        const evListHtml = ev.length
          ? `<ul class="evidence-book-list" style="margin-top:6px;">${ev
              .map((e) => `<li><span class="evidence-book-meta">${esc(e.book || "")} ${esc(e.locator || "")}</span>：${esc(e.point || "")}</li>`)
              .join("")}</ul>`
          : `<div class="evidence-note">暂无额外书籍定位条目。</div>`;

        bodyEl.innerHTML = `
          <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px;">
            <span class="badge ${isModel ? "pick-ready" : "risk-unknown"}">${isModel ? "AI 书本深度分析 (Neon)" : "规则降级分析"}</span>
            <span class="badge ${s.qualified ? "pick-ready" : "pick-closed"}">${s.qualified ? "命中选股条件" : "未命中选股条件"}</span>
            <span class="badge source-tag num">收盘量价分 ${Number(s.score || 0).toFixed(1)} / 100</span>
            ${booksTags}
          </div>
          <div class="sim-kv-row" style="margin-bottom:10px;">
            <div class="sim-kv-box"><div class="k">现价 / 收盘</div><div class="num">${usePrice ? fmtPrice(usePrice, code) : "--"}</div></div>
            <div class="sim-kv-box"><div class="k">条件买点</div><div class="num">${s.entry ? fmtPrice(s.entry, code) : "--"}</div></div>
            <div class="sim-kv-box"><div class="k">止损位</div><div class="num" style="color:var(--up);">${s.stop ? fmtPrice(s.stop, code) : "--"}</div></div>
            <div class="sim-kv-box"><div class="k">参考止盈位 (2:1)</div><div class="num" style="color:var(--down);">${s.target ? fmtPrice(s.target, code) : "--"}</div></div>
          </div>
          <div class="pick-model-box" style="margin-bottom:10px;">
            <div class="ai-review-box">
              <div><strong>总体评价：</strong>${esc(a.verdict || "")}</div>
              <div><strong>书本战法契合点：</strong>${esc(a.book_match || "")}</div>
              <div><strong>反例与风险警示：</strong>${esc(a.risk_warning || "")}</div>
              <div><strong>次日盯盘确认：</strong>${esc(a.watch_plan || "")}</div>
            </div>
          </div>
          <div class="pick-graph-box" style="margin-bottom:10px;">
            <div><strong>23 册书策略图真实依据</strong> <span class="brand-sub">(${esc(d.graph_mode || "")} · 覆盖 ${d.graph_books || 0} 册)</span></div>
            ${evListHtml}
          </div>
          <div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap;">
            <button id="aiModalOpenStockBtn" class="btn sm" type="button">看 K 线</button>
            <button id="aiModalSimBuyBtn" class="btn sm primary" type="button">去模拟买入</button>
          </div>
        `;
        document.getElementById("aiModalOpenStockBtn").addEventListener("click", () => {
          modal.hidden = true;
          openStock(code, s.name || name || code);
        });
        document.getElementById("aiModalSimBuyBtn").addEventListener("click", () => {
          modal.hidden = true;
          openSimTradePrefill({
            side: "buy",
            thscode: code,
            name: s.name || name || code,
            price: usePrice,
            stop_price: s.stop,
            target_price: s.target,
            reason: `AI 书本分析（${Number(s.score || 0).toFixed(1)}分）转入模拟`,
          });
        });
      } catch (err) {
        bodyEl.innerHTML = `<div class="error-box">分析失败：${esc((err && err.message) || "未知错误")}</div>`;
      }
    }

    document.getElementById("aiBookModalCloseBtn").addEventListener("click", () => {
      document.getElementById("aiBookModal").hidden = true;
    });
    document.getElementById("aiBookModal").addEventListener("click", (e) => {
      if (e.target.id === "aiBookModal") {
        document.getElementById("aiBookModal").hidden = true;
      }
    });

    async function loadReviewCenter(refresh = false) {
      if (REVIEW_MODE) return;
      if (state.reviewSubTab === "portfolio" || !state.reviewPortData || refresh) {
        loadReviewPortfolio(refresh);
      }
      if (state.reviewSubTab === "backtest" && state.reviewBtData?.status === "running") {
        loadReviewBacktest({ isPoll: true });
      }
      if (state.reviewSubTab === "ai") {
        loadReviewAi({ isPoll: false, refresh: false });
      }
      if (state.reviewSubTab === "rolling") {
        loadReviewRolling({ isPoll: false });
      }
      const refreshBtn = document.getElementById("reviewRefreshBtn");
      const asOfEl = document.getElementById("reviewAsOf");
      const warnEl = document.getElementById("reviewWarning");
      showError("reviewError", null);
      if (refreshBtn) {
        refreshBtn.disabled = true;
        refreshBtn.textContent = refresh ? "刷新中..." : "加载中...";
      }
      try {
        const { data, fetchedAt } = await reviewApiGet("/api/review");
        if (state.reviewData && state.reviewData.as_of !== data.as_of) {
          reviewBacktestSeq++;
          stopReviewBacktestPolling(true);
          state.reviewBtCache = {};
          state.reviewBtData = null;
        }
        state.reviewData = data;
        state.reviewFetchedAt = fetchedAt;
        state.loadedTabs.add("review");

        if (asOfEl) {
          const asOf = data && data.as_of ? String(data.as_of) : "--";
          const syncStr = fetchedAt ? ` · 同步于 ${String(fetchedAt).slice(11, 19)}` : "";
          asOfEl.textContent = `基准时间：${asOf}${syncStr}`;
        }
        if (warnEl) {
          warnEl.innerHTML = data && data.warning
            ? `<div class="review-warning-bar">提示：${esc(data.warning)}</div>`
            : "";
        }
        renderReviewTracking();
        renderReviewEvents();
        renderReviewBacktest();
        renderReviewAi();
      } catch (err) {
        showError("reviewError", err);
      } finally {
        if (refreshBtn) {
          refreshBtn.disabled = false;
          refreshBtn.textContent = "刷新复盘";
        }
      }
    }

    function switchReviewSubTab(subTab) {
      if (REVIEW_MODE) return;
      if (subTab !== "backtest") {
        reviewBacktestSeq++;
        stopReviewBacktestPolling(true);
      }
      if (subTab !== "qlib") {
        qlibPollSeq++;
        if (qlibPollTimer !== null) { clearTimeout(qlibPollTimer); qlibPollTimer = null; }
      }
      if (subTab !== "ai") {
        reviewAiSeq++;
        stopReviewAiPolling(true);
      }
      if (subTab !== "rolling") {
        reviewRollingSeq++;
        stopReviewRollingPolling(true);
      }
      state.reviewSubTab = subTab;
      document.querySelectorAll("#tab-review .review-subtab-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.reviewSub === subTab);
      });
      document.querySelectorAll("#tab-review .review-subpanel").forEach((p) => {
        p.classList.toggle("active", p.id === `review-sub-${subTab}`);
      });
      if (subTab === "portfolio" && !state.reviewPortData) {
        loadReviewPortfolio(false);
      }
      if (subTab === "backtest" && state.reviewBtData?.status === "running") {
        loadReviewBacktest({ isPoll: true });
      }
      if (subTab === "qlib" && state.reviewQlibData?.status === "running") {
        loadReviewQlib(true);
      }
      if (subTab === "rolling") {
        loadReviewRolling({ isPoll: false });
      }
      if (subTab === "ai") {
        loadReviewAi({ isPoll: false, refresh: false });
      }
      if (subTab === "warehouse") {
        loadWarehouseStatus(false);
      }
    }

    let qlibPollSeq = 0;
    let qlibPollTimer = null;

    function renderReviewQlib() {
      const data = state.reviewQlibData;
      const badge = document.getElementById("reviewQlibStatus");
      const msgEl = document.getElementById("reviewQlibMessage");
      const qEl = document.getElementById("reviewQlibQuantiles");
      const aEl = document.getElementById("reviewQlibAnnual");
      const fBody = document.getElementById("reviewQlibFactorBody");
      const tSum = document.getElementById("reviewQlibTopkSummary");
      const tWrap = document.getElementById("reviewQlibTopkTrades");
      const tBody = document.getElementById("reviewQlibTradeBody");
      if (!data || !badge) return;

      badge.className = "badge " + (data.status === "ready" ? "pick-ready" : data.status === "error" ? "risk-below" : "pick-running");
      badge.textContent = data.status === "ready" ? "已完成" : data.status === "error" ? "失败" : "计算中";
      if (msgEl) msgEl.textContent = data.message || "";
      if (data.status !== "ready") return;

      const fr = data.factor_report || {};
      const qs = fr.quantiles || [];
      const qSum = fr.quantile_summary || {};
      if (qEl && qs.length) {
        const barsHtml = qs.map((q) => {
          const r5 = q.ret_5d ?? 0;
          const r10 = q.ret_10d ?? 0;
          return `
            <div class="metric-box">
              <div class="metric-label">${esc(q.label || q.quantile)}</div>
              <div class="metric-val num ${colorClass(r5)}">5日 ${signPrefix(r5)}${fmtNum(r5, 2)}%</div>
              <div class="brand-sub num ${colorClass(r10)}">10日 ${signPrefix(r10)}${fmtNum(r10, 2)}%</div>
            </div>
          `;
        }).join("");
        qEl.innerHTML = `
          <div style="margin-bottom:6px;font-size:12px;color:var(--text-dim);">
            <strong>Alpha 合成评分 Q1→Q5 五分层未来平均收益</strong>（区间 ${esc(fr.span || "")} · 日均截面 ${esc(fr.avg_universe_per_day || "--")} 只 ·
            5日多空剪刀差 Q5-Q1：<span class="num ${colorClass(qSum.q5_minus_q1_5d)}">${signPrefix(qSum.q5_minus_q1_5d)}${fmtNum(qSum.q5_minus_q1_5d, 2)}%</span> ·
            10日 Q5-Q1：<span class="num ${colorClass(qSum.q5_minus_q1_10d)}">${signPrefix(qSum.q5_minus_q1_10d)}${fmtNum(qSum.q5_minus_q1_10d, 2)}%</span>）
          </div>
          <div class="summary-row" style="margin-bottom:0;">${barsHtml}</div>
        `;
      }

      const annualList = Array.isArray(fr.annual_stats) ? fr.annual_stats : [];
      if (aEl) {
        if (annualList.length) {
          aEl.innerHTML = `
            <div style="font-size:12px;color:var(--text-dim);margin-bottom:6px;"><strong>分年度因子表现（牛熊跨周期验证）</strong></div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr><th>年份</th><th>抽样截面</th><th>Alpha 5日 IC</th><th>5日 Q5-Q1 差</th><th>当年最强因子</th><th>最强因子 IC</th></tr>
                </thead>
                <tbody>
                  ${annualList.map((yr) => `
                    <tr>
                      <td class="num"><strong>${yr.year}</strong></td>
                      <td class="num">${yr.sample_days}</td>
                      <td class="num ${colorClass(yr.alpha_ic_5d)}">${yr.alpha_ic_5d !== null ? fmtNum(yr.alpha_ic_5d, 4) : "--"}</td>
                      <td class="num ${colorClass(yr.q5_minus_q1_5d)}">${yr.q5_minus_q1_5d !== null ? signPrefix(yr.q5_minus_q1_5d) + fmtNum(yr.q5_minus_q1_5d, 2) + "%" : "--"}</td>
                      <td>${esc(yr.best_factor || "--")}</td>
                      <td class="num ${colorClass(yr.best_factor_ic)}">${yr.best_factor_ic !== null ? fmtNum(yr.best_factor_ic, 4) : "--"}</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          `;
        } else {
          aEl.innerHTML = "";
        }
      }

      const factors = fr.factors || [];
      if (fBody && factors.length) {
        fBody.innerHTML = factors.map((f) => {
          const vCls = f.verdict === "正向显著" ? "pick-ready" : f.verdict === "反向有效" ? "source-tag" : f.verdict === "弱信号参考" ? "pick-partial" : "pick-closed";
          return `
            <tr>
              <td><strong>${esc(f.label)}</strong><div class="brand-sub">${esc(f.desc || "")}</div></td>
              <td>${f.direction > 0 ? "正向" : "反向"}</td>
              <td class="num ${colorClass(f.ic_5d)}">${f.ic_5d !== null ? fmtNum(f.ic_5d, 4) : "--"}</td>
              <td class="num">${f.icir_5d !== null ? fmtNum(f.icir_5d, 3) : "--"}</td>
              <td class="num">${f.pos_rate_5d !== null ? fmtNum(f.pos_rate_5d, 1) + "%" : "--"}</td>
              <td class="num ${colorClass(f.ic_10d)}">${f.ic_10d !== null ? fmtNum(f.ic_10d, 4) : "--"}</td>
              <td class="num">${f.icir_10d !== null ? fmtNum(f.icir_10d, 3) : "--"}</td>
              <td><span class="badge ${vCls}">${esc(f.verdict || "")}</span></td>
            </tr>
          `;
        }).join("");
      }

      const tk = data.topk_report || {};
      if (tSum) {
        const es = tk.execution_stats || {};
        const guardSub = (es.circuit_triggers || es.blocked_limit_up || es.blocked_limit_down || es.blocked_risk_gate || es.scaled_buys)
          ? `<div class="brand-sub">涨跌停拦截 ${Number(es.blocked_limit_up || 0) + Number(es.blocked_limit_down || 0)} 次 · 风控缩容/拦截 ${Number(es.scaled_buys || 0)}/${Number(es.blocked_risk_gate || 0)} 次 · 熔断 ${Number(es.circuit_triggers || 0)} 次 · 恢复 ${Number(es.circuit_recoveries || 0)} 次 · 试探成交 ${Number(es.probe_buys || 0)} 笔</div>`
          : "";
        tSum.innerHTML = `
          <div class="metric-box"><div class="metric-label">Top${tk.topk}-Drop${tk.n_drop} 累计收益</div><div class="metric-val num ${colorClass(tk.total_return_pct)}">${signPrefix(tk.total_return_pct)}${fmtNum(tk.total_return_pct, 2)}%</div><div class="brand-sub num">期末 ${fmtNum(tk.final_equity, 2)} 元</div></div>
          <div class="metric-box"><div class="metric-label">最大回撤</div><div class="metric-val num" style="color:var(--down);">-${fmtNum(tk.max_drawdown_pct, 2)}%</div></div>
          <div class="metric-box"><div class="metric-label">平仓胜率</div><div class="metric-val num">${tk.win_rate_pct !== null && tk.win_rate_pct !== undefined ? fmtNum(tk.win_rate_pct, 1) + "%" : "--"}</div></div>
          <div class="metric-box"><div class="metric-label">换仓成交笔数</div><div class="metric-val num">${tk.trade_count || 0} 笔</div><div class="brand-sub">已平仓 ${tk.closed_trades || 0} 笔</div>${guardSub}</div>
        `;
      }
      const trs = tk.trades || [];
      if (tWrap && tBody) {
        tWrap.hidden = !trs.length;
        tBody.innerHTML = trs.map((t) => `
          <tr>
            <td class="num">${esc(t.date)}</td>
            <td><span class="badge ${t.side === "buy" ? "risk-below" : "pick-ready"}">${t.side === "buy" ? "买入" : "卖出"}</span></td>
            <td>${esc(t.name)} <span class="stock-code num">${esc(t.code)}</span></td>
            <td class="num">${fmtNum(t.price, 2)}</td>
            <td class="num">${t.shares}</td>
            <td class="num">${fmtNum(t.fee, 2)}</td>
            <td class="num ${colorClass(t.pnl)}">${t.pnl !== null && t.pnl !== undefined ? signPrefix(t.pnl) + fmtNum(t.pnl, 2) : "--"}</td>
            <td>${esc(t.reason || "")}</td>
          </tr>
        `).join("");
      }
    }

    async function loadReviewQlib(isPoll = false) {
      if (REVIEW_MODE) return;
      if (!isPoll) {
        qlibPollSeq++;
        if (qlibPollTimer !== null) { clearTimeout(qlibPollTimer); qlibPollTimer = null; }
      }
      const seq = qlibPollSeq;
      const mode = document.getElementById("reviewQlibMode")?.value || "reversal";
      const years = document.getElementById("reviewQlibYears")?.value || "0";
      const topk = document.getElementById("reviewQlibTopk")?.value || "5";
      const drop = document.getElementById("reviewQlibDrop")?.value || "1";
      const runBtn = document.getElementById("reviewQlibRunBtn");
      const errEl = document.getElementById("reviewQlibError");
      if (errEl) errEl.innerHTML = "";
      if (!isPoll && runBtn) { runBtn.disabled = true; runBtn.textContent = "运行中..."; }
      try {
        const { data } = await reviewApiGet(`/api/review/qlib?mode=${encodeURIComponent(mode)}&years=${encodeURIComponent(years)}&topk=${encodeURIComponent(topk)}&n_drop=${encodeURIComponent(drop)}`);
        if (seq !== qlibPollSeq || state.activeTab !== "review" || state.reviewSubTab !== "qlib") return;
        state.reviewQlibData = data;
        renderReviewQlib();
        if (data.status === "running") {
          qlibPollTimer = setTimeout(() => loadReviewQlib(true), 2500);
        } else if (runBtn) {
          runBtn.disabled = false;
          runBtn.textContent = "运行因子体检与 TopK 回测";
        }
      } catch (err) {
        if (errEl) errEl.innerHTML = `<div class="error-box">Qlib 因子体检失败：${esc(err.message || "未知错误")}</div>`;
        if (runBtn) { runBtn.disabled = false; runBtn.textContent = "运行因子体检与 TopK 回测"; }
      }
    }

    document.getElementById("reviewQlibRunBtn").addEventListener("click", () => loadReviewQlib(false));

    document.getElementById("reviewGoSimBtn").addEventListener("click", () => switchTab("sim", true));
    document.getElementById("reviewGoPosBtn").addEventListener("click", () => switchTab("positions", true));
    document.getElementById("reviewWatchScoreBtn").addEventListener("click", async () => {
      if (REVIEW_MODE || state.reviewWatchScoring) return;
      const codes = [...new Set(state.watchlist.map((c) => String(c || "").trim().toUpperCase()).filter(Boolean))];
      if (!codes.length) return;
      const btn = document.getElementById("reviewWatchScoreBtn");
      const statusEl = document.getElementById("reviewWatchScoreStatus");
      state.reviewWatchScoring = true;
      btn.disabled = true;
      btn.textContent = "评分中...";
      try {
        let succeeded = 0;
        let failed = 0;
        for (let i = 0; i < codes.length; i += 3) {
          const chunk = codes.slice(i, i + 3);
          await Promise.all(
            chunk.map(async (code) => {
              try {
                state.reviewWatchScores[code] = await apiGet(`/api/pick-score?thscode=${encodeURIComponent(code)}`);
                succeeded += 1;
              } catch (err) {
                state.reviewWatchScores[code] = { _error: err.message || "请求异常，请重试" };
                failed += 1;
              }
            })
          );
          if (statusEl) statusEl.textContent = `评分中 ${succeeded + failed}/${codes.length} · 成功 ${succeeded} · 失败 ${failed}`;
          renderReviewPortfolio();
        }
        if (statusEl) statusEl.textContent = `本轮成功 ${succeeded} 只，失败 ${failed} 只${failed ? "。可再次点击「一键策略打分」重试。" : "。"}`;
      } finally {
        state.reviewWatchScoring = false;
        btn.disabled = false;
        btn.textContent = "一键策略打分";
      }
    });

    function renderWarehouseStatus(status) {
      state.warehouseStatus = status;
      const badge = document.getElementById("whEngineBadge");
      const sizeEl = document.getElementById("whSizeMeta");
      const syncEl = document.getElementById("whSyncedAt");
      const tablesEl = document.getElementById("whTableCounts");
      const presetsEl = document.getElementById("whPresets");
      const engRaw = String(status?.engine || "unknown").toLowerCase();
      const engLabel = engRaw.includes("duck") ? "DuckDB" : engRaw.includes("sqlite") ? "SQLite" : (status?.engine || "未知");
      if (badge) {
        badge.textContent = engLabel;
        badge.className = `badge ${engRaw.includes("duck") ? "pick-ready" : "source-tag"}`;
      }
      if (sizeEl) {
        const kb = Number(status?.size_kb);
        sizeEl.textContent = Number.isFinite(kb) ? `文件: ${kb.toFixed(1)} KB` : "文件: --";
      }
      if (syncEl) {
        const ts = status?.synced_at ? String(status.synced_at).replace("T", " ").slice(0, 19) : "--";
        syncEl.textContent = `同步: ${ts}`;
      }
      if (tablesEl) {
        const tbls = status?.tables && typeof status.tables === "object" ? Object.entries(status.tables) : [];
        tablesEl.innerHTML = tbls.length
          ? tbls.map(([k, v]) => `<span class="wh-table-chip num">${esc(k)} <strong>${Number(v || 0)}</strong> 行</span>`).join("")
          : `<span class="brand-sub">暂无表记录，点击「同步本地数据入库」初始化数仓</span>`;
      }
      if (presetsEl) {
        const presets = Array.isArray(status?.presets) ? status.presets : [];
        presetsEl.innerHTML = presets.length
          ? presets.map((p, idx) => `<button type="button" class="btn sm wh-preset-btn" data-preset-idx="${idx}">${esc(p.label || p.id || `预设 ${idx + 1}`)}</button>`).join("")
          : `<span class="brand-sub">暂无预设查询</span>`;
        presetsEl.querySelectorAll(".wh-preset-btn").forEach((b) => {
          b.addEventListener("click", () => {
            const p = presets[Number(b.dataset.presetIdx)];
            const sqlInput = document.getElementById("whSqlInput");
            if (p && sqlInput) {
              sqlInput.value = String(p.sql || "");
              runWarehouseQuery();
            }
          });
        });
        const sqlInput = document.getElementById("whSqlInput");
        if (sqlInput && !sqlInput.value.trim() && presets[0]?.sql) {
          sqlInput.value = String(presets[0].sql);
        }
      }
    }

    async function loadWarehouseStatus(silent = false) {
      if (REVIEW_MODE) return;
      const msgEl = document.getElementById("whMsg");
      const refreshBtn = document.getElementById("whRefreshBtn");
      if (refreshBtn) refreshBtn.disabled = true;
      try {
        const data = await privateApiGet("/api/warehouse/status", { silent });
        if (msgEl) msgEl.innerHTML = "";
        renderWarehouseStatus(data);
      } catch (err) {
        if (msgEl) msgEl.innerHTML = `<div class="error-box">读取数仓状态失败：${esc((err && err.message) || err)}</div>`;
      } finally {
        if (refreshBtn) refreshBtn.disabled = false;
      }
    }

    async function syncWarehouse() {
      if (REVIEW_MODE) return;
      const btn = document.getElementById("whSyncBtn");
      const msgEl = document.getElementById("whMsg");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "同步中...";
      }
      if (msgEl) msgEl.innerHTML = `<div class="toast-msg" style="margin-bottom:8px;">正在把本地模拟仓、每日推荐与使用日志同步至数仓...</div>`;
      try {
        const data = await privateApiPostJson("/api/warehouse/sync", {});
        const merged = { ...(state.warehouseStatus || {}), ...data };
        renderWarehouseStatus(merged);
        if (msgEl) msgEl.innerHTML = `<div class="toast-msg" style="margin-bottom:8px;">同步完成（引擎：${esc(data?.engine || "--")}，大小：${fmtNum(data?.size_kb, 1)} KB）。</div>`;
        if (!Array.isArray(state.warehouseStatus?.presets) || !state.warehouseStatus.presets.length) {
          loadWarehouseStatus(true);
        }
      } catch (err) {
        if (msgEl) msgEl.innerHTML = `<div class="error-box">同步失败：${esc((err && err.message) || err)}</div>`;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "同步本地数据入库";
        }
      }
    }

    async function runWarehouseQuery() {
      if (REVIEW_MODE) return;
      const sqlInput = document.getElementById("whSqlInput");
      const limitSel = document.getElementById("whLimitSelect");
      const runBtn = document.getElementById("whRunBtn");
      const metaEl = document.getElementById("whMeta");
      const msgEl = document.getElementById("whMsg");
      const wrap = document.getElementById("whResultWrap");
      const thead = document.getElementById("whResultHead");
      const tbody = document.getElementById("whResultBody");
      const sql = String(sqlInput?.value || "").trim();
      const limit = Number(limitSel?.value || 100) || 100;
      if (!sql) {
        if (msgEl) msgEl.innerHTML = `<div class="error-box">请先输入只读 SELECT / WITH 查询语句，或点击上方预设查询按钮。</div>`;
        return;
      }
      if (runBtn) {
        runBtn.disabled = true;
        runBtn.textContent = "查询中...";
      }
      if (msgEl) msgEl.innerHTML = "";
      try {
        const res = await privateApiPostJson("/api/warehouse/query", { sql, limit });
        const cols = Array.isArray(res?.columns) ? res.columns : [];
        const rows = Array.isArray(res?.rows) ? res.rows : [];
        const elapsed = res?.elapsed_ms !== undefined ? `${Number(res.elapsed_ms).toFixed(1)} ms` : "--";
        if (metaEl) metaEl.textContent = `引擎 ${res?.engine || "--"} · 返回 ${res?.row_count ?? rows.length} 行 · 耗时 ${elapsed}`;
        if (wrap) wrap.hidden = false;
        if (thead) thead.innerHTML = `<tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>`;
        if (tbody) {
          tbody.innerHTML = rows.length
            ? rows.map((r) => `<tr>${cols.map((c, idx) => {
                const val = Array.isArray(r) ? r[idx] : r?.[c];
                const txt = val === null || val === undefined ? "" : (typeof val === "object" ? JSON.stringify(val) : String(val));
                return `<td class="num">${esc(txt)}</td>`;
              }).join("")}</tr>`).join("")
            : `<tr><td colspan="${Math.max(1, cols.length)}" class="brand-sub" style="padding:12px;">查询执行成功，0 行结果。</td></tr>`;
        }
      } catch (err) {
        if (wrap) wrap.hidden = true;
        if (msgEl) msgEl.innerHTML = `<div class="error-box">查询失败：${esc((err && err.message) || err)}</div>`;
      } finally {
        if (runBtn) {
          runBtn.disabled = false;
          runBtn.textContent = "执行查询";
        }
      }
    }

    document.getElementById("whRefreshBtn")?.addEventListener("click", () => loadWarehouseStatus(false));
    document.getElementById("whSyncBtn")?.addEventListener("click", syncWarehouse);
    document.getElementById("whRunBtn")?.addEventListener("click", runWarehouseQuery);
    document.getElementById("whSqlInput")?.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
        e.preventDefault();
        runWarehouseQuery();
      }
    });

    document.querySelectorAll("#tab-review .review-subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchReviewSubTab(btn.dataset.reviewSub || "tracking"));
    });

    document.getElementById("reviewRefreshBtn").addEventListener("click", () => {
      loadReviewCenter(true);
    });

    document.getElementById("reviewExportBtn").addEventListener("click", () => {
      if (REVIEW_MODE) return;
      const review = state.reviewData || {};
      const payload = {
        exported_at: new Date().toISOString(),
        as_of: review.as_of || null,
        warning: review.warning || null,
        portfolio_review: state.reviewPortData || null,
        watchlist_scores: state.reviewWatchScores || {},
        tracking: Array.isArray(review.tracking) ? review.tracking : [],
        events: Array.isArray(review.events) ? review.events : [],
        backtest: state.reviewBtData || null,
        rolling: state.reviewRollingData || null,
        ai_review: state.reviewAiData || null,
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `a-share-review-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
      showReviewGlobalMsg("已导出复盘 JSON 文件。");
      setTimeout(() => showReviewGlobalMsg(""), 2500);
    });

    document.getElementById("reviewTrackSearch").addEventListener("input", (e) => {
      state.reviewTrackFilter.q = e.target.value || "";
      renderReviewTracking();
    });
    document.getElementById("reviewTrackStatus").addEventListener("change", (e) => {
      state.reviewTrackFilter.status = e.target.value || "ALL";
      renderReviewTracking();
    });
    document.getElementById("reviewTrackStrategy").addEventListener("change", (e) => {
      state.reviewTrackFilter.strategy = e.target.value || "ALL";
      renderReviewTracking();
    });
    document.getElementById("reviewTrackResetBtn").addEventListener("click", () => {
      state.reviewTrackFilter = { q: "", status: "ALL", strategy: "ALL" };
      document.getElementById("reviewTrackSearch").value = "";
      document.getElementById("reviewTrackStatus").value = "ALL";
      document.getElementById("reviewTrackStrategy").value = "ALL";
      renderReviewTracking();
    });

    document.getElementById("reviewEventSearch").addEventListener("input", (e) => {
      state.reviewEventFilter.q = e.target.value || "";
      renderReviewEvents();
    });
    document.getElementById("reviewEventKind").addEventListener("change", (e) => {
      state.reviewEventFilter.kind = e.target.value || "ALL";
      renderReviewEvents();
    });
    document.getElementById("reviewEventResetBtn").addEventListener("click", () => {
      state.reviewEventFilter = { q: "", kind: "ALL" };
      document.getElementById("reviewEventSearch").value = "";
      document.getElementById("reviewEventKind").value = "ALL";
      renderReviewEvents();
    });

    document.getElementById("reviewBtParamYears").addEventListener("change", handleReviewBtParamsChange);
    document.getElementById("reviewBtParamStrategy").addEventListener("change", handleReviewBtParamsChange);
    document.getElementById("reviewBtRunBtn").addEventListener("click", () => {
      loadReviewBacktest({ isPoll: false });
    });
    document.getElementById("reviewAiRefreshBtn").addEventListener("click", () => {
      loadReviewAi({ isPoll: false, refresh: true });
    });
    document.getElementById("reviewRollingRefreshBtn").addEventListener("click", () => {
      loadReviewRolling({ isPoll: false });
    });
    document.getElementById("reviewBtSearch").addEventListener("input", (e) => {
      state.reviewBtFilter.q = e.target.value || "";
      state.reviewBtPage = 1;
      state.reviewBtExpandedKey = null;
      renderReviewBacktest();
    });
    document.getElementById("reviewBtStrategy").addEventListener("change", (e) => {
      state.reviewBtFilter.strategy = e.target.value || "ALL";
      state.reviewBtPage = 1;
      state.reviewBtExpandedKey = null;
      renderReviewBacktest();
    });
    document.getElementById("reviewBtExitReason").addEventListener("change", (e) => {
      state.reviewBtFilter.exitReason = e.target.value || "ALL";
      state.reviewBtPage = 1;
      state.reviewBtExpandedKey = null;
      renderReviewBacktest();
    });
    document.getElementById("reviewBtPageSize").addEventListener("change", (e) => {
      state.reviewBtPageSize = Number(e.target.value) || 15;
      state.reviewBtPage = 1;
      state.reviewBtExpandedKey = null;
      renderReviewBacktest();
    });

    window.addEventListener("pagehide", () => {
      stopPicksPolling(true);
      stopReviewBacktestPolling(true);
      stopReviewAiPolling(true);
      stopReviewRollingPolling(true);
    });

    // ---------- 分组导航与 Tab 切换 ----------
    const NAV_GROUPS = {
      home: { label: "首页简报", tabs: [{ id: "home", label: "首页简报" }] },
      portfolio: {
        label: "持仓与模拟",
        tabs: [
          { id: "positions", label: "本地持仓" },
          { id: "sim", label: "AI 模拟仓" },
          { id: "watchlist", label: "自选股" },
        ],
      },
      picks: { label: "AI 选股", tabs: [{ id: "picks", label: "AI 选股" }] },
      stock: { label: "个股K线", tabs: [{ id: "stock", label: "个股K线" }] },
      market: {
        label: "市场情绪",
        tabs: [
          { id: "limitup", label: "涨停池" },
          { id: "ladder", label: "连板天梯" },
          { id: "hot", label: "热股榜" },
          { id: "dragontiger", label: "龙虎榜" },
          { id: "intel", label: "情报中心" },
        ],
      },
      vibe: { label: "投研工作台", tabs: [{ id: "vibe", label: "投研工作台" }] },
      review: { label: "复盘与数仓", tabs: [{ id: "review", label: "复盘与数仓" }] },
    };
    const TAB_TO_GROUP = {};
    Object.entries(NAV_GROUPS).forEach(([grp, cfg]) => {
      cfg.tabs.forEach((t) => { TAB_TO_GROUP[t.id] = grp; });
    });
    const groupLastTab = { portfolio: "positions", market: "limitup" };

    function renderGroupSubnav(activeTab) {
      const bar = document.getElementById("groupSubnav");
      if (!bar) return;
      const group = TAB_TO_GROUP[activeTab] || activeTab;
      const cfg = NAV_GROUPS[group];
      if (!cfg || !Array.isArray(cfg.tabs) || cfg.tabs.length <= 1 || (REVIEW_MODE && group === "portfolio")) {
        bar.hidden = true;
        bar.innerHTML = "";
        return;
      }
      bar.hidden = false;
      bar.innerHTML = `<div class="group-subnav-inner">
        <span class="group-subnav-title">${esc(cfg.label)}</span>
        <div class="group-subnav-pills">${cfg.tabs
          .map((t) => `<button type="button" class="group-subnav-btn${t.id === activeTab ? " active" : ""}" role="tab" aria-selected="${t.id === activeTab ? "true" : "false"}" data-subnav-tab="${esc(t.id)}">${esc(t.label)}</button>`)
          .join("")}</div>
      </div>`;
      bar.querySelectorAll("[data-subnav-tab]").forEach((btn) => {
        btn.addEventListener("click", () => switchTab(btn.dataset.subnavTab, true));
      });
    }

    function switchTab(tab, autoLoad = true) {
      if (REVIEW_MODE && tab === "vibe") return;
      if (REVIEW_MODE && (tab === "picks" || tab === "review" || tab === "home")) return;
      if (tab !== "picks") {
        pickSeq++;
        stopPicksPolling(true);
      }
      if (tab !== "review") {
        reviewBacktestSeq++;
        stopReviewBacktestPolling(true);
        reviewAiSeq++;
        stopReviewAiPolling(true);
        reviewRollingSeq++;
        stopReviewRollingPolling(true);
      }
      if (REVIEW_MODE && (tab === "watchlist" || tab === "positions" || tab === "sim" || tab === "review")) return;
      if (typeof recordTabSwitch === "function") recordTabSwitch(state.activeTab, tab);
      state.activeTab = tab;
      const activeGroup = TAB_TO_GROUP[tab] || tab;
      if (NAV_GROUPS[activeGroup]) groupLastTab[activeGroup] = tab;
      marketPanel.hidden = !["home","stock","vibe"].includes(tab);
      loadMarketOverview();
      document.querySelectorAll(".tab-btn").forEach((b) => {
        const isMatch = b.dataset.group ? b.dataset.group === activeGroup : b.dataset.tab === tab;
        b.classList.toggle("active", isMatch);
      });
      renderGroupSubnav(tab);
      document.querySelectorAll(".tab-panel").forEach((p) => {
        p.classList.toggle("active", p.id === `tab-${tab}`);
      });
      if (tab === "stock" && state.stockData) {
        requestAnimationFrame(drawKline);
      }
      if (autoLoad && (!state.loadedTabs.has(tab) || tab === "home" || tab === "watchlist" || tab === "positions" || tab === "picks" || tab === "sim" || tab === "review")) {
        loadTabData(tab, false);
      }
    }

    let intelSubTab = "sectors";
    let intelSectorTag = "industry";
    const intelLoadedSubs = new Set();

    async function loadIntelSub(sub, refresh = false) {
      const metaEl = document.getElementById("intelMeta");
      try {
        if (sub === "sectors") {
          const data = await apiGet(`/api/intel/sectors?tag=${encodeURIComponent(intelSectorTag)}${refresh ? "&refresh=1" : ""}`);
          if (metaEl && data.fetched_at) metaEl.textContent = `更新时间: ${data.fetched_at.slice(11, 19)}`;
          const cntEl = document.getElementById("intelSectorCount");
          if (cntEl) cntEl.textContent = `共覆盖 ${data.total || 0} 个板块指数`;
          const fmtRows = (arr) => (arr || []).map((r) => {
            const cls = r.pct > 0 ? "up" : r.pct < 0 ? "down" : "flat";
            return `<tr class="intel-sector-row" data-sector-code="${esc(r.thscode)}" data-sector-name="${esc(r.name)}">
              <td><strong>${esc(r.name)}</strong> <span class="stock-code num">${esc(r.thscode)}</span></td>
              <td class="num">${fmtNum(r.last_price, 2)}</td>
              <td class="num ${cls}"><strong>${r.pct > 0 ? "+" : ""}${fmtNum(r.pct, 2)}%</strong></td>
              <td class="num">${r.turnover_yi != null ? fmtNum(r.turnover_yi, 1) + "亿" : "--"}</td>
            </tr>`;
          }).join("") || `<tr><td colspan="4" class="brand-sub">暂无数据</td></tr>`;
          const gb = document.getElementById("intelGainersBody");
          const lb = document.getElementById("intelLosersBody");
          if (gb) gb.innerHTML = fmtRows(data.gainers);
          if (lb) lb.innerHTML = fmtRows(data.losers);
          document.querySelectorAll(".intel-sector-row").forEach((tr) => {
            tr.addEventListener("click", () => loadSectorStocks(tr.dataset.sectorCode, tr.dataset.sectorName));
          });
        } else if (sub === "news") {
          const data = await apiGet(`/api/intel/news${refresh ? "?refresh=1" : ""}`);
          if (metaEl && data.fetched_at) metaEl.textContent = `更新时间: ${data.fetched_at.slice(11, 19)}`;
          const fl = document.getElementById("intelFlashList");
          const tp = document.getElementById("intelTopicList");
          if (fl) {
            fl.innerHTML = (data.flashes || []).map((it) => {
              const tHtml = it.url
                ? `<a class="intel-feed-title" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">${esc(it.title)}</a>`
                : `<div class="intel-feed-title">${esc(it.title)}</div>`;
              return `<div class="intel-feed-item">${tHtml}<div class="intel-feed-meta num">${esc(it.time_str || "最新快讯")}</div>${it.summary ? `<div class="intel-feed-sum">${esc(it.summary)}</div>` : ""}</div>`;
            }).join("") || `<div class="brand-sub">暂无快讯</div>`;
          }
          if (tp) {
            tp.innerHTML = (data.topics || []).map((it) => {
              const tHtml = it.url
                ? `<a class="intel-feed-title" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">${esc(it.title)}</a>`
                : `<div class="intel-feed-title">${esc(it.title)}</div>`;
              const pin = it.pin_label ? `<span class="badge source-tag">${esc(it.pin_label)}</span>` : "";
              const chain = it.propagation_chain ? `<div class="intel-feed-sum">传导链：${esc(it.propagation_chain)}</div>` : "";
              return `<div class="intel-feed-item"><div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">${pin}${tHtml}</div>${chain}</div>`;
            }).join("") || `<div class="brand-sub">暂无热点话题</div>`;
          }
        } else if (sub === "signals") {
          const data = await apiGet(`/api/intel/signals${refresh ? "?refresh=1" : ""}`);
          if (metaEl && data.fetched_at) metaEl.textContent = `更新时间: ${data.fetched_at.slice(11, 19)}`;
          const am = document.getElementById("intelAuctionMeta");
          if (am) am.textContent = `交易日 ${data.trade_date || "--"} · 命中持仓 ${data.mine_hits || 0} 条`;
          const ab = document.getElementById("intelAuctionBody");
          const nb = document.getElementById("intelAbnormalBody");
          if (ab) {
            ab.innerHTML = (data.auction || []).map((r) => {
              const mine = r.is_mine ? ` <span class="badge source-tag">我的持仓</span>` : "";
              const cls = (r.bid_change_pct || 0) > 0 ? "up" : (r.bid_change_pct || 0) < 0 ? "down" : "";
              return `<tr class="intel-sector-row" data-open-code="${esc(r.thscode)}" data-open-name="${esc(r.name)}">
                <td><strong>${esc(r.name)}</strong> <span class="stock-code num">${esc(r.thscode)}</span>${mine}</td>
                <td><span class="badge">${esc(r.warn_name)}</span></td>
                <td class="num">${r.bid_price != null ? fmtNum(r.bid_price, 2) : "--"}</td>
                <td class="num ${cls}">${r.bid_change_pct != null ? `${r.bid_change_pct > 0 ? "+" : ""}${fmtNum(r.bid_change_pct, 2)}%` : "--"}</td>
                <td class="num">${r.bid_amount_wan != null ? fmtNum(r.bid_amount_wan, 1) + "万" : "--"}</td>
              </tr>`;
            }).join("") || `<tr><td colspan="5" class="brand-sub">暂无竞价异动记录</td></tr>`;
            ab.querySelectorAll("[data-open-code]").forEach((tr) => tr.addEventListener("click", () => openStock(tr.dataset.openCode, tr.dataset.openName)));
          }
          if (nb) {
            nb.innerHTML = (data.abnormal || []).map((r) => {
              const mine = r.is_mine ? ` <span class="badge risk-below">我的持仓上榜!</span>` : "";
              return `<tr class="intel-sector-row" data-open-code="${esc(r.thscode)}" data-open-name="${esc(r.name)}">
                <td><strong>${esc(r.name)}</strong> <span class="stock-code num">${esc(r.thscode)}</span>${mine}</td>
                <td><span class="badge risk-touch">${esc(r.monitor_label)}</span></td>
                <td class="num">${esc(r.start_date || "--")}</td>
                <td class="num">${esc(r.end_date || "--")}</td>
              </tr>`;
            }).join("") || `<tr><td colspan="4" class="brand-sub">暂无严重异动监控记录</td></tr>`;
            nb.querySelectorAll("[data-open-code]").forEach((tr) => tr.addEventListener("click", () => openStock(tr.dataset.openCode, tr.dataset.openName)));
          }
        }
        intelLoadedSubs.add(sub);
      } catch (err) {
        if (metaEl) metaEl.textContent = "加载失败";
      }
    }

    async function loadSectorStocks(code, name) {
      const box = document.getElementById("intelConstituentsBox");
      const title = document.getElementById("intelConstituentsTitle");
      const list = document.getElementById("intelConstituentsList");
      if (!box || !list) return;
      box.hidden = false;
      if (title) title.textContent = `${name} (${code}) 成分股`;
      list.innerHTML = `<span class="brand-sub">读取成分股中...</span>`;
      try {
        const data = await apiGet(`/api/intel/sector-stocks?thscode=${encodeURIComponent(code)}`);
        const items = data.items || [];
        list.innerHTML = items.length
          ? items.map((s) => `<button type="button" class="btn sm" data-c-code="${esc(s.thscode)}" data-c-name="${esc(s.name)}">${esc(s.name)} <span class="stock-code num">${esc(s.thscode.split(".")[0])}</span></button>`).join("")
          : `<span class="brand-sub">暂无成分股返回</span>`;
        list.querySelectorAll("[data-c-code]").forEach((b) => b.addEventListener("click", () => openStock(b.dataset.cCode, b.dataset.cName)));
      } catch {
        list.innerHTML = `<span class="brand-sub">成分股加载失败</span>`;
      }
    }

    function loadIntel(refresh = false) {
      state.loadedTabs.add("intel");
      return loadIntelSub(intelSubTab, refresh);
    }

    document.querySelectorAll("[data-intel-sub]").forEach((btn) => {
      btn.addEventListener("click", () => {
        intelSubTab = btn.dataset.intelSub;
        document.querySelectorAll("[data-intel-sub]").forEach((b) => b.classList.toggle("active", b.dataset.intelSub === intelSubTab));
        document.querySelectorAll(".intel-subpanel").forEach((p) => p.classList.toggle("active", p.id === `intel-sub-${intelSubTab}`));
        if (!intelLoadedSubs.has(intelSubTab)) loadIntelSub(intelSubTab, false);
      });
    });
    document.querySelectorAll("[data-sector-tag]").forEach((btn) => {
      btn.addEventListener("click", () => {
        intelSectorTag = btn.dataset.sectorTag;
        document.querySelectorAll("[data-sector-tag]").forEach((b) => b.classList.toggle("active", b.dataset.sectorTag === intelSectorTag));
        loadIntelSub("sectors", false);
      });
    });
    document.getElementById("intelConstituentsClose")?.addEventListener("click", () => {
      const box = document.getElementById("intelConstituentsBox");
      if (box) box.hidden = true;
    });

    function loadTabData(tab, refresh, opts = {}) {
      if (tab === "intel") return loadIntel(refresh);
      if (tab === "vibe" && !REVIEW_MODE) return loadVibe(refresh);
      if (tab === "home" && !REVIEW_MODE) return loadHomeBrief(refresh);
      if (tab === "picks" && !REVIEW_MODE) return loadPicks(refresh);
      if (tab === "sim" && !REVIEW_MODE) return loadSimView(refresh, opts);
      if (tab === "review" && !REVIEW_MODE) return loadReviewCenter(refresh);
      if (REVIEW_MODE && (tab === "watchlist" || tab === "positions" || tab === "sim" || tab === "review")) return;
      if (tab === "stock") return loadStock(refresh, opts);
      if (tab === "limitup") return loadLimitUp(refresh, opts);
      if (tab === "ladder") return loadLadder(refresh);
      if (tab === "hot") return loadHot(refresh, opts);
      if (tab === "dragontiger") return loadDragonTiger(refresh);
      if (tab === "watchlist") return loadWatchlist(refresh, opts);
      if (tab === "positions") return loadPositionsView(refresh, opts);
    }

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const grp = btn.dataset.group;
        const targetTab = grp && NAV_GROUPS[grp]
          ? (groupLastTab[grp] || btn.dataset.defaultTab || NAV_GROUPS[grp].tabs[0].id)
          : (btn.dataset.tab || btn.dataset.defaultTab);
        if (targetTab) switchTab(targetTab, true);
      });
    });

    document.getElementById("refreshBtn").addEventListener("click", () => {
      loadMarketOverview(true);
      loadTabData(state.activeTab, true);
    });

    const AUTO_REFRESH_KEY = "hithink_dashboard_auto_refresh_v1";
    const LIVE_AUTO_TABS = new Set(["positions", "sim", "watchlist", "stock", "limitup", "hot"]);
    let autoRefreshTimer = null;
    let autoRefreshBusy = false;

    function setupAutoRefresh() {
      const sel = document.getElementById("autoRefreshSelect");
      if (!sel || REVIEW_MODE) return;
      const saved = localStorage.getItem(AUTO_REFRESH_KEY);
      if (saved && ["0", "5", "10", "15", "30"].includes(saved)) {
        sel.value = saved;
      }
      const restart = () => {
        if (autoRefreshTimer !== null) {
          clearInterval(autoRefreshTimer);
          autoRefreshTimer = null;
        }
        const sec = Number(sel.value) || 0;
        localStorage.setItem(AUTO_REFRESH_KEY, String(sec));
        if (sec <= 0) return;
        autoRefreshTimer = setInterval(async () => {
          if (document.hidden || REVIEW_MODE || autoRefreshBusy) return;
          if (state.activeTab === "picks") {
            autoRefreshBusy = true;
            try { await loadStrongPicks(); } finally { autoRefreshBusy = false; }
            return;
          }
          if (!LIVE_AUTO_TABS.has(state.activeTab)) return;
          autoRefreshBusy = true;
          try {
            await loadTabData(state.activeTab, false, { silent: true });
          } catch {
          } finally {
            autoRefreshBusy = false;
          }
        }, sec * 1000);
      };
      sel.addEventListener("change", restart);
      restart();
    }
    setupAutoRefresh();

    document.getElementById("toggleWatchBtn").addEventListener("click", () => {
      const code = state.currentCode;
      if (state.watchlist.includes(code)) {
        state.watchlist = state.watchlist.filter((c) => c !== code);
      } else {
        state.watchlist.push(code);
      }
      saveWatchlist();
    });

    document.getElementById("addToPosBtn").addEventListener("click", () => {
      switchTab("positions", true);
      const existing = state.positions.find((p) => p.thscode === state.currentCode);
      setPosFormOpen(true);
      document.getElementById("posCodeInput").value = state.currentCode;
      if (existing) {
        const defense = getRiskDefense(existing.thscode);
        state.editingPosCode = existing.thscode;
        document.getElementById("posSharesInput").value = existing.shares;
        document.getElementById("posCostInput").value = existing.cost;
        document.getElementById("posDefenseInput").value = defense === null ? "" : defense;
        document.getElementById("posNoteInput").value = existing.note || "";
        document.getElementById("posSaveBtn").textContent = "更新持仓";
        document.getElementById("posCancelEditBtn").style.display = "inline-block";
      } else {
        state.editingPosCode = null;
        document.getElementById("posSharesInput").value = "";
        document.getElementById("posCostInput").value = "";
        document.getElementById("posDefenseInput").value = "";
        document.getElementById("posNoteInput").value = "";
        document.getElementById("posSaveBtn").textContent = "保存持仓";
        document.getElementById("posCancelEditBtn").style.display = "none";
      }
      document.getElementById("posSharesInput").focus();
    });

    document.getElementById("simBuyFromStockBtn").addEventListener("click", () => {
      const snap = (state.stockData && state.stockData.snapshot) || {};
      const px = snap.last_price || snap.latest_price || snap.close_price || snap.price || snap.nav || null;
      openSimTradePrefill({
        side: "buy",
        thscode: state.currentCode,
        name: state.currentName,
        price: px,
        reason: "个股看盘转入模拟",
      });
    });

    // 自选股批量导入与导出
    document.getElementById("toggleImportBtn").addEventListener("click", () => {
      const panel = document.getElementById("watchImportPanel");
      panel.classList.toggle("open");
      document.getElementById("watchImportMsg").textContent = "";
      if (panel.classList.contains("open")) {
        document.getElementById("watchImportText").focus();
      }
    });

    document.getElementById("cancelImportBtn").addEventListener("click", () => {
      document.getElementById("watchImportPanel").classList.remove("open");
    });

    document.getElementById("runImportBtn").addEventListener("click", () => {
      const raw = document.getElementById("watchImportText").value;
      const parsed = normalizeAshareCodes(raw);
      const msgEl = document.getElementById("watchImportMsg");
      if (!parsed.length) {
        msgEl.textContent = "未识别到有效的 A 股 6 位股票代码，请检查输入格式";
        return;
      }
      let added = 0;
      for (const code of parsed) {
        if (!state.watchlist.includes(code)) {
          if (state.watchlist.length >= 100) break;
          state.watchlist.push(code);
          added += 1;
        }
      }
      saveWatchlist();
      msgEl.textContent = `共识别 ${parsed.length} 只，新增 ${added} 只（其余已在自选中，总上限 100 只）`;
      document.getElementById("watchImportText").value = "";
      loadWatchlist(false);
    });

    document.getElementById("copyWatchBtn").addEventListener("click", async () => {
      const msgEl = document.getElementById("watchActionMsg");
      const text = state.watchlist.join("\n");
      msgEl.style.display = "block";
      try {
        await navigator.clipboard.writeText(text);
        msgEl.textContent = `已复制 ${state.watchlist.length} 只自选股代码到剪贴板`;
      } catch {
        msgEl.textContent = `当前自选代码：${state.watchlist.join(", ")}`;
      }
      setTimeout(() => {
        msgEl.style.display = "none";
      }, 3500);
    });

    // 本地持仓表单与备份恢复
    function resetPosForm() {
      state.editingPosCode = null;
      document.getElementById("posForm").reset();
      document.getElementById("posSaveBtn").textContent = "保存持仓";
      document.getElementById("posCancelEditBtn").style.display = "none";
    }

    document.getElementById("posCancelEditBtn").addEventListener("click", resetPosForm);

    document.getElementById("posForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const msgEl = document.getElementById("posFormMsg");
      const rawCode = document.getElementById("posCodeInput").value;
      const code = normalizeSingleCode(rawCode);
      const shares = Number(document.getElementById("posSharesInput").value);
      const cost = Number(document.getElementById("posCostInput").value);
      const rawDefense = document.getElementById("posDefenseInput").value.trim();
      const defense = rawDefense === "" ? null : Number(rawDefense);
      const note = document.getElementById("posNoteInput").value.trim();

      msgEl.style.display = "block";
      if (!code) {
        msgEl.textContent = "股票代码无效，请输入 6 位 A 股代码（如 600519 或 300033.SZ）";
        return;
      }
      if (!Number.isFinite(shares) || shares <= 0 || !Number.isInteger(shares)) {
        msgEl.textContent = "持仓股数需为正整数";
        return;
      }
      if (!Number.isFinite(cost) || cost <= 0) {
        msgEl.textContent = "成本价需为大于 0 的数字";
        return;
      }
      if (defense !== null && (!Number.isFinite(defense) || defense <= 0)) {
        msgEl.textContent = "防守位需留空或填写大于 0 的数字";
        return;
      }

      const idx = state.positions.findIndex((p) => p.thscode === code);
      const entry = {
        thscode: code,
        name: idx >= 0 ? state.positions[idx].name : (code === state.currentCode ? state.currentName : ""),
        shares,
        cost,
        note,
        updatedAt: Date.now(),
      };
      if (idx >= 0) {
        state.positions[idx] = entry;
      } else {
        if (state.positions.length >= 100) {
          msgEl.textContent = "本地持仓最多支持 100 只标的";
          return;
        }
        state.positions.push(entry);
      }
      savePositions();
      setRiskPlan(code, defense);
      resetPosForm();
      msgEl.textContent = defense === null
        ? `已保存 ${code} 持仓记录`
        : `已保存 ${code} 持仓记录（防守位 ${fmtPrice(defense, code)} 元）`;
      setTimeout(() => {
        msgEl.style.display = "none";
      }, 2800);
      loadPositionsView(false);
    });

    document.getElementById("syncArchivePosBtn").addEventListener("click", async () => {
      if (REVIEW_MODE) return;
      const msgEl = document.getElementById("posFormMsg");
      const btn = document.getElementById("syncArchivePosBtn");
      btn.disabled = true;
      btn.textContent = "同步中...";
      try {
        const r = await fetch("/api/local-holdings", { headers: { "X-Dashboard-View": "private" }, cache: "no-store" });
        const body = await r.json();
        if (!r.ok || !body.ok || !Array.isArray(body.data?.positions)) {
          throw new Error(body.error || "未能读取本机持仓档案");
        }
        const latest = body.data;
        const latestSig = `${latest.date || ""}::${latest.positions.map((x) => `${x.thscode}:${x.shares}:${x.cost}`).join("|")}`;
        const latestMs = Math.max(Date.parse(latest.date || "") || 0, Date.parse(latest.snapshot?.as_of || "") || 0);
        state.positions = latest.positions.map((x) => ({
          thscode: x.thscode,
          name: x.name,
          shares: x.shares,
          cost: x.cost,
          note: "可用 " + x.available + (x.note ? " · " + x.note : ""),
          updatedAt: latestMs || Date.now(),
        }));
        savePositions();
        localStorage.setItem(POSITIONS_ARCHIVE_SIG_KEY, latestSig);
        msgEl.style.display = "block";
        msgEl.textContent = `已同步本机持仓档案（${latest.date || ""}，共 ${state.positions.length} 只）`;
        setTimeout(() => { msgEl.style.display = "none"; }, 2800);
        loadPositionsView(true);
      } catch (err) {
        msgEl.style.display = "block";
        msgEl.textContent = err.message || "同步本机持仓档案失败";
      } finally {
        btn.disabled = false;
        btn.textContent = "同步本机档案";
      }
    });

    document.getElementById("exportPosBtn").addEventListener("click", () => {
      const payload = {
        version: 1,
        exported_at: new Date().toISOString(),
        watchlist: state.watchlist,
        positions: state.positions,
        risk_plans: state.riskPlans,
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `a-share-local-backup-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
    });

    document.getElementById("importPosBtn").addEventListener("click", () => {
      document.getElementById("importPosFile").click();
    });

    document.getElementById("importPosFile").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      const msgEl = document.getElementById("posFormMsg");
      if (!file) return;
      msgEl.style.display = "block";
      try {
        const text = await file.text();
        const data = JSON.parse(text);
        let posCount = 0;
        if (Array.isArray(data.positions)) {
          const cleaned = [];
          for (const item of data.positions) {
            const c = normalizeSingleCode(item && item.thscode);
            const sh = Number(item && item.shares);
            const co = Number(item && item.cost);
            if (c && Number.isInteger(sh) && sh > 0 && Number.isFinite(co) && co > 0) {
              cleaned.push({
                thscode: c,
                name: String(item.name || ""),
                shares: sh,
                cost: co,
                note: String(item.note || ""),
                updatedAt: Number(item.updatedAt || Date.now()),
              });
            }
          }
          state.positions = cleaned.slice(0, 100);
          savePositions();
          posCount = state.positions.length;
        }
        if (data.risk_plans && typeof data.risk_plans === "object" && !Array.isArray(data.risk_plans)) {
          const nextPlans = {};
          const validCodes = new Set(state.positions.map((p) => p.thscode));
          for (const [k, v] of Object.entries(data.risk_plans)) {
            const c = normalizeSingleCode(k);
            const defVal = v && typeof v === "object" ? Number(v.defense) : Number(v);
            if (c && validCodes.has(c) && Number.isFinite(defVal) && defVal > 0) {
              nextPlans[c] = { defense: defVal, updatedAt: Number((v && v.updatedAt) || Date.now()) };
            }
          }
          state.riskPlans = nextPlans;
          saveRiskPlans();
        }
        if (Array.isArray(data.watchlist)) {
          const wl = normalizeAshareCodes(data.watchlist.join(","));
          if (wl.length) {
            state.watchlist = wl.slice(0, 100);
            saveWatchlist();
          }
        }
        msgEl.textContent = `已从备份恢复 ${posCount} 条持仓记录`;
        loadPositionsView(false);
      } catch (err) {
        msgEl.textContent = `导入失败：${err.message || err}`;
      } finally {
        e.target.value = "";
      }
    });

    function emitKronosUpdated(detail) {
      window.dispatchEvent(new CustomEvent("ashare:kronos-updated", { detail }));
    }

    window.addEventListener("ashare:kronos-hydrate", (ev) => {
      const detail = (ev && ev.detail) || {};
      const code = String(detail.code || "").toUpperCase();
      const kf = detail.forecast;
      if (!code || !kf || code !== String(state.currentCode || "").toUpperCase()) return;
      if (state.kronosLoading || state.kronosForecast) return;
      state.kronosForecast = kf;
      renderKronosSummary();
      drawKline();
    });

    function renderKronosSummary(errMsg) {
      const bar = document.getElementById("kronosSummaryBar");
      const clearBtn = document.getElementById("kronosClearBtn");
      const activeCode = String(state.currentCode || "").toUpperCase();
      if (errMsg) {
        if (bar) {
          bar.hidden = false;
          bar.innerHTML = `<span class="kronos-badge fallback">Kronos 预测失败</span><span>${esc(errMsg)}</span>`;
        }
        if (clearBtn) clearBtn.hidden = true;
        emitKronosUpdated({ code: activeCode, loading: false, forecast: null, error: String(errMsg) });
        return;
      }
      const kf = state.kronosForecast;
      if (!kf || String(kf.thscode || "").toUpperCase() !== activeCode) {
        if (bar) {
          bar.hidden = true;
          bar.innerHTML = "";
        }
        if (clearBtn) clearBtn.hidden = true;
        emitKronosUpdated({ code: activeCode, loading: false, forecast: null, error: null });
        return;
      }
      if (clearBtn) clearBtn.hidden = false;
      if (bar) bar.hidden = false;
      const sm = kf.summary || {};
      const ret = Number(sm.expected_return_pct || 0);
      const retCls = ret > 0 ? "up" : ret < 0 ? "down" : "";
      const isFallback = kf.engine !== "kronos";
      const badgeText = isFallback
        ? `统计基线回退`
        : `${kf.model} · ${String(kf.device || "cpu").toUpperCase()}`;
      const cacheTag = kf.cached ? " · 缓存" : "";
      const reasonHtml = kf.fallback_reason ? ` · <span>原因: ${esc(kf.fallback_reason)}</span>` : "";
      const pl = kf.plan || null;
      const planHtml = pl ? `
        <div class="kronos-plan-row">
          <span class="kronos-action-pill ${esc(pl.action_tone || "neutral")}">${esc(pl.action_label || "区间观望")}</span>
          <span>防守位: <strong style="color:#f97316;">${esc(fmtPrice(pl.defense_price, kf.thscode))}</strong> (${Number(pl.defense_pct || 0).toFixed(2)}%)</span>
          <span>止损位: <strong class="down">${esc(fmtPrice(pl.stop_loss_price, kf.thscode))}</strong> (${Number(pl.stop_loss_pct || 0).toFixed(2)}%)</span>
          <span>止盈位: <strong class="up">${esc(fmtPrice(pl.take_profit_price, kf.thscode))}</strong> (+${Number(pl.take_profit_pct || 0).toFixed(2)}%)</span>
          <span>盈亏比: <strong>${Number(pl.risk_reward_ratio || 0).toFixed(2)}</strong></span>
          ${pl.clamped ? `<span class="brand-sub" title="模型原始极端波动已按 A 股风控区间夹逼">已风控夹逼</span>` : ""}
          <div class="kronos-plan-hint">持仓操作建议：${esc(pl.position_hint || "")}</div>
        </div>` : "";
      if (bar) {
        bar.innerHTML = `
          <span class="kronos-badge ${isFallback ? "fallback" : ""}">${esc(badgeText)}${cacheTag}</span>
          <span>未来 <strong>${esc(kf.pred_len)}</strong> 日末价: <strong>${esc(fmtPrice(sm.pred_close, kf.thscode))}</strong></span>
          <span>预期涨跌: <strong class="${retCls}">${ret >= 0 ? "+" : ""}${ret.toFixed(2)}%</strong></span>
          <span>区间: <strong class="down">${Number(sm.max_downside_pct || 0).toFixed(2)}%</strong> ~ <strong class="up">+${Number(sm.max_upside_pct || 0).toFixed(2)}%</strong></span>
          <span>看涨概率: <strong>${Number(sm.up_prob_pct || 0).toFixed(1)}%</strong> (${esc(sm.direction || "震荡")})</span>
          <span>耗时: ${esc(kf.elapsed_ms || 0)}ms${reasonHtml}</span>
          ${planHtml}
          <div class="kronos-disclaimer">${esc(sm.disclaimer || "仅基于历史量价推演，不构成投资建议。")}</div>
        `;
      }
      emitKronosUpdated({ code: String(kf.thscode || activeCode).toUpperCase(), loading: false, forecast: kf, error: null });
    }

    function clearKronosForecast() {
      state.kronosForecast = null;
      renderKronosSummary();
      drawKline();
    }

    async function runKronosForecast(refresh = false) {
      if (state.kronosLoading) return;
      const btn = document.getElementById("kronosPredictBtn");
      const modelEl = document.getElementById("kronosModelSelect");
      const daysEl = document.getElementById("kronosDaysSelect");
      const bar = document.getElementById("kronosSummaryBar");
      const code = String(state.currentCode || "").toUpperCase();
      const model = modelEl ? modelEl.value : "Kronos-small";
      const days = daysEl ? Number(daysEl.value) : 5;
      if (!code) return;

      state.kronosLoading = true;
      if (btn) {
        btn.disabled = true;
        btn.textContent = "推理中...";
      }
      if (bar) {
        bar.hidden = false;
        bar.innerHTML = `<span class="kronos-badge">${esc(model)}</span><span>正在推演未来 ${days} 个交易日 K 线路径（首次加载需下载权重，请稍候）...</span>`;
      }
      emitKronosUpdated({ code, loading: true, forecast: null, error: null, days, model });
      try {
        if (typeof trackEvent === "function") {
          trackEvent("kronos_forecast", code, `${model}:${days}d`);
        }
        const url = `/api/kronos/forecast?thscode=${encodeURIComponent(code)}&days=${days}&model=${encodeURIComponent(model)}${refresh ? "&refresh=1" : ""}`;
        const data = await apiGet(url);
        state.kronosForecast = data;
        renderKronosSummary();
        drawKline();
      } catch (err) {
        renderKronosSummary(err.message || String(err));
      } finally {
        state.kronosLoading = false;
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Kronos AI 预测";
        }
      }
    }

    document.getElementById("kronosPredictBtn")?.addEventListener("click", () => runKronosForecast(false));
    document.getElementById("kronosClearBtn")?.addEventListener("click", () => clearKronosForecast());

    function renderKronosCellHtml(code, name, scope) {
      const key = String(code || "").toUpperCase();
      const kf = state.kronosBatchMap && state.kronosBatchMap[key];
      if (!kf) {
        const err = state.kronosBatchErrors && state.kronosBatchErrors[key];
        if (err) return `<span class="brand-sub" title="${esc(err)}">失败</span>`;
        return `<span class="brand-sub">--</span>`;
      }
      const sm = kf.summary || {};
      const pl = kf.plan || null;
      const ret = Number(sm.expected_return_pct || 0);
      const retCls = ret > 0 ? "up" : ret < 0 ? "down" : "";
      const prob = Number(sm.up_prob_pct || 0).toFixed(0);
      const dir = sm.direction || "震荡";
      const tag = kf.engine === "kronos" ? "" : "基线 · ";
      const hintTitle = pl
        ? `${pl.position_hint || ""}\n点击进入个股 K 线查看预测区间与关键价位`
        : "点击进入个股 K 线查看 Kronos 预测区间";
      const applyBtnHtml = pl
        ? (scope === "positions"
            ? `<button type="button" class="kronos-apply-btn" data-kronos-apply-def="${esc(key)}" data-price="${esc(pl.defense_price)}">套用防守位</button>`
            : scope === "sim"
              ? `<button type="button" class="kronos-apply-btn" data-kronos-apply-sim="${esc(key)}" data-stop="${esc(pl.stop_loss_price)}" data-target="${esc(pl.take_profit_price)}">套用止损止盈</button>`
              : "")
        : "";
      const pricesHtml = pl ? `
        <div class="kronos-cell-plan num">
          <span>防 ${esc(fmtPrice(pl.defense_price, key))}</span>
          <span>损 ${esc(fmtPrice(pl.stop_loss_price, key))}</span>
          <span>盈 ${esc(fmtPrice(pl.take_profit_price, key))}</span>
        </div>` : "";
      const footerHtml = pl ? `
        <div class="kronos-cell-footer">
          <span class="kronos-action-pill ${esc(pl.action_tone || "neutral")}">${esc(pl.action_label || "观望")}</span>
          ${applyBtnHtml}
        </div>` : "";
      return `<div class="kronos-cell-wrap">
        <button type="button" class="kronos-cell-btn" data-kronos-open="${esc(key)}" data-kronos-name="${esc(name || key)}" title="${esc(hintTitle)}">
          <span class="num ${retCls}"><strong>${ret >= 0 ? "+" : ""}${ret.toFixed(2)}%</strong> · ${esc(dir)}</span>
          <span class="kronos-cell-meta num">${esc(tag)}看涨 ${prob}%</span>
        </button>
        ${pricesHtml}
        ${footerHtml}
      </div>`;
    }

    function bindKronosCellClicks(rootEl) {
      if (!rootEl) return;
      rootEl.querySelectorAll("[data-kronos-open]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const code = String(btn.dataset.kronosOpen || "").toUpperCase();
          const name = btn.dataset.kronosName || code;
          const kf = state.kronosBatchMap && state.kronosBatchMap[code];
          if (kf) {
            state.kronosForecast = kf;
          }
          openStock(code, name);
        });
      });
      rootEl.querySelectorAll("[data-kronos-apply-def]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const code = String(btn.dataset.kronosApplyDef || "").toUpperCase();
          const price = Number(btn.dataset.price);
          if (!code || !Number.isFinite(price) || price <= 0) return;
          setRiskPlan(code, price);
          const msgEl = document.getElementById("posFormMsg");
          if (msgEl) {
            msgEl.style.display = "block";
            msgEl.style.color = "";
            msgEl.textContent = `已将 ${code} 防守位更新为 ${fmtPrice(price, code)}（来自 Kronos AI 预测计划）`;
          }
          loadPositionsView(false);
        });
      });
      rootEl.querySelectorAll("[data-kronos-apply-sim]").forEach((btn) => {
        btn.addEventListener("click", async (e) => {
          e.stopPropagation();
          const code = String(btn.dataset.kronosApplySim || "").toUpperCase();
          const stopPrice = Number(btn.dataset.stop);
          const targetPrice = Number(btn.dataset.target);
          if (!code || !Number.isFinite(stopPrice) || !Number.isFinite(targetPrice)) return;
          btn.disabled = true;
          btn.textContent = "套用中...";
          try {
            const res = await apiPostJson("/api/sim/plan", {
              thscode: code,
              stop_price: stopPrice,
              target_price: targetPrice,
              note: "Kronos AI 预测计划",
            });
            renderSimPortfolio(res.portfolio);
            renderKronosBatchBar("sim");
            showSimMsg("simProposalMsg", `已套用 ${code} 止损 ${fmtPrice(stopPrice, code)} / 止盈 ${fmtPrice(targetPrice, code)}`);
          } catch (err) {
            btn.disabled = false;
            btn.textContent = "套用止损止盈";
            showSimMsg("simProposalMsg", err.message || "套用止损止盈失败", true);
          }
        });
      });
    }

    function renderKronosBatchBar(scope, errMsg) {
      const barId = scope === "sim" ? "simKronosBar" : scope === "picks" ? "pickKronosBar" : scope === "watchlist" ? "watchKronosBar" : "posKronosBar";
      const bar = document.getElementById(barId);
      if (!bar) return;
      if (errMsg) {
        bar.hidden = false;
        bar.innerHTML = `<span class="kronos-badge fallback">Kronos 预测失败</span><span>${esc(errMsg)}</span>`;
        return;
      }
      const list = scope === "sim"
        ? ((state.simPortfolio && state.simPortfolio.positions) || []).map((p) => ({
            code: String(p.thscode || "").toUpperCase(),
            mv: Number(p.market_value || 0),
          }))
        : scope === "picks"
          ? ((state.lastPicksData && Array.isArray(state.lastPicksData.items)) ? state.lastPicksData.items : []).map((it) => ({
              code: String((it && (it.code || it.thscode)) || "").toUpperCase(),
              mv: 1,
            })).filter((x) => x.code)
          : scope === "watchlist"
            ? (state.watchlist || []).map((c) => ({ code: String(c || "").toUpperCase(), mv: 1 })).filter((x) => x.code)
            : (state.positions || []).map((p) => {
                const c = String(p.thscode || "").toUpperCase();
                const px = Number((state.posSnapMap && state.posSnapMap[c]?.last_price) || p.cost || 0);
                return { code: c, mv: Math.max(0, Number(p.shares || 0) * px) };
              });
      const matched = list
        .map((x) => ({ ...x, kf: state.kronosBatchMap[x.code] }))
        .filter((x) => x.kf && x.kf.summary);
      if (!matched.length) {
        bar.hidden = true;
        bar.innerHTML = "";
        return;
      }
      let totalMv = 0;
      let weightedRet = 0;
      let bull = 0, flat = 0, bear = 0;
      let hasFallback = false;
      for (const m of matched) {
        const w = m.mv > 0 ? m.mv : 1;
        totalMv += w;
        weightedRet += w * Number(m.kf.summary.expected_return_pct || 0);
        const dir = m.kf.summary.direction;
        if (dir === "偏多") bull += 1;
        else if (dir === "偏空") bear += 1;
        else flat += 1;
        if (m.kf.engine !== "kronos") hasFallback = true;
      }
      const avgRet = totalMv > 0 ? weightedRet / totalMv : 0;
      const retCls = avgRet > 0 ? "up" : avgRet < 0 ? "down" : "";
      const meta = state.kronosBatchMeta || {};
      const badgeText = hasFallback
        ? `部分/全部回退基线`
        : `${meta.model || matched[0].kf.model || "Kronos"} · ${String(meta.device || matched[0].kf.device || "cpu").toUpperCase()}`;
      const elapsedText = meta.elapsed_ms ? ` · 耗时 ${meta.elapsed_ms}ms` : "";
      const avgLabel = (scope === "picks" || scope === "watchlist") ? "等权平均预期(5日)" : "市值加权预期(5日)";
      const clickHint = scope === "picks" ? "点击卡片预测框可跳 K 线看区间" : "点击单行预测可跳 K 线看区间";
      bar.hidden = false;
      bar.innerHTML = `
        <span class="kronos-badge ${hasFallback ? "fallback" : ""}">${esc(badgeText)}</span>
        <span>已预测 <strong>${matched.length}/${list.length}</strong> 只</span>
        <span>${avgLabel}: <strong class="${retCls}">${avgRet >= 0 ? "+" : ""}${avgRet.toFixed(2)}%</strong></span>
        <span>分布: <strong class="up">偏多 ${bull}</strong> / 震荡 ${flat} / <strong class="down">偏空 ${bear}</strong></span>
        <span>${clickHint}${elapsedText}</span>
        <div class="kronos-disclaimer">仅基于历史量价序列的模型推演，不包含公告/突发消息/政策面，不构成投资建议。</div>
      `;
    }

    async function runKronosBatch(scope) {
      if (REVIEW_MODE || state.kronosBatchLoading) return;
      const isSim = scope === "sim";
      const isPicks = scope === "picks";
      const isWatch = scope === "watchlist";
      const btnId = isSim ? "simKronosBtn" : isPicks ? "pickKronosBtn" : isWatch ? "watchKronosBtn" : "posKronosBtn";
      const selId = isSim ? "simKronosModelSelect" : isPicks ? "pickKronosModelSelect" : isWatch ? "watchKronosModelSelect" : "posKronosModelSelect";
      const barId = isSim ? "simKronosBar" : isPicks ? "pickKronosBar" : isWatch ? "watchKronosBar" : "posKronosBar";
      const idleLabel = isPicks ? "Kronos 批量预演" : isWatch ? "Kronos 自选预测" : "Kronos 持仓预测";
      const btn = document.getElementById(btnId);
      const sel = document.getElementById(selId);
      const bar = document.getElementById(barId);
      const model = sel ? sel.value : "Kronos-small";
      const rawCodes = isSim
        ? ((state.simPortfolio && state.simPortfolio.positions) || []).map((p) => String(p.thscode || "").toUpperCase())
        : isPicks
          ? ((state.lastPicksData && Array.isArray(state.lastPicksData.items)) ? state.lastPicksData.items : []).map((it) => String((it && (it.code || it.thscode)) || "").toUpperCase())
          : isWatch
            ? (state.watchlist || []).map((c) => String(c || "").toUpperCase())
            : (state.positions || []).map((p) => String(p.thscode || "").toUpperCase());
      const codes = Array.from(new Set(rawCodes.filter(Boolean)));
      if (!codes.length) {
        renderKronosBatchBar(scope, isPicks ? "当前暂无推荐股标的" : isWatch ? "当前无自选股标的" : "当前无持仓标的");
        return;
      }
      state.kronosBatchLoading = true;
      if (btn) {
        btn.disabled = true;
        btn.textContent = "推理中...";
      }
      if (bar) {
        bar.hidden = false;
        bar.innerHTML = `<span class="kronos-badge">${esc(model)}</span><span>正在批量推演 ${codes.length} 只${isPicks ? "推荐股" : isWatch ? "自选股" : "持仓"}未来 5 个交易日走势（一次加载模型，请稍候）...</span>`;
      }
      try {
        if (typeof trackEvent === "function") {
          trackEvent("kronos_batch", scope, `${model}:${codes.length}`);
        }
        const data = await privateApiPostJson("/api/kronos/batch", {
          codes,
          days: 5,
          model,
          samples: 5,
        });
        if (data && data.items) {
          Object.assign(state.kronosBatchMap, data.items);
        }
        state.kronosBatchErrors = (data && data.errors) || {};
        state.kronosBatchMeta = {
          engine: data?.engine,
          model: data?.model,
          device: data?.device,
          elapsed_ms: data?.elapsed_ms,
        };
        renderPositionsTableOnly();
        if (state.simPortfolio) renderSimPortfolio(state.simPortfolio);
        if (state.lastPicksData) renderPicksView(state.lastPicksData, state.lastPicksFetchedAt);
        if (state.lastWatchlistData) renderWatchlistTable();
        // T-P1-04: 默认不在持仓表顶部自动展开 Kronos 摘要条，点击行展开或点「Kronos 持仓预测」再显示
        renderKronosBatchBar("sim");
        renderKronosBatchBar("picks");
        renderKronosBatchBar("watchlist");
      } catch (err) {
        renderKronosBatchBar(scope, err.message || String(err));
      } finally {
        state.kronosBatchLoading = false;
        if (btn) {
          btn.disabled = false;
          btn.textContent = idleLabel;
        }
      }
    }

    document.getElementById("posKronosBtn")?.addEventListener("click", () => runKronosBatch("positions"));
    document.getElementById("simKronosBtn")?.addEventListener("click", () => runKronosBatch("sim"));
    document.getElementById("pickKronosBtn")?.addEventListener("click", () => runKronosBatch("picks"));
    document.getElementById("watchKronosBtn")?.addEventListener("click", () => runKronosBatch("watchlist"));

    let lastMarketKronosSnap = null;
    function renderMarketKronosPanel(data, fallbackModel = "Kronos-small", opts = {}) {
      lastMarketKronosSnap = data;
      const autoCollapsed = Boolean(opts && opts.collapsed);
      const panel = document.getElementById("marketKronosPanel");
      if (!panel || !data || !Array.isArray(data.indexes) || !data.indexes.length) return;
      const ms = data.market_summary || {};
      const indexes = data.indexes;
      const isFallback = data.engine !== "kronos";
      const badgeText = isFallback
        ? "统计基线回退"
        : `${data.model || fallbackModel} · ${String(data.device || "cpu").toUpperCase()}`;
      const avgRet = Number(ms.avg_return_pct || 0);
      const avgCls = avgRet > 0 ? "up" : avgRet < 0 ? "down" : "";
      const ranAtText = data.ran_at ? ` · 更新 ${String(data.ran_at).slice(0, 19).replace("T", " ")}` : "";
      const cardsHtml = indexes.map((idx) => {
        const f = idx.forecast;
        if (!f || !f.summary) {
          return `<div class="market-kronos-card">
            <div class="market-kronos-card-top"><strong>${esc(idx.name)}</strong><span class="stock-code num">${esc(idx.code)}</span></div>
            <div class="brand-sub">暂无预测：${esc(idx.error || "数据缺失")}</div>
          </div>`;
        }
        const sm = f.summary;
        const pl = f.plan || {};
        const ret = Number(sm.expected_return_pct || 0);
        const rCls = ret > 0 ? "up" : ret < 0 ? "down" : "";
        const lc = Number(f.last_close || 0);
        const pc = Number(sm.pred_close || 0);
        const prob = Number(sm.up_prob_pct || 0).toFixed(0);
        return `<div class="market-kronos-card">
          <div class="market-kronos-card-top">
            <strong>${esc(idx.name)}</strong>
            <span class="kronos-action-pill ${esc(pl.action_tone || "neutral")}">${esc(sm.direction || "震荡")}</span>
          </div>
          <div class="market-kronos-pts num">${lc.toFixed(2)} → <strong class="${rCls}">${pc.toFixed(2)}</strong></div>
          <div class="market-kronos-meta num">
            <span class="${rCls}"><strong>${ret >= 0 ? "+" : ""}${ret.toFixed(2)}%</strong></span>
            <span>看涨 ${prob}%</span>
          </div>
          ${pl.defense_price ? `<div class="market-kronos-meta num">
            <span>支撑 ${Number(pl.defense_price).toFixed(2)}</span>
            <span>压力 ${Number(pl.take_profit_price).toFixed(2)}</span>
          </div>` : ""}
        </div>`;
      }).join("");
      panel.hidden = autoCollapsed;
      const kBtn = document.getElementById("marketKronosBtn");
      if (kBtn && !marketKronosLoading) kBtn.textContent = panel.hidden ? "大盘预测 ▾" : "收起大盘预测";
      panel.innerHTML = `
        <div class="market-kronos-head">
          <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;">
            <span class="kronos-badge ${isFallback ? "fallback" : ""}">${esc(badgeText)}</span>
            <span class="kronos-action-pill ${esc(ms.tone || "neutral")}">${esc(ms.stance || "大盘震荡分化")}</span>
            <span>均值预期(5日): <strong class="num ${avgCls}">${avgRet >= 0 ? "+" : ""}${avgRet.toFixed(2)}%</strong></span>
            <span class="num"><strong class="up">偏多 ${ms.bull_count || 0}</strong> / 震荡 ${ms.flat_count || 0} / <strong class="down">偏空 ${ms.bear_count || 0}</strong></span>
            <span class="brand-sub">耗时 ${esc(data.elapsed_ms || 0)}ms${esc(ranAtText)}</span>
          </div>
          <button type="button" class="btn sm" id="marketKronosCloseBtn">收起</button>
        </div>
        <div style="font-size:12.5px;color:var(--text);"><strong>仓位建议：</strong>${esc(ms.position_suggestion || "")}</div>
        <div class="market-kronos-grid">${cardsHtml}</div>
        <div class="kronos-disclaimer">${esc(ms.disclaimer || "仅基于历史量价序列的模型推演，不构成投资建议。")}</div>
      `;
      document.getElementById("marketKronosCloseBtn")?.addEventListener("click", () => {
        panel.hidden = true;
        const kBtn = document.getElementById("marketKronosBtn");
        if (kBtn && !marketKronosLoading) kBtn.textContent = "大盘预测 ▾";
      });
    }

    async function loadLatestMarketKronosSnapshot() {
      try {
        const res = await fetch("/api/kronos/market/latest", { cache: "no-store" });
        if (!res.ok) return;
        const body = await res.json().catch(() => null);
        const snap = body && body.ok ? body.data : null;
        if (snap && Array.isArray(snap.indexes) && snap.indexes.length) {
          renderMarketKronosPanel(snap, "Kronos-small", { collapsed: true });
        }
      } catch {}
    }

    let marketKronosLoading = false;
    async function runMarketKronosForecast(refresh = false) {
      if (marketKronosLoading) return;
      const btn = document.getElementById("marketKronosBtn");
      const sel = document.getElementById("marketKronosModelSelect");
      const panel = document.getElementById("marketKronosPanel");
      if (!panel) return;
      const model = sel ? sel.value : "Kronos-small";
      marketKronosLoading = true;
      if (btn) {
        btn.disabled = true;
        btn.textContent = "推演中...";
      }
      panel.hidden = false;
      panel.innerHTML = `<div class="market-kronos-head"><span class="kronos-badge">${esc(model)}</span><span>正在一次加载模型批量推演 6 大指数未来 5 个交易日走势...</span></div>`;
      try {
        if (typeof trackEvent === "function") {
          trackEvent("kronos_market", model, "5d");
        }
        const url = `/api/kronos/market?days=5&model=${encodeURIComponent(model)}${refresh ? "&refresh=1" : ""}`;
        const data = await apiGet(url);
        renderMarketKronosPanel(data, model);
      } catch (err) {
        panel.innerHTML = `<div class="market-kronos-head"><span class="kronos-badge fallback">大盘预测失败</span><span>${esc(err.message || String(err))}</span><button type="button" class="btn sm" id="marketKronosCloseBtn">收起</button></div>`;
        document.getElementById("marketKronosCloseBtn")?.addEventListener("click", () => {
          panel.hidden = true;
        });
      } finally {
        marketKronosLoading = false;
        if (btn) {
          btn.disabled = false;
          btn.textContent = "大盘预测";
        }
      }
    }

    document.getElementById("marketKronosBtn")?.addEventListener("click", () => {
      const panel = document.getElementById("marketKronosPanel");
      if (panel && lastMarketKronosSnap && panel.innerHTML.trim()) {
        panel.hidden = !panel.hidden;
        const kBtn = document.getElementById("marketKronosBtn");
        if (kBtn && !marketKronosLoading) kBtn.textContent = panel.hidden ? "大盘预测 ▾" : "收起大盘预测";
        return;
      }
      runMarketKronosForecast(false);
    });

    document.querySelectorAll(".range-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".range-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.currentDays = Number(btn.dataset.days);
        loadStock(false);
      });
    });

    document.getElementById("limitupFilter").addEventListener("input", renderLimitUp);

    document.querySelectorAll(".dt-type-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".dt-type-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.dtBoardType = btn.dataset.type;
        loadDragonTiger(false);
      });
    });

    document.getElementById("dtQueryBtn").addEventListener("click", () => {
      state.dtDate = document.getElementById("dtDateInput").value || "";
      loadDragonTiger(false);
    });

    document.getElementById("dtClearDateBtn").addEventListener("click", () => {
      document.getElementById("dtDateInput").value = "";
      state.dtDate = "";
      loadDragonTiger(false);
    });

    // K 线鼠标悬停交互
    const klineCanvas = document.getElementById("klineCanvas");
    klineCanvas.addEventListener("mousemove", (e) => {
      const bars = (state.stockData && state.stockData.history) || [];
      if (!bars.length) return;
      const rect = klineCanvas.getBoundingClientRect();
      const padL = 12;
      const padR = 64;
      const plotW = rect.width - padL - padR;
      const x = e.clientX - rect.left - padL;
      const idx = Math.max(0, Math.min(bars.length - 1, Math.floor((x / plotW) * bars.length)));
      if (idx !== state.hoverIdx) {
        state.hoverIdx = idx;
        drawKline();
      }
    });
    klineCanvas.addEventListener("mouseleave", () => {
      state.hoverIdx = -1;
      drawKline();
    });
    window.addEventListener("resize", () => {
      if (state.activeTab === "stock" && state.stockData) drawKline();
    });

    // 顶部防抖搜索
    let searchTimer = null;
    const searchInput = document.getElementById("globalSearchInput");
    const searchDropdown = document.getElementById("searchDropdown");

    searchInput.addEventListener("input", () => {
      clearTimeout(searchTimer);
      const q = searchInput.value.trim();
      if (!q) {
        searchDropdown.classList.remove("open");
        searchDropdown.innerHTML = "";
        return;
      }
      searchTimer = setTimeout(async () => {
        try {
          const data = await apiGet(`/api/search?q=${encodeURIComponent(q)}`);
          const items = data.item || [];
          if (!items.length) {
            searchDropdown.innerHTML = `<div class="search-item"><span class="search-item-code">未找到相关标的</span></div>`;
            searchDropdown.classList.add("open");
            return;
          }
          searchDropdown.innerHTML = items
            .map(
              (x) => `
            <div class="search-item" data-code="${esc(x.thscode)}" data-name="${esc(x.name)}">
              <div class="search-item-main">
                <span class="search-item-name">${esc(x.name)}</span>
                <span class="search-item-code num">${esc(x.thscode)}</span>
              </div>
              ${REVIEW_MODE ? "" : `<button class="btn sm add-watch-quick" data-code="${esc(x.thscode)}" type="button">+ 自选</button>`}
            </div>`
            )
            .join("");
          searchDropdown.classList.add("open");

          searchDropdown.querySelectorAll(".search-item[data-code]").forEach((row) => {
            row.addEventListener("click", (e) => {
              if (e.target.closest(".add-watch-quick")) return;
              searchDropdown.classList.remove("open");
              openStock(row.dataset.code, row.dataset.name);
            });
          });
          searchDropdown.querySelectorAll(".add-watch-quick").forEach((btn) => {
            btn.addEventListener("click", (e) => {
              e.stopPropagation();
              const c = btn.dataset.code;
              if (!state.watchlist.includes(c)) {
                state.watchlist.push(c);
                saveWatchlist();
              }
              btn.textContent = "✓ 已加";
            });
          });
        } catch {
          searchDropdown.classList.remove("open");
        }
      }, 280);
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".search-box")) {
        searchDropdown.classList.remove("open");
      }
    });

    const monitorKey = "ashare-monitor-owner";
    let monitorVersion = null;
    try { if (!REVIEW_MODE) monitorVersion = localStorage.getItem(monitorKey); } catch {}
    let monitorQueue = Promise.resolve();
    function showMonitor(info) {
      if (!info) return;
      document.getElementById("monitorStatus").textContent =
        (info.enabled ? "已开启 · " : "") + info.state + " · 本地防守位 " + info.count + " 条" +
        (info.checked ? " · 最近检查 " + info.checked.slice(0,19).replace("T"," ") : "");
    }
    function monitorRules() {
      if (!localStorage.getItem(POSITIONS_KEY)) return [];
      return state.positions.filter(p => Number(p.shares)>0 && getRiskDefense(p.thscode)>0)
        .map(p => ({code:p.thscode, defense:Number(getRiskDefense(p.thscode))}));
    }
    function syncMonitor(enabled, manual=false) {
      if (REVIEW_MODE || (!manual && !monitorVersion)) return;
      const items = enabled ? monitorRules() : [];
      if (enabled && manual) {
        if (!alertConfigState.has_feishu_webhook) {
          showMonitor({state:"请先绑定并保存飞书 Webhook", count:items.length});
          return;
        }
        const summary = items.map(i => i.code + " 防守位 " + i.defense).join("\n");
        if (!confirm("确认用以下规则替换本机监控？交易时段将向已绑定飞书推送触发的代码、价格与阈值。\n" +
                     (summary || "无本地防守位，仅监控模拟仓") + "\n同时监控模拟仓止损止盈。")) return;
      }
      monitorQueue = monitorQueue.then(async () => {
        const res = await fetch("/api/alerts/monitor", {
          method:"POST", headers:{"Content-Type":"application/json","X-Dashboard-View":"private"},
          body:JSON.stringify({enabled, items, update_only:!manual, version:monitorVersion})
        });
        const reply = await res.json();
        if (!reply.ok) throw new Error(reply.error || "监控设置失败");
        monitorVersion = reply.data.version;
        if (enabled) localStorage.setItem(monitorKey,monitorVersion);
        else localStorage.removeItem(monitorKey);
        showMonitor(reply.data);
      }).catch(err => {
        const msg = "后台规则未同步，请检查预警设置 · " + err.message;
        document.getElementById("monitorStatus").textContent = msg;
        document.getElementById("statusPill").textContent = msg;
      });
    }
    document.getElementById("monitorStart").onclick = () => syncMonitor(true,true);
    document.getElementById("monitorStop").onclick = () => syncMonitor(false,true);
    let alertConfigState = { browser_notify: true, sound_enabled: true, cooldown_sec: 300, has_feishu_webhook: false };
    const alertClientCooldown = new Map();

    function playAlertTone(kind) {
      if (!alertConfigState.sound_enabled) return;
      try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        const ctx = new AudioCtx();
        const freqs = kind === "profit" ? [587.33, 880] : [440, 329.63];
        freqs.forEach((hz, idx) => {
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = "sine";
          osc.frequency.value = hz;
          const t0 = ctx.currentTime + idx * 0.14;
          gain.gain.setValueAtTime(0.08, t0);
          gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.12);
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start(t0);
          osc.stop(t0 + 0.13);
        });
      } catch {}
    }

    function showAlertToast(ev) {
      const stack = document.getElementById("alertToastStack");
      if (!stack) return;
      const box = document.createElement("div");
      box.className = `alert-toast kind-${ev.kind === "profit" ? "profit" : "risk"}`;
      const tag = ev.kind === "profit" ? "止盈提醒" : "止损/防守提醒";
      const scope = ev.scope === "sim" ? "模拟仓" : "实盘仓";
      box.innerHTML = `
        <div class="alert-toast-head">
          <span>[${esc(scope)} · ${tag}] ${esc(ev.name || ev.code)}</span>
          <button class="btn sm" type="button" style="padding:1px 6px;font-size:11px;">×</button>
        </div>
        <div class="num" style="color:var(--text-dim);">${esc(ev.code)} · ${esc(ev.message)}</div>
      `;
      box.querySelector("button").addEventListener("click", () => box.remove());
      stack.appendChild(box);
      while (stack.children.length > 4) stack.firstElementChild.remove();
      setTimeout(() => { if (box.parentNode) box.remove(); }, 9000);
    }

    function pushBrowserNotify(ev) {
      if (!alertConfigState.browser_notify || typeof Notification === "undefined") return;
      if (Notification.permission === "granted") {
        try {
          new Notification(`[${ev.scope === "sim" ? "模拟仓" : "实盘仓"}] ${ev.name || ev.code}`, {
            body: ev.message || "",
          });
        } catch {}
      }
    }

    async function checkAndTriggerAlerts(events, force = false) {
      if (REVIEW_MODE || !Array.isArray(events) || !events.length) return;
      const now = Date.now();
      const cdMs = Math.max(30, Number(alertConfigState.cooldown_sec || 300)) * 1000;
      const fresh = [];
      for (const ev of events) {
        const key = `${ev.scope || "positions"}:${ev.code}:${ev.kind || "risk"}`;
        const prev = alertClientCooldown.get(key) || 0;
        if (!force && now - prev < cdMs) continue;
        alertClientCooldown.set(key, now);
        fresh.push(ev);
      }
      if (!fresh.length) return;
      fresh.slice(0, 3).forEach((ev) => {
        showAlertToast(ev);
        pushBrowserNotify(ev);
      });
      playAlertTone(fresh[0].kind);
      if (alertConfigState.has_feishu_webhook || force) {
        try {
          const delivery = await apiPostJson("/api/alerts/notify", { events: fresh });
          if (delivery.feishu_ok === false) {
            document.getElementById("statusPill").textContent = delivery.queued ? "飞书待重试" : "飞书发送失败";
          }
        } catch {
          for (const ev of fresh) alertClientCooldown.delete([ev.scope || "positions",ev.code,ev.kind || "risk"].join(":"));
          document.getElementById("statusPill").textContent = "预警服务不可用，下一次刷新重试";
        }
      }
    }

    function formatQuoteStatsText(sourceData) {
      const st = (sourceData && sourceData.stats) || {};
      const fmtOne = (k, label) => {
        const s = st[k] || {};
        const lat = s.last_latency_ms !== null && s.last_latency_ms !== undefined ? `${s.last_latency_ms}ms` : "--";
        return `${label}: 成功 ${s.success || 0} / 失败 ${s.fail || 0} (${lat})`;
      };
      return `${fmtOne("tencent", "腾讯")} ｜ ${fmtOne("sina", "新浪")}`;
    }

    let schedulerApiReady = false;
    let schedulerConfigCache = null;

    function setSchedulerControlsDisabled(disabled) {
      ["schedEnabledChk", "schedAuctionChk", "schedCloseBriefChk", "schedKronosChk", "schedKronosRunBtn"].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.disabled = disabled;
      });
      ["schedEnabledLabel", "schedAuctionLabel", "schedCloseBriefLabel", "schedKronosLabel"].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.classList.toggle("is-disabled", disabled);
      });
    }

    function applySchedulerPayload(payload) {
      const cfg = (payload && payload.config) ? payload.config : (payload || {});
      const st = (payload && payload.status) ? payload.status : (payload || {});
      schedulerConfigCache = cfg;
      const enChk = document.getElementById("schedEnabledChk");
      const auChk = document.getElementById("schedAuctionChk");
      const cbChk = document.getElementById("schedCloseBriefChk");
      const krChk = document.getElementById("schedKronosChk");
      const auTxt = document.getElementById("schedAuctionTimeText");
      const cbTxt = document.getElementById("schedCloseBriefTimeText");
      const krTxt = document.getElementById("schedKronosTimeText");
      const stEl = document.getElementById("schedStatus");

      if (enChk) enChk.checked = Boolean(cfg.enabled);
      if (auChk) auChk.checked = cfg.auction_enabled !== undefined ? Boolean(cfg.auction_enabled) : true;
      if (cbChk) cbChk.checked = cfg.close_brief_enabled !== undefined ? Boolean(cfg.close_brief_enabled) : true;
      if (krChk) krChk.checked = cfg.kronos_holdings_enabled !== undefined ? Boolean(cfg.kronos_holdings_enabled) : true;
      if (auTxt && cfg.auction_time) auTxt.textContent = cfg.auction_time;
      if (cbTxt && cfg.close_brief_time) cbTxt.textContent = cfg.close_brief_time;
      if (krTxt && cfg.kronos_holdings_time) krTxt.textContent = cfg.kronos_holdings_time;

      if (stEl) {
        const jobLabel = (k) => k === "auction" ? "竞价异动" : k === "close_brief" ? "收盘日报" : k === "kronos_holdings" ? "持仓Kronos" : k;
        const parts = [cfg.enabled ? "已开启" : "未开启"];
        const lr = st.last_run;
        if (lr && typeof lr === "object") {
          const runKeys = Object.keys(lr).filter((k) => lr[k]);
          if (runKeys.length) parts.push(`最近执行: ${runKeys.map((k) => `${jobLabel(k)} ${String(lr[k]).slice(0, 19)}`).join(" / ")}`);
        }
        const le = st.last_error;
        if (le && typeof le === "object") {
          const errKeys = Object.keys(le).filter((k) => le[k]);
          if (errKeys.length) parts.push(`最近异常: ${errKeys.map((k) => `${jobLabel(k)} ${String(le[k])}`).join(" / ")}`);
        } else if (le) {
          parts.push(`最近异常: ${String(le)}`);
        }
        stEl.textContent = parts.join(" ｜ ");
      }
    }

    async function loadSchedulerConfig() {
      if (REVIEW_MODE) return;
      const stEl = document.getElementById("schedStatus");
      try {
        const res = await fetch("/api/scheduler/config", {
          headers: { "X-Dashboard-View": "private" },
          cache: "no-store",
        });
        if (res.status === 404) {
          schedulerApiReady = false;
          setSchedulerControlsDisabled(true);
          if (stEl) stEl.textContent = "等待后端接口就绪";
          return;
        }
        const body = await res.json().catch(() => null);
        if (!res.ok || (body && body.ok === false)) {
          schedulerApiReady = false;
          setSchedulerControlsDisabled(true);
          if (stEl) stEl.textContent = (body && body.error) || `定时配置读取失败 (HTTP ${res.status})`;
          return;
        }
        schedulerApiReady = true;
        setSchedulerControlsDisabled(false);
        const payload = body && Object.prototype.hasOwnProperty.call(body, "data") ? body.data : body;
        applySchedulerPayload(payload);
      } catch {
        schedulerApiReady = false;
        setSchedulerControlsDisabled(true);
        if (stEl) stEl.textContent = "等待后端接口就绪";
      }
    }

    async function loadAlertAndSourceConfig() {
      if (REVIEW_MODE) return;
      loadSchedulerConfig();
      try {
        const [src, alt] = await Promise.all([
          apiGet("/api/quotes/source"),
          apiGet("/api/alerts/config"),
        ]);
        if (alt) {
          alertConfigState = alt;
          showMonitor(alt.monitor);
          if (!alt.monitor?.enabled) {
            monitorVersion = null;
            localStorage.removeItem(monitorKey);
          }
          const delivery = alt.delivery;
          document.getElementById("deliveryStatus").textContent = delivery ?
            "飞书待重试 " + delivery.pending_count + " 条 · 最终失败 " + delivery.stats.total_dropped + " 条" : "";
        }
        const srcEl = document.getElementById("quoteSourceSelect");
        const stEl = document.getElementById("quoteSourceStats");
        const brChk = document.getElementById("alertBrowserChk");
        const sdChk = document.getElementById("alertSoundChk");
        const cdInp = document.getElementById("alertCooldownInput");
        const mkEl = document.getElementById("alertFeishuMasked");
        if (srcEl && src && src.mode) srcEl.value = src.mode;
        if (stEl) stEl.textContent = formatQuoteStatsText(src);
        if (brChk && alt) brChk.checked = Boolean(alt.browser_notify);
        if (sdChk && alt) sdChk.checked = Boolean(alt.sound_enabled);
        if (cdInp && alt) cdInp.value = String(alt.cooldown_sec || 300);
        if (mkEl && alt) {
          mkEl.textContent = alt.has_feishu_webhook
            ? `已绑定：${alt.feishu_webhook_masked}（留空保持不变，填新地址可覆盖）`
            : "当前未绑定飞书 Webhook";
        }
      } catch {}
    }

    const openAlertBtn = document.getElementById("openAlertSettingsBtn");
    const alertModal = document.getElementById("alertSettingsModal");
    const alertCloseBtn = document.getElementById("alertSettingsCloseBtn");
    const saveAlertBtn = document.getElementById("saveAlertSettingsBtn");
    const testAlertBtn = document.getElementById("testAlertSettingsBtn");
    const alertMsgEl = document.getElementById("alertSettingsMsg");

    if (openAlertBtn && alertModal) {
      openAlertBtn.addEventListener("click", async () => {
        if (alertMsgEl) alertMsgEl.textContent = "";
        const hookInp = document.getElementById("alertFeishuInput");
        if (hookInp) hookInp.value = "";
        alertModal.hidden = false;
        await loadAlertAndSourceConfig();
      });
      alertCloseBtn?.addEventListener("click", () => { alertModal.hidden = true; });
      alertModal.addEventListener("click", (e) => {
        if (e.target === alertModal) alertModal.hidden = true;
      });
      saveAlertBtn?.addEventListener("click", async () => {
        try {
          const mode = document.getElementById("quoteSourceSelect")?.value || "auto";
          const browserNotify = Boolean(document.getElementById("alertBrowserChk")?.checked);
          const soundEnabled = Boolean(document.getElementById("alertSoundChk")?.checked);
          const cooldownSec = Number(document.getElementById("alertCooldownInput")?.value || 300);
          const hookVal = (document.getElementById("alertFeishuInput")?.value || "").trim();

          if (browserNotify && typeof Notification !== "undefined" && Notification.permission === "default") {
            try { await Notification.requestPermission(); } catch {}
          }

          const alertPatch = {
            browser_notify: browserNotify,
            sound_enabled: soundEnabled,
            cooldown_sec: cooldownSec,
          };
          if (hookVal) alertPatch.feishu_webhook = hookVal;

          const [srcRes, altRes] = await Promise.all([
            apiPostJson("/api/quotes/source", { mode }),
            apiPostJson("/api/alerts/config", alertPatch),
          ]);
          let schedSavedNote = "";
          if (schedulerApiReady) {
            try {
              const schedPatch = {
                enabled: Boolean(document.getElementById("schedEnabledChk")?.checked),
                auction_enabled: Boolean(document.getElementById("schedAuctionChk")?.checked),
                close_brief_enabled: Boolean(document.getElementById("schedCloseBriefChk")?.checked),
                kronos_holdings_enabled: Boolean(document.getElementById("schedKronosChk")?.checked),
              };
              const sRes = await fetch("/api/scheduler/config", {
                method: "POST",
                headers: {
                  "Content-Type": "application/json",
                  "X-Dashboard-View": "private",
                },
                body: JSON.stringify(schedPatch),
              });
              if (sRes.status === 404) {
                schedulerApiReady = false;
                setSchedulerControlsDisabled(true);
                const stEl2 = document.getElementById("schedStatus");
                if (stEl2) stEl2.textContent = "等待后端接口就绪";
              } else {
                const sBody = await sRes.json().catch(() => null);
                if (sRes.ok && (!sBody || sBody.ok !== false)) {
                  const sPayload = sBody && Object.prototype.hasOwnProperty.call(sBody, "data") ? sBody.data : sBody;
                  applySchedulerPayload(sPayload);
                  schedSavedNote = "与定时推送";
                } else {
                  schedSavedNote = "（定时推送保存失败）";
                }
              }
            } catch {
              schedSavedNote = "（定时推送保存失败）";
            }
          }
          if (altRes) alertConfigState = altRes;
          const stEl = document.getElementById("quoteSourceStats");
          if (stEl) stEl.textContent = formatQuoteStatsText(srcRes);
          const mkEl = document.getElementById("alertFeishuMasked");
          if (mkEl && altRes) {
            mkEl.textContent = altRes.has_feishu_webhook
              ? `已绑定：${altRes.feishu_webhook_masked}（留空保持不变，填新地址可覆盖）`
              : "当前未绑定飞书 Webhook";
          }
          if (alertMsgEl) {
            alertMsgEl.style.color = "var(--down)";
            alertMsgEl.textContent = `已保存数据源、预警${schedSavedNote}设置`;
          }
        } catch (err) {
          if (alertMsgEl) {
            alertMsgEl.style.color = "var(--up)";
            alertMsgEl.textContent = err.message || "保存失败";
          }
        }
      });
      testAlertBtn?.addEventListener("click", async () => {
        const testEv = {
          scope: "positions",
          code: "TEST",
          name: "测试标的",
          kind: "profit",
          message: "本地弹窗、提示音与飞书预警通道测试",
        };
        showAlertToast(testEv);
        pushBrowserNotify(testEv);
        playAlertTone("profit");
        try {
          const res = await apiPostJson("/api/alerts/test", {});
          if (alertMsgEl) {
            if (res && res.feishu_ok === false) {
              alertMsgEl.style.color = "var(--up)";
              alertMsgEl.textContent = `本地提醒已触发，飞书发送失败：${res.error || "未知错误"}`;
            } else if (res && res.feishu_ok === true) {
              alertMsgEl.style.color = "var(--down)";
              alertMsgEl.textContent = "本地提醒与飞书推送均已发送成功";
            } else {
              alertMsgEl.style.color = "var(--text-dim)";
              alertMsgEl.textContent = "本地弹窗与提示音已触发（未配置飞书 Webhook）";
            }
          }
        } catch (err) {
          if (alertMsgEl) {
            alertMsgEl.style.color = "var(--up)";
            alertMsgEl.textContent = err.message || "测试发送失败";
          }
        }
      });
      loadAlertAndSourceConfig();
      loadLatestKronosSnapshot();
      loadLatestMarketKronosSnapshot();
    }

    async function loadLatestKronosSnapshot() {
      if (REVIEW_MODE) return;
      try {
        const res = await fetch("/api/kronos/latest", {
          headers: { "X-Dashboard-View": "private" },
          cache: "no-store",
        });
        if (!res.ok) return;
        const body = await res.json().catch(() => null);
        const snap = body && body.ok ? body.data : null;
        if (!snap || !snap.items || typeof snap.items !== "object") return;
        Object.assign(state.kronosBatchMap, snap.items);
        state.kronosBatchMeta = {
          engine: snap.engine,
          model: snap.model,
          device: snap.device,
          elapsed_ms: snap.elapsed_ms,
          ran_at: snap.ran_at,
        };
        if (typeof renderPositionsTableOnly === "function") renderPositionsTableOnly();
        if (state.simPortfolio && typeof renderSimPortfolio === "function") renderSimPortfolio(state.simPortfolio);
        if (state.lastPicksData && typeof renderPicksView === "function") renderPicksView(state.lastPicksData, state.lastPicksFetchedAt);
        if (state.lastWatchlistData && typeof renderWatchlistTable === "function") renderWatchlistTable();
        // T-P1-04: 持仓页默认不自动弹出顶部 Kronos 摘要条
        renderKronosBatchBar("sim");
        renderKronosBatchBar("picks");
        renderKronosBatchBar("watchlist");
      } catch {}
    }

    document.getElementById("schedKronosRunBtn")?.addEventListener("click", async () => {
      if (REVIEW_MODE) return;
      const btn = document.getElementById("schedKronosRunBtn");
      const stEl = document.getElementById("schedStatus");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "执行中...";
      }
      if (stEl) stEl.textContent = "正在执行大盘 + 本地持仓 + AI模拟仓 Kronos 预演，请稍候...";
      try {
        const data = await privateApiPostJson("/api/scheduler/trigger", { job: "kronos_holdings" });
        if (data && data.status) {
          applySchedulerPayload({ config: data.status.config || schedulerConfigCache || {}, status: data.status });
        }
        await Promise.all([loadLatestKronosSnapshot(), loadLatestMarketKronosSnapshot()]);
        if (alertMsgEl) {
          const r = data && data.result;
          const cnt = r && r.result ? (r.result.count ?? 0) : 0;
          const mCnt = r && r.result ? (r.result.market_count ?? 0) : 0;
          alertMsgEl.style.color = r && r.ok ? "var(--down)" : "var(--up)";
          alertMsgEl.textContent = r && r.ok ? `Kronos 预演已完成（大盘 ${mCnt} 指数 / 持仓 ${cnt} 只）` : `执行失败：${(r && r.error) || "未知错误"}`;
        }
      } catch (err) {
        if (alertMsgEl) {
          alertMsgEl.style.color = "var(--up)";
          alertMsgEl.textContent = err.message || "触发失败";
        }
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "立即执行一次";
        }
      }
    });

    // [LIMITUP-SENTIMENT-START]
    function getShanghaiDateStr(ms) {
      const d = new Date(Number(ms));
      if (Number.isNaN(d.getTime())) return null;
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Asia/Shanghai",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).formatToParts(d);
      const map = {};
      for (const p of parts) map[p.type] = p.value;
      if (!map.year || !map.month || !map.day) return null;
      return `${map.year}-${map.month}-${map.day}`;
    }

    function normalizeLimitUpSession(raw) {
      const s = String(raw || "").trim().toLowerCase();
      if (["closed", "preopen", "open", "break", "after", "unknown"].includes(s)) return s;
      return "unknown";
    }

    function analyzeMarketMood(limitUpData, nowMs = Date.now()) {
      const SESSION_LABELS = {
        closed: "休市/非交易日",
        preopen: "盘前",
        open: "盘中",
        break: "午间休市",
        after: "盘后",
        unknown: "状态未知",
      };
      const hasPayload = Boolean(limitUpData && typeof limitUpData === "object" && !limitUpData._error);
      if (!hasPayload) {
        return {
          status: "unavailable",
          sessionState: "unknown",
          sessionLabel: SESSION_LABELS.unknown,
          shortStatusLabel: "暂无数据",
          tradeDate: null,
          poolTotal: null,
          poolTruncated: false,
          isTruncated: false,
          sampleCount: 0,
          maxBoard: 0,
          hasCount: false,
          countText: "--",
          countNumText: "--",
          phase: null,
          isLiveValid: false,
          isStale: false,
          highlight: false,
          pillText: "情绪: 暂无数据",
          pillTitle: "涨停池数据暂不可用（缺数据不显示冰点），点击查看涨停池",
          noticeText: "涨停池数据暂不可用（缺数据不判定为冰点），请点击刷新重试。",
        };
      }

      const items = Array.isArray(limitUpData.item)
        ? limitUpData.item
        : Array.isArray(limitUpData.items)
          ? limitUpData.items
          : [];
      const sampleCount = items.length;
      const rawTotal = limitUpData.pool_total;
      const poolTotal =
        rawTotal !== null && rawTotal !== undefined && rawTotal !== "" && Number.isFinite(Number(rawTotal)) && Number(rawTotal) >= 0
          ? Math.floor(Number(rawTotal))
          : null;
      const poolTruncated = Boolean(limitUpData.pool_truncated);
      const isTruncated = poolTruncated || (poolTotal !== null && sampleCount < poolTotal);
      const sessionState = normalizeLimitUpSession(limitUpData.session_state);
      const sessionLabel = SESSION_LABELS[sessionState];
      const rawTradeDate = typeof limitUpData.trade_date === "string" ? limitUpData.trade_date.trim() : "";
      const tradeDate = /^\d{4}-\d{2}-\d{2}$/.test(rawTradeDate) ? rawTradeDate : null;
      const todayStr = getShanghaiDateStr(nowMs);
      const rawTs = Number(limitUpData.timestamp);
      const tsMs = Number.isFinite(rawTs) && rawTs > 0 ? (rawTs < 1e11 ? rawTs * 1000 : rawTs) : null;

      const maxBoard = items.reduce((m, x) => {
        const b = Number(
          x && (x.continue_day_cnt ?? x.continue_num ?? x.continuous_days ?? x.board_count ?? 0)
        );
        return Number.isFinite(b) && b > m ? b : m;
      }, 0);

      // 家数文本：严禁把截断列表长度当全市场总数
      let hasCount = false;
      let countText = "--";
      let countNumText = "--";
      if (poolTotal !== null) {
        hasCount = true;
        countText = `${poolTotal}家`;
        countNumText = `${poolTotal}`;
      } else if (poolTruncated && sampleCount > 0) {
        hasCount = true;
        countText = `至少${sampleCount}家`;
        countNumText = `至少 ${sampleCount}`;
      } else if (sampleCount > 0) {
        hasCount = true;
        countText = `${sampleCount}家`;
        countNumText = `${sampleCount}`;
      }

      // 过期行情判定
      let isStale = Boolean(limitUpData.stale || limitUpData.is_stale);
      let staleReason = isStale ? "数据源标记为过期行情" : "";
      if (!isStale && tradeDate && todayStr) {
        if (["open", "break", "after", "unknown"].includes(sessionState) && tradeDate !== todayStr) {
          isStale = true;
          staleReason = `返回数据交易日为 ${tradeDate}，非当日 ${todayStr}`;
        }
      }
      if (!isStale && tsMs !== null && Number.isFinite(nowMs)) {
        const ageMs = nowMs - tsMs;
        if (sessionState === "open" && (ageMs > 15 * 60 * 1000 || ageMs < -5 * 60 * 1000)) {
          isStale = true;
          staleReason = ageMs < 0 ? "行情时间戳超前异常" : "盘中行情超过 15 分钟未更新";
        } else if (sessionState === "unknown" && ageMs > 24 * 60 * 60 * 1000) {
          isStale = true;
          staleReason = "行情更新时间已超过 24 小时";
        }
      }

      const shortDate = tradeDate ? tradeDate.slice(5) : "";

      // 1. 盘前：不判定今日情绪，不显示冰点
      if (sessionState === "preopen") {
        const hasPrevRef = hasCount && (poolTotal === null ? sampleCount > 0 : poolTotal > 0);
        const pillText = hasPrevRef
          ? `情绪: 盘前(上日${countText})`
          : "情绪: 盘前未开盘";
        const noticeText = hasPrevRef
          ? `当前处于盘前阶段，以下为上一交易日${tradeDate ? `（${tradeDate}）` : ""}参考数据（${countText}），开盘后自动更新。`
          : "当前处于盘前阶段，尚未开盘，暂不判定当日市场情绪。";
        return {
          status: "preopen",
          sessionState,
          sessionLabel,
          shortStatusLabel: "盘前未开盘",
          tradeDate,
          poolTotal,
          poolTruncated,
          isTruncated,
          sampleCount,
          maxBoard,
          hasCount: hasPrevRef,
          countText: hasPrevRef ? countText : "--",
          countNumText: hasPrevRef ? countNumText : "--",
          phase: null,
          isLiveValid: false,
          isStale: false,
          highlight: false,
          pillText,
          pillTitle: noticeText,
          noticeText,
        };
      }

      // 2. 休市 / 非交易日：明确休市态，缺数据不显示冰点
      if (sessionState === "closed") {
        const hasRefData = hasCount && (poolTotal === null ? sampleCount > 0 : poolTotal > 0);
        const dateTag = shortDate ? `${shortDate} ` : "";
        const pillText = hasRefData
          ? `休市 · ${dateTag}${countText}`
          : "情绪: 休市(无数据)";
        const noticeText = hasRefData
          ? `当前为休市/非交易日，下方为最近交易日${tradeDate ? `（${tradeDate}）` : ""}涨停池参考（全市场 ${countText}${isTruncated ? `，列表仅展示前 ${sampleCount} 只` : ""}），不作为实时情绪判定。`
          : "当前为休市/非交易日，暂无实时涨停池数据（缺数据不判定为冰点）。";
        return {
          status: "closed",
          sessionState,
          sessionLabel,
          shortStatusLabel: "休市/非交易日",
          tradeDate,
          poolTotal,
          poolTruncated,
          isTruncated,
          sampleCount,
          maxBoard,
          hasCount: hasRefData,
          countText: hasRefData ? countText : "--",
          countNumText: hasRefData ? countNumText : "--",
          phase: null,
          isLiveValid: false,
          isStale: false,
          highlight: false,
          pillText,
          pillTitle: noticeText,
          noticeText,
        };
      }

      // 3. 过期行情：不显示冰点，明确提示过期
      if (isStale) {
        const dateTag = shortDate ? `${shortDate} ` : "";
        const pillText = hasCount
          ? `情绪: 过期(${dateTag}${countText})`
          : "情绪: 行情过期";
        const noticeText = `涨停池行情已过期（${staleReason || "非最新交易日数据"}），暂不据此判定当日情绪${isTruncated ? `；且当前列表已截断，仅展示前 ${sampleCount} 只` : ""}。`;
        return {
          status: "stale",
          sessionState,
          sessionLabel,
          shortStatusLabel: "行情过期",
          tradeDate,
          poolTotal,
          poolTruncated,
          isTruncated,
          sampleCount,
          maxBoard,
          hasCount,
          countText,
          countNumText,
          phase: null,
          isLiveValid: false,
          isStale: true,
          highlight: false,
          pillText,
          pillTitle: noticeText,
          noticeText,
        };
      }

      // 4. 空数据 / 缺少总数：绝不显示冰点
      if (!hasCount || (sampleCount === 0 && !poolTotal)) {
        return {
          status: "empty",
          sessionState,
          sessionLabel,
          shortStatusLabel: "暂无数据",
          tradeDate,
          poolTotal: null,
          poolTruncated,
          isTruncated,
          sampleCount: 0,
          maxBoard: 0,
          hasCount: false,
          countText: "--",
          countNumText: "--",
          phase: null,
          isLiveValid: false,
          isStale: false,
          highlight: false,
          pillText: "情绪: 暂无数据",
          pillTitle: "未获取到有效涨停池数据（缺数据不显示冰点），点击查看涨停池",
          noticeText: "暂未获取到有效涨停池数据（缺数据不判定为冰点），请稍后刷新。",
        };
      }

      if (sessionState === "unknown") {
        return {status:"unknown",sessionState,sessionLabel,tradeDate,poolTotal,poolTruncated,
          isTruncated,sampleCount,maxBoard,hasCount,countText,countNumText,
          shortStatusLabel:"日历未确认",phase:null,isLiveValid:false,isStale:false,highlight:false,
          pillText:"交易日待确认",pillTitle:"日历暂不可用",noticeText:"交易日历暂不可用，暂停情绪判断。"};
      }
      // 5. 有效交易数据（open / break / after）
      let phase = null;
      let highlight = false;
      if (poolTotal !== null) {
        if (poolTotal >= 90) {
          phase = "高潮";
          highlight = true;
        } else if (poolTotal >= 50) {
          phase = "发酵";
          highlight = true;
        } else if (poolTotal >= 25) {
          phase = "修复";
        } else {
          phase = "冰点";
        }
      } else if (poolTruncated) {
        // 截断且无真实总数：仅在样本下界已足够高时给出方向，绝不因样本少误判冰点
        if (sampleCount >= 90) {
          phase = "高潮";
          highlight = true;
        } else if (sampleCount >= 50) {
          phase = "发酵+";
          highlight = true;
        } else {
          phase = null;
        }
      } else {
        // 未截断且 sampleCount > 0
        if (sampleCount >= 90) {
          phase = "高潮";
          highlight = true;
        } else if (sampleCount >= 50) {
          phase = "发酵";
          highlight = true;
        } else if (sampleCount >= 25) {
          phase = "修复";
        } else {
          phase = "冰点";
        }
      }

      const prefix = sessionState === "break" ? "午休·" : sessionState === "after" ? "收盘·" : "情绪:";
      const boardText = maxBoard > 0 ? ` · ${maxBoard}板` : "";
      const pillText = phase
        ? `${prefix}${phase} ${countText}${boardText}`
        : `${prefix}${countText}${boardText}`;

      let noticeText = "";
      if (poolTruncated && poolTotal === null) {
        noticeText = `涨停池列表已截断且未返回全市场总数，当前仅展示前 ${sampleCount} 只（全市场至少 ${sampleCount} 家），首板/连板/封单仅统计样本内数据。`;
      } else if (isTruncated && poolTotal !== null) {
        noticeText = `全市场涨停共 ${poolTotal} 家，当前列表仅展示前 ${sampleCount} 只，首板/连板/封单仅统计样本内数据。`;
      }

      const pillTitle = [
        `${sessionLabel}${tradeDate ? ` (${tradeDate})` : ""}`,
        `全市场涨停 ${countText}`,
        phase ? `情绪阶段：${phase}` : "列表截断未返回全市场总数，暂不判定精确情绪分档",
        maxBoard > 0 ? `${isTruncated ? "样本" : ""}最高连板 ${maxBoard} 板` : "",
      ]
        .filter(Boolean)
        .join(" · ");

      return {
        status: "live",
        sessionState,
        sessionLabel,
        shortStatusLabel: sessionLabel,
        tradeDate,
        poolTotal,
        poolTruncated,
        isTruncated,
        sampleCount,
        maxBoard,
        hasCount: true,
        countText,
        countNumText,
        phase,
        isLiveValid: true,
        isStale: false,
        highlight,
        pillText,
        pillTitle,
        noticeText,
      };
    }
    // [LIMITUP-SENTIMENT-END]

    function updateMarketMoodPill(limitUpData) {
      const pill = document.getElementById("marketMoodPill");
      if (!pill) return;
      const mood = analyzeMarketMood(limitUpData);
      pill.textContent = mood.pillText;
      pill.title = mood.pillTitle || "点击查看涨停池与市场情绪";
      if (mood.highlight) {
        pill.style.borderColor = "var(--up)";
        pill.style.color = "var(--up)";
      } else {
        pill.style.borderColor = "var(--border)";
        pill.style.color = "var(--text-dim)";
      }
    }

    const marketPanel = document.getElementById("marketOverview");
    let marketPending = false, marketChecked = 0;
    function formatTurnoverYi(yi) {
      if (yi === null || yi === undefined || !Number.isFinite(Number(yi))) return "--";
      const val = Number(yi);
      if (val >= 10000) return (val / 10000).toFixed(2) + " 万亿";
      return val.toFixed(0) + " 亿";
    }
    function renderMarketOverview(data, envelopeAsOf = null) {
      lastMarketOverviewData = data;
      try {
        if ((localStorage.getItem("ashare_dashboard_theme") || "auto") === "auto") {
          applyDashboardTheme("auto");
        }
      } catch {}
      const phase = {open:"盘中",after:"收盘",break:"午间休市",closed:"休市",preopen:"盘前",unknown:"交易日待确认"}[data.session] || "待确认";
      const time = ts => fmtTs(ts).split(" ").pop();
      const counts = data.breadth;
      const b = counts && counts.up+counts.down+counts.flat>0 ? counts : null;
      const title = document.getElementById("marketDirection");
      const asOfEl = document.getElementById("marketAsOf");
      const body = document.getElementById("marketNumbers");
      const detail = document.getElementById("marketDetailPanel");
      const detailToggle = document.getElementById("marketDetailToggle");
      const { ymd: asOfYmd, label: asOfLabel } = resolveAsOf(data, envelopeAsOf);
      const isLivePhase = ["open","break","after"].includes(data.session);
      const staleNonToday = isDateStale(asOfYmd, data.session);
      const idxTs = Number(data.index_ts || 0);
      const lagMin = (data.session === "open" && idxTs > 0) ? Math.floor((Date.now() - idxTs) / 60000) : 0;
      const isDelayed = lagMin >= 5;
      title.textContent = (asOfLabel || data.date || "--") + " · " + phase;

      if (asOfEl) {
        const chips = [];
        chips.push(`<span class="market-asof-text num">数据时间: ${esc(asOfLabel || data.date || "—")}${isLivePhase && data.index_ts ? " " + esc(time(data.index_ts)) : ""}</span>`);
        if (staleNonToday) {
          chips.push(`<span class="stale-badge">⚠ 非当日行情（${esc(asOfYmd)}）· 仅作参考</span>`);
        } else if (isDelayed) {
          chips.push(`<span class="stale-badge">⚠ 指数数据已延迟 ${lagMin} 分钟 · 仅作参考</span>`);
        }
        if (isLivePhase && data.limit_ts && data.session === "open") {
          const limLag = Math.floor((Date.now() - Number(data.limit_ts)) / 60000);
          if (limLag >= 5) chips.push(`<span class="stale-badge">⚠ 涨停池已延迟 ${limLag} 分钟</span>`);
        }
        if (!isLivePhase) {
          chips.push(`<span class="market-asof-muted">当前${esc(phase)}，Kronos 与详情已默认折叠</span>`);
        }
        asOfEl.innerHTML = chips.join(" ");
      }

      if (!isLivePhase) {
        body.innerHTML = `<div class="market-preopen-note">当前不判断当日风向，未使用上一交易日数据。</div>`;
        if (detail) {
          detail.innerHTML = "";
          detail.hidden = true;
        }
        if (detailToggle) {
          detailToggle.disabled = true;
          detailToggle.textContent = "详情（开盘后可用）";
          detailToggle.title = "盘前或休市时段暂无盘中详情可展开";
        }
        return;
      }

      if (detailToggle) {
        detailToggle.disabled = false;
        detailToggle.title = "展开或收起涨跌分布与异动雷达";
        if (detail) detailToggle.textContent = detail.hidden ? "展开大盘详情" : "收起大盘详情";
      }

      const summary = ["指数"+(data.direction || "数据不全")];
      if (b) summary.push(b.up>b.down?"涨多跌少":b.up<b.down?"跌多涨少":"涨跌家数持平");
      if (data.heat) summary.push("涨停情绪 "+data.heat+"（"+data.limit_up+" 家）");
      title.textContent += "　"+summary.join(" · ");
      const allIndices = [...(data.indices || []), ...(data.extra_indices || [])];
      const cards = allIndices.map(r=>{
        const color = r.pct>0?"var(--up)":r.pct<0?"var(--down)":"var(--text)";
        return '<div><span>'+esc(r.name)+'</span><div class="num"><b>'+fmtNum(r.price)+'</b> <strong style="color:'+color+'">'+
          esc(fmtPctArrow(r.pct, 2, true))+'</strong></div></div>';
      }).join("");
      let distribution = "涨跌分布暂缺，等待完整市场快照。";
      if (b) {
        const total = b.up+b.down+b.flat;
        distribution = '<div class="market-split"><b style="color:var(--up)">▲ 上涨 '+b.up+' 家（'+fmtNum(b.up_pct,1)+'%）</b>'+
          '<span>平盘 '+b.flat+'</span><b style="color:var(--down)">▼ 下跌 '+b.down+' 家</b></div>'+
          '<div class="market-track"><i style="width:'+100*b.up/total+'%;background:var(--up)"></i>'+
          '<i style="width:'+100*b.down/total+'%;background:var(--down)"></i></div>';
      }
      const medVal = b && b.median_pct !== null && b.median_pct !== undefined ? Number(b.median_pct) : null;
      const medColor = medVal === null ? "var(--text)" : medVal > 0 ? "var(--up)" : medVal < 0 ? "var(--down)" : "var(--text)";
      const medText = medVal === null ? "—" : fmtPctArrow(medVal, 2, false);
      const kpiStrip = '<div class="market-kpi-strip num">'+
        '<span class="market-kpi-chip">两市成交 <strong>'+esc(formatTurnoverYi(b ? b.total_turnover_yi : null))+'</strong></span>'+
        '<span class="market-kpi-chip">涨跌中位 <strong style="color:'+medColor+'">'+esc(medText)+'</strong></span>'+
        '<span class="market-kpi-chip">涨停 <strong style="color:var(--up)">'+(data.limit_up ?? "—")+'</strong> / 跌停 <strong style="color:var(--down)">'+(data.limit_down ?? "—")+'</strong></span>'+
        '<span class="market-kpi-chip">炸板 <strong>'+(data.limit_break ?? "—")+(data.break_rate_pct !== null && data.break_rate_pct !== undefined ? "（"+fmtNum(data.break_rate_pct,1)+"%）" : "")+'</strong></span>'+
        '<span class="market-kpi-chip">最高连板 <strong style="color:var(--accent)">'+(data.max_board ? data.max_board+" 板" : "—")+'</strong></span>'+
        '</div>';
      const sources = ["同花顺", "指数 "+(allIndices.length?time(data.index_ts):"待更新"),
        "沪深京 "+(b?time(b.timestamp)+" · 未统计 "+b.excluded+" 家":"待更新"),
        "涨停池 "+(data.heat?time(data.limit_ts):"待更新")];
      body.innerHTML = '<div class="market-grid"><div class="market-index">'+cards+'</div><div>'+distribution+'</div></div>'+
        kpiStrip+
        '<details style="margin-top:8px"><summary>'+esc(sources.join("　"))+' · 查看口径</summary>'+
        '四个核心指数（上证/深证/创业板/沪深300）中至少三个上涨为偏强，至少三个下跌为偏弱；科创50与中证1000作大小盘参考。涨跌家数、中位数、两市成交额与7档分布按有成交且涨跌幅有效的股票统计。炸板率 = 炸板 / (涨停 + 炸板)。涨停情绪按家数分档，少于 25 家为冰点，25～49 家为修复，50～89 家为发酵，90 家及以上为高潮。</details>';

      if (detail) {
        const buckets = (b && Array.isArray(b.buckets)) ? b.buckets : [];
        const maxBucket = Math.max(1, ...buckets.map(x => Number(x.count || 0)));
        const histHtml = buckets.length
          ? '<div class="market-hist">'+buckets.map(item => {
              const cnt = Number(item.count || 0);
              const pctH = Math.max(6, Math.round(cnt / maxBucket * 100));
              const tone = item.tone === "up" ? "up" : item.tone === "down" ? "down" : "flat";
              return '<div class="market-hist-col"><span class="market-hist-cnt num">'+cnt+'</span>'+
                '<div class="market-hist-bar '+tone+'" style="height:'+pctH+'%"></div>'+
                '<span class="market-hist-lbl num">'+esc(item.label)+'</span></div>';
            }).join("")+'</div>'
          : '<div class="brand-sub">等待完整市场快照后生成涨跌分布图。</div>';

        const themes = Array.isArray(data.hot_themes) ? data.hot_themes : [];
        state.marketHotThemes = themes.map((t) => String((t && t.theme) || "").trim()).filter(Boolean);
        const themeHtml = themes.length
          ? '<div class="market-themes">'+themes.map(t => {
              const ldr = (t.leaders || []).length ? '<span class="market-theme-leaders">'+esc(t.leaders.join(" / "))+'</span>' : "";
              return '<button type="button" class="market-theme-chip" data-theme-filter="'+esc(t.theme)+'">'+
                '<span class="market-theme-head"><span>'+esc(t.theme)+'</span><span class="market-theme-cnt num">'+t.count+'家</span></span>'+
                ldr+'</button>';
            }).join("")+'</div>'
          : '<div class="brand-sub">当前涨停池暂无可用主线归因。</div>';

        detail.innerHTML =
          '<div class="market-detail-box"><div class="market-detail-title">全市场涨跌分布（7档）<span>有效活跃股票 '+
          (b ? b.up+b.down+b.flat : 0)+' 家</span></div>'+histHtml+'</div>'+
          '<div class="market-detail-box"><div class="market-detail-title">今日涨停热门主线 Top 6<span>点击主线直达涨停池筛选</span></div>'+themeHtml+'</div>'+
          '<div class="market-detail-box market-radar-box">'+
            '<div class="market-detail-title"><span>盘中飙升 & 公告异动催化雷达 <span id="marketRadarHint" class="brand-sub"></span></span>'+
              '<div class="market-radar-tabs">'+
                '<button type="button" class="btn sm '+(marketRadarTab==="skyrocket"?"active":"")+'" data-radar-tab="skyrocket">热度飙升榜</button>'+
                '<button type="button" class="btn sm '+(marketRadarTab==="anomalies"?"active":"")+'" data-radar-tab="anomalies">公告异动催化</button>'+
                '<button type="button" class="btn sm" id="marketRadarRefreshBtn">刷新雷达</button>'+
              '</div>'+
            '</div>'+
            '<div id="marketRadarList" class="market-radar-list"><div class="brand-sub">展开详情后自动加载雷达数据...</div></div>'+
          '</div>';

        detail.querySelectorAll("[data-theme-filter]").forEach(btn => {
          btn.addEventListener("click", () => {
            const kw = btn.dataset.themeFilter || "";
            const input = document.getElementById("limitupFilter");
            if (input) input.value = kw;
            switchTab("limitup", true);
            if (typeof renderLimitUp === "function") renderLimitUp();
          });
        });
        detail.querySelectorAll("[data-radar-tab]").forEach(btn => {
          btn.addEventListener("click", () => {
            marketRadarTab = btn.dataset.radarTab || "skyrocket";
            detail.querySelectorAll("[data-radar-tab]").forEach(b => b.classList.toggle("active", b.dataset.radarTab === marketRadarTab));
            renderMarketRadar();
          });
        });
        document.getElementById("marketRadarRefreshBtn")?.addEventListener("click", () => loadMarketRadar(true));
        if (marketRadarData) renderMarketRadar();
      }
      if (state.activeTab === "home") renderHomeRiskBar();
    }
    let marketRadarData = null;
    let marketRadarTab = "skyrocket";
    let marketRadarLoading = false;
    function renderMarketRadar() {
      const box = document.getElementById("marketRadarList");
      const hint = document.getElementById("marketRadarHint");
      if (!box) return;
      if (!marketRadarData) {
        box.innerHTML = '<div class="brand-sub">正在加载飙升与异动雷达...</div>';
        return;
      }
      if (hint) {
        const hits = Number(marketRadarData.mine_hits || 0);
        hint.textContent = (hits > 0 ? " · 命中我的持仓 "+hits+" 条" : "") + " · 更新 " + (marketRadarData.fetched_at || "").slice(11, 19);
      }
      const list = marketRadarTab === "anomalies" ? (marketRadarData.anomalies || []) : (marketRadarData.skyrocket || []);
      if (!list.length) {
        box.innerHTML = '<div class="brand-sub">当前暂无相关记录。</div>';
        return;
      }
      box.innerHTML = list.map(item => {
        const mineTag = item.is_mine ? '<span class="badge source-tag">我的持仓</span>' : "";
        if (marketRadarTab === "anomalies") {
          return '<button type="button" class="market-radar-item '+(item.is_mine?"is-mine":"")+'" data-radar-code="'+esc(item.thscode)+'" data-radar-name="'+esc(item.name)+'">'+
            '<span class="market-radar-head"><span>'+esc(item.name)+' <span class="stock-code num">'+esc(item.thscode)+'</span></span>'+mineTag+'</span>'+
            '<span class="market-radar-sub">'+esc(item.summary)+'</span></button>';
        }
        const chg = Number(item.rank_change || 0);
        const chgHtml = chg > 0 ? '<span class="up num">↑'+chg+'名</span>' : chg < 0 ? '<span class="down num">↓'+Math.abs(chg)+'名</span>' : '<span class="flat num">持平</span>';
        return '<button type="button" class="market-radar-item '+(item.is_mine?"is-mine":"")+'" data-radar-code="'+esc(item.thscode)+'" data-radar-name="'+esc(item.name)+'">'+
          '<span class="market-radar-head"><span>#'+item.rank+' '+esc(item.name)+' '+mineTag+'</span>'+chgHtml+'</span>'+
          '<span class="market-radar-sub num">'+esc(item.thscode)+' · 热度 '+(item.heat !== null && item.heat !== undefined ? fmtNum(item.heat, 0) : "--")+'</span></button>';
      }).join("");
      box.querySelectorAll("[data-radar-code]").forEach(el => {
        el.addEventListener("click", () => openStock(el.dataset.radarCode, el.dataset.radarName));
      });
    }
    async function loadMarketRadar(force = false) {
      if (marketRadarLoading) return;
      marketRadarLoading = true;
      const btn = document.getElementById("marketRadarRefreshBtn");
      if (btn) btn.disabled = true;
      try {
        marketRadarData = await apiGet("/api/market-radar"+(force?"?refresh=1":""), { silent: true });
        renderMarketRadar();
      } catch {
        const box = document.getElementById("marketRadarList");
        if (box) box.innerHTML = '<div class="brand-sub">雷达数据暂不可用，请稍后刷新。</div>';
      } finally {
        marketRadarLoading = false;
        if (btn) btn.disabled = false;
      }
    }
    async function loadMarketOverview(force=false) {
      if (marketPanel.hidden || marketPending || (!force && Date.now()-marketChecked<45000)) return;
      marketPending = true;
      const button = document.getElementById("marketReload");
      button.disabled = true;
      button.textContent = "更新中…";
      try {
        const res = await fetch("/api/market-overview"+(force?"?refresh=1":""),{cache:"no-store"});
        const json = await res.json();
        if (!res.ok || !json.ok) throw Error();
        renderMarketOverview(json.data, json.as_of || null);
        marketChecked = Date.now();
      } catch {
        document.getElementById("marketDirection").textContent = "暂时无法获取行情";
        document.getElementById("marketNumbers").textContent = "请检查同花顺连接后刷新大盘。";
      } finally {
        marketPending = false;
        button.disabled = false;
        button.textContent = "刷新大盘";
      }
    }
    document.getElementById("marketReload").onclick=()=>loadMarketOverview(true);
    const marketDetailToggle = document.getElementById("marketDetailToggle");
    marketDetailToggle?.addEventListener("click", () => {
      const panel = document.getElementById("marketDetailPanel");
      if (!panel || marketDetailToggle.disabled || !panel.innerHTML.trim()) {
        if (panel) panel.hidden = true;
        return;
      }
      panel.hidden = !panel.hidden;
      marketDetailToggle.textContent = panel.hidden ? "展开大盘详情" : "收起大盘详情";
      if (!panel.hidden && !marketRadarData) loadMarketRadar(false);
    });

    const dailyBriefModal = document.getElementById("dailyBriefModal");
    const dailyBriefPre = document.getElementById("dailyBriefPre");
    const dailyBriefMsg = document.getElementById("dailyBriefMsg");
    let latestBriefText = "";
    async function loadDailyBrief(force = false) {
      if (!dailyBriefPre) return;
      dailyBriefPre.textContent = "正在汇总大盘风向、热门主线、异动雷达与持仓状态...";
      if (dailyBriefMsg) dailyBriefMsg.textContent = "";
      try {
        const res = await fetch("/api/daily-brief" + (force ? "?refresh=1" : ""), {
          headers: { "X-Dashboard-View": "private" },
          cache: "no-store",
        });
        const body = await res.json();
        if (!res.ok || !body.ok) throw new Error((body && body.error) || ("HTTP " + res.status));
        latestBriefText = (body.data && body.data.markdown) || "";
        dailyBriefPre.textContent = latestBriefText || "暂无日报内容";
      } catch (err) {
        dailyBriefPre.textContent = "生成日报失败：" + (err.message || err);
      }
    }
    document.getElementById("marketBriefBtn")?.addEventListener("click", () => {
      if (!dailyBriefModal) return;
      dailyBriefModal.hidden = false;
      loadDailyBrief(false);
    });
    document.getElementById("dailyBriefCloseBtn")?.addEventListener("click", () => {
      if (dailyBriefModal) dailyBriefModal.hidden = true;
    });
    dailyBriefModal?.addEventListener("click", (e) => {
      if (e.target === dailyBriefModal) dailyBriefModal.hidden = true;
    });
    document.getElementById("refreshDailyBriefBtn")?.addEventListener("click", () => loadDailyBrief(true));
    document.getElementById("copyDailyBriefBtn")?.addEventListener("click", async () => {
      if (!latestBriefText) return;
      try {
        await navigator.clipboard.writeText(latestBriefText);
        if (dailyBriefMsg) { dailyBriefMsg.style.color = "var(--down)"; dailyBriefMsg.textContent = "已复制日报全文到剪贴板"; }
      } catch {
        if (dailyBriefMsg) { dailyBriefMsg.style.color = "var(--up)"; dailyBriefMsg.textContent = "复制失败，请手动选中复制"; }
      }
    });
    document.getElementById("pushDailyBriefBtn")?.addEventListener("click", async () => {
      const btn = document.getElementById("pushDailyBriefBtn");
      if (btn) btn.disabled = true;
      if (dailyBriefMsg) { dailyBriefMsg.style.color = "var(--text-dim)"; dailyBriefMsg.textContent = "正在推送到飞书..."; }
      try {
        const res = await fetch("/api/daily-brief/push", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Dashboard-View": "private" },
          body: JSON.stringify({}),
        });
        const body = await res.json();
        if (!res.ok || !body.ok) throw new Error((body && body.error) || ("HTTP " + res.status));
        const d = body.data || {};
        if (dailyBriefMsg) {
          if (d.feishu_ok === true) {
            dailyBriefMsg.style.color = "var(--down)";
            dailyBriefMsg.textContent = "已成功推送到飞书：" + (d.title || "");
          } else {
            dailyBriefMsg.style.color = "var(--up)";
            dailyBriefMsg.textContent = d.error || "未完成飞书推送";
          }
        }
      } catch (err) {
        if (dailyBriefMsg) { dailyBriefMsg.style.color = "var(--up)"; dailyBriefMsg.textContent = "推送失败：" + (err.message || err); }
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    async function loadMarketMood() {
      try {
        const data = await apiGet("/api/limit-up?size=200", { silent: true });
        updateMarketMoodPill(data || null);
      } catch {
        updateMarketMoodPill(null);
      }
    }

    document.getElementById("marketMoodPill")?.addEventListener("click", () => {
      switchTab("limitup", true);
    });

    const cmdModal = document.getElementById("cmdPaletteModal");
    const cmdInput = document.getElementById("cmdPaletteInput");
    const cmdList = document.getElementById("cmdPaletteList");
    const cmdBtn = document.getElementById("cmdPaletteBtn");
    let cmdSelectedIdx = 0;
    let cmdMatches = [];

    const THEME_NAMES = {
      lacquer: "东方漆金",
      obsidian: "曜石黑金",
      cyberpunk: "赛博朋克",
    };
    let lastMarketOverviewData = null;

    function resolveMarketTheme(data) {
      if (!data || !["open", "break", "after"].includes(data.session)) {
        return "obsidian";
      }
      const indices = Array.isArray(data.indices) ? data.indices : [];
      const pcts = indices
        .map((r) => Number(r && r.pct))
        .filter((v) => Number.isFinite(v));
      let metric = null;
      if (pcts.length > 0) {
        metric = pcts.reduce((a, b) => a + b, 0) / pcts.length;
      } else {
        const med = Number(data.breadth && data.breadth.median_pct);
        if (Number.isFinite(med)) metric = med;
      }
      if (metric === null) return "obsidian";
      if (metric >= 0.3) return "lacquer";
      if (metric <= -0.3) return "cyberpunk";
      return "obsidian";
    }

    function applyDashboardTheme(themeMode) {
      const validThemes = ["lacquer", "obsidian", "cyberpunk"];
      const mode = themeMode === "auto" || validThemes.includes(themeMode) ? themeMode : "auto";
      const prevTheme = document.documentElement.getAttribute("data-theme") || "";
      const next = mode === "auto" ? resolveMarketTheme(lastMarketOverviewData) : mode;
      document.documentElement.setAttribute("data-theme", next);
      try {
        localStorage.setItem("ashare_dashboard_theme", mode);
        if (mode === "auto") {
          localStorage.setItem("ashare_dashboard_theme_resolved", next);
        }
      } catch {}
      const sel = document.getElementById("themeSelect");
      if (sel) {
        const autoOpt = sel.querySelector('option[value="auto"]');
        if (autoOpt) {
          autoOpt.textContent = mode === "auto"
            ? `主题: 自动(${THEME_NAMES[next] || next})`
            : "主题: 随大盘自动";
        }
        sel.value = mode;
      }
      if (next !== prevTheme && state && state.activeTab === "stock" && state.stockData && typeof drawKline === "function") {
        drawKline();
      }
    }

    function buildCommandCatalog() {
      const cmds = [
        { label: "切换页面：个股与 K 线", tag: "页面", kw: "stock kline 个股 k线", run: () => switchTab("stock", true) },
        { label: "切换页面：涨停池", tag: "页面", kw: "limitup 涨停 情绪", run: () => switchTab("limitup", true) },
        { label: "切换页面：连板天梯", tag: "页面", kw: "ladder 连板 天梯", run: () => switchTab("ladder", true) },
        { label: "切换页面：热股榜", tag: "页面", kw: "hot 热股 榜单", run: () => switchTab("hot", true) },
        { label: "切换页面：情报中心 (板块/快讯/竞价异动)", tag: "页面", kw: "intel news auction 情报 快讯 板块 概念 竞价 异动", run: () => switchTab("intel", true) },
        { label: "切换页面：龙虎榜", tag: "页面", kw: "dragontiger 龙虎榜 游资", run: () => switchTab("dragontiger", true) },
        { label: "切换主题：随大盘自动（涨东方/跌赛博/平黑金）", tag: "主题", kw: "theme auto 自动 大盘", run: () => applyDashboardTheme("auto") },
        { label: "切换主题：东方漆金", tag: "主题", kw: "theme lacquer 东方漆金 漆金", run: () => applyDashboardTheme("lacquer") },
        { label: "切换主题：曜石黑金", tag: "主题", kw: "theme obsidian 曜石黑金 黑金", run: () => applyDashboardTheme("obsidian") },
        { label: "切换主题：赛博朋克 HUD", tag: "主题", kw: "theme cyberpunk 赛博朋克", run: () => applyDashboardTheme("cyberpunk") },
        { label: "刷新当前页面数据", tag: "操作", kw: "refresh 刷新 行情", run: () => document.getElementById("refreshBtn")?.click() },
      ];
      if (!REVIEW_MODE) {
        cmds.unshift(
          { label: "切换页面：本地持仓", tag: "页面", kw: "positions 本地持仓 持仓", run: () => switchTab("positions", true) },
          { label: "切换页面：AI 模拟仓", tag: "页面", kw: "sim ai 模拟仓 下单", run: () => switchTab("sim", true) },
          { label: "切换页面：推荐股", tag: "页面", kw: "picks 推荐股 选股", run: () => switchTab("picks", true) },
          { label: "切换页面：复盘中心 (Qlib 因子)", tag: "页面", kw: "review qlib 复盘 因子 回测", run: () => switchTab("review", true) },
          { label: "切换页面：自选股", tag: "页面", kw: "watchlist 自选股", run: () => switchTab("watchlist", true) },
          { label: "打开预警与数据源设置", tag: "设置", kw: "alert source 预警 飞书 新浪 腾讯 数据源", run: () => document.getElementById("openAlertSettingsBtn")?.click() },
          { label: "打开功能热度统计（埋点看板）", tag: "设置", kw: "analytics stats 埋点 统计 热度", run: () => document.getElementById("openAnalyticsBtn")?.click() }
        );
      }
      return cmds;
    }

    function renderCmdPalette() {
      if (!cmdList || !cmdInput) return;
      const q = cmdInput.value.trim();
      const ql = q.toLowerCase();
      const catalog = buildCommandCatalog();
      cmdMatches = ql
        ? catalog.filter((c) => c.label.toLowerCase().includes(ql) || c.kw.toLowerCase().includes(ql))
        : catalog;

      if (q) {
        cmdMatches.push({
          label: `搜索并打开个股：${q}`,
          tag: "直达个股",
          kw: q,
          run: async () => {
            try {
              const data = await apiGet(`/api/search?q=${encodeURIComponent(q)}`);
              const first = (data && data.item && data.item[0]) || null;
              if (first && first.thscode) openStock(first.thscode, first.name);
              else showAlertToast({ scope: "positions", code: q, name: "未找到标的", kind: "risk", message: `未搜到与「${q}」匹配的股票` });
            } catch {}
          },
        });
      }
      if (!cmdMatches.length) {
        cmdList.innerHTML = `<div class="brand-sub" style="padding:10px;">未匹配命令</div>`;
        return;
      }
      if (cmdSelectedIdx >= cmdMatches.length) cmdSelectedIdx = 0;
      cmdList.innerHTML = cmdMatches
        .map((c, idx) => `
          <div class="cmd-item ${idx === cmdSelectedIdx ? "selected" : ""}" data-cmd-idx="${idx}">
            <span>${esc(c.label)}</span>
            <span class="cmd-item-tag">${esc(c.tag)}</span>
          </div>
        `)
        .join("");
      cmdList.querySelectorAll(".cmd-item").forEach((el) => {
        el.addEventListener("click", () => {
          const item = cmdMatches[Number(el.dataset.cmdIdx)];
          if (cmdModal) cmdModal.hidden = true;
          if (item) item.run();
        });
      });
    }

    function openCmdPalette() {
      if (!cmdModal || !cmdInput) return;
      cmdModal.hidden = false;
      cmdInput.value = "";
      cmdSelectedIdx = 0;
      renderCmdPalette();
      setTimeout(() => cmdInput.focus(), 10);
    }

    cmdBtn?.addEventListener("click", openCmdPalette);
    cmdModal?.addEventListener("click", (e) => {
      if (e.target === cmdModal) cmdModal.hidden = true;
    });
    cmdInput?.addEventListener("input", () => {
      cmdSelectedIdx = 0;
      renderCmdPalette();
    });
    cmdInput?.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        cmdModal.hidden = true;
        return;
      }
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (cmdMatches.length) {
          cmdSelectedIdx = (cmdSelectedIdx + 1) % cmdMatches.length;
          renderCmdPalette();
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (cmdMatches.length) {
          cmdSelectedIdx = (cmdSelectedIdx - 1 + cmdMatches.length) % cmdMatches.length;
          renderCmdPalette();
        }
      } else if (e.key === "Enter" && cmdMatches.length) {
        e.preventDefault();
        const item = cmdMatches[cmdSelectedIdx] || cmdMatches[0];
        cmdModal.hidden = true;
        if (item) item.run();
      }
    });
    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (cmdModal && cmdModal.hidden) openCmdPalette();
        else if (cmdModal) cmdModal.hidden = true;
      }
    });

    const themeSelect = document.getElementById("themeSelect");
    if (themeSelect) {
      let savedMode = "auto";
      try { savedMode = localStorage.getItem("ashare_dashboard_theme") || "auto"; } catch {}
      applyDashboardTheme(savedMode);
      themeSelect.addEventListener("change", () => applyDashboardTheme(themeSelect.value));
    }

    // Vibe-Trading 私人研究页。数据查询与账户写入完全分开。
    const vt = id => document.getElementById("vt"+id);
    let vtPage = "market", vtTeam = "investment_committee", vtData, vtSeq = 0, vtRecent;
    const vtVal = (x, digits=2) => x == null || !Number.isFinite(Number(x)) ? "—" : Number(x).toFixed(digits);
    const vtStats = pairs => '<div class="vt-kpi">'+pairs.map(([k,v])=>'<div><small>'+esc(k)+'</small><strong>'+esc(v)+'</strong></div>').join("")+'</div>';
    const vtRow = (key,value) => '<div class="vt-line"><small>'+esc(key)+'</small>　'+esc(value)+'</div>';
    async function vtRequest(query="",body=null) {
      const r=await fetch("/api/review/vibe"+query,{method:body?"POST":"GET",cache:"no-store",
        headers:{"X-Dashboard-View":"private","Content-Type":"application/json"},body:body?JSON.stringify(body):undefined});
      const json=await r.json();
      if (!r.ok || !json.ok) throw new Error(json.error||"研究数据不可用");
      return json.data;
    }
    function vtCalculator(kind) {
      const dcf=kind==="dcf";
      const fields=dcf?[["f1","第一年 FCFF"],["f2","第二年"],["f3","第三年"],["f4","第四年"],["f5","第五年"],["discount","折现率 %"],["growth","永续增长 %"],["debt","债务"],["cash","现金"],["minority","少数股权"],["preferred","优先股"],["assoc","联营投资"],["shares","稀释股数（亿股）"]]:
        [["spot","标的现价"],["strike","行权价"],["days","剩余天数"],["vol","年化波动 %"],["rate","无风险利率 %"],["yield","股息率 %"]];
      return '<details><summary>'+ (dcf?"DCF 企业估值 · 五年现金流":"欧式期权 · 理论价与希腊字母")+'</summary><small>'+
        (dcf?"金额均用亿元，明确填写各项假设，无对应项填 0。年末折现，永续增长模型。":"按每单位标的计算，Theta 按天，Vega、Rho 按一个百分点。")+
        '</small><form class="vt-row" id="vtCalc">'+(dcf?'':'<select name="side" aria-label="期权方向"><option value="call">看涨</option><option value="put">看跌</option></select>')+
        fields.map(([name,label])=>'<label>'+label+'<input required name="'+name+'" type="number" step="any"></label>').join("")+
        '<button>计算</button></form><div id="vtResult"></div></details>';
    }
    function vtBindCalc(kind) {
      vt("Calc").onsubmit=async e=>{
        e.preventDefault();
        const form=e.target, result=vt("Result"), button=form.querySelector("button"), args={kind};
        for(const [k,v] of new FormData(form)) args[k]=k==="side"?v:Number(v);
        result.textContent="计算中…"; button.disabled=true;
        try {
          const x=await vtRequest("",args);
          result.innerHTML=vtStats(kind==="dcf"?[["预测期现值（亿）",vtVal(x.explicit)],["终值现值（亿）",vtVal(x.terminal)],["每股估值（元）",vtVal(x.price)]]:
            Object.entries(x).map(([k,v])=>[k==="price"?"每单位理论价":k,vtVal(v,5)]));
        }catch(err){result.textContent=err.message;}finally{button.disabled=false;}
      };
    }
    async function vtBooks(seq) {
      const report=await vtRequest("?part=books");
      if(seq!==vtSeq)return;
      const groups={all:"不限市况",bull:"牛市",bear:"熊市",neutral:"震荡市"};
      vt("Body").innerHTML='<article><h3>23 本书 · 五年策略对照</h3><small>截至 '+esc(report.asof)+
        ' · 数据按信号日市况分组。每格先列量比排序，再列均量排序。后两年是看过的历史留出期，双通过仅指历史门槛，不自动加入强推荐。</small>'+
        '<div class="vt-row"><select id="vtGroup" aria-label="市场状态">'+Object.entries(groups).map(([k,v])=>'<option value="'+k+'">'+v+'</option>').join("")+
        '</select><input id="vtRule" placeholder="规则编号或关键词"><label><input type="checkbox" id="vtBoth"> 仅双通过</label><span id="vtN"></span></div>'+
        '<div class="vt-scroll"><table><thead><tr><th>规则</th><th>五年 %</th><th>前三年 %</th><th>后两年 %</th><th>加成本 %</th><th>后两年回撤 %</th><th>平仓笔数</th><th>历史门槛</th></tr></thead><tbody id="vtRows"></tbody></table></div>'+
        '<small>55 条入场规则、8 条控制实验和 1 个期限对照。部分长周期规则需预热，控制实验不能独立选股。切换市况查看仅在该环境开仓的账户。</small></article>';
      const draw=()=>{
        const both=r=>r.ratio.passed&&r.volume.passed;
        const rows=report.rows.filter(r=>r.group===vt("Group").value&&(!vt("Both").checked||both(r))&&
          (r.key+r.title).toLowerCase().includes(vt("Rule").value.trim().toLowerCase()));
        rows.sort((a,b)=>Number(both(b))-Number(both(a))||a.key.localeCompare(b.key));
        vt("N").textContent=rows.length+" 项 · 双通过 "+rows.filter(both).length+" 项";
        vt("Rows").innerHTML=rows.map(r=>'<tr><td><b>'+esc(r.key)+'</b> '+esc(r.title)+'</td>'+
          ["full","train","oos","stress","dd","trades"].map(k=>'<td>'+[r.ratio,r.volume].map(x=>vtVal(x[k],k==="trades"?0:2)).join(" / ")+'</td>').join("")+
          '<td>'+(both(r)?"双通过":'<details><summary>未双通过</summary>量比：'+esc(r.ratio.reason)+'<br>均量：'+esc(r.volume.reason)+'</details>')+'</td></tr>').join("");
      };
      for(const k of ["Group","Rule","Both"])vt(k).oninput=draw;
      draw();
    }
    function vtShadow() {
      const box=vt("Shadow");
      box.innerHTML='<h3>影子账户 · 成本回放</h3><small>保留模拟账本内每笔成交，买卖各自增加费用。1 个基点等于 0.01%。不改写账本，不重新撮合。</small>'+
        '<form class="vt-row"><label>每笔额外基点<input name="bps" type="number" min="0" max="100" step="1" value="10" required></label><button>回放成本</button></form><div id="vtImpact"></div>';
      const form=box.querySelector("form"), out=vt("Impact");
      form.onsubmit=async e=>{
        e.preventDefault();
        const bps=form.elements.bps.value;
        form.querySelector("button").disabled=true;
        out.textContent="正在回放…";
        try {
          const r=await vtRequest("?part=shadow&bps="+encodeURIComponent(bps));
          out.innerHTML='<small>本次每笔增加 '+esc(bps)+' 个基点，金额单位为元</small>'+
            vtStats([["成交笔数",r.count],["总成交额",vtVal(r.gross)],["原费用",vtVal(r.fees)],["额外成本",vtVal(r.extra)],["回放总费用",vtVal(r.shadow_fees)]])+
            r.by_code.map(t=>vtRow(t.code,t.count+" 笔 · 额外 "+vtVal(t.extra)+" 元")).join("");
        }catch(err){out.textContent=err.message;}finally{form.querySelector("button").disabled=false;}
      };
    }
    function vtLab() {
      const b=vtData.bench;
      if(!b){vt("Body").textContent="没有因子评测快照，请运行本地 bench.py。";return;}
      const valid=b.items.filter(x=>x.ic!=null);
      vt("Body").innerHTML='<article><h3>五库因子评测</h3>'+vtStats([["收录因子",b.items.length],["已评测",valid.length],["缺数据或样本不足",b.items.length-valid.length],["期初抽样",b.codes.length+" 只"]])+
        '<small>信号日 '+esc(b.start)+' 至 '+esc(b.end)+' · 行情截至 '+esc(b.asof)+'。Rank IC 衡量因子排名与次日开盘至第 5 日收盘收益排名的相关性。按绝对值排序，负值表示反向关系。未计交易成本，未做样本外验证。</small>'+
        '<div class="vt-row"><select id="vtFamily" aria-label="因子库"><option value="">全部因子库</option>'+
        [...new Set(b.items.map(x=>x.family))].map(k=>'<option>'+esc(k)+'</option>').join("")+
        '</select><input placeholder="搜编号或名称" id="vtFind"><label><input type="checkbox" id="vtOnly"> 只看已评测</label><span id="vtCount"></span><button id="vtReview">查看五年策略复盘</button></div>'+
        '<div class="vt-scroll"><table><thead><tr><th>因子</th><th>名称</th><th>平均 Rank IC</th><th>有效天数</th><th>状态</th></tr></thead><tbody id="vtFactors"></tbody></table></div></article>'+vtCalculator("option");
      const sorted=[...b.items].sort((a,b)=>Math.abs(b.ic??0)-Math.abs(a.ic??0));
      const draw=()=>{
        const rows=sorted.filter(x=>(!vt("Family").value||vt("Family").value===x.family)&&(!vt("Only").checked||x.ic!=null)&&(x.name+x.id).toLowerCase().includes(vt("Find").value.trim().toLowerCase()));
        vt("Count").textContent=rows.length+" 项";
        vt("Factors").innerHTML=rows.map(x=>'<tr><td>'+esc(x.id)+'</td><td>'+esc(x.name)+'</td><td>'+vtVal(x.ic,4)+'</td><td>'+x.days+'</td><td>'+esc(x.status)+'</td></tr>').join("");
      };
      for(const k of ["Family","Find","Only"]) vt(k).oninput=draw;
      vt("Review").onclick=()=>{switchTab("review");switchReviewSubTab("rolling");};
      draw(); vtBindCalc("option");
    }
    function vtHoldingRows(positions, quotes, now) {
      const positive = n => ["number","string"].includes(typeof n) && Number.isFinite(+n) && +n > 0 ? +n : null;
      const byCode = new Map((quotes.item || []).map(q => [q.thscode,q]));
      return positions.map(p => {
        const q = byCode.get(p.thscode) || {};
        const live = positive(q.last_price);
        const price = live ?? [q.latest_price,q.close_price,q.price,q.nav,q.unit_nav].map(positive).find(Boolean) ?? null;
        const prev = live ? positive(q.prev_price) : null;
        const age = now - Number(q.quote_ts);
        const fresh = live !== null && Number.isInteger(q.quote_ts) && age >= -60000 && age <= 300000;
        const value = price === null ? null : price*p.shares;
        const defense = getRiskDefense(p.thscode);
        const status = !fresh ? "unknown" : defense === null ? "unset" :
          price < defense ? "below" : price === defense ? "touch" : "above";
        return {...p, name:quotes.names?.[p.thscode] || p.name || p.thscode,
          price, value, defense, status, fresh, ts:q.quote_ts,
          basis:p.cost*p.shares, pnl:value === null ? null : value-p.cost*p.shares,
          day:price && prev ? (price-prev)*p.shares : null};
      }).sort((a,b) => (b.value || 0)-(a.value || 0));
    }

    function vtHoldingReport(rows) {
      if (!rows.length) return "暂无持仓。";
      const sum = key => rows.every(r => Number.isFinite(r[key]))
        ? rows.reduce((s,r) => s+r[key],0) : null;
      const money = n => n == null ? "—" : fmtNum(n);
      const total = sum("value"), basis = sum("basis"), pnl = sum("pnl");
      const share = value => total ? vtVal(value/total*100,1)+"%" : "—";
      const missing = rows.filter(r => !r.price);
      const stale = rows.filter(r => r.price && !r.fresh);
      const names = list => list.map(r => r.name).join("、");
      const alerts = rows.filter(r => ["touch","below"].includes(r.status));
      const unset = rows.filter(r => r.defense === null);
      const notes = [];
      if (missing.length) notes.push(vtRow("缺少报价",names(missing)+"。全仓市值、占比和盈亏暂不合计。"));
      if (stale.length) notes.push(vtRow("非实时估值",names(stale)+" 使用参考价、净值或非实时行情，不判断防守位。"));
      if (rows.some(r => r.price && r.day === null)) notes.push(vtRow("缺少可比的现价或昨收","当日参考盈亏暂不合计。"));
      if (alerts.length) notes.push(vtRow("优先复核",alerts.map(r =>
        r.name+(r.status==="touch" ? "触及防守位" : "低于防守位 "+fmtPrice(r.defense-r.price,r.thscode)+" 元")).join("，")));
      else if (!missing.length && !stale.length && unset.length < rows.length)
        notes.push(vtRow("防守检查","已设置防守位的持仓均在防守位之上。"));
      if (unset.length) notes.push(vtRow("未设防守位",names(unset)+"。可在本地持仓中补充。"));
      if (total) {
        const top = rows[0];
        notes.push(vtRow("集中度",top.name+" 占 "+share(top.value)+"，单独下跌 5% 时，证券市值将减少约 "+money(top.value*.05)+" 元。"));
      }
      if (sum("day") !== null) {
        const daily = [...rows].sort((a,b) => a.day-b.day);
        const contributions = [daily[0],daily.at(-1)].filter((r,i) => i ? r.day>0 : r.day<0);
        if (contributions.length) notes.push(vtRow("当日贡献",contributions.map(r =>
          (r.day<0?"拖累最大 ":"拉动最大 ")+r.name+" "+money(r.day)+" 元").join("　")));
      }
      const cards = rows.map((r,i) => {
        const weight = total ? '<div class="vt-weight"><div style="width:'+r.value/total*100+'%"></div></div>' : "";
        const check = !r.price ? "缺报价" : !r.fresh ? "快照，待更新" : getRiskStatusMeta(r.status).label;
        const gap = r.status==="above" ? " · 回落至该价约减少 "+money((r.price-r.defense)*r.shares)+" 元" : "";
        return '<article><div class="vt-row"><b>'+esc(r.name)+'</b><small>'+esc(r.thscode)+'</small>'+
          '<strong style="margin-left:auto">'+share(r.value)+'</strong></div>'+weight+
          vtStats([["市值（元）",money(r.value)],["浮动盈亏",money(r.pnl)],["当日参考",money(r.day)]])+
          vtRow("持仓",r.shares+" 股/份 · 成本 "+fmtPrice(r.cost,r.thscode)+" · 最新 "+(r.price?fmtPrice(r.price,r.thscode):"—"))+
          vtRow("防守位",(r.defense===null?"":fmtPrice(r.defense,r.thscode)+" 元 · ")+check+gap)+
          '<div class="vt-row"><small>报价 '+esc(fmtTs(r.ts))+'</small><button style="margin-left:auto" data-research="'+i+'">单项研究</button></div></article>';
      }).join("");
      return '<article>'+vtStats([["证券市值（元）",money(total)],["持仓成本",money(basis)],["浮动盈亏",money(pnl)],
        ["浮动收益率",basis>0 && pnl!==null?vtVal(pnl/basis*100)+"%":"—"],["当日参考盈亏",money(sum("day"))]])+
        notes.join("")+'</article><div class="vt-grid">'+cards+'</div>'+
        '<small>按当前持股数和昨收估算当日盈亏，未计日内成交和费用。防守位按查询时的报价检查。</small>';
    }

    async function vtPortfolio(seq,refresh) {
      const merged = new Map();
      for (const p of state.positions) {
        const shares = Number(p?.shares), cost = Number(p?.cost);
        if (!/^\d{6}\.(SH|SZ|BJ)$/.test(p?.thscode) || !Number.isSafeInteger(shares) || shares <= 0 ||
            !Number.isFinite(cost*shares) || cost <= 0 || typeof p.cost === "boolean" || typeof p.shares === "boolean") {
          vt("Body").textContent = "持仓代码、数量或成本异常，请先在本地持仓核对记录。";
          return;
        }
        const prior = merged.get(p.thscode);
        const count = shares+(prior?.shares || 0);
        merged.set(p.thscode,{...p,shares:count,cost:prior ? (prior.cost*prior.shares+cost*shares)/count : cost});
      }
      const positions = [...merged.values()];
      let origin = "本地记录";
      try {
        if (!localStorage.getItem(POSITIONS_KEY) && archive) origin = (archiveTime || "")+" 本机持仓快照";
      } catch { /* 仍可使用内存中的记录 */ }
      vt("Body").innerHTML = '<div class="vt-row"><h3>全仓分析 · 本地持仓 '+positions.length+' 只</h3>'+
        '<button id="vtReprice">刷新分析</button><button id="vtManage">本地持仓</button></div>'+
        '<small>'+esc(origin)+' · 按证券市值计算占比，不含现金和模拟仓。</small><div id="vtWhole">正在核对持仓报价…</div>';
      vt("Manage").onclick = () => switchTab("positions");
      vt("Reprice").onclick = () => loadVibe(true);
      if (!positions.length) {
        vt("Whole").textContent = "暂无可分析的本地记录，请先到本地持仓核对或录入。";
        return;
      }
      const codes = positions.map(p => p.thscode).join(",");
      let quotes = {}, warning = "";
      try {
        quotes = await apiGet("/api/watchlist?thscodes="+encodeURIComponent(codes)+(refresh?"&refresh=1":""),{silent:true});
      } catch {
        warning = vtRow("行情请求失败","仅展示持仓和成本，请稍后刷新。");
      }
      if (seq !== vtSeq) return;
      const rows = vtHoldingRows(positions,quotes || {},Date.now());
      vt("Whole").innerHTML = warning+vtHoldingReport(rows);
      vt("Whole").querySelectorAll("[data-research]").forEach(button => {
        button.onclick = () => {
          vt("Code").value = rows[Number(button.dataset.research)].thscode;
          vtPage = "market";
          loadVibe(false);
        };
      });
    }

    async function vtRisk(seq,refresh) {
      const positions=state.positions.map(p=>({...p}));
      vt("Body").innerHTML='<div class="vt-grid"><article><h3>本地持仓 · 压力测试</h3><div id="vtExposure">正在取价…</div><button id="vtPositions">查看持仓</button></article><article><h3>模拟账户 · 成交复盘</h3><div id="vtSim">正在核对…</div><button id="vtToSim">打开模拟仓</button></article></div><article id="vtShadow"></article>';
      vtShadow();
      vt("Positions").onclick=()=>switchTab("positions"); vt("ToSim").onclick=()=>switchTab("sim");
      const suffix=refresh?"&refresh=1":"";
      const read=async url=>{
        const r=await fetch(url,{cache:"no-store"}),x=await r.json();
        if(!r.ok||!x.ok)throw Error("不可用"); return x.data;
      };
      const compute=async()=>{
        const target=vt("Exposure");
        if(!positions.length){target.textContent="本机没有持仓记录";return;}
        const q=await read("/api/watchlist?thscodes="+encodeURIComponent(positions.map(p=>p.thscode).join(","))+suffix);
        if(seq!==vtSeq)return;
        const rows=positions.map(p=>{
          const quote=q.item.find(x=>x.thscode===p.thscode);
          const price=[quote?.last_price,quote?.latest_price,quote?.close_price,quote?.price,quote?.nav,quote?.unit_nav].map(Number).find(n=>Number.isFinite(n)&&n>0);
          return {name:p.name||p.thscode,value:price*p.shares};
        });
        const missing=rows.filter(x=>!(x.value>0));
        if(missing.length){target.textContent="以下持仓缺报价，暂停组合测算："+missing.map(x=>x.name).join("、");return;}
        rows.sort((a,b)=>b.value-a.value);
        const total=rows.reduce((t,r)=>t+r.value,0);
        target.innerHTML='<small>按本地记录与最近报价，分母为证券市值，不含现金。行情时间 '+esc(fmtTs(q.timestamp))+'</small>'+
          vtStats([["市值（元）",vtVal(total)],["最大单项占比",vtVal(rows[0].value/total*100)+"%"]])+
          '<label>全仓同幅变动 <input id="vtShock" type="range" min="-20" max="20" value="-5"> <b id="vtLoss"></b></label><div id="vtByName"></div>';
        const draw=()=>{
          const n=Number(vt("Shock").value);
          vt("Loss").textContent=n+"% → "+vtVal(total*n/100)+" 元";
          vt("ByName").innerHTML=rows.map(x=>vtRow(x.name,vtVal(x.value/total*100)+"%　变动 "+vtVal(x.value*n/100)+" 元")).join("");
        };
        vt("Shock").oninput=draw;draw();
      };
      const sim=async()=>{
        const s=await read("/api/sim/account?view=research"+suffix);
        if(seq!==vtSeq)return;
        vt("Sim").innerHTML=vtStats([["模拟权益",vtVal(s.summary.total_equity)],["已实现盈亏",vtVal(s.summary.realized_pnl)],["累计费用",vtVal(s.summary.total_fees)]])+
          (s.trades.slice(0,6).map(t=>vtRow(t.date+" · "+(t.side==="buy"?"买":"卖"),(t.name||t.thscode)+" "+t.shares+" 股 × "+t.price+"　"+(t.reason||"未记录理由"))).join("")||"没有模拟成交。");
      };
      await Promise.all([compute().catch(()=>{if(seq===vtSeq)vt("Exposure").textContent="报价不全，无法测算";}),
        sim().catch(()=>{if(seq===vtSeq)vt("Sim").textContent="模拟账本暂不可用";})]);
    }
    function vtMarket(x) {
      const f=x.facts, v=x.valuation||{}, code=x.code;
      const summary=f?vtStats([["收盘（前复权）",vtVal(f.close,3)],["20 日涨跌",vtVal(f.momentum)+"%"],["较 20 日均线",vtVal(f.deviation)+"%"],["距 20 日最高收盘",vtVal(f.drawdown)+"%"]])+
        vtRow("20 日收盘区间",f.low+" — "+f.high):"完整交易日不足，暂停趋势判断";
      vt("Body").innerHTML='<div class="vt-grid"><article><h3>'+esc(v.name||code)+' · '+esc(f?.asof||"日线缺失")+'</h3>'+summary+
        (x.etf?'':vtRow("最新滚动市盈率 / 市净率",vtVal(v.pe_ttm)+" / "+vtVal(v.pb_mrq)))+
        '<p>'+esc(x.errors.join(" · "))+'</p><button id="vtDiscuss">交给研究团队</button></article><article><h3>'+
        (x.etf?"ETF 披露持仓 · 最多 10 项":"最近公告 · 点击查看解读")+'</h3>'+
        (x.events.map(r=>x.etf?vtRow(r.stock_name||r.thscode,vtVal(r.hold_ratio??r.security_market_value_rate_pct)+"% · "+(r.end_date_ms?new Date(r.end_date_ms).toLocaleDateString("zh-CN"):"报告期未知")):
          '<div class="vt-line"><small>'+esc(r.date)+'</small> <button data-notice="'+esc(r.seq)+'">'+esc(r.title)+'</button><div></div></div>').join("")||"暂未取得披露数据")+
        '</article></div>'+(x.etf?"":vtCalculator("dcf"));
      vt("Discuss").onclick=()=>{vtPage="desk";loadVibe(false);};
      if(!x.etf)vtBindCalc("dcf");
      vt("Body").querySelectorAll("[data-notice]").forEach(btn=>btn.onclick=async()=>{
        const out=btn.nextElementSibling;
        if(out.textContent){out.textContent="";return;}
        btn.disabled=true;out.textContent="正在读取…";
        try{const info=await vtRequest("?seq="+encodeURIComponent(btn.dataset.notice));out.textContent=info.lines.join(" · ")||"暂无公告解读";}
        catch{out.textContent="公告解读暂不可用";}finally{btn.disabled=false;}
      });
    }
    function vtDeskFacts(f) {
      if (!f) return "缺少完整日线";
      const path = Array.isArray(f.path) && f.path.every(r=>Array.isArray(r) && r.length===2 && r.every(Number.isFinite)) ? f.path : [];
      const prices = path.map(r => r[0]);
      const lo = Math.min(...prices), hi = Math.max(...prices);
      const peak = Math.max(1,...path.map(r => r[1]));
      const x = i => 10+i*20;
      const y = p => hi === lo ? 36 : 64-56*(p-lo)/(hi-lo);
      const chart = path.length===20 ? '<svg role="img" aria-label="最近20个交易日收盘走势与成交量，左早右晚" viewBox="0 0 400 112" style="display:block;width:100%;max-height:165px">'+
        '<polyline fill="none" stroke="var(--accent)" stroke-width="2" points="'+prices.map((p,i)=>x(i)+","+y(p)).join(" ")+'"/>'+
        path.map(([p,v],i)=>'<rect x="'+(x(i)-6)+'" y="'+(110-34*v/peak)+'" width="12" height="'+(34*v/peak)+'" fill="var(--accent)" opacity=".55"><title>收盘 '+Number(p)+' · 相对成交量 '+Number(v)+' 倍</title></rect>').join("")+'</svg>' : "";
      return '<h3>近 20 日收盘与成交量 · '+esc(f.asof)+'</h3>'+
        vtStats([["收盘",f.close],["5 日涨跌",vtVal(f.change5)+"%"],["20 日涨跌",vtVal(f.momentum)+"%"],
          ["最新成交量",vtVal(f.volume_ratio)+" 倍"],["20 日均线",f.ma20],["均线偏离",vtVal(f.deviation)+"%"]])+
        '<div class="vt-grid"><div>'+chart+'</div><div>'+
        vtRow("20 日收盘区间",f.low+" ～ "+f.high)+vtRow("距最高收盘",vtVal(f.drawdown)+"%")+
        vtRow("均线较前一日",vtVal(f.ma20_delta,5))+'</div></div>'+
        '<small>折线为收盘价，柱形为成交量。倍数按最新交易日之前 20 个有效交易日的平均成交量计算。</small>';
    }

    function vtCommitteeSummary(team,res) {
      const n = team.members.length;
      const chair = team.members.findIndex(m=>m.label==="主席裁决");
      const roles = team.members.map((m,i)=>i===chair?"":vtRow(m.label,res.lines[i])).join("");
      const m = res.market;
      const context = m && (m.direction || m.breadth || m.heat) ? vtRow("评审时的大盘",[
        m.date, m.direction && "指数"+m.direction, m.breadth && "上涨占比 "+m.breadth.up_pct+"%",
        m.heat && "涨停 "+m.limit_up+" 家", m.vs_csi300_pp!=null && "标的同期相对沪深300 "+m.vs_csi300_pp+" 个百分点"
      ].filter(Boolean).join(" · ")) : vtRow("大盘","暂无有效快照，仅分析标的日线");
      return '<small>Neon · 标的日线 '+esc(res.asof)+'</small>'+context+
        (chair<0?"":'<h3 style="margin-top:10px">'+esc(res.lines[chair])+'</h3>')+
        vtRow("验证条件",res.lines[n+2])+vtRow("支持依据",res.lines[n])+vtRow("反对依据",res.lines[n+1])+
        (chair<0 ? roles : roles ? '<details><summary>查看其他角色的判断</summary>'+roles+'</details>' : "");
    }

    function vtDesk(x) {
      const f=x.facts, teams=vtData.teams, t=teams.find(v=>v.key===vtTeam);
      vt("Body").innerHTML='<article><div class="vt-row"><h3>'+esc(x.code)+' · '+esc(f?.asof||"缺日线")+'</h3><select aria-label="研究团队" id="vtTeam">'+teams.map(z=>'<option value="'+esc(z.key)+'" '+(z.key===vtTeam?"selected":"")+'>'+esc(z.label)+'</option>').join("")+
        '</select><button id="vtRun">运行 Neon 评审</button></div>'+
        '<small>同一个 Neon 模型分角色评审，仅传证券类别、匿名量价和公开大盘概览，不传代码、账户或持仓。</small>'+
        '<div id="vtOpinion" style="margin-top:12px"></div></article>'+
        '<article id="vtDeskFacts">'+vtDeskFacts(f)+'</article>';
      vt("Team").onchange=e=>{vtTeam=e.target.value;vtDesk(x);};
      const button=vt("Run"), out=vt("Opinion"), teamSelect=vt("Team");
      if(!vtData.ai||!f){button.disabled=true;out.textContent=!vtData.ai?"服务未启用 Neon，仅展示研究分工和本地证据。":"日线不足，无法评审。";}
      button.onclick=async()=>{
        const started = Date.now();
        button.disabled = true;
        teamSelect.disabled = true;
        button.textContent = "评审中…";
        out.setAttribute("role", "status");
        out.textContent = "正在核对多空依据，请稍候。";
        const timer = setInterval(() => {
          if (!button.isConnected) return clearInterval(timer);
          button.textContent = "评审中 · "+Math.floor((Date.now()-started)/1000)+" 秒";
        }, 1000);
        try{
          const res=await vtRequest("",{kind:"committee",code:x.code,team:t.key});
          if (!out.isConnected) return;
          out.innerHTML = vtCommitteeSummary(t,res);
          if (res.facts) { x.facts = res.facts; vt("DeskFacts").innerHTML = vtDeskFacts(res.facts); }
        }catch(err){if (out.isConnected) out.textContent=err.message;}finally{
          clearInterval(timer);
          teamSelect.disabled = false;
          button.textContent = "运行 Neon 评审";
          button.disabled = false;
        }
      };
    }
    async function loadVibe(refresh=false) {
      if(REVIEW_MODE)return;
      const seq=++vtSeq, ticker=["market","desk"].includes(vtPage);
      vt("Ticker").style.display=ticker?"flex":"none";
      vt("Nav").querySelectorAll("button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.page===vtPage)));
      if(!vt("Code").value)vt("Code").value=state.positions[0]?.thscode||state.currentCode;
      vt("Held").replaceChildren(...state.positions.map(p=>{
        const b=document.createElement("button");b.textContent=p.name||p.thscode;
        b.onclick=()=>{vt("Code").value=p.thscode;loadVibe(false);};return b;
      }));
      vt("Body").textContent="正在读取研究资料…";
      try{
        if(vtPage==="portfolio")return await vtPortfolio(seq,refresh);
        if(vtPage==="risk")return await vtRisk(seq,refresh);
        if(vtPage==="books")return await vtBooks(seq);
        if(!vtData||refresh)vtData=await vtRequest();
        if(seq!==vtSeq)return;
        if(vtPage==="lab")return vtLab();
        const code=normalizeSingleCode(vt("Code").value);
        if(!/^\d{6}\.(SH|SZ|BJ)$/.test(code))throw Error("请填写六位 A 股或 ETF 代码");
        if(refresh||vtRecent?.code!==code||Date.now()-vtRecent.time>90000){
          const x=await vtRequest("?thscode="+encodeURIComponent(code)+(refresh?"&refresh=1":""));
          if(seq!==vtSeq)return;
          vtRecent={code,time:Date.now(),x};
        }
        if(vtPage==="desk")vtDesk(vtRecent.x);else vtMarket(vtRecent.x);
      }catch(e){if(seq===vtSeq)vt("Body").textContent=e.message;}
    }
    vt("Nav").querySelectorAll("button").forEach(b=>b.onclick=()=>{vtPage=b.dataset.page;loadVibe(false);});
    vt("Go").onclick=()=>loadVibe(true);
    vt("Code").onkeydown=e=>{if(e.key==="Enter")loadVibe(true);};
    vt("Stock").onclick=()=>{const c=normalizeSingleCode(vt("Code").value);if(/^\d{6}\.(SH|SZ|BJ)$/.test(c))openStock(c,c);};
    const TAB_LABELS = {
      positions: "本地持仓",
      sim: "AI 模拟仓",
      picks: "推荐股",
      vibe: "投研工作台",
      review: "复盘中心",
      stock: "个股K线",
      limitup: "涨停池",
      ladder: "连板天梯",
      hot: "热股榜",
      intel: "情报中心",
      dragontiger: "龙虎榜",
      watchlist: "自选股",
    };
    let analyticsQueue = [];
    let analyticsFlushTimer = null;
    let analyticsTabEnterAt = Date.now();
    let analyticsActiveDays = 7;

    function flushAnalytics() {
      if (REVIEW_MODE || !analyticsQueue.length) return;
      const batch = analyticsQueue.splice(0, 30);
      try {
        fetch("/api/analytics/track", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ events: batch }),
          keepalive: true,
        }).catch(() => {});
      } catch {}
    }

    function trackEvent(event, target, label, durationMs) {
      if (REVIEW_MODE || !event || !target) return;
      const item = { event, target, label: label || target };
      if (Number.isFinite(durationMs) && durationMs >= 0) item.duration_ms = Math.round(durationMs);
      analyticsQueue.push(item);
      if (analyticsQueue.length >= 10) {
        flushAnalytics();
      } else if (!analyticsFlushTimer) {
        analyticsFlushTimer = setTimeout(() => {
          analyticsFlushTimer = null;
          flushAnalytics();
        }, 2000);
      }
    }

    function recordTabSwitch(prevTab, nextTab) {
      const now = Date.now();
      if (prevTab && prevTab !== nextTab) {
        trackEvent("tab_leave", prevTab, TAB_LABELS[prevTab] || prevTab, now - analyticsTabEnterAt);
      }
      if (nextTab) {
        trackEvent("tab_view", nextTab, TAB_LABELS[nextTab] || nextTab);
      }
      analyticsTabEnterAt = now;
    }

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) flushAnalytics();
    });
    window.addEventListener("pagehide", () => {
      if (state.activeTab) {
        trackEvent("tab_leave", state.activeTab, TAB_LABELS[state.activeTab] || state.activeTab, Date.now() - analyticsTabEnterAt);
      }
      flushAnalytics();
    });

    function bindTrackClick(id, target, label) {
      document.getElementById(id)?.addEventListener("click", () => trackEvent("action", target, label));
    }
    bindTrackClick("marketDetailToggle", "market_detail", "展开大盘热度详情");
    bindTrackClick("marketBriefBtn", "daily_brief", "查看今日决策日报");
    bindTrackClick("pushDailyBriefBtn", "brief_push_feishu", "推送日报到飞书");
    bindTrackClick("marketMoodPill", "mood_pill", "点击顶栏情绪温度计");
    bindTrackClick("cmdPaletteBtn", "cmd_palette", "呼出命令面板");
    bindTrackClick("openAlertSettingsBtn", "alert_settings", "打开预警与数据源设置");
    bindTrackClick("refreshBtn", "manual_refresh", "手动刷新行情");
    bindTrackClick("simSubmitBtn", "sim_order", "模拟仓下单");
    document.getElementById("themeSelect")?.addEventListener("change", (e) => {
      const val = e.target?.value || "auto";
      const map = { auto: "随大盘自动", lacquer: "东方漆金", obsidian: "曜石黑金", cyberpunk: "赛博朋克" };
      trackEvent("action", `theme_${val}`, `切换皮肤:${map[val] || val}`);
    });
    document.querySelectorAll("[data-intel-sub]").forEach((btn) => {
      btn.addEventListener("click", () => {
        trackEvent("subtab", `intel_${btn.dataset.intelSub}`, `情报:${btn.textContent.trim()}`);
      });
    });
    document.querySelectorAll("[data-sector-tag]").forEach((btn) => {
      btn.addEventListener("click", () => {
        trackEvent("action", `sector_${btn.dataset.sectorTag}`, `板块:${btn.textContent.trim()}`);
      });
    });
    document.querySelectorAll("[data-review-sub]").forEach((btn) => {
      btn.addEventListener("click", () => {
        trackEvent("subtab", `review_${btn.dataset.reviewSub}`, `复盘:${btn.textContent.trim()}`);
      });
    });

    function fmtDwell(sec) {
      const s = Number(sec || 0);
      if (s >= 60) return `${Math.floor(s / 60)}分${Math.round(s % 60)}秒`;
      return `${s.toFixed(1)}秒`;
    }

    async function loadAnalyticsSummary(days = analyticsActiveDays) {
      analyticsActiveDays = days;
      const kpiBox = document.getElementById("analyticsKpiRow");
      const tabsBox = document.getElementById("analyticsTabsBox");
      const actBox = document.getElementById("analyticsActionsBox");
      const msgEl = document.getElementById("analyticsMsg");
      if (!tabsBox || !actBox || !kpiBox) return;
      document.querySelectorAll(".analytics-range-btn").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.days) === days);
      });
      if (msgEl) msgEl.textContent = "统计加载中...";
      try {
        flushAnalytics();
        const res = await fetch(`/api/analytics/summary?days=${encodeURIComponent(days)}`, {
          headers: { "X-Dashboard-View": "private" },
          cache: "no-store",
        });
        const body = await res.json();
        if (!res.ok || !body.ok) throw new Error((body && body.error) || `HTTP ${res.status}`);
        const d = body.data || {};
        const topTab = (d.top_tabs && d.top_tabs[0]) || null;
        const topAct = (d.top_actions && d.top_actions[0]) || null;
        kpiBox.innerHTML = [
          ["总交互次数", String(d.total_events || 0)],
          ["活跃天数", `${d.active_days || 0} 天`],
          ["最常用页面", topTab ? topTab.label : "--"],
          ["最常用技能", topAct ? topAct.label : "--"],
        ].map(([k, v]) => `<div class="metric-box"><div class="metric-label">${esc(k)}</div><div class="metric-val num" style="font-size:14px;">${esc(v)}</div></div>`).join("");

        const tabs = d.top_tabs || [];
        tabsBox.innerHTML = tabs.length
          ? tabs.map((t) => `<div class="analytics-bar-row">
              <div class="analytics-bar-head"><span>${esc(t.label)}</span><span class="num brand-sub">${t.views}次 · ${fmtDwell(t.duration_sec)}</span></div>
              <div class="analytics-bar-track"><div class="analytics-bar-fill" style="width:${Math.max(4, t.pct)}%"></div></div>
            </div>`).join("")
          : `<div class="brand-sub">暂无页面访问记录</div>`;

        const acts = d.top_actions || [];
        actBox.innerHTML = acts.length
          ? acts.map((a) => `<div class="analytics-bar-row">
              <div class="analytics-bar-head"><span>${esc(a.label)}</span><span class="num brand-sub">${a.count}次 (${a.pct}%)</span></div>
              <div class="analytics-bar-track"><div class="analytics-bar-fill" style="width:${Math.max(4, a.pct)}%"></div></div>
            </div>`).join("")
          : `<div class="brand-sub">暂无功能交互记录，多点几下再回来看看</div>`;

        if (msgEl) msgEl.textContent = `更新时间：${d.generated_at || "--"}`;
      } catch (err) {
        if (msgEl) msgEl.textContent = `读取失败：${(err && err.message) || err}`;
      }
    }

    const analyticsModal = document.getElementById("analyticsModal");
    document.getElementById("openAnalyticsBtn")?.addEventListener("click", () => {
      if (!analyticsModal) return;
      analyticsModal.hidden = false;
      loadAnalyticsSummary(analyticsActiveDays);
    });
    document.getElementById("analyticsCloseBtn")?.addEventListener("click", () => {
      if (analyticsModal) analyticsModal.hidden = true;
    });
    analyticsModal?.addEventListener("click", (e) => {
      if (e.target === analyticsModal) analyticsModal.hidden = true;
    });
    document.querySelectorAll(".analytics-range-btn").forEach((b) => {
      b.addEventListener("click", () => loadAnalyticsSummary(Number(b.dataset.days)));
    });
    document.getElementById("analyticsRefreshBtn")?.addEventListener("click", () => loadAnalyticsSummary(analyticsActiveDays));
    document.getElementById("analyticsClearBtn")?.addEventListener("click", async () => {
      if (!window.confirm("确定清空所有本地功能使用统计记录？")) return;
      try {
        await fetch("/api/analytics/clear", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Dashboard-View": "private" },
          body: "{}",
        });
        loadAnalyticsSummary(analyticsActiveDays);
      } catch {}
    });

    // 顶栏「更多设置 ▾」下拉菜单
    const moreSettingsBtn = document.getElementById("moreSettingsBtn");
    const moreSettingsMenu = document.getElementById("moreSettingsMenu");
    if (moreSettingsBtn && moreSettingsMenu) {
      const closeMore = () => {
        moreSettingsMenu.hidden = true;
        moreSettingsBtn.setAttribute("aria-expanded", "false");
      };
      moreSettingsBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const nextOpen = moreSettingsMenu.hidden;
        moreSettingsMenu.hidden = !nextOpen;
        moreSettingsBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
      });
      moreSettingsMenu.querySelectorAll("button.more-menu-item, button.more-menu-pill").forEach((b) => {
        b.addEventListener("click", closeMore);
      });
      document.addEventListener("click", (e) => {
        if (!moreSettingsMenu.hidden && !e.target.closest(".more-menu-wrap")) closeMore();
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") closeMore();
      });
    }

    document.getElementById("topRiskBtn")?.addEventListener("click", () => switchTab("positions", true));
    document.getElementById("homeRiskGoBtn")?.addEventListener("click", () => switchTab("positions", true));
    document.getElementById("topReviewBtn")?.addEventListener("click", () => {
      if (REVIEW_MODE) return;
      state.reviewSubTab = "tracking";
      switchTab("review", true);
      if (typeof switchReviewSubTab === "function") switchReviewSubTab("tracking");
    });
    document.getElementById("homePicksAdvancedBtn")?.addEventListener("click", () => {
      switchTab("picks", true);
      const adv = document.getElementById("pickAdvanced");
      if (adv) {
        adv.open = true;
        requestAnimationFrame(() => adv.scrollIntoView({ behavior: "smooth", block: "start" }));
      }
    });
    document.getElementById("posFormToggleBtn")?.addEventListener("click", () => {
      const drawer = document.getElementById("posFormDrawer");
      if (!drawer) return;
      setPosFormOpen(drawer.hidden);
      if (!drawer.hidden) document.getElementById("posCodeInput")?.focus();
    });

    if (REVIEW_MODE) {
      document.getElementById("topRiskBtn")?.setAttribute("hidden", "");
      document.getElementById("topReviewBtn")?.setAttribute("hidden", "");
    }

    const initialTab = new URLSearchParams(location.search).get("tab");
    if (REVIEW_MODE) {
      state.activeTab = "stock";
      switchTab("stock", false);
      loadStock(false);
    } else if (["stock", "positions", "picks", "sim", "review", "vibe", "watchlist", "limitup", "ladder", "hot", "dragontiger", "intel"].includes(initialTab)) {
      switchTab(initialTab, true);
    } else {
      switchTab("home", true);
    }
    loadMarketOverview();
    setInterval(()=>{if(!document.hidden)loadMarketOverview();},60000);
    document.addEventListener("visibilitychange",()=>{if(!document.hidden)loadMarketOverview();});
    setTimeout(loadMarketMood, 1500);
    setInterval(() => {
      if (!document.hidden) loadMarketMood();
    }, 60000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) loadMarketMood();
    });

      const lwcScript = document.querySelector('script[src*="lightweight-charts"]');
      if (lwcScript) {
        lwcScript.addEventListener("load", () => {
          if (state && state.activeTab === "stock" && state.stockData && typeof drawKline === "function") {
            drawKline();
          }
        });
      }

      activeImpl = {
        isReviewMode() {
          return REVIEW_MODE;
        },
        getCurrentCode() {
          return state.currentCode || "";
        },
        openStock(code, name) {
          if (code) openStock(code, name || code);
        },
        getPositions() {
          return Array.isArray(state.positions) ? state.positions.map((p) => ({ ...p })) : [];
        },
        getWatchlist() {
          return Array.isArray(state.watchlist) ? [...state.watchlist] : [];
        },
        getRiskPlans() {
          return state.riskPlans && typeof state.riskPlans === "object" ? { ...state.riskPlans } : {};
        },
        mergePositions(items) {
          if (REVIEW_MODE || !Array.isArray(items) || !items.length) return 0;
          const map = new Map((state.positions || []).map((p) => [String(p.thscode).toUpperCase(), { ...p }]));
          let written = 0;
          for (const p of items) {
            if (!p || !p.thscode) continue;
            const code = String(p.thscode).toUpperCase();
            const shares = Number(p.shares);
            const cost = Number(p.cost);
            if (!Number.isFinite(shares) || shares <= 0 || !Number.isFinite(cost) || cost <= 0) continue;
            map.set(code, {
              thscode: code,
              name: p.name || code,
              shares,
              cost,
              note: p.note || "截图导入",
              updatedAt: Date.now(),
            });
            if (p.defense !== null && p.defense !== undefined && Number(p.defense) > 0) {
              setRiskPlan(code, Number(p.defense));
            }
            written += 1;
          }
          if (written > 0) {
            state.positions = Array.from(map.values());
            savePositions();
            loadPositionsView(true);
          }
          return written;
        },
        mergeWatchlist(codes) {
          if (REVIEW_MODE || !Array.isArray(codes) || !codes.length) return 0;
          let added = 0;
          for (const raw of codes) {
            const c = String(raw || "").trim().toUpperCase();
            if (!c || state.watchlist.includes(c)) continue;
            state.watchlist.push(c);
            added += 1;
          }
          if (added > 0) {
            saveWatchlist();
            loadWatchlist(false);
          }
          return added;
        },
        applySettings(settings) {
          if (REVIEW_MODE || !settings || typeof settings !== "object") return [];
          const applied = [];
          if (settings.theme && typeof applyDashboardTheme === "function") {
            applyDashboardTheme(settings.theme);
            applied.push(`主题 ${settings.theme}`);
          }
          if (settings.auto_refresh_sec !== null && settings.auto_refresh_sec !== undefined) {
            const arSel = document.getElementById("autoRefreshSelect");
            if (arSel) {
              arSel.value = String(settings.auto_refresh_sec);
              arSel.dispatchEvent(new Event("change"));
              applied.push(`自动刷新 ${settings.auto_refresh_sec}s`);
            }
          }
          if (settings.defense_plans && typeof settings.defense_plans === "object") {
            let count = 0;
            for (const [k, v] of Object.entries(settings.defense_plans)) {
              const dv = Number(v);
              if (k && Number.isFinite(dv) && dv > 0) {
                setRiskPlan(String(k).toUpperCase(), dv);
                count += 1;
              }
            }
            if (count > 0) applied.push(`防守位 ${count} 项`);
          }
          return applied;
        },
        openAlertSettings() {
          document.getElementById("openAlertSettingsBtn")?.click();
        },
      };
    })();
  }

  return bridge;
}
