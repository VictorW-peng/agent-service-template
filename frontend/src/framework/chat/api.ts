import { request } from "../api";
import type { Run, Session, SessionSummary } from "./types";

export function startRun(input: string, session_id?: string, context?: object) {
  return request<{ session_id: string; run_id: string }>("runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input, session_id, context }),
  });
}

const sessionUrl = (id: string) => "sessions/" + encodeURIComponent(id);
const runUrl = (id: string) => "runs/" + encodeURIComponent(id);

export const listSessions = () => request<SessionSummary[]>("sessions");
export const deleteSession = (sid: string) => request<void>(sessionUrl(sid), { method: "DELETE" });
export const getSession = (sid: string, signal: AbortSignal) => request<Session>(sessionUrl(sid), { signal });
export const subscribe = (sid: string, cursor: string) =>
  new EventSource("/api/" + sessionUrl(sid) + "/events?after=" + encodeURIComponent(cursor) + "&live=1");
export const getRun = (rid: string, signal: AbortSignal) => request<Run>(runUrl(rid), { signal });
export const controlRun = (rid: string, action: "retry" | "stop") =>
  request<{ run_id: string }>(runUrl(rid) + "/" + action, { method: "POST" });
