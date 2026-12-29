import {
  analyzeDeliveryEpisode,
  deleteDeliverySlip,
  getDeliverySlips,
  importDeliverySlips,
} from "../api/client";
import type {
  DashboardBridge,
  DeliveryAnalyzeResponse,
  DeliveryEpisode,
  DeliveryNewsItem,
  DeliverySide,
  DeliverySlip,
  DeliverySlipInput,
  DeliverySlipsResponse,
  DeliverySummary,
} from "../types/api";
import { renderMarkdownToFragment } from "../utils/renderMarkdown";

const REFRESH_COOLDOWN_MS = 60_000;
const DELETE_CONFIRM_MS = 4_000;
const SAFE_HTTP_URL_RE = /^https?:\/\/[^\s<>"']+$/i;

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

function formatPrice(v: number | null | undefined): string {
  if (!isFiniteNum(v)) return "--";
  return v.toFixed(v >= 100 ? 2 : 3).replace(/0$/, "");
}

function formatPriceFixed(v: number | null | undefined, digits = 2): string {
  if (!isFiniteNum(v)) return "--";
  return v.toFixed(digits);
}

function formatPct(v: number | null | undefined, signed = true): string {
  if (!isFiniteNum(v)) return "--";
  const prefix = signed && v > 0 ? "+" : "";
  return `${prefix}${v.toFixed(2)}%`;
}

function formatMoney(v: number | null | undefined, signed = true): string {
  if (!isFiniteNum(v)) return "--";
  const prefix = signed && v > 0 ? "+" : v < 0 ? "-" : "";
  const absText = Math.abs(v).toLocaleString("zh-CN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${prefix}${absText}`;
}

function formatShares(v: number | null | undefined): string {
  if (!isFiniteNum(v)) return "--";
  if (Math.abs(v - Math.round(v)) < 1e-6) {
    return Math.round(v).toLocaleString("zh-CN");
  }
  return v.toFixed(2);
}

function deltaToneClass(v: number | null | undefined, base: string): string {
  if (!isFiniteNum(v) || v === 0) return "";
  return v > 0 ? `${base}-up` : `${base}-down`;
}

function todayLocalIso(): string {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function arrayBufferToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  const chunkSize = 0x8000;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, Math.min(i + chunkSize, bytes.length));
    let part = "";
    for (let j = 0; j < slice.length; j += 1) {
      part += String.fromCharCode(slice[j] ?? 0);
    }
    binary += part;
  }
  return window.btoa(binary);
}

function buildKpiCard(opts: {
  label: string;
  value: string;
  sub: string;
  valueTone?: "is-up" | "is-down" | "is-accent" | "";
}): HTMLElement {
  const card = el("div", "drev-kpi");
  card.appendChild(el("div", "drev-kpi-label", opts.label));
  const valCls = opts.valueTone ? `drev-kpi-value ${opts.valueTone}` : "drev-kpi-value";
  card.appendChild(el("div", valCls, opts.value));
  card.appendChild(el("div", "drev-kpi-sub", opts.sub));
  return card;
}

function buildMetricCard(opts: {
  label: string;
  value: string;
  sub: string;
  tone?: "is-up" | "is-down" | "is-accent" | "";
}): HTMLElement {
  const card = el("div", "drev-metric-card");
  card.appendChild(el("div", "drev-metric-label", opts.label));
  const cls = opts.tone ? `drev-metric-value ${opts.tone}` : "drev-metric-value";
  card.appendChild(el("div", cls, opts.value));
  card.appendChild(el("div", "drev-metric-sub", opts.sub));
  return card;
}

function buildNewsItemNode(item: DeliveryNewsItem, fallbackFlag: boolean): HTMLLIElement {
  const li = el("li", "drev-timeline-item");
  li.appendChild(el("span", "drev-tl-date", item.date || "--"));
  const sourceLabel = fallbackFlag ? item.source || "非持仓期" : item.source || "消息";
  li.appendChild(el("span", "drev-tl-source", sourceLabel));

  const titleWrap = el("span", "drev-tl-title");
  if (item.url && SAFE_HTTP_URL_RE.test(item.url)) {
    const link = el("a", "drev-tl-link", item.title);
    link.href = item.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    titleWrap.appendChild(link);
  } else {
    titleWrap.textContent = item.title;
  }
  li.appendChild(titleWrap);
  return li;
}

function buildEmptySummary(): DeliverySummary {
  return {
    total_episodes: 0,
    closed_count: 0,
    open_count: 0,
    win_count: 0,
    loss_count: 0,
    win_rate_pct: null,
    avg_return_pct: null,
    avg_holding_days: null,
    total_realized_pnl: 0,
  };
}

function postSellTone(pct: number | null | undefined): "is-up" | "is-down" | "" {
  if (!isFiniteNum(pct) || Math.abs(pct) < 0.01) return "";
  // 卖出后上涨说明卖飞（偏红警示），卖出后下跌说明规避回调（偏绿）
  return pct > 0 ? "is-up" : "is-down";
}

function buildReviewPanelContent(
  ep: DeliveryEpisode,
  result: DeliveryAnalyzeResponse | null,
  isLoading: boolean,
  errorMsg: string | null,
  onRerun: () => void,
  onClose: () => void,
): HTMLElement {
  const panel = el("div", "drev-review-panel");

  const head = el("div", "drev-review-head");
  const titleWrap = el("div", "drev-review-title");
  titleWrap.appendChild(el("span", undefined, `${ep.name || ep.thscode}（${ep.thscode}）区间消息与走势复盘`));
  if (result) {
    const modeTag = el(
      "span",
      result.analysis.mode === "llm" ? "drev-tag is-closed" : "drev-tag is-fallback",
      result.analysis.mode === "llm" ? "AI 模型复盘" : "本地确定性报告",
    );
    titleWrap.appendChild(modeTag);
  }
  head.appendChild(titleWrap);

  const actions = el("div", "drev-head-actions");
  if (result) {
    const elapsedText = isFiniteNum(result.analysis.elapsed_ms)
      ? `${(result.analysis.elapsed_ms / 1000).toFixed(1)}s`
      : "--";
    actions.appendChild(el("span", "drev-review-meta", `${result.analysis.model} · ${elapsedText}`));
  }
  const rerunBtn = el("button", "btn sm drev-analyze-btn", isLoading ? "分析中..." : "重新分析");
  rerunBtn.type = "button";
  rerunBtn.disabled = isLoading;
  rerunBtn.addEventListener("click", onRerun);
  actions.appendChild(rerunBtn);

  const closeBtn = el("button", "btn sm drev-analyze-btn", "收起");
  closeBtn.type = "button";
  closeBtn.addEventListener("click", onClose);
  actions.appendChild(closeBtn);
  head.appendChild(actions);
  panel.appendChild(head);

  if (isLoading && !result) {
    panel.appendChild(
      el("div", "drev-state", "正在拉取持仓区间 K 线、上证指数基准、相关消息并生成 AI 复盘报告..."),
    );
    return panel;
  }

  if (errorMsg && !result) {
    const errBox = el("div", "drev-state is-error");
    errBox.appendChild(el("span", undefined, `复盘失败：${errorMsg}`));
    const retryBtn = el("button", "btn sm", "重试");
    retryBtn.type = "button";
    retryBtn.addEventListener("click", onRerun);
    errBox.appendChild(retryBtn);
    panel.appendChild(errBox);
    return panel;
  }

  if (!result) {
    return panel;
  }

  const ctx = result.context;
  const metricsGrid = el("div", "drev-metrics-grid");
  metricsGrid.appendChild(
    buildMetricCard({
      label: "最大浮盈 MFE",
      value: formatPct(ctx.mfe_pct, true),
      sub: ctx.mfe_date ? `触及日期 ${ctx.mfe_date}` : "区间内高点较均买价",
      tone: isFiniteNum(ctx.mfe_pct) ? (ctx.mfe_pct >= 0 ? "is-up" : "is-down") : "",
    }),
  );
  metricsGrid.appendChild(
    buildMetricCard({
      label: "最大回撤 MAE",
      value: formatPct(ctx.mae_pct, true),
      sub: ctx.mae_date ? `触及日期 ${ctx.mae_date}` : "区间内低点较均买价",
      tone: isFiniteNum(ctx.mae_pct) ? (ctx.mae_pct < 0 ? "is-down" : "is-up") : "",
    }),
  );
  const psSubParts: string[] = [];
  if (ctx.post_sell_label) {
    psSubParts.push(ctx.post_sell_label);
  } else if (ep.status === "open") {
    psSubParts.push("当前持仓中，尚未卖出");
  } else {
    psSubParts.push("卖出后暂无后续交易日数据");
  }
  if (ctx.post_sell_ref_date) {
    psSubParts.push(`至 ${ctx.post_sell_ref_date}`);
  }
  metricsGrid.appendChild(
    buildMetricCard({
      label: "卖出后 5 日涨跌",
      value: formatPct(ctx.post_sell_5d_pct, true),
      sub: psSubParts.join(" · "),
      tone: postSellTone(ctx.post_sell_5d_pct),
    }),
  );
  metricsGrid.appendChild(
    buildMetricCard({
      label: "同期上证超额 Alpha",
      value: formatPct(ctx.alpha_pct, true),
      sub: isFiniteNum(ctx.benchmark_return_pct)
        ? `上证同期 ${formatPct(ctx.benchmark_return_pct, true)}`
        : "暂无基准指数数据",
      tone: isFiniteNum(ctx.alpha_pct) ? (ctx.alpha_pct > 0 ? "is-up" : ctx.alpha_pct < 0 ? "is-down" : "") : "",
    }),
  );
  panel.appendChild(metricsGrid);

  // 消息时间线
  const newsCard = el("div", "drev-section-card");
  const newsHead = el("div", "drev-section-head");
  const matched = Array.isArray(ctx.matched_news) ? ctx.matched_news : [];
  const fallbackNews = Array.isArray(ctx.fallback_recent_news) ? ctx.fallback_recent_news : [];
  const isFallbackNews = matched.length === 0 && fallbackNews.length > 0;
  newsHead.appendChild(
    el(
      "div",
      "drev-section-title",
      isFallbackNews
        ? `消息时间线（非持仓期兜底最新 ${fallbackNews.length} 条）`
        : `持仓期间消息时间线（${matched.length} 条）`,
    ),
  );
  if (isFallbackNews) {
    newsHead.appendChild(el("span", "drev-tag is-fallback", "非持仓期最新消息"));
  } else if (ctx.window.news_start_date || ctx.window.news_end_date) {
    newsHead.appendChild(
      el(
        "span",
        "drev-review-meta",
        `窗口 ${ctx.window.news_start_date || "--"} 至 ${ctx.window.news_end_date || "--"}`,
      ),
    );
  }
  newsCard.appendChild(newsHead);

  if (ctx.news_window_note) {
    newsCard.appendChild(el("div", "drev-box-desc", ctx.news_window_note));
  }

  const listItems = isFallbackNews ? fallbackNews : matched;
  if (listItems.length > 0) {
    const timeline = el("ul", "drev-timeline");
    for (const item of listItems) {
      timeline.appendChild(buildNewsItemNode(item, isFallbackNews || Boolean(item.is_fallback)));
    }
    newsCard.appendChild(timeline);
  } else {
    newsCard.appendChild(el("div", "drev-box-desc", "当前未抓取到该标的的消息面记录。"));
  }
  panel.appendChild(newsCard);

  // AI 复盘 Markdown 报告
  const reportCard = el("div", "drev-section-card");
  const reportHead = el("div", "drev-section-head");
  reportHead.appendChild(el("div", "drev-section-title", "AI 复盘报告"));
  if (result.analysis.fallback_reason) {
    reportHead.appendChild(
      el("span", "drev-review-meta", `降级原因：${result.analysis.fallback_reason}`),
    );
  }
  reportCard.appendChild(reportHead);

  if (result.analysis.reasoning && result.analysis.reasoning.trim()) {
    const reasoningDetails = el("details", "drev-reasoning");
    reasoningDetails.appendChild(el("summary", undefined, "查看模型思考过程（Reasoning）"));
    reasoningDetails.appendChild(el("pre", "drev-reasoning-pre", result.analysis.reasoning.trim()));
    reportCard.appendChild(reasoningDetails);
  }

  const mdBody = el("div", "ai-md-body");
  mdBody.appendChild(renderMarkdownToFragment(result.analysis.reply));
  reportCard.appendChild(mdBody);
  panel.appendChild(reportCard);

  return panel;
}

export function initDeliveryReviewPanel(bridge: DashboardBridge): void {
  if (bridge.isReviewMode()) {
    return;
  }
  const reviewTab = document.getElementById("tab-review");
  if (!reviewTab) {
    return;
  }
  if (reviewTab.querySelector(".delivery-review-card")) {
    return;
  }

  let slips: DeliverySlip[] = [];
  let episodes: DeliveryEpisode[] = [];
  let summary: DeliverySummary = buildEmptySummary();
  let lastLoadedAt = 0;
  let loadSeq = 0;
  let busyImport = false;
  let expandedEpisodeId: string | null = null;
  let pendingDeleteSlipId: string | null = null;
  let pendingDeleteTimer: number | null = null;

  const analysisCache = new Map<string, DeliveryAnalyzeResponse>();
  const analysisLoading = new Set<string>();
  const analysisErrors = new Map<string, string>();
  const deletingSlipIds = new Set<string>();

  const card = el("section", "delivery-review-card");
  card.setAttribute("aria-label", "交割单导入与持仓区间 AI 复盘");

  // Header
  const head = el("div", "drev-head");
  const titleWrap = el("div", "drev-title-wrap");
  const titleRow = el("div", "drev-title-row");
  titleRow.appendChild(el("h3", "drev-title", "交割单导入与持仓区间 AI 复盘"));
  const badge = el("span", "drev-badge", "本地私有账本");
  titleRow.appendChild(badge);
  const metaLine = el("div", "drev-meta", "正在读取本地交割单与持仓周期统计...");
  titleWrap.appendChild(titleRow);
  titleWrap.appendChild(metaLine);

  const headActions = el("div", "drev-head-actions");
  const refreshBtn = el("button", "btn sm", "刷新列表");
  refreshBtn.type = "button";
  refreshBtn.addEventListener("click", () => {
    void loadSlips(true);
  });
  headActions.appendChild(refreshBtn);
  head.appendChild(titleWrap);
  head.appendChild(headActions);

  // Feedback bar
  const feedbackBar = el("div", "drev-feedback");
  feedbackBar.hidden = true;
  const feedbackText = el("span");
  const feedbackClose = el("button", "drev-feedback-close", "×");
  feedbackClose.type = "button";
  feedbackClose.setAttribute("aria-label", "关闭提示");
  feedbackClose.addEventListener("click", () => {
    feedbackBar.hidden = true;
  });
  feedbackBar.appendChild(feedbackText);
  feedbackBar.appendChild(feedbackClose);

  // Import area (collapsible)
  const importDetails = el("details", "drev-import-details");
  const importSummary = el("summary", "drev-import-summary");
  const importSummaryLeft = el("span", "drev-import-summary-left");
  importSummaryLeft.appendChild(el("span", undefined, "导入券商交割单 / 手动补录"));
  importSummary.appendChild(importSummaryLeft);
  importSummary.appendChild(
    el("span", "drev-import-summary-hint", "支持 GBK/UTF-8 CSV·TSV 文件、表格粘贴、单笔录入（自动去重）"),
  );
  importDetails.appendChild(importSummary);

  const importBody = el("div", "drev-import-body");
  const importGrid = el("div", "drev-import-grid");

  // 1) CSV/TSV file upload
  const fileBox = el("div", "drev-import-box");
  fileBox.appendChild(el("div", "drev-box-title", "1. 上传券商 CSV / TSV 文件"));
  fileBox.appendChild(
    el(
      "div",
      "drev-box-desc",
      "读取原始字节并 base64 上传，兼容同花顺 / 东方财富 / 华泰 / 招商 / 中信导出的 GBK、GB18030 或 UTF-8 中文文件。",
    ),
  );
  const fileRow = el("div", "drev-file-row");
  const fileInput = el("input", "drev-file-input");
  fileInput.type = "file";
  fileInput.accept = ".csv,.tsv,.txt,text/csv,text/tab-separated-values,text/plain";
  const uploadBtn = el("button", "btn sm primary", "上传并导入");
  uploadBtn.type = "button";
  uploadBtn.addEventListener("click", () => {
    void handleFileImport();
  });
  fileRow.appendChild(fileInput);
  fileRow.appendChild(uploadBtn);
  fileBox.appendChild(fileRow);

  // 2) Paste CSV/TSV text
  const pasteBox = el("div", "drev-import-box");
  pasteBox.appendChild(el("div", "drev-box-title", "2. 粘贴交割单文本"));
  pasteBox.appendChild(
    el("div", "drev-box-desc", "可从 Excel 或同花顺复制带表头的表格直接粘贴到下方，点击「解析导入」。"),
  );
  const pasteArea = el("textarea", "drev-paste-area");
  pasteArea.placeholder = "示例：\n成交日期\t证券代码\t证券名称\t买卖标志\t成交数量\t成交价格\t手续费\n2026-12-01\t600519\t贵州茅台\t买入\t100\t1500.00\t5.00";
  const pasteActions = el("div", "drev-box-actions");
  pasteActions.appendChild(el("span", "drev-box-desc", "自动过滤撤单、银证转账、红利利息等非买卖行"));
  const pasteBtn = el("button", "btn sm primary", "解析导入");
  pasteBtn.type = "button";
  pasteBtn.addEventListener("click", () => {
    void handlePasteImport();
  });
  pasteActions.appendChild(pasteBtn);
  pasteBox.appendChild(pasteArea);
  pasteBox.appendChild(pasteActions);

  // 3) Manual single-entry form
  const manualBox = el("div", "drev-import-box is-full");
  manualBox.appendChild(el("div", "drev-box-title", "3. 单笔手动录入"));
  const manualForm = el("form", "drev-manual-grid");

  const makeField = (labelText: string, control: HTMLElement, extraCls?: string): HTMLElement => {
    const wrap = el("div", extraCls ? `drev-field ${extraCls}` : "drev-field");
    wrap.appendChild(el("label", undefined, labelText));
    wrap.appendChild(control);
    return wrap;
  };

  const mDate = el("input", "drev-input");
  mDate.type = "date";
  mDate.required = true;
  mDate.value = todayLocalIso();

  const mCode = el("input", "drev-input");
  mCode.type = "text";
  mCode.required = true;
  mCode.placeholder = "600519 / 000001.SZ";

  const mName = el("input", "drev-input");
  mName.type = "text";
  mName.placeholder = "可选";

  const mSide = el("select", "drev-select");
  const optBuy = el("option", undefined, "买入");
  optBuy.value = "buy";
  const optSell = el("option", undefined, "卖出");
  optSell.value = "sell";
  mSide.appendChild(optBuy);
  mSide.appendChild(optSell);

  const mShares = el("input", "drev-input");
  mShares.type = "number";
  mShares.required = true;
  mShares.min = "1";
  mShares.step = "any";
  mShares.placeholder = "100";

  const mPrice = el("input", "drev-input");
  mPrice.type = "number";
  mPrice.required = true;
  mPrice.min = "0.0001";
  mPrice.step = "any";
  mPrice.placeholder = "10.50";

  const mFees = el("input", "drev-input");
  mFees.type = "number";
  mFees.min = "0";
  mFees.step = "any";
  mFees.placeholder = "5.00";
  mFees.value = "0";

  const mNote = el("input", "drev-input");
  mNote.type = "text";
  mNote.placeholder = "买入理由/卖出纪律（可选）";

  const manualSubmit = el("button", "btn sm primary", "添加一笔");
  manualSubmit.type = "submit";
  manualSubmit.style.height = "30px";
  manualSubmit.style.whiteSpace = "nowrap";

  manualForm.appendChild(makeField("日期", mDate));
  manualForm.appendChild(makeField("代码", mCode));
  manualForm.appendChild(makeField("名称（可选）", mName));
  manualForm.appendChild(makeField("方向", mSide));
  manualForm.appendChild(makeField("股数", mShares));
  manualForm.appendChild(makeField("成交价", mPrice));
  manualForm.appendChild(makeField("手续费", mFees));
  manualForm.appendChild(makeField("备注", mNote, "span-2"));
  const btnWrap = el("div", "drev-field");
  btnWrap.appendChild(el("label", undefined, "\u00A0"));
  btnWrap.appendChild(manualSubmit);
  manualForm.appendChild(btnWrap);

  manualForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    void handleManualSubmit();
  });

  manualBox.appendChild(manualForm);

  importGrid.appendChild(fileBox);
  importGrid.appendChild(pasteBox);
  importGrid.appendChild(manualBox);
  importBody.appendChild(importGrid);
  importDetails.appendChild(importBody);

  // KPI, episodes body, raw slips collapsible area
  const kpiGrid = el("div", "drev-kpi-grid");
  const episodesWrap = el("div");
  const slipsWrap = el("div");

  card.appendChild(head);
  card.appendChild(feedbackBar);
  card.appendChild(importDetails);
  card.appendChild(kpiGrid);
  card.appendChild(episodesWrap);
  card.appendChild(slipsWrap);

  // 挂载到「操作复盘」子页签内，避免强行 prepend 到复盘中心顶部遮挡昨日推荐跟踪
  const eventsSub = document.getElementById("review-sub-events");
  if (eventsSub) {
    eventsSub.appendChild(card);
  } else {
    reviewTab.appendChild(card);
  }

  function showFeedback(text: string, kind: "is-ok" | "is-error"): void {
    feedbackText.textContent = text;
    feedbackBar.className = `drev-feedback ${kind}`;
    feedbackBar.hidden = false;
  }

  function setImportBusy(busy: boolean): void {
    busyImport = busy;
    uploadBtn.disabled = busy;
    pasteBtn.disabled = busy;
    manualSubmit.disabled = busy;
    uploadBtn.textContent = busy ? "导入中..." : "上传并导入";
    pasteBtn.textContent = busy ? "解析中..." : "解析导入";
    manualSubmit.textContent = busy ? "添加中..." : "添加一笔";
  }

  function clearDeleteConfirmTimer(): void {
    if (pendingDeleteTimer !== null) {
      window.clearTimeout(pendingDeleteTimer);
      pendingDeleteTimer = null;
    }
  }

  function applySlipsPayload(data: DeliverySlipsResponse): void {
    slips = Array.isArray(data.slips) ? data.slips : [];
    episodes = Array.isArray(data.episodes) ? data.episodes : [];
    summary = data.summary ?? buildEmptySummary();
    if (expandedEpisodeId && !episodes.some((ep) => ep.episode_id === expandedEpisodeId)) {
      expandedEpisodeId = null;
    }
    const validIds = new Set(episodes.map((ep) => ep.episode_id));
    for (const key of Array.from(analysisCache.keys())) {
      if (!validIds.has(key)) {
        analysisCache.delete(key);
      }
    }
    if (slips.length === 0) {
      importDetails.open = true;
    }
    renderAll();
  }

  function renderKpis(): void {
    const winRateTone = isFiniteNum(summary.win_rate_pct)
      ? summary.win_rate_pct >= 50
        ? "is-up"
        : "is-down"
      : "";
    const avgRetTone = isFiniteNum(summary.avg_return_pct)
      ? summary.avg_return_pct > 0
        ? "is-up"
        : summary.avg_return_pct < 0
          ? "is-down"
          : ""
      : "";
    const totalPnlTone = isFiniteNum(summary.total_realized_pnl)
      ? summary.total_realized_pnl > 0
        ? "is-up"
        : summary.total_realized_pnl < 0
          ? "is-down"
          : ""
      : "";

    kpiGrid.replaceChildren(
      buildKpiCard({
        label: "交割笔数",
        value: `${slips.length} 笔`,
        sub: `已保存原始买卖记录`,
      }),
      buildKpiCard({
        label: "完整周期",
        value: `${summary.closed_count} 轮`,
        sub: `另持仓中 ${summary.open_count} 轮`,
        valueTone: summary.closed_count > 0 ? "is-accent" : "",
      }),
      buildKpiCard({
        label: "胜率",
        value: formatPct(summary.win_rate_pct, false),
        sub: `胜 ${summary.win_count} / 负 ${summary.loss_count}`,
        valueTone: winRateTone,
      }),
      buildKpiCard({
        label: "平均收益率",
        value: formatPct(summary.avg_return_pct, true),
        sub: "按已平仓周期均值",
        valueTone: avgRetTone,
      }),
      buildKpiCard({
        label: "平均持股天数",
        value: isFiniteNum(summary.avg_holding_days) ? `${summary.avg_holding_days.toFixed(1)} 天` : "--",
        sub: "FIFO 配对持股跨度",
      }),
      buildKpiCard({
        label: "累计已实现盈亏",
        value: formatMoney(summary.total_realized_pnl, true),
        sub: "扣除手续费/印花税净额",
        valueTone: totalPnlTone,
      }),
    );
  }

  function renderEpisodesTable(): void {
    if (episodes.length === 0) {
      const empty = el("div", "drev-state");
      empty.appendChild(
        el(
          "span",
          undefined,
          "暂无交割单持仓周期，请在上方上传券商 CSV/TSV、粘贴表格或手动添加一笔交易。",
        ),
      );
      episodesWrap.replaceChildren(empty);
      return;
    }

    const wrap = el("div", "drev-table-wrap");
    const table = el("table", "drev-table");
    const thead = el("thead");
    const headRow = el("tr");
    const headers: ReadonlyArray<string> = [
      "标的",
      "持仓区间",
      "均买 → 均卖",
      "收益率 / 盈亏",
      "状态",
      "操作",
    ];
    for (const h of headers) {
      headRow.appendChild(el("th", undefined, h));
    }
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = el("tbody");
    for (const ep of episodes) {
      const isExpanded = expandedEpisodeId === ep.episode_id;
      const isLoading = analysisLoading.has(ep.episode_id);
      const tr = el("tr", isExpanded ? "is-expanded" : undefined);

      // 标的
      const tdSym = el("td");
      tdSym.appendChild(el("span", "drev-cell-main", ep.name || ep.thscode));
      tdSym.appendChild(el("span", "drev-cell-sub drev-num", `${ep.thscode} · ${formatShares(ep.shares)} 股`));
      tr.appendChild(tdSym);

      // 持仓区间
      const tdRange = el("td", "drev-num");
      const rangeLine = el("div");
      rangeLine.appendChild(el("span", "drev-cell-main", ep.buy_date || "--"));
      rangeLine.appendChild(el("span", "drev-arrow", "→"));
      rangeLine.appendChild(
        el("span", ep.sell_date ? "drev-cell-main" : "drev-flat", ep.sell_date || "持仓中"),
      );
      tdRange.appendChild(rangeLine);
      tdRange.appendChild(el("span", "drev-cell-sub", `${ep.holding_days} 天`));
      tr.appendChild(tdRange);

      // 均买 -> 均卖
      const tdPrice = el("td", "drev-num");
      const priceLine = el("div");
      priceLine.appendChild(el("span", "drev-flat", formatPrice(ep.avg_buy_price)));
      priceLine.appendChild(el("span", "drev-arrow", "→"));
      priceLine.appendChild(
        el(
          "span",
          isFiniteNum(ep.avg_sell_price) ? "drev-cell-main" : "drev-flat",
          isFiniteNum(ep.avg_sell_price) ? formatPrice(ep.avg_sell_price) : "--",
        ),
      );
      tdPrice.appendChild(priceLine);
      tdPrice.appendChild(el("span", "drev-cell-sub", `费用 ${formatPriceFixed(ep.fees, 2)} 元`));
      tr.appendChild(tdPrice);

      // 收益率 / 盈亏
      const tdPnl = el("td", "drev-num");
      if (ep.status === "closed") {
        const retCls = deltaToneClass(ep.return_pct, "drev");
        const pnlCls = deltaToneClass(ep.realized_pnl, "drev");
        tdPnl.appendChild(el("span", retCls ? `drev-cell-main ${retCls}` : "drev-cell-main", formatPct(ep.return_pct, true)));
        tdPnl.appendChild(el("span", pnlCls ? `drev-cell-sub ${pnlCls}` : "drev-cell-sub", `${formatMoney(ep.realized_pnl, true)} 元`));
      } else {
        tdPnl.appendChild(el("span", "drev-flat", "未平仓"));
        tdPnl.appendChild(el("span", "drev-cell-sub", "点击右侧查看浮动"));
      }
      tr.appendChild(tdPnl);

      // 状态
      const tdStatus = el("td");
      tdStatus.appendChild(
        el(
          "span",
          ep.status === "closed" ? "drev-tag is-closed" : "drev-tag is-open",
          ep.status === "closed" ? "已平仓" : "持仓中",
        ),
      );
      tr.appendChild(tdStatus);

      // 操作
      const tdOp = el("td");
      const btnText = isLoading
        ? "分析中..."
        : isExpanded
          ? "收起复盘"
          : analysisCache.has(ep.episode_id)
            ? "查看 AI 复盘"
            : "AI 复盘消息与走势";
      const analyzeBtn = el("button", isExpanded ? "btn sm drev-analyze-btn" : "btn sm primary drev-analyze-btn", btnText);
      analyzeBtn.type = "button";
      analyzeBtn.disabled = isLoading;
      analyzeBtn.addEventListener("click", () => {
        if (isExpanded) {
          expandedEpisodeId = null;
          renderEpisodesTable();
          return;
        }
        expandedEpisodeId = ep.episode_id;
        if (analysisCache.has(ep.episode_id)) {
          renderEpisodesTable();
        } else {
          void runAnalyzeEpisode(ep.episode_id, false);
        }
      });
      tdOp.appendChild(analyzeBtn);
      tr.appendChild(tdOp);

      tbody.appendChild(tr);

      if (isExpanded) {
        const expandTr = el("tr", "drev-expand-row");
        const expandTd = el("td");
        expandTd.colSpan = headers.length;
        const cached = analysisCache.get(ep.episode_id) ?? null;
        const err = analysisErrors.get(ep.episode_id) ?? null;
        expandTd.appendChild(
          buildReviewPanelContent(
            ep,
            cached,
            isLoading,
            err,
            () => {
              void runAnalyzeEpisode(ep.episode_id, true);
            },
            () => {
              expandedEpisodeId = null;
              renderEpisodesTable();
            },
          ),
        );
        expandTr.appendChild(expandTd);
        tbody.appendChild(expandTr);
      }
    }

    table.appendChild(tbody);
    wrap.appendChild(table);
    episodesWrap.replaceChildren(wrap);
  }

  function renderRawSlips(): void {
    const existingDetails = slipsWrap.querySelector("details.drev-slips-details") as HTMLDetailsElement | null;
    const wasOpen = existingDetails ? existingDetails.open : false;

    const details = el("details", "drev-slips-details");
    details.open = wasOpen;

    const summaryEl = el("summary", "drev-slips-summary");
    summaryEl.appendChild(el("span", undefined, `原始交割单明细（${slips.length} 笔）`));
    summaryEl.appendChild(
      el("span", "drev-import-summary-hint", wasOpen ? "点击折叠 · 删单需二次确认" : "点击展开 · 支持逐笔删除"),
    );
    details.addEventListener("toggle", () => {
      const hint = summaryEl.querySelector(".drev-import-summary-hint");
      if (hint) {
        hint.textContent = details.open ? "点击折叠 · 删单需二次确认" : "点击展开 · 支持逐笔删除";
      }
    });
    details.appendChild(summaryEl);

    const body = el("div", "drev-slips-body");
    if (slips.length === 0) {
      body.appendChild(el("div", "drev-box-desc", "暂无原始交割单记录。"));
    } else {
      const wrap = el("div", "drev-slips-table-wrap");
      const table = el("table", "drev-table");
      const thead = el("thead");
      const headRow = el("tr");
      const headers: ReadonlyArray<string> = ["日期", "标的", "方向", "股数", "成交价", "费用", "来源/备注", "操作"];
      for (const h of headers) {
        headRow.appendChild(el("th", undefined, h));
      }
      thead.appendChild(headRow);
      table.appendChild(thead);

      const tbody = el("tbody");
      for (const slip of slips) {
        const tr = el("tr");
        tr.appendChild(el("td", "drev-num", slip.date));

        const tdSym = el("td");
        tdSym.appendChild(el("span", "drev-cell-main", slip.name || slip.thscode));
        tdSym.appendChild(el("span", "drev-cell-sub drev-num", slip.thscode));
        tr.appendChild(tdSym);

        const tdSide = el("td");
        tdSide.appendChild(
          el("span", slip.side === "buy" ? "drev-tag is-buy" : "drev-tag is-sell", slip.side === "buy" ? "买入" : "卖出"),
        );
        tr.appendChild(tdSide);

        tr.appendChild(el("td", "drev-num", formatShares(slip.shares)));
        tr.appendChild(el("td", "drev-num", formatPrice(slip.price)));
        tr.appendChild(el("td", "drev-num", formatPriceFixed(slip.fees, 2)));

        const tdNote = el("td");
        const metaParts = [slip.source || "manual"];
        if (slip.note) metaParts.push(slip.note);
        tdNote.appendChild(el("span", "drev-box-desc", metaParts.join(" · ")));
        tr.appendChild(tdNote);

        const tdOp = el("td");
        const isDeleting = deletingSlipIds.has(slip.slip_id);
        const isConfirm = pendingDeleteSlipId === slip.slip_id;
        const delBtn = el(
          "button",
          isConfirm ? "btn sm drev-delete-btn is-confirm" : "btn sm drev-delete-btn",
          isDeleting ? "删除中..." : isConfirm ? "确认删除?" : "删除",
        );
        delBtn.type = "button";
        delBtn.disabled = isDeleting;
        delBtn.addEventListener("click", () => {
          if (pendingDeleteSlipId !== slip.slip_id) {
            clearDeleteConfirmTimer();
            pendingDeleteSlipId = slip.slip_id;
            renderRawSlips();
            pendingDeleteTimer = window.setTimeout(() => {
              if (pendingDeleteSlipId === slip.slip_id) {
                pendingDeleteSlipId = null;
                renderRawSlips();
              }
            }, DELETE_CONFIRM_MS);
            return;
          }
          clearDeleteConfirmTimer();
          pendingDeleteSlipId = null;
          void handleDeleteSlip(slip.slip_id);
        });
        tdOp.appendChild(delBtn);
        tr.appendChild(tdOp);

        tbody.appendChild(tr);
      }

      table.appendChild(tbody);
      wrap.appendChild(table);
      body.appendChild(wrap);
    }

    details.appendChild(body);
    slipsWrap.replaceChildren(details);
  }

  function renderAll(): void {
    metaLine.textContent = `共 ${slips.length} 笔交割记录 · ${summary.closed_count} 个已平仓周期 / ${summary.open_count} 个持仓中（FIFO 撮合）`;
    badge.textContent = slips.length > 0 ? `已入账 ${slips.length} 笔` : "待导入交割单";
    renderKpis();
    renderEpisodesTable();
    renderRawSlips();
  }

  async function loadSlips(showErrorBanner: boolean): Promise<void> {
    const seq = ++loadSeq;
    try {
      const data = await getDeliverySlips();
      if (seq !== loadSeq) return;
      lastLoadedAt = Date.now();
      applySlipsPayload(data);
    } catch (err) {
      if (seq !== loadSeq) return;
      const msg = err instanceof Error ? err.message : String(err ?? "未知错误");
      metaLine.textContent = "未能加载交割单数据，请稍后重试。";
      if (showErrorBanner) {
        showFeedback(`读取失败：${msg}`, "is-error");
      }
      if (slips.length === 0) {
        renderKpis();
        const errBox = el("div", "drev-state is-error");
        errBox.appendChild(el("span", undefined, `加载失败：${msg}`));
        const retryBtn = el("button", "btn sm", "重试");
        retryBtn.type = "button";
        retryBtn.addEventListener("click", () => {
          void loadSlips(true);
        });
        errBox.appendChild(retryBtn);
        episodesWrap.replaceChildren(errBox);
        renderRawSlips();
      }
    }
  }

  async function handleFileImport(): Promise<void> {
    if (busyImport) return;
    const file = fileInput.files && fileInput.files[0];
    if (!file) {
      showFeedback("请先选择一个券商导出的 CSV / TSV 文件。", "is-error");
      return;
    }
    setImportBusy(true);
    try {
      const buffer = await file.arrayBuffer();
      const csvBase64 = arrayBufferToBase64(buffer);
      const data = await importDeliverySlips({ csv_base64: csvBase64 });
      lastLoadedAt = Date.now();
      analysisCache.clear();
      analysisErrors.clear();
      fileInput.value = "";
      applySlipsPayload(data);
      const r = data.import_result;
      showFeedback(
        `文件导入完成：新增 ${r.added} 笔，跳过重复 ${r.skipped} 笔，无效 ${r.invalid} 笔，当前共 ${r.total} 笔。`,
        "is-ok",
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err ?? "导入失败");
      showFeedback(`文件导入失败：${msg}`, "is-error");
    } finally {
      setImportBusy(false);
    }
  }

  async function handlePasteImport(): Promise<void> {
    if (busyImport) return;
    const text = pasteArea.value.trim();
    if (!text) {
      showFeedback("请先粘贴交割单文本（需包含表头行）。", "is-error");
      return;
    }
    setImportBusy(true);
    try {
      const data = await importDeliverySlips({ csv_text: text });
      lastLoadedAt = Date.now();
      analysisCache.clear();
      analysisErrors.clear();
      pasteArea.value = "";
      applySlipsPayload(data);
      const r = data.import_result;
      showFeedback(
        `文本解析导入完成：新增 ${r.added} 笔，跳过重复 ${r.skipped} 笔，无效 ${r.invalid} 笔，当前共 ${r.total} 笔。`,
        "is-ok",
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err ?? "解析导入失败");
      showFeedback(`解析导入失败：${msg}`, "is-error");
    } finally {
      setImportBusy(false);
    }
  }

  async function handleManualSubmit(): Promise<void> {
    if (busyImport) return;
    const dateVal = mDate.value.trim();
    const codeVal = mCode.value.trim();
    const sideVal: DeliverySide = mSide.value === "sell" ? "sell" : "buy";
    const sharesVal = Number(mShares.value);
    const priceVal = Number(mPrice.value);
    const feesRaw = mFees.value.trim() ? Number(mFees.value) : 0;

    if (!dateVal || !codeVal) {
      showFeedback("请填写交易日期和股票代码。", "is-error");
      return;
    }
    if (!Number.isFinite(sharesVal) || sharesVal <= 0 || !Number.isFinite(priceVal) || priceVal <= 0) {
      showFeedback("股数和成交价必须为大于 0 的数字。", "is-error");
      return;
    }

    const record: DeliverySlipInput = {
      date: dateVal,
      thscode: codeVal,
      side: sideVal,
      shares: sharesVal,
      price: priceVal,
      fees: Number.isFinite(feesRaw) && feesRaw >= 0 ? feesRaw : 0,
    };
    const nameVal = mName.value.trim();
    if (nameVal) record.name = nameVal;
    const noteVal = mNote.value.trim();
    if (noteVal) record.note = noteVal;

    setImportBusy(true);
    try {
      const data = await importDeliverySlips({ records: [record] });
      lastLoadedAt = Date.now();
      analysisCache.clear();
      analysisErrors.clear();
      mShares.value = "";
      mPrice.value = "";
      mNote.value = "";
      applySlipsPayload(data);
      const r = data.import_result;
      showFeedback(
        r.added > 0
          ? `已添加 1 笔交割记录，当前共 ${r.total} 笔。`
          : `未新增（跳过重复 ${r.skipped} 笔，无效 ${r.invalid} 笔）。`,
        r.added > 0 ? "is-ok" : "is-error",
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err ?? "添加失败");
      showFeedback(`添加失败：${msg}`, "is-error");
    } finally {
      setImportBusy(false);
    }
  }

  async function handleDeleteSlip(slipId: string): Promise<void> {
    if (deletingSlipIds.has(slipId)) return;
    deletingSlipIds.add(slipId);
    renderRawSlips();
    try {
      const data = await deleteDeliverySlip(slipId);
      lastLoadedAt = Date.now();
      analysisCache.clear();
      analysisErrors.clear();
      applySlipsPayload(data);
      showFeedback(data.deleted ? "已删除该笔交割单并重新撮合周期。" : "未找到对应交割单。", data.deleted ? "is-ok" : "is-error");
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err ?? "删除失败");
      showFeedback(`删除失败：${msg}`, "is-error");
      renderRawSlips();
    } finally {
      deletingSlipIds.delete(slipId);
    }
  }

  async function runAnalyzeEpisode(episodeId: string, force: boolean): Promise<void> {
    if (analysisLoading.has(episodeId)) return;
    if (!force && analysisCache.has(episodeId)) {
      renderEpisodesTable();
      return;
    }
    analysisLoading.add(episodeId);
    analysisErrors.delete(episodeId);
    if (force) {
      analysisCache.delete(episodeId);
    }
    renderEpisodesTable();
    try {
      const res = await analyzeDeliveryEpisode(episodeId);
      analysisCache.set(episodeId, res);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err ?? "分析失败");
      analysisErrors.set(episodeId, msg);
    } finally {
      analysisLoading.delete(episodeId);
      renderEpisodesTable();
    }
  }

  const reviewTabEl = reviewTab;
  const eventsSubPanel = document.getElementById("review-sub-events");
  function maybeRefreshOnVisible(): void {
    const tabVisible = reviewTabEl.classList.contains("active");
    const subVisible = !eventsSubPanel || eventsSubPanel.classList.contains("active");
    if (!tabVisible || !subVisible) return;
    if (lastLoadedAt === 0 || Date.now() - lastLoadedAt > REFRESH_COOLDOWN_MS) {
      void loadSlips(false);
    }
  }

  // 监听 #tab-review 与操作复盘子页签激活状态变化：切入时按需自动刷新
  const observer = new MutationObserver(() => {
    maybeRefreshOnVisible();
  });
  observer.observe(reviewTabEl, { attributes: true, attributeFilter: ["class"] });
  if (eventsSubPanel) {
    observer.observe(eventsSubPanel, { attributes: true, attributeFilter: ["class"] });
  }

  maybeRefreshOnVisible();
}
