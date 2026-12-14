export interface AppInfo {
  name: string;
  welcome: string;
  suggestions: string[];
  tools: { name: string; description: string }[];
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const result = await fetch("/api/" + url, init);
  if (!result.ok) {
    const body = await result.json().catch(() => ({}));
    throw new ApiError(
      result.status,
      typeof body.detail === "string" ? body.detail : "请求失败（HTTP " + result.status + "）",
    );
  }
  return result.status === 204 ? (undefined as T) : result.json();
}

export function startRun(input: string, session_id?: string, context?: object) {
  return request<{ session_id: string; run_id: string }>("runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input, session_id, context }),
  });
}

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
  base_run_id: string | null;
  retry_of_run_id: string | null;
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
export const sessionUrl = (id: string) => "sessions/" + encodeURIComponent(id);
export const runUrl = (id: string) => "runs/" + encodeURIComponent(id);
