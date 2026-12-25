import type {
  ApiEnvelope,
  ChatRequest,
  ChatResponse,
  LlmConfig,
  LlmConfigPatch,
  LlmTestResult,
  ParsedShotConfig,
  ShotTarget,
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

export async function parseScreenshotConfig(
  imageDataUrl: string,
  target: ShotTarget = "auto",
): Promise<ParsedShotConfig> {
  return privatePostJson<ParsedShotConfig>("/api/llm/parse-screenshot", {
    image: imageDataUrl,
    target,
  });
}
