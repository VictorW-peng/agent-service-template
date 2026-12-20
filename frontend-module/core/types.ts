import type { ReactElement } from "react";

export type Status = "accepted" | "running" | "stopping" | "completed" | "failed" | "stopped" | "interrupted";
export interface ToolCall {
  invocation_id?: string;
  initiator?: "business" | "model";
  reply_id?: string | null;
  tool_call_id: string;
  name: string;
  source: string;
  status: string;
  output: unknown;
}
export function toolKey(tool: Partial<ToolCall>) {
  return JSON.stringify(tool.invocation_id ? [tool.invocation_id] : [tool.reply_id, tool.tool_call_id]);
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
  tools: ToolCall[];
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

export type ToolRenderer = (result: Readonly<Pick<ToolCall, "initiator" | "source" | "name" | "status" | "output">>) => ReactElement | null;
export interface ChatTransportConfig {
  baseUrl?: string;
  getAuthHeaders?: () => Record<string, string> | Promise<Record<string, string>>;
  credentials?: RequestCredentials;
}
export interface ChatOptions extends ChatTransportConfig {
  home?: string;
  renderers?: readonly ToolRenderer[];
}
