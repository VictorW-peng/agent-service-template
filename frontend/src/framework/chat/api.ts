import { ApiError, request, type AppInfo } from "../api";
import type { Run, Session, SessionSummary } from "./types";

const sessionUrl = (id: string) => "sessions/" + encodeURIComponent(id);
const runUrl = (id: string) => "runs/" + encodeURIComponent(id);

export function chatApi(app: AppInfo, signal: AbortSignal, reset: (reason: string) => void) {
  // All requests and painters for this viewer share one pause across overlapping checks.
  let pending: Promise<void> | undefined;
  let release: () => void;
  function pause() {
    pending ??= new Promise<void>(resolve => { release = resolve; });
  }
  function resume() {
    if (!pending) return;
    pending = undefined;
    release();
  }
  signal.addEventListener("abort", resume, { once: true });

  function close(reason: string) {
    if (!signal.aborted) reset(reason);
  }

  async function authorized<T>(url: string, init?: RequestInit) {
    const response = request<T>(url, {
      ...init,
      headers: { ...init?.headers, "X-Chat-Viewer": app.viewer_key },
      signal: init?.signal ? AbortSignal.any([signal, init.signal]) : signal,
    });
    try {
      const result = await response;
      signal.throwIfAborted();
      return result;
    } catch (e) {
      if (e instanceof ApiError) {
        if (e.code === "viewer_changed") close("身份已变更，请重新打开助手。");
        else if (e.status === 401 || e.code === "access_denied" || e.code === "access_unavailable") close(e.message);
      }
      throw e;
    }
  }

  async function send<T>(url: string, init?: RequestInit) {
    try {
      return await authorized<T>(url, init);
    } finally {
      while (pending) await pending;
      signal.throwIfAborted();
    }
  }

  async function verify() {
    const next = await authorized<AppInfo>("app");
    if (next.viewer_key !== app.viewer_key) close("身份已变更，请重新打开助手。");
    signal.throwIfAborted();
  }

  return {
    app, signal, verify, close, pause, resume,
    get pending() { return pending; },
    startRun(input: string, session_id?: string, context?: object) {
      return send<{ session_id: string; run_id: string }>("runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input, session_id, context }),
      });
    },
    listSessions: () => send<SessionSummary[]>("sessions"),
    deleteSession: (sid: string) => send<void>(sessionUrl(sid), { method: "DELETE" }),
    getSession: (sid: string, signal: AbortSignal) => send<Session>(sessionUrl(sid), { signal }),
    getRun: (rid: string, signal: AbortSignal) => send<Run>(runUrl(rid), { signal }),
    controlRun: (rid: string, action: "retry" | "stop") =>
      send<{ run_id: string }>(runUrl(rid) + "/" + action, { method: "POST" }),
  };
}

export const subscribe = (sid: string, cursor: string) =>
  new EventSource("/api/" + sessionUrl(sid) + "/events?after=" + encodeURIComponent(cursor) + "&live=1");
