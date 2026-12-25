import {
  getLlmConfig,
  parseScreenshotConfig,
  saveLlmConfig,
  streamLlmChat,
  testLlmConnection,
} from "../api/client";
import { renderMarkdownToFragment } from "../utils/renderMarkdown";
import type {
  ChatMessage,
  DashboardBridge,
  LlmConfigPatch,
  ParsedShotConfig,
  ShotTarget,
  TraceStep,
} from "../types/api";

interface QuickPrompt {
  label: string;
  question: string;
}

interface StoredChatEntry {
  role: "user" | "assistant";
  content: string;
  meta?: string;
  reasoning?: string;
  trace?: TraceStep[];
}

interface ChatSession {
  id: string;
  title: string;
  updatedAt: number;
  messages: StoredChatEntry[];
}

interface ChatStoreState {
  activeId: string;
  contextTurns: number;
  sessions: ChatSession[];
}

const VIEWPORT_MARGIN = 8;
const MAX_IMAGE_BYTES = 6 * 1024 * 1024;
const ALLOWED_IMAGE_MIME = /^image\/(png|jpeg|webp)$/i;
const SESSION_STORAGE_KEY = "ashare_ai_sessions_v1";
const MAX_STORED_SESSIONS = 15;
const MAX_STORED_MESSAGES = 40;
const MAX_SESSION_TITLE_LEN = 18;
const DEFAULT_CONTEXT_TURNS = 6;
const ALLOWED_CONTEXT_TURNS = [0, 3, 6, 8] as const;
const MAX_HISTORY_ASSISTANT_CHARS = 2000;
const CONTEXT_WARN_CHARS = 8000;
const MAX_STORED_REASONING_CHARS = 4000;

function createSessionId(): string {
  return `s_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

function createEmptySession(): ChatSession {
  return {
    id: createSessionId(),
    title: "新对话",
    updatedAt: Date.now(),
    messages: [],
  };
}

function sanitizeTraceStep(raw: unknown): TraceStep | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  if (typeof obj.id !== "string" || typeof obj.label !== "string") return null;
  const status =
    obj.status === "running" || obj.status === "done" || obj.status === "error"
      ? obj.status
      : "done";
  const detail = typeof obj.detail === "string" ? obj.detail.slice(0, 240) : "";
  const elapsed =
    typeof obj.elapsed_ms === "number" && Number.isFinite(obj.elapsed_ms)
      ? Math.max(0, Math.round(obj.elapsed_ms))
      : 0;
  return { id: obj.id, label: obj.label, status, detail, elapsed_ms: elapsed };
}

function sanitizeStoredEntry(raw: unknown): StoredChatEntry | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const role = obj.role;
  const content = obj.content;
  if ((role !== "user" && role !== "assistant") || typeof content !== "string") return null;
  const entry: StoredChatEntry = { role, content };
  if (typeof obj.meta === "string") entry.meta = obj.meta;
  if (typeof obj.reasoning === "string" && obj.reasoning.trim()) {
    entry.reasoning = obj.reasoning.slice(0, MAX_STORED_REASONING_CHARS);
  }
  if (Array.isArray(obj.trace)) {
    const cleanTrace: TraceStep[] = [];
    for (const s of obj.trace.slice(0, 24)) {
      const step = sanitizeTraceStep(s);
      if (step) cleanTrace.push(step);
    }
    if (cleanTrace.length > 0) entry.trace = cleanTrace;
  }
  return entry;
}

function buildTraceStepListElement(steps: readonly TraceStep[]): HTMLUListElement {
  const ul = document.createElement("ul");
  ul.className = "ai-trace-steps";
  for (const step of steps) {
    const li = document.createElement("li");
    li.className = `ai-trace-step is-${step.status}`;

    const icon = document.createElement("span");
    icon.className = "ai-trace-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = step.status === "done" ? "✓" : step.status === "error" ? "!" : "";

    const textWrap = document.createElement("div");
    textWrap.className = "ai-trace-step-text";
    const labelEl = document.createElement("span");
    labelEl.className = "ai-trace-step-label";
    labelEl.textContent = step.label;
    textWrap.append(labelEl);
    if (step.detail) {
      const detailEl = document.createElement("span");
      detailEl.className = "ai-trace-step-detail";
      detailEl.textContent = step.detail;
      textWrap.append(detailEl);
    }

    const msEl = document.createElement("span");
    msEl.className = "ai-trace-step-ms num";
    msEl.textContent = step.status === "running" ? "进行中" : `${step.elapsed_ms}ms`;

    li.append(icon, textWrap, msEl);
    ul.append(li);
  }
  return ul;
}

function buildTraceDetailsElement(
  trace?: readonly TraceStep[],
  reasoning?: string,
  elapsedMs?: number,
): HTMLDetailsElement | null {
  const hasTrace = Boolean(trace && trace.length > 0);
  const cleanReasoning = (reasoning ?? "").trim();
  if (!hasTrace && !cleanReasoning) return null;

  const details = document.createElement("details");
  details.className = "ai-trace-box";

  const summary = document.createElement("summary");
  summary.className = "ai-trace-summary";
  const parts: string[] = [];
  if (trace && trace.length > 0) parts.push(`执行 ${trace.length} 步`);
  if (cleanReasoning) parts.push("含思考过程");
  if (elapsedMs !== undefined && elapsedMs > 0) parts.push(`${elapsedMs}ms`);
  summary.textContent = `执行与思考过程（${parts.join(" · ")}）`;
  details.append(summary);

  const body = document.createElement("div");
  body.className = "ai-trace-body";
  if (trace && trace.length > 0) {
    const secTitle = document.createElement("div");
    secTitle.className = "ai-trace-sec-title";
    secTitle.textContent = "执行轨迹";
    body.append(secTitle, buildTraceStepListElement(trace));
  }
  if (cleanReasoning) {
    const rTitle = document.createElement("div");
    rTitle.className = "ai-trace-sec-title";
    rTitle.textContent = "模型思考过程";
    const pre = document.createElement("pre");
    pre.className = "ai-trace-reasoning";
    pre.textContent = cleanReasoning;
    body.append(rTitle, pre);
  }
  details.append(body);
  return details;
}

function sanitizeSession(raw: unknown): ChatSession | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  if (typeof obj.id !== "string" || !obj.id.trim()) return null;
  const title =
    typeof obj.title === "string" && obj.title.trim() ? obj.title.trim().slice(0, 40) : "新对话";
  const updatedAt =
    typeof obj.updatedAt === "number" && Number.isFinite(obj.updatedAt) ? obj.updatedAt : Date.now();
  const rawMsgs = Array.isArray(obj.messages) ? obj.messages : [];
  const messages: StoredChatEntry[] = [];
  for (const item of rawMsgs.slice(-MAX_STORED_MESSAGES)) {
    const entry = sanitizeStoredEntry(item);
    if (entry) messages.push(entry);
  }
  return { id: obj.id, title, updatedAt, messages };
}

function loadChatStore(): ChatStoreState {
  try {
    const rawText = window.localStorage.getItem(SESSION_STORAGE_KEY);
    if (!rawText) {
      const fresh = createEmptySession();
      return { activeId: fresh.id, contextTurns: DEFAULT_CONTEXT_TURNS, sessions: [fresh] };
    }
    const parsed: unknown = JSON.parse(rawText);
    if (!parsed || typeof parsed !== "object") {
      throw new Error("invalid store");
    }
    const obj = parsed as Record<string, unknown>;
    const rawSessions = Array.isArray(obj.sessions) ? obj.sessions : [];
    const sessions: ChatSession[] = [];
    for (const item of rawSessions) {
      const session = sanitizeSession(item);
      if (session) sessions.push(session);
    }
    sessions.sort((a, b) => b.updatedAt - a.updatedAt);
    const trimmed = sessions.slice(0, MAX_STORED_SESSIONS);
    if (trimmed.length === 0) {
      const fresh = createEmptySession();
      return { activeId: fresh.id, contextTurns: DEFAULT_CONTEXT_TURNS, sessions: [fresh] };
    }
    const rawTurns = obj.contextTurns;
    const contextTurns =
      typeof rawTurns === "number" &&
      (ALLOWED_CONTEXT_TURNS as readonly number[]).includes(rawTurns)
        ? rawTurns
        : DEFAULT_CONTEXT_TURNS;
    const rawActiveId = typeof obj.activeId === "string" ? obj.activeId : "";
    const activeExists = trimmed.some((s) => s.id === rawActiveId);
    return {
      activeId: activeExists ? rawActiveId : trimmed[0]!.id,
      contextTurns,
      sessions: trimmed,
    };
  } catch {
    const fresh = createEmptySession();
    return { activeId: fresh.id, contextTurns: DEFAULT_CONTEXT_TURNS, sessions: [fresh] };
  }
}

function saveChatStore(store: ChatStoreState): void {
  try {
    const sorted = [...store.sessions]
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, MAX_STORED_SESSIONS)
      .map((s) => ({
        id: s.id,
        title: s.title,
        updatedAt: s.updatedAt,
        messages: s.messages.slice(-MAX_STORED_MESSAGES),
      }));
    const payload: ChatStoreState = {
      activeId: sorted.some((s) => s.id === store.activeId)
        ? store.activeId
        : (sorted[0]?.id ?? ""),
      contextTurns: store.contextTurns,
      sessions: sorted,
    };
    window.localStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // localStorage 不可用或配额已满时忽略，不影响实时对话
  }
}

function buildContextMessages(
  messages: readonly StoredChatEntry[],
  contextTurns: number,
  currentQuestion: string,
): ChatMessage[] {
  const current: ChatMessage = { role: "user", content: currentQuestion };
  if (contextTurns <= 0) return [current];
  const limit = contextTurns * 2;
  const slice = messages.slice(-limit);
  const history: ChatMessage[] = slice.map((entry) => {
    const trimmedContent =
      entry.role === "assistant" && entry.content.length > MAX_HISTORY_ASSISTANT_CHARS
        ? `${entry.content.slice(0, MAX_HISTORY_ASSISTANT_CHARS)}\n…（历史回复已裁剪）`
        : entry.content;
    return { role: entry.role, content: trimmedContent };
  });
  return [...history, current];
}

function formatCharCount(chars: number): string {
  if (chars >= 1000) {
    return `~${(chars / 1000).toFixed(1)}k 字`;
  }
  return `~${chars} 字`;
}

function makeSessionTitle(question: string): string {
  const singleLine = question.replace(/\s+/g, " ").trim();
  if (!singleLine) return "新对话";
  return singleLine.length > MAX_SESSION_TITLE_LEN
    ? `${singleLine.slice(0, MAX_SESSION_TITLE_LEN)}…`
    : singleLine;
}

const REVIEW_HIDDEN_TRIGGER_IDS = [
  "openAiDrawerBtn",
  "posShotImportBtn",
  "watchShotImportBtn",
] as const;

const QUICK_PROMPTS: readonly QuickPrompt[] = [
  {
    label: "持仓盈亏统计",
    question: "请统计分析我当前的本地持仓总成本、总市值、浮盈、集中度和防守位覆盖情况",
  },
  {
    label: "模拟仓绩效分析",
    question: "请分析 AI 模拟仓的资产、仓位占比、胜率以及 QuantStats 夏普和最大回撤",
  },
  {
    label: "大盘与资金流汇总",
    question: "请结合今日大盘指数、涨跌家数、热股明暗资金流和 Kronos 大盘预演做客观汇总",
  },
  {
    label: "持仓风控体检",
    question: "请排查我持仓中未设防守位或已经跌破防守位的标的，做客观风控统计",
  },
];

function formatErrorMessage(err: unknown): string {
  if (err instanceof Error && err.message.trim()) {
    return err.message.trim();
  }
  const text = String(err ?? "").trim();
  return text || "未知错误";
}

function getEl<T extends HTMLElement>(id: string): T | null {
  return document.getElementById(id) as T | null;
}

function createButton(
  id: string | null,
  className: string,
  label: string,
  title?: string,
): HTMLButtonElement {
  const btn = document.createElement("button");
  if (id) btn.id = id;
  btn.type = "button";
  btn.className = className;
  btn.textContent = label;
  if (title) btn.title = title;
  return btn;
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(new Error("读取图片失败"));
    reader.readAsDataURL(file);
  });
}

function setStatusText(
  el: HTMLElement | null,
  text: string,
  tone: "neutral" | "ok" | "error",
): void {
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("is-error", tone === "error");
  el.classList.toggle("is-ok", tone === "ok");
}

function buildWelcomeElement(): HTMLDivElement {
  const msg = document.createElement("div");
  msg.className = "ai-msg assistant";
  msg.append(
    document.createTextNode(
      "你可以直接问我任何全站数据统计问题（持仓、模拟仓、绩效、大盘、热股明暗资金流、Kronos 预演、SQL 数仓）。",
    ),
    document.createElement("br"),
    document.createTextNode("也可以直接点击下方「传截图」或按 "),
  );
  const shortcut = document.createElement("strong");
  shortcut.textContent = "Ctrl/Cmd+V";
  msg.append(shortcut, document.createTextNode(" 粘贴券商持仓/自选截图，识别核对后一键导入配置。"));
  return msg;
}

function buildShotTargetHintText(target: ShotTarget): string | null {
  if (target === "positions") {
    return "当前识图目标：本地持仓（上传或 Ctrl/Cmd+V 粘贴券商持仓截图）";
  }
  if (target === "watchlist") {
    return "当前识图目标：自选股（上传或 Ctrl/Cmd+V 粘贴自选列表截图）";
  }
  if (target === "settings") {
    return "当前识图目标：页面设置（上传或 Ctrl/Cmd+V 粘贴设置截图）";
  }
  return null;
}

interface MountedNodes {
  fabBtn: HTMLButtonElement;
  fabDot: HTMLSpanElement;
  winEl: HTMLElement;
  headEl: HTMLDivElement;
  badgeEl: HTMLSpanElement;
  expandBtn: HTMLButtonElement;
  configBtn: HTMLButtonElement;
  clearBtn: HTMLButtonElement;
  closeBtn: HTMLButtonElement;
  sessionSelect: HTMLSelectElement;
  newSessionBtn: HTMLButtonElement;
  contextTurnsSelect: HTMLSelectElement;
  contextMetaEl: HTMLSpanElement;
  messagesEl: HTMLDivElement;
  shotHintEl: HTMLDivElement;
  fileInputEl: HTMLInputElement;
  uploadBtn: HTMLButtonElement;
  inputEl: HTMLTextAreaElement;
  sendBtn: HTMLButtonElement;
  quickButtons: HTMLButtonElement[];
}

function mountFloatAssistant(): MountedNodes {
  const fabBtn = document.createElement("button");
  fabBtn.id = "aiFloatFab";
  fabBtn.type = "button";
  fabBtn.className = "ai-float-fab";
  fabBtn.setAttribute("aria-controls", "aiFloatWindow");
  fabBtn.setAttribute("aria-expanded", "false");
  fabBtn.title = "打开 / 收起 AI 全站统计与截图配置助手";

  const fabDot = document.createElement("span");
  fabDot.id = "aiFabStatusDot";
  fabDot.className = "ai-fab-dot";
  fabDot.setAttribute("aria-hidden", "true");

  const fabLabel = document.createElement("span");
  fabLabel.className = "ai-fab-label";
  fabLabel.textContent = "AI 助手";
  fabBtn.append(fabDot, fabLabel);

  const winEl = document.createElement("section");
  winEl.id = "aiFloatWindow";
  winEl.className = "ai-float-win";
  winEl.hidden = true;
  winEl.setAttribute("role", "dialog");
  winEl.setAttribute("aria-modal", "false");
  winEl.setAttribute("aria-label", "AI 全站统计与截图配置助手");

  // 标题栏（支持拖拽）
  const headEl = document.createElement("div");
  headEl.className = "ai-float-head";

  const titleGroup = document.createElement("div");
  titleGroup.className = "ai-float-title-group";
  const titleEl = document.createElement("strong");
  titleEl.className = "ai-float-title";
  titleEl.textContent = "AI 统计与识图助手";
  const badgeEl = document.createElement("span");
  badgeEl.id = "aiDrawerModelBadge";
  badgeEl.className = "kronos-badge";
  badgeEl.textContent = "检测中";
  titleGroup.append(titleEl, badgeEl);

  const actionsEl = document.createElement("div");
  actionsEl.className = "ai-float-actions";
  const expandBtn = createButton("aiDrawerExpandBtn", "btn sm", "放大", "放大 / 还原悬浮窗");
  expandBtn.setAttribute("aria-pressed", "false");
  const configBtn = createButton("aiDrawerConfigBtn", "btn sm", "LLM设置", "打开 LLM 与预警设置");
  const clearBtn = createButton("aiDrawerClearBtn", "btn sm", "清空", "清空当前对话");
  const closeBtn = createButton("aiDrawerCloseBtn", "btn sm", "收起", "收起悬浮窗（保留对话）");
  actionsEl.append(expandBtn, configBtn, clearBtn, closeBtn);
  headEl.append(titleGroup, actionsEl);

  // 会话与上下文窗口管理栏
  const ctxBarEl = document.createElement("div");
  ctxBarEl.className = "ai-ctx-bar";

  const sessionSelect = document.createElement("select");
  sessionSelect.id = "aiSessionSelect";
  sessionSelect.className = "ai-ctx-select ai-session-select";
  sessionSelect.title = "切换历史对话会话";
  sessionSelect.setAttribute("aria-label", "切换历史对话会话");

  const newSessionBtn = createButton(
    "aiNewSessionBtn",
    "btn sm ai-ctx-new-btn",
    "+ 新对话",
    "新建空白对话（保留旧会话历史）",
  );

  const contextTurnsSelect = document.createElement("select");
  contextTurnsSelect.id = "aiContextTurnsSelect";
  contextTurnsSelect.className = "ai-ctx-select ai-turns-select";
  contextTurnsSelect.title = "设置每次提问携带的历史轮数";
  contextTurnsSelect.setAttribute("aria-label", "携带历史轮数");
  const turnsLabels: ReadonlyArray<{ value: number; label: string }> = [
    { value: 0, label: "仅本次" },
    { value: 3, label: "带 3 轮" },
    { value: 6, label: "带 6 轮" },
    { value: 8, label: "带 8 轮" },
  ];
  for (const item of turnsLabels) {
    const opt = document.createElement("option");
    opt.value = String(item.value);
    opt.textContent = item.label;
    contextTurnsSelect.append(opt);
  }

  const contextMetaEl = document.createElement("span");
  contextMetaEl.id = "aiContextMeta";
  contextMetaEl.className = "ai-ctx-meta num";
  contextMetaEl.textContent = "携带 0 条 · ~0 字";

  ctxBarEl.append(sessionSelect, newSessionBtn, contextTurnsSelect, contextMetaEl);

  // 4 个快捷统计提问按钮
  const chipsEl = document.createElement("div");
  chipsEl.className = "ai-float-chips";
  const quickButtons: HTMLButtonElement[] = QUICK_PROMPTS.map((item) => {
    const btn = createButton(null, "btn sm ai-quick-btn", item.label, item.question);
    btn.dataset.aiQ = item.question;
    chipsEl.append(btn);
    return btn;
  });

  // 对话消息区
  const messagesEl = document.createElement("div");
  messagesEl.id = "aiDrawerMessages";
  messagesEl.className = "ai-float-messages";
  messagesEl.append(buildWelcomeElement());

  // 输入与截图区
  const footEl = document.createElement("div");
  footEl.className = "ai-float-foot";

  const shotHintEl = document.createElement("div");
  shotHintEl.id = "aiShotTargetHint";
  shotHintEl.className = "ai-shot-hint";
  shotHintEl.hidden = true;

  const inputRow = document.createElement("div");
  inputRow.className = "ai-input-row";

  const fileInputEl = document.createElement("input");
  fileInputEl.id = "aiShotFileInput";
  fileInputEl.type = "file";
  fileInputEl.accept = "image/png,image/jpeg,image/webp";
  fileInputEl.hidden = true;

  const uploadBtn = createButton("aiShotUploadBtn", "btn sm", "传截图", "上传截图识别持仓/自选/设置");

  const inputEl = document.createElement("textarea");
  inputEl.id = "aiChatInput";
  inputEl.className = "form-input";
  inputEl.rows = 2;
  inputEl.placeholder = "输入统计问题，或直接 Ctrl/Cmd+V 粘贴持仓/自选截图...";

  const sendBtn = createButton("aiChatSendBtn", "btn sm primary", "发送");
  inputRow.append(fileInputEl, uploadBtn, inputEl, sendBtn);
  footEl.append(shotHintEl, inputRow);

  winEl.append(headEl, ctxBarEl, chipsEl, messagesEl, footEl);
  document.body.append(fabBtn, winEl);

  return {
    fabBtn,
    fabDot,
    winEl,
    headEl,
    badgeEl,
    expandBtn,
    configBtn,
    clearBtn,
    closeBtn,
    sessionSelect,
    newSessionBtn,
    contextTurnsSelect,
    contextMetaEl,
    messagesEl,
    shotHintEl,
    fileInputEl,
    uploadBtn,
    inputEl,
    sendBtn,
    quickButtons,
  };
}

let initialized = false;

export function initAiFloatAssistant(bridge: DashboardBridge): void {
  if (bridge.isReviewMode()) {
    for (const id of REVIEW_HIDDEN_TRIGGER_IDS) {
      const trigger = getEl<HTMLElement>(id);
      if (trigger) trigger.hidden = true;
    }
    return;
  }

  if (initialized || document.getElementById("aiFloatWindow")) {
    return;
  }
  initialized = true;

  const nodes = mountFloatAssistant();

  const chatStore = loadChatStore();
  const sessionEpochs = new Map<string, number>();
  let chatBusy = false;
  let activeChatAbort: AbortController | null = null;
  let activeChatSessionId: string | null = null;
  let shotTarget: ShotTarget = "auto";
  let hasCustomPosition = false;
  let isExpanded = false;

  const getSessionEpoch = (sessionId: string): number => sessionEpochs.get(sessionId) ?? 0;

  const bumpSessionEpoch = (sessionId: string): void => {
    sessionEpochs.set(sessionId, getSessionEpoch(sessionId) + 1);
  };

  const getActiveSession = (): ChatSession => {
    const found = chatStore.sessions.find((s) => s.id === chatStore.activeId);
    if (found) return found;
    const fresh = createEmptySession();
    chatStore.sessions.unshift(fresh);
    chatStore.activeId = fresh.id;
    saveChatStore(chatStore);
    return fresh;
  };

  const renderContextControls = (): void => {
    const sorted = [...chatStore.sessions].sort((a, b) => b.updatedAt - a.updatedAt);
    nodes.sessionSelect.replaceChildren(
      ...sorted.map((s) => {
        const opt = document.createElement("option");
        opt.value = s.id;
        const countLabel = s.messages.length > 0 ? ` (${s.messages.length})` : "";
        opt.textContent = `${s.title}${countLabel}`;
        return opt;
      }),
    );
    nodes.sessionSelect.value = chatStore.activeId;
    nodes.contextTurnsSelect.value = String(chatStore.contextTurns);

    const active = getActiveSession();
    const limit = chatStore.contextTurns > 0 ? chatStore.contextTurns * 2 : 0;
    const carrySlice = limit > 0 ? active.messages.slice(-limit) : [];
    const totalChars = carrySlice.reduce((sum, entry) => {
      const len =
        entry.role === "assistant"
          ? Math.min(entry.content.length, MAX_HISTORY_ASSISTANT_CHARS)
          : entry.content.length;
      return sum + len;
    }, 0);
    const isWarn = totalChars > CONTEXT_WARN_CHARS;
    nodes.contextMetaEl.textContent = isWarn
      ? `携带 ${carrySlice.length} 条 · ${formatCharCount(totalChars)} · 建议新开`
      : `携带 ${carrySlice.length} 条 · ${formatCharCount(totalChars)}`;
    nodes.contextMetaEl.classList.toggle("is-warn", isWarn);
  };

  const updateConnectionIndicator = (online: boolean, badgeText: string): void => {
    nodes.fabDot.classList.toggle("is-online", online);
    nodes.badgeEl.textContent = badgeText;
    nodes.badgeEl.classList.toggle("fallback", !online);
  };

  const appendMessage = (
    role: "user" | "assistant",
    text: string,
    metaText?: string,
    trace?: readonly TraceStep[],
    reasoning?: string,
  ): HTMLDivElement => {
    const bubble = document.createElement("div");
    bubble.className = `ai-msg ${role}`;
    if (metaText) {
      const meta = document.createElement("div");
      meta.className = "ai-msg-meta num";
      meta.textContent = metaText;
      bubble.append(meta);
    }
    if (role === "assistant") {
      const traceEl = buildTraceDetailsElement(trace, reasoning);
      if (traceEl) bubble.append(traceEl);
    }
    const body = document.createElement("div");
    if (role === "assistant") {
      body.className = "ai-md-body";
      body.append(renderMarkdownToFragment(text));
    } else {
      body.textContent = text;
    }
    bubble.append(body);
    nodes.messagesEl.append(bubble);
    nodes.messagesEl.scrollTop = nodes.messagesEl.scrollHeight;
    return bubble;
  };

  const pushSessionMessage = (
    role: "user" | "assistant",
    text: string,
    metaText?: string,
    trace?: readonly TraceStep[],
    reasoning?: string,
    targetSessionId?: string,
    targetEpoch?: number,
  ): HTMLDivElement | null => {
    const session = targetSessionId
      ? chatStore.sessions.find((s) => s.id === targetSessionId)
      : getActiveSession();
    if (!session) return null;
    if (targetEpoch !== undefined && getSessionEpoch(session.id) !== targetEpoch) {
      return null;
    }

    const hadUserMsg = session.messages.some((m) => m.role === "user");
    const entry: StoredChatEntry = { role, content: text };
    if (metaText) entry.meta = metaText;
    if (reasoning && reasoning.trim()) {
      entry.reasoning = reasoning.trim().slice(0, MAX_STORED_REASONING_CHARS);
    }
    if (trace && trace.length > 0) {
      entry.trace = trace.slice(0, 24).map((s) => ({ ...s }));
    }
    session.messages.push(entry);
    if (session.messages.length > MAX_STORED_MESSAGES) {
      session.messages = session.messages.slice(-MAX_STORED_MESSAGES);
    }
    if (role === "user" && !hadUserMsg && session.title === "新对话") {
      session.title = makeSessionTitle(text);
    }
    session.updatedAt = Date.now();
    saveChatStore(chatStore);
    renderContextControls();
    if (session.id !== chatStore.activeId) {
      return null;
    }
    return appendMessage(role, text, metaText, entry.trace, entry.reasoning);
  };

  const renderActiveSession = (): void => {
    const active = getActiveSession();
    nodes.messagesEl.replaceChildren();
    if (active.messages.length === 0) {
      nodes.messagesEl.append(buildWelcomeElement());
    } else {
      for (const entry of active.messages) {
        appendMessage(entry.role, entry.content, entry.meta, entry.trace, entry.reasoning);
      }
    }
    nodes.messagesEl.scrollTop = nodes.messagesEl.scrollHeight;
    renderContextControls();
  };

  const appendShotPreviewCard = (parsed: ParsedShotConfig): void => {
    const posList = Array.isArray(parsed.positions) ? parsed.positions : [];
    const wlList = Array.isArray(parsed.watchlist) ? parsed.watchlist : [];
    const stObj = parsed.settings ?? {};
    const lines: string[] = [];

    lines.push(
      `识别类型：${parsed.detected_type || "mixed"}（${parsed.model || "vision"} · ${parsed.elapsed_ms ?? 0}ms）`,
    );

    if (posList.length > 0) {
      lines.push(`识别到持仓 ${posList.length} 笔：`);
      for (const p of posList) {
        const defText =
          p.defense !== undefined && p.defense !== null && Number(p.defense) > 0
            ? ` 防守 ${p.defense}`
            : "";
        lines.push(`  - ${p.name || p.thscode} (${p.thscode}) ${p.shares}股 @ ${p.cost}${defText}`);
      }
    }

    if (wlList.length > 0) {
      lines.push(`识别到自选 ${wlList.length} 只：${wlList.join(", ")}`);
    }

    const stPairs: string[] = [];
    if (stObj.initial_cash) stPairs.push(`初始资金 ${stObj.initial_cash}`);
    if (stObj.auto_refresh_sec !== null && stObj.auto_refresh_sec !== undefined) {
      stPairs.push(`刷新 ${stObj.auto_refresh_sec}s`);
    }
    if (stObj.theme) stPairs.push(`主题 ${stObj.theme}`);
    const defensePlanCount = stObj.defense_plans ? Object.keys(stObj.defense_plans).length : 0;
    if (defensePlanCount > 0) stPairs.push(`防守位 ${defensePlanCount} 项`);
    if (stPairs.length > 0) lines.push(`识别到设置：${stPairs.join(" / ")}`);

    if (parsed.notes) lines.push(`说明：${parsed.notes}`);
    if (posList.length === 0 && wlList.length === 0 && stPairs.length === 0) {
      lines.push("未提取到有效结构化条目，请换一张更清晰的截图重试。");
    }

    const card = document.createElement("div");
    card.className = "ai-msg assistant ai-shot-card";

    const textNode = document.createElement("div");
    textNode.textContent = lines.join("\n");
    card.append(textNode);

    const actionRow = document.createElement("div");
    actionRow.className = "ai-msg-actions";

    if (posList.length > 0) {
      const btnPos = createButton(null, "btn sm primary", `写入本地持仓 (${posList.length}笔)`);
      btnPos.addEventListener("click", () => {
        const count = bridge.mergePositions(posList);
        pushSessionMessage("assistant", `已将 ${count} 笔识别结果合并写入「本地持仓」。`);
      });
      actionRow.append(btnPos);
    }

    if (wlList.length > 0) {
      const btnWl = createButton(null, "btn sm primary", `合并加入自选 (${wlList.length}只)`);
      btnWl.addEventListener("click", () => {
        const added = bridge.mergeWatchlist(wlList);
        const skipped = Math.max(0, wlList.length - added);
        pushSessionMessage("assistant", `已新增 ${added} 只自选股（跳过重复 ${skipped} 只）。`);
      });
      actionRow.append(btnWl);
    }

    if (stPairs.length > 0) {
      const btnSettings = createButton(null, "btn sm", "应用识别设置");
      btnSettings.addEventListener("click", () => {
        const applied = bridge.applySettings(stObj);
        const summary = applied.length > 0 ? applied.join(" / ") : stPairs.join(" / ");
        pushSessionMessage("assistant", `已应用识别设置：${summary}。`);
      });
      actionRow.append(btnSettings);
    }

    if (actionRow.childNodes.length > 0) {
      card.append(actionRow);
    }

    nodes.messagesEl.append(card);
    nodes.messagesEl.scrollTop = nodes.messagesEl.scrollHeight;
  };

  const clampWindowToViewport = (): void => {
    if (nodes.winEl.hidden) return;
    const rect = nodes.winEl.getBoundingClientRect();
    const maxLeft = Math.max(VIEWPORT_MARGIN, window.innerWidth - rect.width - VIEWPORT_MARGIN);
    const maxTop = Math.max(VIEWPORT_MARGIN, window.innerHeight - rect.height - VIEWPORT_MARGIN);

    if (hasCustomPosition) {
      const nextLeft = Math.min(maxLeft, Math.max(VIEWPORT_MARGIN, rect.left));
      const nextTop = Math.min(maxTop, Math.max(VIEWPORT_MARGIN, rect.top));
      nodes.winEl.style.right = "auto";
      nodes.winEl.style.bottom = "auto";
      nodes.winEl.style.left = `${Math.round(nextLeft)}px`;
      nodes.winEl.style.top = `${Math.round(nextTop)}px`;
      return;
    }

    if (rect.left < VIEWPORT_MARGIN || rect.top < VIEWPORT_MARGIN) {
      const nextLeft = Math.min(maxLeft, Math.max(VIEWPORT_MARGIN, rect.left));
      const nextTop = Math.min(maxTop, Math.max(VIEWPORT_MARGIN, rect.top));
      hasCustomPosition = true;
      nodes.winEl.style.right = "auto";
      nodes.winEl.style.bottom = "auto";
      nodes.winEl.style.left = `${Math.round(nextLeft)}px`;
      nodes.winEl.style.top = `${Math.round(nextTop)}px`;
    }
  };

  // 标题栏指针拖拽（忽略内部按钮点击，限制视口内 8px 边距）
  let dragState: {
    pointerId: number;
    startX: number;
    startY: number;
    originLeft: number;
    originTop: number;
    width: number;
    height: number;
  } | null = null;

  nodes.headEl.addEventListener("pointerdown", (event: PointerEvent) => {
    if (event.button !== 0) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest("button, a, input, select, textarea")) return;

    const rect = nodes.winEl.getBoundingClientRect();
    hasCustomPosition = true;
    nodes.winEl.style.right = "auto";
    nodes.winEl.style.bottom = "auto";
    nodes.winEl.style.left = `${Math.round(rect.left)}px`;
    nodes.winEl.style.top = `${Math.round(rect.top)}px`;
    nodes.winEl.classList.add("dragging");

    dragState = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originLeft: rect.left,
      originTop: rect.top,
      width: rect.width,
      height: rect.height,
    };

    try {
      nodes.headEl.setPointerCapture(event.pointerId);
    } catch {
      // 某些合成事件不支持 pointer capture，仍继续跟随移动
    }
  });

  nodes.headEl.addEventListener("pointermove", (event: PointerEvent) => {
    if (!dragState || event.pointerId !== dragState.pointerId) return;
    const maxLeft = Math.max(VIEWPORT_MARGIN, window.innerWidth - dragState.width - VIEWPORT_MARGIN);
    const maxTop = Math.max(VIEWPORT_MARGIN, window.innerHeight - dragState.height - VIEWPORT_MARGIN);
    const nextLeft = Math.min(
      maxLeft,
      Math.max(VIEWPORT_MARGIN, dragState.originLeft + (event.clientX - dragState.startX)),
    );
    const nextTop = Math.min(
      maxTop,
      Math.max(VIEWPORT_MARGIN, dragState.originTop + (event.clientY - dragState.startY)),
    );
    nodes.winEl.style.left = `${Math.round(nextLeft)}px`;
    nodes.winEl.style.top = `${Math.round(nextTop)}px`;
  });

  const endDrag = (event: PointerEvent): void => {
    if (!dragState || event.pointerId !== dragState.pointerId) return;
    try {
      if (nodes.headEl.hasPointerCapture(event.pointerId)) {
        nodes.headEl.releasePointerCapture(event.pointerId);
      }
    } catch {
      // 忽略已释放的 pointer capture
    }
    dragState = null;
    nodes.winEl.classList.remove("dragging");
  };

  nodes.headEl.addEventListener("pointerup", endDrag);
  nodes.headEl.addEventListener("pointercancel", endDrag);

  window.addEventListener("resize", clampWindowToViewport);

  const loadLlmConfigUi = async (): Promise<void> => {
    try {
      const cfg = await getLlmConfig();
      const urlInput = getEl<HTMLInputElement>("llmBaseUrlInput");
      const keyInput = getEl<HTMLInputElement>("llmApiKeyInput");
      const modelInput = getEl<HTMLInputElement>("llmModelInput");
      const visionInput = getEl<HTMLInputElement>("llmVisionModelInput");
      const statusEl = getEl<HTMLElement>("llmStatusText");

      if (urlInput) urlInput.value = cfg.base_url || "http://172.18.8.12:51120/v1";
      if (keyInput) {
        keyInput.placeholder = cfg.has_api_key
          ? `已绑定 ${cfg.api_key_masked}（留空保持不变）`
          : "请填写 API Key";
      }
      if (modelInput) modelInput.value = cfg.model || "Qwen4-35B-A3B";
      if (visionInput) visionInput.value = cfg.vision_model || "";

      if (cfg.has_api_key) {
        setStatusText(statusEl, `已配置 Key（${cfg.api_key_masked}）· ${cfg.base_url}`, "ok");
        updateConnectionIndicator(true, cfg.model || "LLM");
      } else {
        setStatusText(statusEl, "尚未配置 API Key（对话自动降级本地统计报告）", "neutral");
        updateConnectionIndicator(false, "本地统计模式");
      }
    } catch (err) {
      const statusEl = getEl<HTMLElement>("llmStatusText");
      setStatusText(statusEl, `读取 LLM 配置失败：${formatErrorMessage(err)}`, "error");
      updateConnectionIndicator(false, "本地统计模式");
    }
  };

  const applyShotTargetHint = (target: ShotTarget): void => {
    shotTarget = target;
    const hintText = buildShotTargetHintText(target);
    if (hintText) {
      nodes.shotHintEl.hidden = false;
      nodes.shotHintEl.textContent = hintText;
    } else {
      nodes.shotHintEl.hidden = true;
      nodes.shotHintEl.textContent = "";
    }
  };

  const openFloatWindow = (target: ShotTarget = "auto"): void => {
    applyShotTargetHint(target);
    nodes.winEl.hidden = false;
    nodes.fabBtn.classList.add("is-open");
    nodes.fabBtn.setAttribute("aria-expanded", "true");
    clampWindowToViewport();
    nodes.messagesEl.scrollTop = nodes.messagesEl.scrollHeight;
    void loadLlmConfigUi();
    nodes.inputEl.focus();
  };

  const closeFloatWindow = (): void => {
    nodes.winEl.hidden = true;
    nodes.fabBtn.classList.remove("is-open");
    nodes.fabBtn.setAttribute("aria-expanded", "false");
  };

  nodes.fabBtn.addEventListener("click", () => {
    if (nodes.winEl.hidden) {
      openFloatWindow(shotTarget);
    } else {
      closeFloatWindow();
    }
  });

  nodes.expandBtn.addEventListener("click", () => {
    isExpanded = !isExpanded;
    // 清除手动拖拽缩放留下的内联宽高，确保放大/还原尺寸生效
    nodes.winEl.style.width = "";
    nodes.winEl.style.height = "";
    nodes.winEl.classList.toggle("expanded", isExpanded);
    nodes.expandBtn.textContent = isExpanded ? "还原" : "放大";
    nodes.expandBtn.setAttribute("aria-pressed", String(isExpanded));
    requestAnimationFrame(clampWindowToViewport);
  });

  nodes.configBtn.addEventListener("click", () => {
    bridge.openAlertSettings();
    void loadLlmConfigUi();
  });

  nodes.clearBtn.addEventListener("click", () => {
    const active = getActiveSession();
    bumpSessionEpoch(active.id);
    if (activeChatAbort && activeChatSessionId === active.id) {
      activeChatAbort.abort();
    }
    active.messages = [];
    active.title = "新对话";
    active.updatedAt = Date.now();
    saveChatStore(chatStore);
    renderActiveSession();
  });

  nodes.sessionSelect.addEventListener("change", () => {
    const nextId = nodes.sessionSelect.value;
    if (!chatStore.sessions.some((s) => s.id === nextId)) return;
    chatStore.activeId = nextId;
    saveChatStore(chatStore);
    renderActiveSession();
  });

  nodes.newSessionBtn.addEventListener("click", () => {
    const fresh = createEmptySession();
    chatStore.sessions.unshift(fresh);
    if (chatStore.sessions.length > MAX_STORED_SESSIONS) {
      chatStore.sessions = chatStore.sessions
        .sort((a, b) => b.updatedAt - a.updatedAt)
        .slice(0, MAX_STORED_SESSIONS);
    }
    chatStore.activeId = fresh.id;
    saveChatStore(chatStore);
    renderActiveSession();
    nodes.inputEl.focus();
  });

  nodes.contextTurnsSelect.addEventListener("change", () => {
    const val = Number(nodes.contextTurnsSelect.value);
    if ((ALLOWED_CONTEXT_TURNS as readonly number[]).includes(val)) {
      chatStore.contextTurns = val;
      saveChatStore(chatStore);
      renderContextControls();
    }
  });

  nodes.closeBtn.addEventListener("click", closeFloatWindow);

  getEl<HTMLElement>("openAiDrawerBtn")?.addEventListener("click", () => openFloatWindow("auto"));
  getEl<HTMLElement>("posShotImportBtn")?.addEventListener("click", () =>
    openFloatWindow("positions"),
  );
  getEl<HTMLElement>("watchShotImportBtn")?.addEventListener("click", () =>
    openFloatWindow("watchlist"),
  );

  const sendChat = async (rawQuestion: string): Promise<void> => {
    const question = rawQuestion.trim();
    if (!question || chatBusy) return;

    const active = getActiveSession();
    const originSessionId = active.id;
    const originEpoch = getSessionEpoch(originSessionId);
    const requestMessages = buildContextMessages(
      active.messages,
      chatStore.contextTurns,
      question,
    );

    const abortController = new AbortController();
    activeChatAbort = abortController;
    activeChatSessionId = originSessionId;
    chatBusy = true;
    nodes.sendBtn.disabled = true;
    nodes.sendBtn.textContent = "分析中...";
    pushSessionMessage(
      "user",
      question,
      undefined,
      undefined,
      undefined,
      originSessionId,
      originEpoch,
    );
    nodes.inputEl.value = "";

    // 实时执行进度卡片（SSE 边执行边更新）
    const liveSteps: TraceStep[] = [];
    const liveCard = document.createElement("div");
    liveCard.className = "ai-msg assistant ai-live-trace";
    const liveHead = document.createElement("div");
    liveHead.className = "ai-live-trace-head";
    const liveDot = document.createElement("span");
    liveDot.className = "ai-live-pulse";
    liveDot.setAttribute("aria-hidden", "true");
    const liveTitle = document.createElement("span");
    liveTitle.textContent = "正在执行分析流程…";
    liveHead.append(liveDot, liveTitle);
    const liveBody = document.createElement("div");
    liveBody.className = "ai-live-trace-body";
    liveCard.append(liveHead, liveBody);
    nodes.messagesEl.append(liveCard);
    nodes.messagesEl.scrollTop = nodes.messagesEl.scrollHeight;

    const isStillViewingOrigin = (): boolean =>
      chatStore.activeId === originSessionId && getSessionEpoch(originSessionId) === originEpoch;

    const removeLiveCardIfCurrent = (): void => {
      if (liveCard.parentElement === nodes.messagesEl) {
        liveCard.remove();
      }
    };

    const upsertLiveStep = (step: TraceStep): void => {
      const idx = liveSteps.findIndex((s) => s.id === step.id);
      if (idx >= 0) {
        liveSteps[idx] = step;
      } else {
        liveSteps.push(step);
      }
      if (!isStillViewingOrigin() || liveCard.parentElement !== nodes.messagesEl) {
        return;
      }
      liveTitle.textContent =
        step.status === "running"
          ? `正在执行：${step.label}`
          : `已完成 ${liveSteps.filter((s) => s.status === "done").length}/${liveSteps.length} 步…`;
      liveBody.replaceChildren(buildTraceStepListElement(liveSteps));
      nodes.messagesEl.scrollTop = nodes.messagesEl.scrollHeight;
    };

    try {
      const res = await streamLlmChat(
        {
          messages: requestMessages,
          current_code: bridge.getCurrentCode(),
          client_positions: bridge.getPositions(),
          client_watchlist: bridge.getWatchlist(),
          risk_plans: bridge.getRiskPlans(),
        },
        upsertLiveStep,
        { signal: abortController.signal },
      );
      removeLiveCardIfCurrent();
      const reply = res.reply || "未返回内容";
      const isLlm = res.mode === "llm";
      const engineLabel = isLlm ? res.model || "LLM" : "本地统计引擎";
      const finalTrace =
        Array.isArray(res.trace) && res.trace.length > 0 ? res.trace : liveSteps;
      pushSessionMessage(
        "assistant",
        reply,
        `${engineLabel} · ${res.elapsed_ms ?? 0}ms`,
        finalTrace,
        res.reasoning,
        originSessionId,
        originEpoch,
      );
      updateConnectionIndicator(isLlm, isLlm ? res.model || "LLM" : "本地统计模式");
    } catch (err) {
      removeLiveCardIfCurrent();
      pushSessionMessage(
        "assistant",
        `请求失败：${formatErrorMessage(err)}`,
        undefined,
        liveSteps.length > 0 ? liveSteps : undefined,
        undefined,
        originSessionId,
        originEpoch,
      );
    } finally {
      if (activeChatAbort === abortController) {
        activeChatAbort = null;
        activeChatSessionId = null;
      }
      chatBusy = false;
      nodes.sendBtn.disabled = false;
      nodes.sendBtn.textContent = "发送";
    }
  };

  nodes.sendBtn.addEventListener("click", () => {
    void sendChat(nodes.inputEl.value);
  });

  nodes.inputEl.addEventListener("keydown", (event: KeyboardEvent) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void sendChat(nodes.inputEl.value);
    }
  });

  for (const btn of nodes.quickButtons) {
    btn.addEventListener("click", () => {
      const q = btn.dataset.aiQ ?? "";
      void sendChat(q);
    });
  }

  const handleShotFile = async (file: File): Promise<void> => {
    if (chatBusy) return;
    if (!ALLOWED_IMAGE_MIME.test(file.type)) {
      appendMessage("assistant", "仅支持 PNG / JPEG / WEBP 图片。");
      return;
    }
    if (file.size > MAX_IMAGE_BYTES) {
      appendMessage("assistant", "图片超过 6 MB，请压缩后再试。");
      return;
    }

    const active = getActiveSession();
    const originSessionId = active.id;
    const originEpoch = getSessionEpoch(originSessionId);
    const originTarget = shotTarget;

    chatBusy = true;
    pushSessionMessage(
      "user",
      `[已提交截图识别：${file.name || "粘贴图片"} · 目标 ${originTarget}]`,
      undefined,
      undefined,
      undefined,
      originSessionId,
      originEpoch,
    );
    try {
      const dataUrl = await readFileAsDataUrl(file);
      const parsed = await parseScreenshotConfig(dataUrl, originTarget);
      if (getSessionEpoch(originSessionId) !== originEpoch) {
        return;
      }
      if (chatStore.activeId === originSessionId) {
        appendShotPreviewCard(parsed);
      } else {
        const posCount = Array.isArray(parsed.positions) ? parsed.positions.length : 0;
        const wlCount = Array.isArray(parsed.watchlist) ? parsed.watchlist.length : 0;
        pushSessionMessage(
          "assistant",
          `截图识别已完成（持仓 ${posCount} 笔 / 自选 ${wlCount} 只），因已切换会话，请在原会话重新提交以打开导入卡片。`,
          undefined,
          undefined,
          undefined,
          originSessionId,
          originEpoch,
        );
      }
    } catch (err) {
      pushSessionMessage(
        "assistant",
        `截图识别失败：${formatErrorMessage(err)}`,
        undefined,
        undefined,
        undefined,
        originSessionId,
        originEpoch,
      );
    } finally {
      chatBusy = false;
    }
  };

  nodes.uploadBtn.addEventListener("click", () => {
    nodes.fileInputEl.click();
  });

  nodes.fileInputEl.addEventListener("change", () => {
    const file = nodes.fileInputEl.files?.[0];
    if (file) void handleShotFile(file);
    nodes.fileInputEl.value = "";
  });

  nodes.inputEl.addEventListener("paste", (event: ClipboardEvent) => {
    const items = event.clipboardData?.items;
    if (!items) return;
    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      if (item && item.type && item.type.startsWith("image/")) {
        event.preventDefault();
        const file = item.getAsFile();
        if (file) void handleShotFile(file);
        return;
      }
    }
  });

  // 绑定设置弹窗（#alertSettingsModal）中的 LLM 加载、测试与保存
  getEl<HTMLButtonElement>("llmTestBtn")?.addEventListener("click", () => {
    void (async () => {
      const statusEl = getEl<HTMLElement>("llmStatusText");
      const baseUrl = (getEl<HTMLInputElement>("llmBaseUrlInput")?.value ?? "").trim();
      const apiKey = (getEl<HTMLInputElement>("llmApiKeyInput")?.value ?? "").trim();
      setStatusText(statusEl, "正在测试连通...", "neutral");
      try {
        const res = await testLlmConnection({
          base_url: baseUrl,
          api_key: apiKey,
        });
        if (res.ok) {
          const models = Array.isArray(res.models) ? res.models : [];
          const datalist = getEl<HTMLDataListElement>("llmModelsDatalist");
          if (datalist) {
            datalist.replaceChildren(
              ...models.map((modelName) => {
                const option = document.createElement("option");
                option.value = modelName;
                return option;
              }),
            );
          }
          const preview = models.slice(0, 4).join(", ");
          setStatusText(
            statusEl,
            `连通成功（${res.latency_ms ?? 0}ms），可用模型 ${models.length} 个：${preview}`,
            "ok",
          );
        } else {
          setStatusText(statusEl, `连通失败：${res.error || "未知错误"}`, "error");
        }
      } catch (err) {
        setStatusText(statusEl, `连通失败：${formatErrorMessage(err)}`, "error");
      }
    })();
  });

  getEl<HTMLElement>("openAlertSettingsBtn")?.addEventListener("click", () => {
    void loadLlmConfigUi();
  });

  getEl<HTMLButtonElement>("saveAlertSettingsBtn")?.addEventListener("click", () => {
    void (async () => {
      const statusEl = getEl<HTMLElement>("llmStatusText");
      const baseUrlInput = getEl<HTMLInputElement>("llmBaseUrlInput");
      if (!baseUrlInput) return;

      const baseUrl = baseUrlInput.value.trim();
      const apiKeyInput = getEl<HTMLInputElement>("llmApiKeyInput");
      const apiKey = (apiKeyInput?.value ?? "").trim();
      const model = (getEl<HTMLInputElement>("llmModelInput")?.value ?? "").trim();
      const visionModel = (getEl<HTMLInputElement>("llmVisionModelInput")?.value ?? "").trim();

      if (!baseUrl) {
        setStatusText(statusEl, "保存失败：LLM Base URL 不能为空", "error");
        return;
      }

      const patch: LlmConfigPatch = {
        base_url: baseUrl,
        vision_model: visionModel,
      };
      if (model) patch.model = model;
      if (apiKey) patch.api_key = apiKey;

      try {
        await saveLlmConfig(patch);
        if (apiKeyInput) apiKeyInput.value = "";
        await loadLlmConfigUi();
      } catch (err) {
        setStatusText(statusEl, `保存失败：${formatErrorMessage(err)}`, "error");
      }
    })();
  });

  renderActiveSession();
  void loadLlmConfigUi();
}
