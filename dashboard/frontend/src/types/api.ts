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
  openStock?(code: string, name?: string): void;
}

export type KronosEvalScope = "all" | "market" | "holdings";

export type KronosEvalRecordStatus = "settled" | "intraday" | "pending";

export type KronosTrustLevel = "cold_start" | "normal" | "low_confidence";

export interface KronosCalibrationProfile {
  active: boolean;
  settled_count: number;
  bias_correction_pct: number;
  band_scale: number;
  trust_score: number;
  trust_level: KronosTrustLevel;
  direction_hit_rate_pct: number | null;
  in_band_rate_pct: number | null;
  mae_return_pct: number | null;
  note: string;
}

export interface KronosEvalSummary {
  total: number;
  settled_count: number;
  intraday_count: number;
  pending_count: number;
  direction_hit_rate_pct: number | null;
  in_band_rate_pct: number | null;
  mae_return_pct: number | null;
  bias_return_pct: number | null;
  calibrated_mae_return_pct?: number | null;
}

export interface KronosEvalRecord {
  target_date: string;
  pred_date: string;
  thscode: string;
  name: string;
  scope: "market" | "holdings" | "stock";
  model: string;
  engine: string;
  base_close: number | null;
  pred_close: number | null;
  raw_pred_close?: number | null;
  raw_pred_return_pct?: number | null;
  calibrated_pred_close?: number | null;
  calibrated_pred_return_pct?: number | null;
  pred_open?: number | null;
  pred_high: number | null;
  pred_low: number | null;
  pred_upper: number | null;
  pred_lower: number | null;
  pred_return_pct: number | null;
  actual_close: number | null;
  actual_return_pct: number | null;
  price_diff: number | null;
  return_diff_pct: number | null;
  abs_error_pct: number | null;
  direction_hit: boolean | null;
  in_band: boolean | null;
  status: KronosEvalRecordStatus;
  price_source: string;
  recorded_at: string;
  settled_at: string | null;
}

export interface KronosEvalDateBucket extends KronosEvalSummary {
  target_date: string;
  intraday_summary: KronosEvalSummary;
}

export interface KronosEvalCalibrationMap {
  all: KronosCalibrationProfile;
  market: KronosCalibrationProfile;
  holdings: KronosCalibrationProfile;
}

export interface KronosEvalReport {
  summary: KronosEvalSummary;
  intraday_summary: KronosEvalSummary;
  by_date: KronosEvalDateBucket[];
  by_scope: Record<string, KronosEvalSummary>;
  records: KronosEvalRecord[];
  available_dates: string[];
  updated_at: string;
  calibration?: KronosEvalCalibrationMap;
}

export type DeliverySide = "buy" | "sell";

export type DeliveryEpisodeStatus = "closed" | "open";

export interface DeliverySlip {
  slip_id: string;
  date: string;
  thscode: string;
  name: string;
  side: DeliverySide;
  shares: number;
  price: number;
  fees: number;
  note: string;
  source: string;
}

export interface DeliverySlipInput {
  date: string;
  thscode: string;
  name?: string;
  side: DeliverySide;
  shares: number;
  price: number;
  fees?: number;
  note?: string;
}

export interface DeliveryEpisodeTrade {
  slip_id: string;
  date: string;
  side: DeliverySide;
  shares: number;
  price: number;
  fees: number;
  note: string;
}

export interface DeliveryEpisode {
  episode_id: string;
  thscode: string;
  name: string;
  buy_date: string;
  sell_date: string | null;
  holding_days: number;
  shares: number;
  avg_buy_price: number;
  avg_sell_price: number | null;
  fees: number;
  realized_pnl: number | null;
  return_pct: number | null;
  status: DeliveryEpisodeStatus;
  trades?: DeliveryEpisodeTrade[];
}

export interface DeliverySummary {
  total_episodes: number;
  closed_count: number;
  open_count: number;
  win_count: number;
  loss_count: number;
  win_rate_pct: number | null;
  avg_return_pct: number | null;
  avg_holding_days: number | null;
  total_realized_pnl: number;
}

export interface DeliveryImportResult {
  added: number;
  skipped: number;
  total: number;
  invalid: number;
}

export interface DeliverySlipsResponse {
  slips: DeliverySlip[];
  episodes: DeliveryEpisode[];
  summary: DeliverySummary;
}

export interface DeliveryImportRequest {
  csv_text?: string;
  csv_base64?: string;
  records?: DeliverySlipInput[];
}

export interface DeliveryImportResponse extends DeliverySlipsResponse {
  import_result: DeliveryImportResult;
}

export interface DeliveryDeleteResponse extends DeliverySlipsResponse {
  deleted: boolean;
}

export interface DeliveryNewsItem {
  date: string;
  title: string;
  summary: string;
  source: string;
  url: string;
  is_fallback?: boolean;
  note?: string;
}

export interface DeliveryEpisodeContext {
  episode: Partial<DeliveryEpisode>;
  window: {
    start_date: string;
    end_date: string;
    news_start_date: string;
    news_end_date: string;
  };
  buy_day_close: number | null;
  sell_day_close: number | null;
  current_close: number | null;
  open_unrealized_pct: number | null;
  mfe_pct: number | null;
  mfe_date: string | null;
  mae_pct: number | null;
  mae_date: string | null;
  post_sell_5d_pct: number | null;
  post_sell_ref_date: string | null;
  post_sell_bars_count: number;
  post_sell_label: string | null;
  benchmark_return_pct: number | null;
  alpha_pct: number | null;
  period_bars_count: number;
  period_volume_avg: number | null;
  matched_news: DeliveryNewsItem[];
  fallback_recent_news: DeliveryNewsItem[];
  news_window_note: string;
}

export interface DeliveryAnalysisResult {
  reply: string;
  mode: "llm" | "fallback";
  model: string;
  reasoning: string;
  elapsed_ms: number;
  fallback_reason: string | null;
}

export interface DeliveryAnalyzeResponse {
  episode: DeliveryEpisode;
  context: DeliveryEpisodeContext;
  analysis: DeliveryAnalysisResult;
}
