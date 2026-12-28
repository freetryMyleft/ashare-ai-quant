import type { ApiEnvelope, DashboardBridge } from "../types/api";

interface HorizonStats {
  horizon: number;
  sample_count: number;
  win_count: number;
  win_rate_pct: number | null;
  avg_net_return_pct: number | null;
  median_net_return_pct: number | null;
  p10_net_return_pct: number | null;
  avg_mfe_pct: number | null;
  avg_mae_pct: number | null;
}

interface HorizonRecentItem {
  as_of?: string;
  code?: string;
  name?: string;
  strategy?: string;
  score?: number | null;
  price?: number | null;
  status?: string;
  r1?: number | null;
  r3?: number | null;
  r5?: number | null;
  r10?: number | null;
  mfe?: number | null;
  mae?: number | null;
}

interface HorizonsResponse {
  total_records: number;
  round_trip_fee_pct: number;
  as_of?: string;
  warning?: string;
  horizons: HorizonStats[];
  by_strategy: Record<string, Record<string, HorizonStats>>;
  recent_items: HorizonRecentItem[];
}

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

function clearNode(node: HTMLElement): void {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function fmtPct(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "--";
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function fmtNum(v: number | null | undefined, digits = 2): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "--";
  return v.toFixed(digits);
}

function stratLabel(key: string | undefined): string {
  if (key === "breakout") return "突破策略";
  if (key === "pullback") return "回踩策略";
  return key || "其他";
}

function pctTone(v: number | null | undefined): string {
  if (typeof v !== "number" || !Number.isFinite(v) || v === 0) return "";
  return v > 0 ? "is-up" : "is-down";
}

async function fetchHorizons(refresh: boolean): Promise<HorizonsResponse> {
  const res = await fetch(`/api/picks/horizons${refresh ? "?refresh=1" : ""}`, {
    method: "GET",
    cache: "no-store",
  });
  let body: ApiEnvelope<HorizonsResponse> | null = null;
  try {
    body = (await res.json()) as ApiEnvelope<HorizonsResponse>;
  } catch {
    body = null;
  }
  if (!res.ok || !body || !body.ok || !body.data) {
    throw new Error(body && body.error ? body.error : `HTTP ${res.status}`);
  }
  return body.data;
}

export function initPickHorizonsPanel(bridge: DashboardBridge): void {
  if (document.getElementById("pickHorizonsCard")) return;
  const tabPicks = document.getElementById("tab-picks");
  const pickScoreResult = document.getElementById("pickScoreResult");
  if (!tabPicks || !pickScoreResult || !pickScoreResult.parentElement) return;

  const card = el("div", "pick-horizons-card");
  card.id = "pickHorizonsCard";

  const head = el("div", "phz-head");
  const titleWrap = el("div", "phz-title-wrap");
  titleWrap.appendChild(el("strong", "phz-title", "分周期选股后验胜率榜"));
  const metaEl = el("span", "phz-meta", "统计历史推荐扣费后 1 / 3 / 5 / 10 日真实表现");
  titleWrap.appendChild(metaEl);

  const controls = el("div", "phz-controls");
  const horizonTabs = el("div", "phz-tabs");
  const refreshBtn = el("button", "btn sm", "刷新统计");
  refreshBtn.type = "button";
  controls.appendChild(horizonTabs);
  controls.appendChild(refreshBtn);
  head.appendChild(titleWrap);
  head.appendChild(controls);

  const bodyWrap = el("div", "phz-body");
  card.appendChild(head);
  card.appendChild(bodyWrap);

  pickScoreResult.insertAdjacentElement("afterend", card);

  let selectedHorizon = 5;
  let lastData: HorizonsResponse | null = null;
  let loading = false;

  const horizonBtns = new Map<number, HTMLButtonElement>();
  for (const h of [1, 3, 5, 10]) {
    const btn = el("button", `phz-tab-btn${h === selectedHorizon ? " is-active" : ""}`, `${h}日`);
    btn.type = "button";
    btn.addEventListener("click", () => {
      selectedHorizon = h;
      for (const [k, b] of horizonBtns.entries()) {
        b.classList.toggle("is-active", k === h);
      }
      if (lastData) renderData(lastData);
    });
    horizonBtns.set(h, btn);
    horizonTabs.appendChild(btn);
  }

  function makeKpi(label: string, value: string, valCls = "", sub = ""): HTMLElement {
    const box = el("div", "phz-kpi");
    box.appendChild(el("div", "phz-kpi-label", label));
    box.appendChild(el("div", `phz-kpi-val num ${valCls}`.trim(), value));
    if (sub) box.appendChild(el("div", "phz-kpi-sub", sub));
    return box;
  }

  function renderData(data: HorizonsResponse): void {
    clearNode(bodyWrap);
    const fee = fmtNum(data.round_trip_fee_pct, 2);
    metaEl.textContent = `样本总计 ${data.total_records} 条 · 估算双边费用 ${fee}%${data.as_of ? ` · 截至 ${data.as_of}` : ""}`;

    if (!data.total_records) {
      bodyWrap.appendChild(
        el("div", "phz-empty", data.warning || "当前暂无已归档的历史推荐记录，产生多日选股快照后将自动汇总胜率。"),
      );
      return;
    }

    const active = data.horizons.find((x) => x.horizon === selectedHorizon) || data.horizons[0];
    const kpiGrid = el("div", "phz-kpi-grid");
    kpiGrid.appendChild(
      makeKpi(`${active.horizon}日有效样本`, String(active.sample_count), "", `盈利 ${active.win_count} 笔`),
    );
    kpiGrid.appendChild(
      makeKpi(
        "扣费胜率",
        active.win_rate_pct === null ? "--" : `${active.win_rate_pct.toFixed(1)}%`,
        active.win_rate_pct !== null && active.win_rate_pct >= 50 ? "is-up" : active.win_rate_pct !== null ? "is-down" : "",
      ),
    );
    kpiGrid.appendChild(
      makeKpi(
        "平均净收益",
        fmtPct(active.avg_net_return_pct),
        pctTone(active.avg_net_return_pct),
        `中位 ${fmtPct(active.median_net_return_pct)}`,
      ),
    );
    kpiGrid.appendChild(
      makeKpi(
        "最差一成 (P10)",
        fmtPct(active.p10_net_return_pct),
        pctTone(active.p10_net_return_pct),
        `MFE ${fmtPct(active.avg_mfe_pct)} / MAE ${fmtPct(active.avg_mae_pct)}`,
      ),
    );
    bodyWrap.appendChild(kpiGrid);

    const stratMap = (data.by_strategy && data.by_strategy[String(active.horizon)]) || {};
    const stratKeys = Object.keys(stratMap);
    if (stratKeys.length > 0) {
      const wrap = el("div", "phz-table-wrap");
      const table = el("table", "phz-table");
      const thead = el("thead");
      const hr = el("tr");
      for (const h of ["策略", `${active.horizon}日样本`, "扣费胜率", "平均净收益", "中位收益", "最差一成 P10"]) {
        hr.appendChild(el("th", undefined, h));
      }
      thead.appendChild(hr);
      table.appendChild(thead);

      const tbody = el("tbody");
      for (const sk of stratKeys) {
        const st = stratMap[sk];
        const tr = el("tr");
        tr.appendChild(el("td", undefined, stratLabel(sk)));
        tr.appendChild(el("td", "num", String(st.sample_count)));
        tr.appendChild(
          el("td", `num ${st.win_rate_pct !== null && st.win_rate_pct >= 50 ? "is-up" : st.win_rate_pct !== null ? "is-down" : ""}`.trim(), st.win_rate_pct === null ? "--" : `${st.win_rate_pct.toFixed(1)}%`),
        );
        tr.appendChild(el("td", `num ${pctTone(st.avg_net_return_pct)}`.trim(), fmtPct(st.avg_net_return_pct)));
        tr.appendChild(el("td", `num ${pctTone(st.median_net_return_pct)}`.trim(), fmtPct(st.median_net_return_pct)));
        tr.appendChild(el("td", `num ${pctTone(st.p10_net_return_pct)}`.trim(), fmtPct(st.p10_net_return_pct)));
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      bodyWrap.appendChild(wrap);
    }

    if (Array.isArray(data.recent_items) && data.recent_items.length > 0) {
      const details = el("details", "phz-details");
      const summary = el("summary", "phz-summary", `查看近期推荐后验明细（${data.recent_items.length} 条）`);
      details.appendChild(summary);

      const wrap = el("div", "phz-table-wrap");
      const table = el("table", "phz-table");
      const thead = el("thead");
      const hr = el("tr");
      for (const h of ["日期", "标的", "策略", "评分", "状态", "1日", "3日", "5日", "10日", "MFE/MAE"]) {
        hr.appendChild(el("th", undefined, h));
      }
      thead.appendChild(hr);
      table.appendChild(thead);

      const tbody = el("tbody");
      for (const it of data.recent_items) {
        const tr = el("tr");
        tr.appendChild(el("td", "num", String(it.as_of || "--")));
        const tdStock = el("td");
        const link = el("button", "phz-link-btn", `${it.name || it.code || "--"} ${it.code || ""}`);
        link.type = "button";
        link.addEventListener("click", () => {
          if (it.code && bridge.openStock) bridge.openStock(it.code, it.name || it.code);
        });
        tdStock.appendChild(link);
        tr.appendChild(tdStock);
        tr.appendChild(el("td", undefined, stratLabel(it.strategy)));
        tr.appendChild(el("td", "num", fmtNum(it.score, 1)));
        tr.appendChild(el("td", undefined, String(it.status || "--")));
        tr.appendChild(el("td", `num ${pctTone(it.r1)}`.trim(), fmtPct(it.r1)));
        tr.appendChild(el("td", `num ${pctTone(it.r3)}`.trim(), fmtPct(it.r3)));
        tr.appendChild(el("td", `num ${pctTone(it.r5)}`.trim(), fmtPct(it.r5)));
        tr.appendChild(el("td", `num ${pctTone(it.r10)}`.trim(), fmtPct(it.r10)));
        tr.appendChild(el("td", "num", `${fmtPct(it.mfe)} / ${fmtPct(it.mae)}`));
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      details.appendChild(wrap);
      bodyWrap.appendChild(details);
    }

    if (data.warning) {
      bodyWrap.appendChild(el("div", "phz-warn", data.warning));
    }
  }

  async function load(refresh = false): Promise<void> {
    if (loading) return;
    loading = true;
    refreshBtn.disabled = true;
    clearNode(bodyWrap);
    bodyWrap.appendChild(el("div", "phz-empty", "正在汇总历史选股后验统计..."));
    try {
      const data = await fetchHorizons(refresh);
      lastData = data;
      renderData(data);
    } catch (err) {
      clearNode(bodyWrap);
      bodyWrap.appendChild(
        el("div", "phz-empty is-err", `加载分周期后验统计失败：${err instanceof Error ? err.message : String(err)}`),
      );
    } finally {
      loading = false;
      refreshBtn.disabled = false;
    }
  }

  refreshBtn.addEventListener("click", () => {
    void load(true);
  });

  void load(false);
}
