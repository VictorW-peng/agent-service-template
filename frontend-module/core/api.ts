import { ApiError, createTransport, isAccessError, type Subscription } from "./transport";
import type { OutputTypeInfo, Run, Session, SessionSummary } from "./types";

export interface AppInfo {
  viewer_key: string;
  name: string;
  welcome: string;
  suggestions: string[];
  tools: { name: string; description: string }[];
  output_types?: OutputTypeInfo[];
}

export interface Health {
  status: string;
  app: string;
  version: string;
  model_configured: boolean;
  template_version: string;
}

type Transport = ReturnType<typeof createTransport>;
export const getAppInfo = (signal: AbortSignal, transport = createTransport()) => transport.request<AppInfo>("app", { signal });
export const getHealth = (transport = createTransport()) => transport.request<Health>("health");

const sessionUrl = (id: string) => "sessions/" + encodeURIComponent(id);
const runUrl = (id: string) => "runs/" + encodeURIComponent(id);

export function chatApi(transport: Transport, app: AppInfo, signal: AbortSignal, reset: (reason: string) => void) {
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

  function denied(error: ApiError) {
    close(error.code === "viewer_changed" ? "身份已变更，请重新打开助手。" : error.message);
  }

  async function authorized<T>(url: string, init?: RequestInit) {
    const response = transport.request<T>(url, {
      ...init,
      headers: { ...init?.headers, "X-Chat-Viewer": app.viewer_key },
      signal: init?.signal ? AbortSignal.any([signal, init.signal]) : signal,
    });
    try {
      const result = await response;
      signal.throwIfAborted();
      return result;
    } catch (e) {
      if (e instanceof ApiError && isAccessError(e)) denied(e);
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
    subscribe(sid: string, cursor: string, handlers: Pick<Subscription, "signal" | "onEvent" | "onError">) {
      transport.subscribe(sessionUrl(sid) + "/events?after=" + encodeURIComponent(cursor) + "&live=1", {
        ...handlers,
        headers: { "X-Chat-Viewer": app.viewer_key },
        lastEventId: cursor,
        signal: AbortSignal.any([signal, handlers.signal]),
        onAuthError: denied,
      });
    },
    startRun(input: string, session_id?: string, context?: object, output_type?: string) {
      const payload: Record<string, unknown> = { input };
      if (session_id !== undefined) payload.session_id = session_id;
      if (context !== undefined) payload.context = context;
      if (output_type) payload.output_type = output_type;
      return send<{ session_id: string; run_id: string }>("runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },
    listSessions: () => send<SessionSummary[]>("sessions"),
    deleteSession: (sid: string) => send<void>(sessionUrl(sid), { method: "DELETE" }),
    getSession: (sid: string, signal: AbortSignal) => send<Session>(sessionUrl(sid), { signal }),
    getRun: (rid: string, signal: AbortSignal) => send<Run>(runUrl(rid), { signal }),
    controlRun: (rid: string, action: "retry" | "stop") =>
      send<{ run_id: string }>(runUrl(rid) + "/" + action, { method: "POST" }),
    decideConfirmation: (rid: string, cid: string, decision: "approve" | "reject") =>
      send<{ run_id: string; confirmation_id: string; decision: "approve" | "reject"; resolved_at: string }>(
        runUrl(rid) + "/confirmations/" + encodeURIComponent(cid),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ decision }),
        },
      ),
  };
}
