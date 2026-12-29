import type { ReactElement } from "react";

export type ThemeMode = "light" | "dark" | "auto" | "inherit";
export type WidgetLayout = "floating" | "drawer";

export type Status =
  | "accepted"
  | "running"
  | "stopping"
  | "completed"
  | "failed"
  | "stopped"
  | "interrupted";

export type ToolOutputStatus =
  | "available"
  | "hidden"
  | "truncated"
  | "too_large"
  | "conversion_failed"
  | null;

export interface OutputTypeInfo {
  name: string;
  description: string;
}

export interface ToolCall {
  progress?: { seq: number; text: string }[];
  start_seq?: number;
  invocation_id?: string | null;
  initiator?: "business" | "model" | null;
  reply_id?: string | null;
  tool_call_id: string;
  name: string;
  source: string;
  status: string;
  output: unknown;
  output_status?: ToolOutputStatus;
}

export interface ThinkingBlock {
  body_status?: "available" | "status_only" | "expired";
  through?: number;
  expires_at?: number;
  remaining_ms?: number;
  /** Local performance.now() deadline, never sent to the server. */
  deadline?: number;
  windowed?: boolean;
  kind?: "reasoning" | "outline";
  start_seq: number;
  status: "active" | "finished" | "interrupted";
  reply_id: string;
  block_index: number;
  text: string;
  duration_ms?: number | null;
}

export function toolKey(tool: Partial<ToolCall>) {
  return JSON.stringify(tool.invocation_id ? [tool.invocation_id] : [tool.reply_id, tool.tool_call_id]);
}

export interface Citation {
  number: number;
  library: string;
  document_id: string;
  chunk_id: string;
  title: string;
  version?: string | null;
  location?: Readonly<Record<string, string | number>> | null;
  paths: readonly string[];
}

export interface PendingConfirmation {
  start_seq?: number;
  confirmation_id: string;
  action: string;
  target: string;
  parameters: Record<string, unknown>;
  impact: string;
  requested_at: string;
  expires_at: string;
}

export type ConfirmationResolution = "approved" | "rejected" | "expired" | "invalidated";
export type ConfirmationExecution = "pending" | "not_sent" | "completed" | "rejected" | "failed" | "unknown";

export interface ConfirmationRecord extends PendingConfirmation {
  resolution: ConfirmationResolution;
  resolved_at: string | null;
  reason: string | null;
  execution: ConfirmationExecution;
  executed_at: string | null;
  result_summary: string | null;
}

export interface Run {
  session_id: string;
  run_id: string;
  input: string;
  answer: string;
  status: Status;
  error: string | null;
  error_code?: string | null;
  base_run_id: string | null;
  retry_of_run_id: string | null;
  original_run_id: string;
  output_type?: string | null;
  structured_output?: Record<string, unknown> | null;
  citations?: Citation[];
  pending_confirmation?: PendingConfirmation | null;
  confirmations?: ConfirmationRecord[];
  thinking?: ThinkingBlock[];
  tools: ToolCall[];
}

export interface TurnBranchGroup {
  original_run_id: string;
  attempts: readonly Run[];
  selectedIndex: number;
  selectedRun: Run;
}

export interface SessionSummary {
  session_id: string;
  title: string;
  updated_at: string;
  active_run_id: string | null;
}

export interface Session extends SessionSummary {
  runs: Run[];
  cursor: string;
  context_head_run_id: string | null;
}

export type ToolRenderer = (
  result: Readonly<Pick<ToolCall, "initiator" | "source" | "name" | "status" | "output" | "output_status">>,
) => ReactElement | null;

export interface OutputRenderContext {
  readonly output_type: string;
  readonly output: Record<string, unknown>;
  readonly citations: readonly Citation[];
  readonly openOriginal: (citationNumber: number) => void;
}

export type OutputRenderer = (ctx: OutputRenderContext) => ReactElement | null;

export interface ChatTransportConfig {
  baseUrl?: string;
  getAuthHeaders?: () => Record<string, string> | Promise<Record<string, string>>;
  credentials?: RequestCredentials;
}

export interface ChatOptions extends ChatTransportConfig {
  home?: string;
  /** Ask the host to recheck the login after chat has discarded the current identity. */
  onIdentityInvalidated?: (reason: "unauthenticated" | "viewer_changed") => void;
  theme?: ThemeMode;
  debug?: boolean;
  renderers?: readonly ToolRenderer[];
  outputRenderers?: readonly OutputRenderer[];
}

export interface ChatBindingSelection {
  key: string;
  context?: object;
  contextLabel?: string;
  sessionId?: string;
  outputType?: string;
}
