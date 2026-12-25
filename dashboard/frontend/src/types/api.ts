export interface PositionItem {
  thscode: string;
  name: string;
  shares: number;
  cost: number;
  note?: string;
  updatedAt?: number;
}

export interface RiskPlanEntry {
  defense: number;
  updatedAt?: number;
}

export interface LlmConfig {
  base_url: string;
  model: string;
  vision_model: string;
  timeout_sec: number;
  has_api_key: boolean;
  api_key_masked: string;
}

export interface LlmConfigPatch {
  base_url?: string;
  model?: string;
  vision_model?: string;
  api_key?: string;
  clear_api_key?: boolean;
  timeout_sec?: number;
}

export interface LlmTestResult {
  ok: boolean;
  models: string[];
  latency_ms: number;
  error: string | null;
}

export type ChatRole = "user" | "assistant";

export interface ChatMessage {
  role: ChatRole;
  content: string;
}

export interface ChatRequest {
  messages: ChatMessage[];
  current_code?: string;
  client_positions?: PositionItem[];
  client_watchlist?: string[];
  risk_plans?: Record<string, RiskPlanEntry | number>;
}

export type TraceStepStatus = "running" | "done" | "error";

export interface TraceStep {
  id: string;
  label: string;
  status: TraceStepStatus;
  detail: string;
  elapsed_ms: number;
}

export interface ChatResponse {
  reply: string;
  mode: "llm" | "fallback";
  model: string;
  elapsed_ms: number;
  fallback_reason?: string;
  reasoning?: string;
  trace?: TraceStep[];
  stats_snapshot?: Record<string, unknown>;
}

export interface ParsedShotPosition {
  thscode: string;
  name: string;
  shares: number;
  cost: number;
  defense: number | null;
  note?: string;
}

export interface ParsedShotSettings {
  initial_cash: number | null;
  auto_refresh_sec: number | null;
  theme: "auto" | "lacquer" | "obsidian" | "cyberpunk" | null;
  defense_plans: Record<string, number>;
}

export interface ParsedShotConfig {
  detected_type: "positions" | "watchlist" | "settings" | "mixed";
  positions: ParsedShotPosition[];
  watchlist: string[];
  settings: ParsedShotSettings;
  notes: string;
  model?: string;
  elapsed_ms?: number;
}

export type ShotTarget = "auto" | "positions" | "watchlist" | "settings";

export interface ApiEnvelope<T> {
  ok: boolean;
  data: T | null;
  error: string | null;
  fetched_at?: string;
}

export interface DashboardBridge {
  isReviewMode(): boolean;
  getCurrentCode(): string;
  getPositions(): PositionItem[];
  getWatchlist(): string[];
  getRiskPlans(): Record<string, RiskPlanEntry | number>;
  mergePositions(items: ParsedShotPosition[]): number;
  mergeWatchlist(codes: string[]): number;
  applySettings(settings: ParsedShotSettings): string[];
  openAlertSettings(): void;
}
