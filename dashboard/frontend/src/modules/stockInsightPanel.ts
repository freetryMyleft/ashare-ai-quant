import type { ApiEnvelope, DashboardBridge } from "../types/api";

interface EntryGateItem {
  key?: string;
  label?: string;
  level?: "green" | "yellow" | "red" | "neutral" | string;
  summary?: string;
}

interface EntryGatesResult {
  verdict?: "pass" | "caution" | "block" | string;
  verdict_label?: string;
  verdict_reason?: string;
  gates?: EntryGateItem[];
}

interface ScoreBreakdownItem {
  key?: string;
  label?: string;
  score?: number;
  max?: number;
  detail?: string;
}

interface PickScoreData {
  qualified?: boolean;
  code?: string;
  name?: string;
  strategy?: string | null;
  price?: number | null;
  live_price?: number | null;
  entry?: number | null;
  stop?: number | null;
  target?: number | null;
  score?: number | null;
  reasons?: string[];
  reason?: string;
  as_of?: string;
  entry_gates?: EntryGatesResult | null;
  breakdown?: ScoreBreakdownItem[];
  cached_kronos?: KronosForecastPayload | null;
}

interface KronosPlan {
  action_label?: string;
  action_tone?: string;
  defense_price?: number | null;
  defense_pct?: number | null;
  stop_loss_price?: number | null;
  stop_loss_pct?: number | null;
  take_profit_price?: number | null;
  take_profit_pct?: number | null;
  risk_reward_ratio?: number | null;
  position_hint?: string;
  clamped?: boolean;
}

interface KronosSummary {
  pred_close?: number | null;
  expected_return_pct?: number | null;
  max_downside_pct?: number | null;
  max_upside_pct?: number | null;
  up_prob_pct?: number | null;
  direction?: string;
  disclaimer?: string;
}

interface KronosForecastPayload {
  thscode?: string;
  pred_len?: number;
  model?: string;
  engine?: string;
  device?: string;
  cached?: boolean;
  elapsed_ms?: number;
  fallback_reason?: string;
  summary?: KronosSummary;
  plan?: KronosPlan | null;
}

interface StockChangedDetail {
  code?: string;
  name?: string;
}

interface KronosUpdatedDetail {
  code?: string;
  loading?: boolean;
  forecast?: KronosForecastPayload | null;
  error?: string | null;
  days?: number;
  model?: string;
}

const DISCLAIMER_TEXT = "基于历史量价序列与本地策略规则计算，仅供参考，不构成投资建议。";

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (typeof text === "string") node.textContent = text;
  return node;
}

function normCode(raw: string | undefined | null): string {
  const text = String(raw || "").trim().toUpperCase();
  if (!text || text === "--") return "";
  return text;
}

function isFiniteNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function toNum(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function isEtfCode(code: string): boolean {
  return /^(51|56|58|15|16)\d{4}(\.(SH|SZ))?$/.test(normCode(code));
}

function fmtPrice(v: unknown, code: string): string {
  const n = toNum(v);
  if (n === null) return "--";
  return n.toFixed(isEtfCode(code) ? 3 : 2);
}

function fmtPct(v: unknown, signed = true): string {
  const n = toNum(v);
  if (n === null) return "--";
  const prefix = signed && n > 0 ? "+" : "";
  return `${prefix}${n.toFixed(2)}%`;
}

function fmtNum(v: unknown, digits = 2): string {
  const n = toNum(v);
  if (n === null) return "--";
  return n.toFixed(digits);
}

function getStrategyLabel(strategy: string | null | undefined): string {
  if (strategy === "breakout") return "突破策略";
  if (strategy === "pullback") return "回踩策略";
  return strategy ? String(strategy) : "规则诊断";
}

function makeKpi(label: string, value: string, opts?: { valClass?: string; sub?: string }): HTMLElement {
  const box = el("div", "sinsight-kpi");
  box.appendChild(el("div", "sinsight-kpi-label", label));
  const valCls = opts?.valClass ? `sinsight-kpi-val ${opts.valClass}` : "sinsight-kpi-val";
  box.appendChild(el("div", valCls, value));
  if (opts?.sub) {
    box.appendChild(el("div", "sinsight-kpi-sub", opts.sub));
  }
  return box;
}

function clearNode(node: HTMLElement): void {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

async function fetchPickScore(code: string, refresh: boolean): Promise<PickScoreData> {
  const query = `/api/pick-score?thscode=${encodeURIComponent(code)}${refresh ? "&refresh=1" : ""}`;
  // 使用普通 fetch（不硬编码 X-Dashboard-View: private），以兼容离线 Demo 与公网真机模式。
  const res = await fetch(query, {
    method: "GET",
    cache: "no-store",
  });
  let body: ApiEnvelope<PickScoreData> | null = null;
  try {
    body = (await res.json()) as ApiEnvelope<PickScoreData>;
  } catch {
    body = null;
  }
  if (!res.ok || !body || !body.ok || body.data === null) {
    const errMsg = body && body.error ? body.error : `HTTP ${res.status}`;
    throw new Error(errMsg);
  }
  return body.data;
}

function mountCard(): HTMLElement | null {
  const existing = document.getElementById("stockInsightCard");
  if (existing) return existing;

  const tabStock = document.getElementById("tab-stock");
  const metricsEl = document.getElementById("stockMetrics");
  if (!tabStock || !metricsEl) return null;

  const overviewCard = metricsEl.closest(".card");
  if (!overviewCard || overviewCard.parentElement !== tabStock) return null;

  const card = el("div", "card stock-insight-card");
  card.id = "stockInsightCard";
  overviewCard.insertAdjacentElement("afterend", card);
  return card;
}

export function initStockInsightPanel(bridge: DashboardBridge): void {
  const card = mountCard();
  if (!card) return;

  clearNode(card);

  // 顶部标题栏
  const head = el("div", "sinsight-head");
  const titleRow = el("div", "sinsight-title-row");
  titleRow.appendChild(el("h3", "sinsight-title", "策略推荐诊断 & Kronos 预测计划"));
  const symbolEl = el("span", "sinsight-symbol", "--");
  titleRow.appendChild(symbolEl);
  head.appendChild(titleRow);
  card.appendChild(head);

  // 四层入场门控横条（大盘 / 情绪 / 结构 / 仓位）
  const gateBar = el("div", "sinsight-gate-bar");
  gateBar.hidden = true;
  card.appendChild(gateBar);

  // 双栏网格
  const grid = el("div", "sinsight-grid");

  // 左栏：策略推荐分诊断
  const pickCol = el("div", "sinsight-col");
  const pickHead = el("div", "sinsight-col-head");
  const pickTitleWrap = el("div", "sinsight-col-title-wrap");
  pickTitleWrap.appendChild(el("span", "sinsight-col-title", "策略推荐分诊断"));
  const pickBadge = el("span", "sinsight-badge", "待测分");
  pickTitleWrap.appendChild(pickBadge);
  const pickActions = el("div", "sinsight-actions");
  const pickRefreshBtn = el("button", "sinsight-btn", "重新测分");
  pickRefreshBtn.type = "button";
  pickActions.appendChild(pickRefreshBtn);
  pickHead.appendChild(pickTitleWrap);
  pickHead.appendChild(pickActions);
  const pickBody = el("div", "sinsight-body");
  pickCol.appendChild(pickHead);
  pickCol.appendChild(pickBody);

  // 右栏：Kronos 未来预测与操作计划
  const kronosCol = el("div", "sinsight-col");
  const kronosHead = el("div", "sinsight-col-head");
  const kronosTitleWrap = el("div", "sinsight-col-title-wrap");
  kronosTitleWrap.appendChild(el("span", "sinsight-col-title", "Kronos 未来预测与操作计划"));
  const kronosBadge = el("span", "sinsight-badge", "未推演");
  kronosTitleWrap.appendChild(kronosBadge);
  const kronosActions = el("div", "sinsight-actions");
  const pred5Btn = el("button", "sinsight-btn", "预测 5 日");
  pred5Btn.type = "button";
  const pred10Btn = el("button", "sinsight-btn", "预测 10 日");
  pred10Btn.type = "button";
  kronosActions.appendChild(pred5Btn);
  kronosActions.appendChild(pred10Btn);
  kronosHead.appendChild(kronosTitleWrap);
  kronosHead.appendChild(kronosActions);
  const kronosBody = el("div", "sinsight-body");
  kronosCol.appendChild(kronosHead);
  kronosCol.appendChild(kronosBody);

  grid.appendChild(pickCol);
  grid.appendChild(kronosCol);
  card.appendChild(grid);

  card.appendChild(el("div", "sinsight-disclaimer", DISCLAIMER_TEXT));

  let activeCode = "";
  let activeName = "";
  let pickSeq = 0;
  let lastPickLoadedCode = "";
  let pickLoading = false;
  let kronosLoading = false;
  let kronosLoadingDays: number | null = null;
  let kronosLoadedCode = "";

  function updateSymbolHeader(): void {
    if (!activeCode) {
      symbolEl.textContent = "--";
      return;
    }
    symbolEl.textContent =
      activeName && activeName !== activeCode ? `${activeName} · ${activeCode}` : activeCode;
  }

  function renderEntryGates(gatesResult: EntryGatesResult | null | undefined): void {
    clearNode(gateBar);
    const items = Array.isArray(gatesResult?.gates) ? gatesResult.gates : [];
    if (!gatesResult || !items.length) {
      gateBar.hidden = true;
      return;
    }
    const verdict = gatesResult.verdict === "block" ? "block" : gatesResult.verdict === "caution" ? "caution" : "pass";
    gateBar.className = `sinsight-gate-bar is-${verdict}`;
    gateBar.hidden = false;

    const left = el("div", "sinsight-gate-verdict");
    left.appendChild(el("span", `sinsight-gate-badge is-${verdict}`, String(gatesResult.verdict_label || "门控检查")));
    if (gatesResult.verdict_reason) {
      left.appendChild(el("span", "sinsight-gate-reason", String(gatesResult.verdict_reason)));
    }

    const pills = el("div", "sinsight-gate-pills");
    for (const item of items) {
      const level =
        item.level === "red" || item.level === "yellow" || item.level === "green" ? item.level : "neutral";
      const pill = el("span", `sinsight-gate-pill is-${level}`);
      if (item.summary) pill.title = String(item.summary);
      pill.appendChild(el("i", `sinsight-gate-dot is-${level}`));
      pill.appendChild(el("strong", undefined, String(item.label || item.key || "")));
      if (item.summary) {
        pill.appendChild(el("span", "sinsight-gate-pill-text", String(item.summary)));
      }
      pills.appendChild(pill);
    }

    gateBar.appendChild(left);
    gateBar.appendChild(pills);
  }

  function renderPickEmpty(): void {
    renderEntryGates(null);
    pickBadge.className = "sinsight-badge";
    pickBadge.textContent = "待选择";
    pickRefreshBtn.disabled = true;
    clearNode(pickBody);
    pickBody.appendChild(el("div", "sinsight-state", "在顶部搜索任意股票后，这里会自动拉取该股策略推荐分诊断。"));
  }

  function renderPickLoading(code: string): void {
    renderEntryGates(null);
    pickBadge.className = "sinsight-badge";
    pickBadge.textContent = "测分中";
    pickRefreshBtn.disabled = true;
    clearNode(pickBody);
    pickBody.appendChild(
      el("div", "sinsight-state", `正在读取 ${code} 近 90 日前复权日线并计算策略推荐分...`),
    );
  }

  function renderPickError(code: string, message: string): void {
    renderEntryGates(null);
    pickBadge.className = "sinsight-badge is-miss";
    pickBadge.textContent = "测分失败";
    pickRefreshBtn.disabled = false;
    clearNode(pickBody);
    const box = el("div", "sinsight-state is-error");
    box.appendChild(el("div", undefined, `${code} 策略诊断失败：${message}`));
    const retryBtn = el("button", "sinsight-btn", "重试");
    retryBtn.type = "button";
    retryBtn.addEventListener("click", () => {
      void loadPickScore(code, true);
    });
    box.appendChild(retryBtn);
    pickBody.appendChild(box);
  }

  function renderPickSuccess(data: PickScoreData, code: string): void {
    renderEntryGates(data.entry_gates);
    const score = toNum(data.score) ?? 0;
    const clampedScore = Math.max(0, Math.min(100, score));
    const qualified = Boolean(data.qualified);
    const stratLabel = getStrategyLabel(data.strategy);

    if (data.name && (!activeName || activeName === activeCode)) {
      activeName = data.name;
      updateSymbolHeader();
    }

    pickBadge.className = qualified ? "sinsight-badge is-hit" : "sinsight-badge is-miss";
    pickBadge.textContent = qualified ? `命中 · ${stratLabel}` : "未命中";
    pickRefreshBtn.disabled = false;

    clearNode(pickBody);

    // 总分与进度条
    const scoreRow = el("div", "sinsight-score-row");
    const scoreNum = el("div", "sinsight-score-num");
    scoreNum.appendChild(
      el("span", `sinsight-score-val ${qualified ? "is-hit" : "is-miss"}`, clampedScore.toFixed(1)),
    );
    scoreNum.appendChild(el("span", "sinsight-score-max", "/ 100"));

    const meterWrap = el("div", "sinsight-meter-wrap");
    const track = el("div", "sinsight-meter-track");
    const fill = el(
      "div",
      `sinsight-meter-fill ${qualified ? "is-hit" : clampedScore >= 50 ? "is-high" : ""}`.trim(),
    );
    fill.style.width = `${clampedScore}%`;
    track.appendChild(fill);
    meterWrap.appendChild(track);

    const metaParts: string[] = [];
    if (data.as_of) metaParts.push(`截至 ${data.as_of}`);
    const refPx = toNum(data.live_price) ?? toNum(data.price);
    if (refPx !== null) {
      metaParts.push(`${toNum(data.live_price) !== null ? "现价" : "收盘"} ${fmtPrice(refPx, code)}`);
    }
    metaParts.push(qualified ? `触发${stratLabel}` : "仅量价结构评分");
    meterWrap.appendChild(el("div", "sinsight-meta", metaParts.join(" · ")));

    scoreRow.appendChild(scoreNum);
    scoreRow.appendChild(meterWrap);
    pickBody.appendChild(scoreRow);

    // 规则参考位（如有）
    const entryVal = toNum(data.entry);
    const stopVal = toNum(data.stop);
    const targetVal = toNum(data.target);
    if (entryVal !== null || stopVal !== null || targetVal !== null) {
      const kpiGrid = el("div", "sinsight-kpi-grid");
      kpiGrid.appendChild(
        makeKpi(qualified ? "参考入场位" : "规则参考入场", fmtPrice(entryVal, code), {
          valClass: "sinsight-accent",
        }),
      );
      kpiGrid.appendChild(
        makeKpi(qualified ? "参考止损位" : "规则参考止损", fmtPrice(stopVal, code), {
          valClass: "sinsight-down",
        }),
      );
      kpiGrid.appendChild(
        makeKpi(qualified ? "参考止盈位" : "规则参考止盈", fmtPrice(targetVal, code), {
          valClass: "sinsight-up",
        }),
      );
      pickBody.appendChild(kpiGrid);
    }

    // 5 项量化子分拆解条
    const bdItems = Array.isArray(data.breakdown) ? data.breakdown : [];
    if (bdItems.length > 0) {
      const bdGrid = el("div", "sinsight-breakdown");
      for (const item of bdItems) {
        const sc = toNum(item.score) ?? 0;
        const mx = Math.max(1, toNum(item.max) ?? 10);
        const pct = Math.max(0, Math.min(100, (sc / mx) * 100));
        const row = el("div", "sinsight-bd-item");
        const top = el("div", "sinsight-bd-top");
        top.appendChild(el("span", "sinsight-bd-label", String(item.label || item.key || "")));
        top.appendChild(el("span", "sinsight-bd-score num", `${sc.toFixed(1)}/${mx.toFixed(0)}`));
        const bar = el("div", "sinsight-bd-bar");
        const fillEl = el("div", `sinsight-bd-fill ${pct >= 70 ? "is-high" : pct >= 45 ? "is-mid" : "is-low"}`);
        fillEl.style.width = `${pct.toFixed(0)}%`;
        bar.appendChild(fillEl);
        row.appendChild(top);
        row.appendChild(bar);
        if (item.detail) {
          row.appendChild(el("div", "sinsight-bd-detail", String(item.detail)));
        }
        bdGrid.appendChild(row);
      }
      pickBody.appendChild(bdGrid);
    }

    // 命中依据或未命中原因
    const reasons = Array.isArray(data.reasons)
      ? data.reasons.map((item) => String(item || "").trim()).filter(Boolean)
      : [];
    if (qualified) {
      const reasonText = String(data.reason || "").trim() || `满足${stratLabel}量价触发条件。`;
      pickBody.appendChild(el("div", "sinsight-reason-box", reasonText));
    } else if (reasons.length > 0) {
      const list = el("ul", "sinsight-reasons");
      for (const reason of reasons) {
        list.appendChild(el("li", undefined, reason));
      }
      pickBody.appendChild(list);
    } else if (data.reason) {
      pickBody.appendChild(el("div", "sinsight-reason-box", String(data.reason)));
    }

    // 若后端命中了本地 Kronos 缓存且右栏尚未推演/加载当前股票，自动秒填充并同步 K 线图
    if (data.cached_kronos && !kronosLoading && kronosLoadedCode !== code) {
      renderKronosForecast(data.cached_kronos);
      window.dispatchEvent(
        new CustomEvent("ashare:kronos-hydrate", {
          detail: { code, forecast: data.cached_kronos },
        }),
      );
    }
  }

  async function loadPickScore(code: string, refresh: boolean): Promise<void> {
    const target = normCode(code);
    if (!target) {
      renderPickEmpty();
      return;
    }
    const seq = ++pickSeq;
    pickLoading = true;
    lastPickLoadedCode = target;
    renderPickLoading(target);
    try {
      const data = await fetchPickScore(target, refresh);
      if (seq !== pickSeq || target !== activeCode) return;
      renderPickSuccess(data, target);
    } catch (err) {
      if (seq !== pickSeq || target !== activeCode) return;
      const msg = err instanceof Error ? err.message : String(err || "请求失败");
      renderPickError(target, msg);
    } finally {
      if (seq === pickSeq) {
        pickLoading = false;
      }
    }
  }

  function syncKronosButtons(activeDays?: number | null): void {
    pred5Btn.disabled = kronosLoading || !activeCode;
    pred10Btn.disabled = kronosLoading || !activeCode;
    const is5 = activeDays === 5;
    const is10 = activeDays === 10;
    pred5Btn.classList.toggle("is-active", is5);
    pred10Btn.classList.toggle("is-active", is10);
    pred5Btn.textContent = kronosLoading && kronosLoadingDays === 5 ? "推演中..." : "预测 5 日";
    pred10Btn.textContent = kronosLoading && kronosLoadingDays === 10 ? "推演中..." : "预测 10 日";
  }

  function renderKronosEmpty(): void {
    kronosLoading = false;
    kronosLoadingDays = null;
    kronosLoadedCode = "";
    syncKronosButtons(null);
    kronosBadge.className = "sinsight-badge";
    kronosBadge.textContent = activeCode ? "待推演" : "未选择";
    clearNode(kronosBody);

    const box = el("div", "sinsight-state");
    box.appendChild(
      el(
        "div",
        undefined,
        activeCode
          ? `当前股票 ${activeCode} 尚无 Kronos 预测结果。点击上方「预测 5 日」或「预测 10 日」，将联动下方 K 线图同步绘制预测带。`
          : "请先在顶部搜索或选择一只股票，再发起未来 5 日 / 10 日预测。",
      ),
    );
    kronosBody.appendChild(box);
  }

  function renderKronosLoading(days: number, model?: string): void {
    kronosLoading = true;
    kronosLoadingDays = days;
    syncKronosButtons(days);
    kronosBadge.className = "sinsight-badge is-neutral";
    kronosBadge.textContent = "推演中";
    clearNode(kronosBody);
    const modelText = model ? `${model} ` : "";
    kronosBody.appendChild(
      el(
        "div",
        "sinsight-state",
        `正在使用 ${modelText}推演未来 ${days} 个交易日 K 线路径（首次加载权重耗时较长，请稍候）...`,
      ),
    );
  }

  function renderKronosError(message: string): void {
    kronosLoading = false;
    kronosLoadingDays = null;
    syncKronosButtons(null);
    kronosBadge.className = "sinsight-badge is-fallback";
    kronosBadge.textContent = "预测失败";
    clearNode(kronosBody);
    const box = el("div", "sinsight-state is-error");
    box.appendChild(el("div", undefined, `Kronos 预测失败：${message}`));
    box.appendChild(el("div", "sinsight-meta", "可点击右上角「预测 5 日」或「预测 10 日」重试。"));
    kronosBody.appendChild(box);
  }

  function renderKronosForecast(kf: KronosForecastPayload): void {
    kronosLoading = false;
    kronosLoadingDays = null;
    const predLen = toNum(kf.pred_len);
    syncKronosButtons(predLen);

    const code = normCode(kf.thscode) || activeCode;
    kronosLoadedCode = code;
    const sm = kf.summary || {};
    const pl = kf.plan || null;
    const isFallback = kf.engine !== "kronos";

    if (isFallback) {
      kronosBadge.className = "sinsight-badge is-fallback";
      kronosBadge.textContent = `统计基线回退${kf.cached ? " · 缓存" : ""}`;
    } else {
      const modelName = kf.model || "Kronos";
      const dev = kf.device ? ` · ${String(kf.device).toUpperCase()}` : "";
      kronosBadge.className = "sinsight-badge is-neutral";
      kronosBadge.textContent = `${modelName}${dev}${kf.cached ? " · 缓存" : ""}`;
    }

    clearNode(kronosBody);

    // 操作建议标签 + 方向概括
    const topMeta = el("div", "sinsight-col-title-wrap");
    if (pl?.action_label) {
      const tone = pl.action_tone === "bull" ? "is-bull" : pl.action_tone === "bear" ? "is-bear" : "is-neutral";
      topMeta.appendChild(el("span", `sinsight-badge ${tone}`, String(pl.action_label)));
    }
    const dirParts: string[] = [];
    if (predLen !== null) dirParts.push(`未来 ${predLen} 日`);
    if (sm.direction) dirParts.push(String(sm.direction));
    const predClose = toNum(sm.pred_close);
    if (predClose !== null) dirParts.push(`目标末价 ${fmtPrice(predClose, code)}`);
    if (isFiniteNum(kf.elapsed_ms)) dirParts.push(`${kf.elapsed_ms}ms`);
    topMeta.appendChild(el("span", "sinsight-meta", dirParts.join(" · ")));
    kronosBody.appendChild(topMeta);

    // 核心预测指标
    const retVal = toNum(sm.expected_return_pct);
    const retCls = retVal === null ? "" : retVal > 0 ? "sinsight-up" : retVal < 0 ? "sinsight-down" : "";
    const probVal = toNum(sm.up_prob_pct);
    const downRange = toNum(sm.max_downside_pct);
    const upRange = toNum(sm.max_upside_pct);
    const summaryGrid = el("div", "sinsight-kpi-grid");
    summaryGrid.appendChild(
      makeKpi("预期涨跌幅", fmtPct(retVal), {
        valClass: retCls,
        sub: sm.direction ? `方向：${sm.direction}` : undefined,
      }),
    );
    summaryGrid.appendChild(
      makeKpi("看涨概率", probVal !== null ? `${probVal.toFixed(1)}%` : "--", {
        valClass: probVal !== null && probVal >= 55 ? "sinsight-up" : probVal !== null && probVal <= 45 ? "sinsight-down" : "",
      }),
    );
    summaryGrid.appendChild(
      makeKpi(
        "波动区间",
        downRange !== null && upRange !== null
          ? `${downRange > 0 ? "+" : ""}${downRange.toFixed(1)}% ~ ${upRange > 0 ? "+" : ""}${upRange.toFixed(1)}%`
          : "--",
      ),
    );
    kronosBody.appendChild(summaryGrid);

    // 操作计划关键价位
    if (pl) {
      const planGrid = el("div", "sinsight-kpi-grid is-four");
      planGrid.appendChild(
        makeKpi("防守位", fmtPrice(pl.defense_price, code), {
          valClass: "sinsight-warn",
          sub: fmtPct(pl.defense_pct),
        }),
      );
      planGrid.appendChild(
        makeKpi("止损位", fmtPrice(pl.stop_loss_price, code), {
          valClass: "sinsight-down",
          sub: fmtPct(pl.stop_loss_pct),
        }),
      );
      planGrid.appendChild(
        makeKpi("止盈位", fmtPrice(pl.take_profit_price, code), {
          valClass: "sinsight-up",
          sub: fmtPct(pl.take_profit_pct),
        }),
      );
      planGrid.appendChild(
        makeKpi("盈亏比", fmtNum(pl.risk_reward_ratio, 2), {
          valClass: "sinsight-accent",
          sub: pl.clamped ? "已风控夹逼" : undefined,
        }),
      );
      kronosBody.appendChild(planGrid);

      if (pl.position_hint) {
        kronosBody.appendChild(el("div", "sinsight-hint", `持仓提示：${pl.position_hint}`));
      }
    }

    if (kf.fallback_reason) {
      kronosBody.appendChild(el("div", "sinsight-meta", `说明：${kf.fallback_reason}`));
    }
  }

  function triggerKronosPrediction(days: 5 | 10): void {
    const daysEl = document.getElementById("kronosDaysSelect") as HTMLSelectElement | null;
    const predictBtn = document.getElementById("kronosPredictBtn") as HTMLButtonElement | null;
    if (daysEl) {
      daysEl.value = String(days);
      daysEl.dispatchEvent(new Event("change", { bubbles: true }));
    }
    if (predictBtn && !predictBtn.disabled) {
      predictBtn.click();
    }
  }

  function handleStockChanged(rawCode: string, rawName?: string, forceRefresh = false): void {
    const code = normCode(rawCode);
    if (!code) return;

    const codeChanged = code !== activeCode;
    activeCode = code;
    if (rawName && rawName.trim()) {
      activeName = rawName.trim();
    } else if (codeChanged) {
      activeName = "";
    }
    updateSymbolHeader();

    if (codeChanged) {
      renderKronosEmpty();
    }
    if (forceRefresh || codeChanged || lastPickLoadedCode !== code) {
      void loadPickScore(code, forceRefresh);
    }
  }

  pickRefreshBtn.addEventListener("click", () => {
    if (!activeCode || pickLoading) return;
    void loadPickScore(activeCode, true);
  });

  pred5Btn.addEventListener("click", () => triggerKronosPrediction(5));
  pred10Btn.addEventListener("click", () => triggerKronosPrediction(10));

  window.addEventListener("ashare:stock-changed", (ev: Event) => {
    const detail = (ev as CustomEvent<StockChangedDetail>).detail || {};
    handleStockChanged(detail.code || "", detail.name);
  });

  window.addEventListener("ashare:kronos-updated", (ev: Event) => {
    const detail = (ev as CustomEvent<KronosUpdatedDetail>).detail || {};
    const eventCode = normCode(detail.code);
    if (eventCode && activeCode && eventCode !== activeCode) return;

    if (detail.loading) {
      renderKronosLoading(toNum(detail.days) ?? 5, detail.model);
      return;
    }
    if (detail.error) {
      renderKronosError(String(detail.error));
      return;
    }
    if (detail.forecast && (!normCode(detail.forecast.thscode) || normCode(detail.forecast.thscode) === activeCode)) {
      renderKronosForecast(detail.forecast);
      return;
    }
    renderKronosEmpty();
  });

  // 初始化时读取当前股票代码并触发一次
  const domCode = normCode(document.getElementById("stockCode")?.textContent);
  const domName = String(document.getElementById("stockName")?.textContent || "").trim();
  const initCode = domCode || normCode(bridge.getCurrentCode());
  if (initCode) {
    handleStockChanged(initCode, domName && domName !== "--" ? domName : "");
  } else {
    renderPickEmpty();
    renderKronosEmpty();
  }
}
