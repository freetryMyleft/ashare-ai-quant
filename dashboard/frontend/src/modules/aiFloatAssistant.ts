import {
  getLlmConfig,
  parseScreenshotConfig,
  saveLlmConfig,
  sendLlmChat,
  testLlmConnection,
} from "../api/client";
import type {
  ChatMessage,
  DashboardBridge,
  LlmConfigPatch,
  ParsedShotConfig,
  ShotTarget,
} from "../types/api";

interface QuickPrompt {
  label: string;
  question: string;
}

const VIEWPORT_MARGIN = 8;
const MAX_IMAGE_BYTES = 6 * 1024 * 1024;
const ALLOWED_IMAGE_MIME = /^image\/(png|jpeg|webp)$/i;
const MAX_HISTORY_SEND = 12;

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

  winEl.append(headEl, chipsEl, messagesEl, footEl);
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

  let chatHistory: ChatMessage[] = [];
  let chatBusy = false;
  let shotTarget: ShotTarget = "auto";
  let hasCustomPosition = false;
  let isExpanded = false;

  const updateConnectionIndicator = (online: boolean, badgeText: string): void => {
    nodes.fabDot.classList.toggle("is-online", online);
    nodes.badgeEl.textContent = badgeText;
    nodes.badgeEl.classList.toggle("fallback", !online);
  };

  const appendMessage = (
    role: "user" | "assistant",
    text: string,
    metaText?: string,
  ): HTMLDivElement => {
    const bubble = document.createElement("div");
    bubble.className = `ai-msg ${role}`;
    if (metaText) {
      const meta = document.createElement("div");
      meta.className = "ai-msg-meta num";
      meta.textContent = metaText;
      bubble.append(meta);
    }
    const body = document.createElement("div");
    body.textContent = text;
    bubble.append(body);
    nodes.messagesEl.append(bubble);
    nodes.messagesEl.scrollTop = nodes.messagesEl.scrollHeight;
    return bubble;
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
        appendMessage("assistant", `已将 ${count} 笔识别结果合并写入「本地持仓」。`);
      });
      actionRow.append(btnPos);
    }

    if (wlList.length > 0) {
      const btnWl = createButton(null, "btn sm primary", `合并加入自选 (${wlList.length}只)`);
      btnWl.addEventListener("click", () => {
        const added = bridge.mergeWatchlist(wlList);
        const skipped = Math.max(0, wlList.length - added);
        appendMessage("assistant", `已新增 ${added} 只自选股（跳过重复 ${skipped} 只）。`);
      });
      actionRow.append(btnWl);
    }

    if (stPairs.length > 0) {
      const btnSettings = createButton(null, "btn sm", "应用识别设置");
      btnSettings.addEventListener("click", () => {
        const applied = bridge.applySettings(stObj);
        const summary = applied.length > 0 ? applied.join(" / ") : stPairs.join(" / ");
        appendMessage("assistant", `已应用识别设置：${summary}。`);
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
    chatHistory = [];
    nodes.messagesEl.replaceChildren();
    appendMessage("assistant", "对话已清空。可以直接提问全站数据统计，或上传/粘贴截图识别配置。");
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

    chatBusy = true;
    nodes.sendBtn.disabled = true;
    nodes.sendBtn.textContent = "分析中...";
    appendMessage("user", question);
    chatHistory.push({ role: "user", content: question });
    nodes.inputEl.value = "";

    try {
      const res = await sendLlmChat({
        messages: chatHistory.slice(-MAX_HISTORY_SEND),
        current_code: bridge.getCurrentCode(),
        client_positions: bridge.getPositions(),
        client_watchlist: bridge.getWatchlist(),
        risk_plans: bridge.getRiskPlans(),
      });
      const reply = res.reply || "未返回内容";
      chatHistory.push({ role: "assistant", content: reply });
      const isLlm = res.mode === "llm";
      const engineLabel = isLlm ? res.model || "LLM" : "本地统计引擎";
      appendMessage("assistant", reply, `${engineLabel} · ${res.elapsed_ms ?? 0}ms`);
      updateConnectionIndicator(isLlm, isLlm ? res.model || "LLM" : "本地统计模式");
    } catch (err) {
      appendMessage("assistant", `请求失败：${formatErrorMessage(err)}`);
    } finally {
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

    chatBusy = true;
    appendMessage("user", `[已提交截图识别：${file.name || "粘贴图片"} · 目标 ${shotTarget}]`);
    try {
      const dataUrl = await readFileAsDataUrl(file);
      const parsed = await parseScreenshotConfig(dataUrl, shotTarget);
      appendShotPreviewCard(parsed);
    } catch (err) {
      appendMessage("assistant", `截图识别失败：${formatErrorMessage(err)}`);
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

  void loadLlmConfigUi();
}
