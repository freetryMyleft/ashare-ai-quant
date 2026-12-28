import type {
  ApiEnvelope,
  ChatRequest,
  ChatResponse,
  DeliveryAnalyzeResponse,
  DeliveryDeleteResponse,
  DeliveryImportRequest,
  DeliveryImportResponse,
  DeliverySlipsResponse,
  KronosEvalReport,
  KronosEvalScope,
  LlmConfig,
  LlmConfigPatch,
  LlmTestResult,
  ParsedShotConfig,
  ShotTarget,
  TraceStep,
} from "../types/api";

const PRIVATE_VIEW_HEADERS: Record<string, string> = {
  "X-Dashboard-View": "private",
};

async function parseEnvelope<T>(res: Response): Promise<T> {
  let body: ApiEnvelope<T> | null = null;
  try {
    body = (await res.json()) as ApiEnvelope<T>;
  } catch {
    body = null;
  }
  if (!res.ok || !body || !body.ok || body.data === null) {
    const errMsg = body && body.error ? body.error : `HTTP ${res.status}`;
    throw new Error(errMsg);
  }
  return body.data;
}

async function privateGetJson<T>(url: string): Promise<T> {
  const res = await fetch(url, {
    method: "GET",
    headers: { ...PRIVATE_VIEW_HEADERS },
    cache: "no-store",
  });
  return parseEnvelope<T>(res);
}

async function privatePostJson<T>(url: string, payload: unknown): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...PRIVATE_VIEW_HEADERS,
    },
    body: JSON.stringify(payload ?? {}),
  });
  return parseEnvelope<T>(res);
}

export async function getLlmConfig(): Promise<LlmConfig> {
  return privateGetJson<LlmConfig>("/api/llm/config");
}

export async function saveLlmConfig(patch: LlmConfigPatch): Promise<LlmConfig> {
  return privatePostJson<LlmConfig>("/api/llm/config", patch);
}

export async function testLlmConnection(params: {
  base_url: string;
  api_key?: string;
}): Promise<LlmTestResult> {
  return privatePostJson<LlmTestResult>("/api/llm/test", params);
}

export async function sendLlmChat(req: ChatRequest): Promise<ChatResponse> {
  return privatePostJson<ChatResponse>("/api/llm/chat", req);
}

function parseSseBlock(block: string): { event: string; data: string } | null {
  const lines = block.split(/\r?\n/);
  let eventName = "message";
  const dataLines: string[] = [];
  for (const line of lines) {
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (dataLines.length === 0) return null;
  return { event: eventName, data: dataLines.join("\n") };
}

const DEFAULT_STREAM_TIMEOUT_MS = 135_000;

export interface StreamLlmChatOptions {
  signal?: AbortSignal;
  timeoutMs?: number;
}

export async function streamLlmChat(
  req: ChatRequest,
  onStep: (step: TraceStep) => void,
  options?: StreamLlmChatOptions,
): Promise<ChatResponse> {
  const timeoutMs =
    options?.timeoutMs && Number.isFinite(options.timeoutMs) && options.timeoutMs > 0
      ? options.timeoutMs
      : DEFAULT_STREAM_TIMEOUT_MS;
  const controller = new AbortController();
  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  const externalSignal = options?.signal;
  const onExternalAbort = (): void => {
    controller.abort();
  };
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const cleanup = (): void => {
    window.clearTimeout(timer);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  };

  try {
    let res: Response;
    try {
      res = await fetch("/api/llm/chat/stream", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
          ...PRIVATE_VIEW_HEADERS,
        },
        body: JSON.stringify(req ?? {}),
        signal: controller.signal,
      });
    } catch (err) {
      if (timedOut) {
        throw new Error(`流式分析超时（超过 ${Math.round(timeoutMs / 1000)} 秒），请稍后重试`);
      }
      if (externalSignal?.aborted) {
        throw new Error("分析已取消");
      }
      // 网络中断或连接异常不再无条件回退 sendLlmChat，避免服务端已受理导致双发
      throw err instanceof Error ? err : new Error(String(err ?? "流式连接失败"));
    }

    if (res.status === 404 || res.status === 405) {
      return await sendLlmChat(req);
    }

    const contentType = res.headers.get("content-type") || "";
    if (!res.ok) {
      let errText = `HTTP ${res.status}`;
      try {
        const body = (await res.json()) as ApiEnvelope<unknown>;
        if (body && body.error) errText = body.error;
      } catch {
        // 保留 HTTP 状态错误
      }
      throw new Error(errText);
    }
    if (!contentType.includes("text/event-stream") || !res.body) {
      // 200 但非 SSE 时先尝试按 JSON 包络解析，避免重复发起第二次请求
      let body: ApiEnvelope<ChatResponse> | null = null;
      try {
        body = (await res.json()) as ApiEnvelope<ChatResponse>;
      } catch {
        body = null;
      }
      if (body && body.ok && body.data) {
        return body.data;
      }
      throw new Error(body && body.error ? body.error : "服务端未返回有效的流式或 JSON 响应");
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let finalResult: ChatResponse | null = null;
    let streamError: string | null = null;

    const consumeFrame = (frame: string): void => {
      const parsed = parseSseBlock(frame);
      if (!parsed) return;
      let payload: unknown;
      try {
        payload = JSON.parse(parsed.data);
      } catch {
        return;
      }
      if (!payload || typeof payload !== "object") return;
      if (parsed.event === "step") {
        const step = payload as Partial<TraceStep>;
        if (typeof step.id === "string" && typeof step.label === "string") {
          onStep({
            id: step.id,
            label: step.label,
            status:
              step.status === "running" || step.status === "error" || step.status === "done"
                ? step.status
                : "done",
            detail: typeof step.detail === "string" ? step.detail : "",
            elapsed_ms: typeof step.elapsed_ms === "number" ? step.elapsed_ms : 0,
          });
        }
        return;
      }
      if (parsed.event === "done") {
        const env = payload as ApiEnvelope<ChatResponse>;
        if (env.ok && env.data) {
          finalResult = env.data;
        } else {
          streamError = env.error || "流式分析未返回结果";
        }
        return;
      }
      if (parsed.event === "error") {
        const env = payload as ApiEnvelope<unknown>;
        streamError = env.error || "流式分析失败";
      }
    };

    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let sepMatch = /\r?\n\r?\n/.exec(buffer);
        while (sepMatch) {
          const frame = buffer.slice(0, sepMatch.index);
          buffer = buffer.slice(sepMatch.index + sepMatch[0].length);
          consumeFrame(frame);
          sepMatch = /\r?\n\r?\n/.exec(buffer);
        }
      }
    } catch (err) {
      if (timedOut) {
        throw new Error(`流式分析超时（超过 ${Math.round(timeoutMs / 1000)} 秒），请稍后重试`);
      }
      if (externalSignal?.aborted) {
        throw new Error("分析已取消");
      }
      throw err instanceof Error ? err : new Error(String(err ?? "流式读取失败"));
    }

    buffer += decoder.decode();
    if (buffer.trim()) {
      consumeFrame(buffer);
    }

    if (streamError) {
      throw new Error(streamError);
    }
    if (!finalResult) {
      throw new Error("流式连接提前结束，未收到最终报告（可能因网络波动、服务重启或模型等待超时，请重试）");
    }
    return finalResult;
  } finally {
    cleanup();
  }
}

export async function parseScreenshotConfig(
  imageDataUrl: string,
  target: ShotTarget = "auto",
): Promise<ParsedShotConfig> {
  return privatePostJson<ParsedShotConfig>("/api/llm/parse-screenshot", {
    image: imageDataUrl,
    target,
  });
}

export async function getKronosEval(params?: {
  scope?: KronosEvalScope;
  date?: string;
  refresh?: boolean;
}): Promise<KronosEvalReport> {
  const qs = new URLSearchParams();
  if (params?.scope) qs.set("scope", params.scope);
  if (params?.date) qs.set("date", params.date);
  qs.set("refresh", params?.refresh ? "1" : "0");
  const query = qs.toString();
  return privateGetJson<KronosEvalReport>(`/api/kronos/eval${query ? `?${query}` : ""}`);
}

export async function reconcileKronosEval(): Promise<KronosEvalReport> {
  return privatePostJson<KronosEvalReport>("/api/kronos/eval/reconcile", {});
}

export async function getDeliverySlips(): Promise<DeliverySlipsResponse> {
  return privateGetJson<DeliverySlipsResponse>("/api/delivery/slips");
}

export async function importDeliverySlips(
  payload: DeliveryImportRequest,
): Promise<DeliveryImportResponse> {
  return privatePostJson<DeliveryImportResponse>("/api/delivery/import", payload);
}

export async function deleteDeliverySlip(slipId: string): Promise<DeliveryDeleteResponse> {
  return privatePostJson<DeliveryDeleteResponse>("/api/delivery/delete", { slip_id: slipId });
}

export async function analyzeDeliveryEpisode(episodeId: string): Promise<DeliveryAnalyzeResponse> {
  return privatePostJson<DeliveryAnalyzeResponse>("/api/delivery/analyze", {
    episode_id: episodeId,
  });
}
