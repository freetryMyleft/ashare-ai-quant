import { getKronosEval, reconcileKronosEval } from "../api/client";
import type {
  DashboardBridge,
  KronosCalibrationProfile,
  KronosEvalRecord,
  KronosEvalRecordStatus,
  KronosEvalReport,
  KronosEvalScope,
  KronosEvalSummary,
} from "../types/api";

interface ScopeOption {
  value: KronosEvalScope;
  label: string;
}

const SCOPE_OPTIONS: ReadonlyArray<ScopeOption> = [
  { value: "all", label: "全部" },
  { value: "market", label: "大盘指数" },
  { value: "holdings", label: "持仓" },
];

const REFRESH_COOLDOWN_MS = 60_000;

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

function isFiniteNum(v: number | null | undefined): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function formatPriceClean(v: number | null | undefined): string {
  if (!isFiniteNum(v)) return "--";
  return v.toFixed(2);
}

function formatPct(v: number | null | undefined, signed = true): string {
  if (!isFiniteNum(v)) return "--";
  const prefix = signed && v > 0 ? "+" : "";
  return `${prefix}${v.toFixed(2)}%`;
}

function formatPp(v: number | null | undefined, signed = true): string {
  if (!isFiniteNum(v)) return "--";
  const prefix = signed && v > 0 ? "+" : "";
  return `${prefix}${v.toFixed(2)} pp`;
}

function formatUpdatedAt(raw: string): string {
  if (!raw) return "--";
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  const pad = (n: number): string => String(n).padStart(2, "0");
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function deltaClass(v: number | null | undefined): string {
  if (!isFiniteNum(v) || v === 0) return "keval-flat";
  return v > 0 ? "keval-up" : "keval-down";
}

function statusLabel(status: KronosEvalRecordStatus): string {
  if (status === "settled") return "已结算";
  if (status === "intraday") return "盘中实时";
  return "待开盘";
}

function statusClass(status: KronosEvalRecordStatus): string {
  if (status === "settled") return "is-settled";
  if (status === "intraday") return "is-intraday";
  return "is-pending";
}

function scopeLabel(scope: KronosEvalRecord["scope"]): string {
  if (scope === "market") return "大盘指数";
  if (scope === "holdings") return "持仓";
  return "个股";
}

function pickSummaryMode(report: KronosEvalReport): {
  active: KronosEvalSummary;
  isSettledMode: boolean;
  isIntradayMode: boolean;
  sampleCount: number;
} {
  const s = report.summary;
  const intra = report.intraday_summary;
  if (s.settled_count > 0) {
    return {
      active: s,
      isSettledMode: true,
      isIntradayMode: false,
      sampleCount: s.settled_count,
    };
  }
  const intradayCount = Math.max(intra.intraday_count, s.intraday_count);
  if (intradayCount > 0) {
    return {
      active: intra,
      isSettledMode: false,
      isIntradayMode: true,
      sampleCount: intradayCount,
    };
  }
  return {
    active: s,
    isSettledMode: false,
    isIntradayMode: false,
    sampleCount: 0,
  };
}

function biasInterpretation(bias: number | null | undefined): {
  text: string;
  isWarn: boolean;
  valueClass: string;
} {
  if (!isFiniteNum(bias)) {
    return { text: "暂无足够样本", isWarn: false, valueClass: "" };
  }
  if (bias < 0) {
    return {
      text: "偏乐观高估（实际低于预测）",
      isWarn: Math.abs(bias) >= 0.5,
      valueClass: "down",
    };
  }
  if (bias > 0) {
    return {
      text: "偏保守低估（实际高于预测）",
      isWarn: Math.abs(bias) >= 0.5,
      valueClass: "up",
    };
  }
  return { text: "无系统偏差", isWarn: false, valueClass: "accent" };
}

function buildKpiCard(opts: {
  label: string;
  value: string;
  sub: string;
  showIntradayTag: boolean;
  valueClass?: string;
  subWarn?: boolean;
}): HTMLElement {
  const card = el("div", "keval-kpi");
  const top = el("div", "keval-kpi-top");
  top.appendChild(el("span", "keval-kpi-label", opts.label));
  if (opts.showIntradayTag) {
    top.appendChild(el("span", "keval-kpi-tag", "盘中"));
  }
  const valCls = opts.valueClass ? `keval-kpi-value ${opts.valueClass}` : "keval-kpi-value";
  const subCls = opts.subWarn ? "keval-kpi-sub is-warn" : "keval-kpi-sub";
  card.appendChild(top);
  card.appendChild(el("div", valCls, opts.value));
  card.appendChild(el("div", subCls, opts.sub));
  return card;
}

function buildBandText(rec: KronosEvalRecord): { primary: string; sub: string } {
  const hasConformal = isFiniteNum(rec.pred_lower) && isFiniteNum(rec.pred_upper);
  if (hasConformal) {
    return {
      primary: `${formatPriceClean(rec.pred_lower)} ~ ${formatPriceClean(rec.pred_upper)}`,
      sub: "置信区间",
    };
  }
  const hasHighLow = isFiniteNum(rec.pred_low) && isFiniteNum(rec.pred_high);
  if (hasHighLow) {
    return {
      primary: `${formatPriceClean(rec.pred_low)} ~ ${formatPriceClean(rec.pred_high)}`,
      sub: "预测高低",
    };
  }
  return { primary: "--", sub: "" };
}

function buildRecordRow(rec: KronosEvalRecord): HTMLTableRowElement {
  const tr = document.createElement("tr");

  // 1. 日期
  const tdDate = el("td");
  tdDate.appendChild(el("span", "keval-cell-main keval-num", rec.target_date || "--"));
  if (rec.pred_date && rec.pred_date !== rec.target_date) {
    tdDate.appendChild(el("span", "keval-cell-sub keval-num", `预测于 ${rec.pred_date}`));
  }
  tr.appendChild(tdDate);

  // 2. 标的
  const tdSym = el("td");
  const modelMeta = [rec.model, rec.engine].filter(Boolean).join(" / ");
  if (modelMeta) tdSym.title = modelMeta;
  tdSym.appendChild(el("span", "keval-cell-main", rec.name || rec.thscode));
  tdSym.appendChild(el("span", "keval-cell-sub keval-num", rec.thscode));
  tr.appendChild(tdSym);

  // 3. 维度
  const tdScope = el("td");
  const scopeBadge = el(
    "span",
    rec.scope === "market" ? "keval-scope-pill is-market" : "keval-scope-pill",
    scopeLabel(rec.scope),
  );
  tdScope.appendChild(scopeBadge);
  tr.appendChild(tdScope);

  // 4. 基准价 -> 预测收盘(预测%)
  const tdPred = el("td", "keval-num");
  const predLine = el("div");
  predLine.appendChild(el("span", "keval-flat", formatPriceClean(rec.base_close)));
  predLine.appendChild(el("span", "keval-arrow", "→"));
  predLine.appendChild(el("span", "keval-cell-main", formatPriceClean(rec.pred_close)));
  tdPred.appendChild(predLine);
  tdPred.appendChild(
    el("span", `keval-cell-sub ${deltaClass(rec.pred_return_pct)}`, formatPct(rec.pred_return_pct)),
  );
  tr.appendChild(tdPred);

  // 5. 实际(涨跌%)
  const tdActual = el("td", "keval-num");
  if (isFiniteNum(rec.actual_close)) {
    tdActual.appendChild(el("span", "keval-cell-main", formatPriceClean(rec.actual_close)));
    tdActual.appendChild(
      el("span", `keval-cell-sub ${deltaClass(rec.actual_return_pct)}`, formatPct(rec.actual_return_pct)),
    );
  } else {
    tdActual.appendChild(el("span", "keval-flat", "--"));
  }
  if (rec.price_source) {
    tdActual.title = `价格来源：${rec.price_source}`;
  }
  tr.appendChild(tdActual);

  // 6. 误差(百分点)
  const tdErr = el("td", "keval-num");
  if (isFiniteNum(rec.return_diff_pct)) {
    tdErr.appendChild(el("span", deltaClass(rec.return_diff_pct), formatPp(rec.return_diff_pct)));
    const parts: string[] = [];
    if (isFiniteNum(rec.price_diff)) {
      const sign = rec.price_diff > 0 ? "+" : "";
      parts.push(`价差 ${sign}${rec.price_diff.toFixed(2)}`);
    }
    if (isFiniteNum(rec.abs_error_pct)) {
      parts.push(`|误差| ${rec.abs_error_pct.toFixed(2)}`);
    }
    if (parts.length > 0) {
      tdErr.appendChild(el("span", "keval-cell-sub", parts.join(" · ")));
    }
  } else {
    tdErr.appendChild(el("span", "keval-flat", "--"));
  }
  tr.appendChild(tdErr);

  // 7. 区间
  const tdBand = el("td", "keval-num");
  const band = buildBandText(rec);
  tdBand.appendChild(el("span", band.primary === "--" ? "keval-flat" : "keval-cell-main", band.primary));
  if (band.sub) {
    tdBand.appendChild(el("span", "keval-cell-sub", band.sub));
  }
  tr.appendChild(tdBand);

  // 8. 状态与命中
  const tdStatus = el("td");
  const tags = el("div", "keval-tags");
  tags.appendChild(el("span", `keval-tag ${statusClass(rec.status)}`, statusLabel(rec.status)));
  if (rec.direction_hit === true) {
    tags.appendChild(el("span", "keval-tag is-hit", "方向✓"));
  } else if (rec.direction_hit === false) {
    tags.appendChild(el("span", "keval-tag is-miss", "方向✗"));
  }
  if (rec.in_band === true) {
    tags.appendChild(el("span", "keval-tag is-hit", "区间✓"));
  } else if (rec.in_band === false) {
    tags.appendChild(el("span", "keval-tag is-miss", "区间✗"));
  }
  tdStatus.appendChild(tags);
  tr.appendChild(tdStatus);

  return tr;
}

function buildTable(records: ReadonlyArray<KronosEvalRecord>): HTMLElement {
  const wrap = el("div", "keval-table-wrap");
  const table = el("table", "keval-table");
  const thead = el("thead");
  const headRow = el("tr");
  const headers: ReadonlyArray<string> = [
    "日期",
    "标的",
    "维度",
    "基准价 → 预测收盘",
    "实际",
    "误差(百分点)",
    "区间",
    "状态与命中",
  ];
  for (const h of headers) {
    headRow.appendChild(el("th", undefined, h));
  }
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = el("tbody");
  for (const rec of records) {
    tbody.appendChild(buildRecordRow(rec));
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  return wrap;
}

function syncDateOptions(select: HTMLSelectElement, dates: ReadonlyArray<string>, selectedDate: string): string {
  const sorted = [...dates].filter(Boolean);
  const nextSelected = selectedDate && sorted.includes(selectedDate) ? selectedDate : "";
  const frag = document.createDocumentFragment();
  const allOpt = el("option", undefined, "全部日期");
  allOpt.value = "";
  frag.appendChild(allOpt);
  for (const d of sorted) {
    const opt = el("option", undefined, d);
    opt.value = d;
    frag.appendChild(opt);
  }
  select.replaceChildren(frag);
  select.value = nextSelected;
  return nextSelected;
}

function buildCalMetricPill(label: string, valueText: string, valueClass?: string): HTMLElement {
  const pill = el("span", "keval-cal-pill");
  pill.appendChild(document.createTextNode(`${label} `));
  pill.appendChild(el("strong", valueClass, valueText));
  return pill;
}

function buildCalibrationBar(
  report: KronosEvalReport,
  scope: KronosEvalScope,
): HTMLElement | null {
  const calMap = report.calibration;
  if (!calMap) return null;
  const profile: KronosCalibrationProfile | undefined = calMap[scope] ?? calMap.all;
  if (!profile) return null;

  const barCls =
    profile.trust_level === "low_confidence"
      ? "keval-cal-bar is-low-confidence"
      : profile.trust_level === "cold_start"
        ? "keval-cal-bar is-cold-start"
        : "keval-cal-bar";
  const bar = el("div", barCls);

  const left = el("div", "keval-cal-left");
  left.appendChild(el("span", "keval-cal-title", "在线自动纠偏引擎"));

  const badgeCls =
    profile.trust_level === "low_confidence"
      ? "keval-cal-badge is-low-confidence"
      : profile.trust_level === "normal"
        ? "keval-cal-badge is-normal"
        : "keval-cal-badge";
  const badgeText =
    profile.trust_level === "low_confidence"
      ? "低置信降权模式"
      : profile.trust_level === "normal"
        ? "自动纠偏生效中"
        : `冷启动积累样本 (${profile.settled_count}/3)`;
  left.appendChild(el("span", badgeCls, badgeText));

  if (profile.note) {
    left.appendChild(el("span", "keval-cal-note", profile.note));
  }

  const metrics = el("div", "keval-cal-metrics");
  const scoreText = isFiniteNum(profile.trust_score) ? `${Math.round(profile.trust_score)}/100` : "--";
  const scoreCls =
    profile.trust_level === "low_confidence"
      ? "keval-down"
      : profile.trust_level === "normal"
        ? "keval-accent"
        : undefined;
  metrics.appendChild(buildCalMetricPill("可信度", scoreText, scoreCls));

  const biasCls = isFiniteNum(profile.bias_correction_pct)
    ? profile.bias_correction_pct > 0
      ? "keval-up"
      : profile.bias_correction_pct < 0
        ? "keval-down"
        : undefined
    : undefined;
  metrics.appendChild(buildCalMetricPill("偏置修正", formatPp(profile.bias_correction_pct), biasCls));

  const scaleText = isFiniteNum(profile.band_scale) ? `${profile.band_scale.toFixed(2)}×` : "--";
  metrics.appendChild(buildCalMetricPill("区间缩放", scaleText));

  const rawMae = report.summary.mae_return_pct;
  const calMae = report.summary.calibrated_mae_return_pct;
  if (report.summary.settled_count > 0 && isFiniteNum(rawMae) && isFiniteNum(calMae)) {
    const improved = calMae < rawMae;
    metrics.appendChild(
      buildCalMetricPill(
        "MAE 对比",
        `${rawMae.toFixed(2)} → ${calMae.toFixed(2)} pp`,
        improved ? "keval-accent" : undefined,
      ),
    );
  }

  bar.appendChild(left);
  bar.appendChild(metrics);
  return bar;
}

export function initKronosEvalPanel(bridge: DashboardBridge): void {
  if (bridge.isReviewMode()) {
    return;
  }
  const reviewTab = document.getElementById("tab-review");
  if (!reviewTab) {
    return;
  }
  const mountHost = document.getElementById("review-sub-kronos-eval") || reviewTab;
  if (mountHost.querySelector(".kronos-eval-card") || reviewTab.querySelector(".kronos-eval-card")) {
    return;
  }

  let currentScope: KronosEvalScope = "all";
  let currentDate = "";
  let requestSeq = 0;
  let lastLoadedAt = 0;
  let reconcileBusy = false;
  let lastReport: KronosEvalReport | null = null;

  const card = el("div", "kronos-eval-card");
  card.setAttribute("aria-label", "Kronos 预测 vs 实际收盘对比复盘");

  // Header
  const head = el("div", "keval-head");
  const titleWrap = el("div", "keval-title-wrap");
  const titleRow = el("div", "keval-title-row");
  titleRow.appendChild(el("h3", "keval-title", "Kronos 预测 vs 实际收盘复盘"));
  const calibreBadge = el("span", "keval-calibre", "正在加载...");
  titleRow.appendChild(calibreBadge);
  const metaLine = el("div", "keval-meta", "正在读取预测与实际收盘核对账本...");
  titleWrap.appendChild(titleRow);
  titleWrap.appendChild(metaLine);

  const controls = el("div", "keval-controls");
  const scopeGroup = el("div", "keval-scope-group");
  scopeGroup.setAttribute("role", "group");
  scopeGroup.setAttribute("aria-label", "预测范围筛选");
  const scopeButtons = new Map<KronosEvalScope, HTMLButtonElement>();
  for (const item of SCOPE_OPTIONS) {
    const btn = el("button", item.value === currentScope ? "keval-scope-btn active" : "keval-scope-btn", item.label);
    btn.type = "button";
    btn.setAttribute("aria-pressed", item.value === currentScope ? "true" : "false");
    btn.addEventListener("click", () => {
      if (currentScope === item.value) return;
      currentScope = item.value;
      updateScopeButtons();
      void loadReport(false);
    });
    scopeGroup.appendChild(btn);
    scopeButtons.set(item.value, btn);
  }

  const dateSelect = el("select", "keval-date-select");
  dateSelect.setAttribute("aria-label", "按目标日期筛选");
  const defaultDateOpt = el("option", undefined, "全部日期");
  defaultDateOpt.value = "";
  dateSelect.appendChild(defaultDateOpt);
  dateSelect.addEventListener("change", () => {
    currentDate = dateSelect.value;
    void loadReport(false);
  });

  const reconcileBtn = el("button", "btn sm primary keval-reconcile-btn", "立即核对");
  reconcileBtn.type = "button";
  reconcileBtn.addEventListener("click", () => {
    void handleReconcile();
  });

  controls.appendChild(scopeGroup);
  controls.appendChild(dateSelect);
  controls.appendChild(reconcileBtn);

  head.appendChild(titleWrap);
  head.appendChild(controls);

  // T-P2-05 实证风险提示（常态市况未跑赢随机游走，P15-P85 区间偏窄）
  const riskHint = el(
    "div",
    "kronos-risk-hint keval-risk-hint",
    "实证提示（T-P2-05）：常态市况下 T+1/3/5 预测误差未跑赢随机游走，P15–P85 区间实测覆盖率仅 20%–33%（偏窄），仅供辅助参考，不作买卖依据。",
  );

  // Calibration bar, KPI & body containers
  const calBarSlot = el("div");
  const kpiGrid = el("div", "keval-kpi-grid");
  const bodyWrap = el("div", "keval-body");

  card.appendChild(head);
  card.appendChild(riskHint);
  card.appendChild(calBarSlot);
  card.appendChild(kpiGrid);
  card.appendChild(bodyWrap);
  // 挂载到独立子页签 #review-sub-kronos-eval 内，避免强行置顶遮挡推荐跟踪
  mountHost.appendChild(card);

  function updateScopeButtons(): void {
    for (const [scope, btn] of scopeButtons.entries()) {
      const active = scope === currentScope;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function renderLoading(): void {
    calibreBadge.className = "keval-calibre";
    calibreBadge.textContent = "同步中...";
    if (!lastReport) {
      calBarSlot.replaceChildren();
      kpiGrid.replaceChildren();
      bodyWrap.replaceChildren(el("div", "keval-state", "正在拉取 Kronos 预测与实际收盘核对数据..."));
    }
  }

  function renderError(message: string): void {
    calibreBadge.className = "keval-calibre";
    calibreBadge.textContent = "读取失败";
    metaLine.textContent = "未能获取预测复盘数据，请稍后重试。";
    const errBox = el("div", "keval-state is-error");
    errBox.appendChild(el("span", undefined, `加载失败：${message}`));
    const retryBtn = el("button", "btn sm", "重试");
    retryBtn.type = "button";
    retryBtn.addEventListener("click", () => {
      void loadReport(true);
    });
    errBox.appendChild(retryBtn);
    calBarSlot.replaceChildren();
    kpiGrid.replaceChildren();
    bodyWrap.replaceChildren(errBox);
  }

  function renderReport(report: KronosEvalReport): void {
    lastReport = report;
    currentDate = syncDateOptions(dateSelect, report.available_dates ?? [], currentDate);

    const { active, isSettledMode, isIntradayMode, sampleCount } = pickSummaryMode(report);
    const total = report.summary.total;
    const settled = report.summary.settled_count;
    const intraday = Math.max(report.summary.intraday_count, report.intraday_summary.intraday_count);
    const pending = report.summary.pending_count;

    if (isSettledMode) {
      calibreBadge.className = "keval-calibre is-settled";
      calibreBadge.textContent = `已结算 ${settled} 条`;
    } else if (isIntradayMode) {
      calibreBadge.className = "keval-calibre is-intraday";
      calibreBadge.textContent = "盘中实时预演对比 · 收盘后自动定格";
    } else if (pending > 0) {
      calibreBadge.className = "keval-calibre is-pending";
      calibreBadge.textContent = `待开盘 ${pending} 条`;
    } else {
      calibreBadge.className = "keval-calibre";
      calibreBadge.textContent = "暂无已结算记录";
    }

    metaLine.textContent = `共 ${total} 条（已结算 ${settled} / 盘中 ${intraday} / 待开盘 ${pending}） · 更新于 ${formatUpdatedAt(report.updated_at)}`;

    const biasInfo = biasInterpretation(active.bias_return_pct);
    const sampleNote = isSettledMode
      ? `基于 ${sampleCount} 条已结算样本`
      : isIntradayMode
        ? `基于 ${sampleCount} 条盘中实时样本`
        : "暂无有效对比样本";

    const calBar = buildCalibrationBar(report, currentScope);
    if (calBar) {
      calBarSlot.replaceChildren(calBar);
    } else {
      calBarSlot.replaceChildren();
    }

    kpiGrid.replaceChildren(
      buildKpiCard({
        label: "方向命中率",
        value: formatPct(active.direction_hit_rate_pct, false),
        sub: sampleNote,
        showIntradayTag: isIntradayMode,
        valueClass: isFiniteNum(active.direction_hit_rate_pct)
          ? active.direction_hit_rate_pct >= 50
            ? "up"
            : "down"
          : "",
      }),
      buildKpiCard({
        label: "区间命中率",
        value: formatPct(active.in_band_rate_pct, false),
        sub: "实际价落在预测上下轨内",
        showIntradayTag: isIntradayMode,
        valueClass: isFiniteNum(active.in_band_rate_pct)
          ? active.in_band_rate_pct >= 50
            ? "accent"
            : "down"
          : "",
      }),
      buildKpiCard({
        label: "MAE 平均绝对误差",
        value: isFiniteNum(active.mae_return_pct) ? `${active.mae_return_pct.toFixed(2)} 个百分点` : "--",
        sub: "|实际涨跌 - 预测涨跌| 均值",
        showIntradayTag: isIntradayMode,
      }),
      buildKpiCard({
        label: "系统偏差 Bias",
        value: formatPp(active.bias_return_pct),
        sub: biasInfo.text,
        showIntradayTag: isIntradayMode,
        valueClass: biasInfo.valueClass,
        subWarn: biasInfo.isWarn,
      }),
    );

    if (!Array.isArray(report.records) || report.records.length === 0) {
      const emptyBox = el("div", "keval-state");
      emptyBox.appendChild(el("span", undefined, "当前筛选条件下暂无预测对比记录，可点击「立即核对」同步最新预测快照。"));
      const retryBtn = el("button", "btn sm", "立即核对");
      retryBtn.type = "button";
      retryBtn.addEventListener("click", () => {
        void handleReconcile();
      });
      emptyBox.appendChild(retryBtn);
      bodyWrap.replaceChildren(emptyBox);
      return;
    }

    bodyWrap.replaceChildren(buildTable(report.records));
  }

  async function loadReport(refresh: boolean): Promise<void> {
    const seq = ++requestSeq;
    renderLoading();
    try {
      const report = await getKronosEval({
        scope: currentScope,
        date: currentDate || undefined,
        refresh,
      });
      if (seq !== requestSeq) return;
      lastLoadedAt = Date.now();
      renderReport(report);
    } catch (err) {
      if (seq !== requestSeq) return;
      const msg = err instanceof Error ? err.message : String(err ?? "未知错误");
      renderError(msg);
    }
  }

  async function handleReconcile(): Promise<void> {
    if (reconcileBusy) return;
    reconcileBusy = true;
    reconcileBtn.disabled = true;
    reconcileBtn.textContent = "核对中...";
    const seq = ++requestSeq;
    try {
      const reconciled = await reconcileKronosEval();
      if (seq !== requestSeq) return;
      lastLoadedAt = Date.now();
      if (currentScope === "all" && !currentDate) {
        renderReport(reconciled);
      } else {
        const filtered = await getKronosEval({
          scope: currentScope,
          date: currentDate || undefined,
          refresh: false,
        });
        if (seq !== requestSeq) return;
        renderReport(filtered);
      }
    } catch (err) {
      if (seq !== requestSeq) return;
      const msg = err instanceof Error ? err.message : String(err ?? "核对失败");
      renderError(msg);
    } finally {
      reconcileBusy = false;
      reconcileBtn.disabled = false;
      reconcileBtn.textContent = "立即核对";
    }
  }

  const reviewTabEl = reviewTab;
  function maybeRefreshOnVisible(): void {
    const tabVisible = reviewTabEl.classList.contains("active");
    const subVisible = mountHost === reviewTabEl || mountHost.classList.contains("active");
    if (!tabVisible || !subVisible) return;
    if (lastLoadedAt === 0 || Date.now() - lastLoadedAt > REFRESH_COOLDOWN_MS) {
      void loadReport(false);
    }
  }

  // 监听 #tab-review 与独立子页签激活状态变化：切入 Kronos 预测复盘时按需懒加载/刷新
  const observer = new MutationObserver(() => {
    maybeRefreshOnVisible();
  });
  observer.observe(reviewTabEl, { attributes: true, attributeFilter: ["class"] });
  if (mountHost !== reviewTabEl) {
    observer.observe(mountHost, { attributes: true, attributeFilter: ["class"] });
  }

  // 若当前已处于该子页签则立即加载，否则等切入时按需加载
  maybeRefreshOnVisible();
}
