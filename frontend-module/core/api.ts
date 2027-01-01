import type { ThinkingPage } from "./thinking";
import { ApiError, createTransport, isAccessError, type Subscription } from "./transport";
import type { OutputTypeInfo, Run, Session, SessionSummary } from "./types";

export class CitationOriginalError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code?: string,
  ) {
    super(message);
    this.name = "CitationOriginalError";
  }
}

function isSafeOriginalUrl(value: unknown): value is string {
  if (typeof value !== "string" || !value.trim()) return false;
  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

export interface AppInfo {
  viewer_key: string;
  model_configured: boolean;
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

export function chatApi(transport: Transport, app: AppInfo, signal: AbortSignal, reset: (reason: string, error?: ApiError) => void) {
  const listeners = new Set<() => void>();
  let model = app.model_configured;
  function updateModel(next: boolean) {
    if (next === model) return;
    model = next;
    listeners.forEach(notify => notify());
  }
  function modelNotice() {
    if (model === true) return "";
    return model === false ? "模型尚未配置，暂时无法发送" : "模型配置状态未核实，暂时无法发送";
  }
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

  function close(reason: string, error?: ApiError) {
    if (!signal.aborted) reset(reason, error);
  }

  function denied(error: ApiError) {
    close(error.message, error);
  }

  async function authorized<T>(url: string, init?: RequestInit) {
    const requestSignal = init?.signal ? AbortSignal.any([signal, init.signal]) : signal;
    try {
      return await transport.request<T>(url, {
        ...init,
        headers: { ...init?.headers, "X-Chat-Viewer": app.viewer_key },
        signal: requestSignal,
      });
    } catch (e) {
      // A superseded check or disconnected session cannot invalidate the active viewer.
      requestSignal.throwIfAborted();
      if (e instanceof ApiError && isAccessError(e)) denied(e);
      if (e instanceof ApiError && e.status === 503 && e.code === "model_not_configured") updateModel(false);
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

  async function verify(checkSignal?: AbortSignal) {
    const next = await authorized<AppInfo>("app", { signal: checkSignal });
    signal.throwIfAborted();
    checkSignal?.throwIfAborted();
    if (next.viewer_key !== app.viewer_key) close("身份已变更，请重新打开助手。");
    signal.throwIfAborted();
    updateModel(next.model_configured);
  }

  async function openCitationOriginal(rid: string, citationNumber: number): Promise<string> {
    const path = runUrl(rid) + "/citations/" + encodeURIComponent(String(citationNumber)) + "/original";
    let result: { url?: unknown };
    try {
      result = await transport.request<{ url?: unknown }>(path, {
        method: "GET",
        headers: { "X-Chat-Viewer": app.viewer_key },
        signal,
      });
    } catch (e) {
      if (signal.aborted) throw e;
      if (e instanceof ApiError) {
        if (e.status === 401 || e.code === "viewer_changed") {
          denied(e);
          throw e;
        }
        if (e.status === 404) {
          throw new CitationOriginalError(404, "当前文档未配置原文入口或原文不可用。", e.code);
        }
        if (e.status === 403 || e.status === 503) {
          // Two-stage verification: confirm assistant admission & viewer identity before treating as local denial.
          await verify();
          if (e.status === 403) {
            throw new CitationOriginalError(403, "暂无该篇文档的原文访问权限，您仍可继续当前对话。", e.code);
          }
          throw new CitationOriginalError(503, "文档权限核验服务暂时不可用，请稍后再试。", e.code);
        }
        throw new CitationOriginalError(e.status, e.message || "无法打开原文，请稍后再试。", e.code);
      }
      throw new CitationOriginalError(0, "网络异常，暂时无法打开原文。");
    } finally {
      while (pending) await pending;
    }
    signal.throwIfAborted();
    if (!isSafeOriginalUrl(result?.url)) {
      throw new CitationOriginalError(200, "原文链接无效，无法打开。", "invalid_url");
    }
    return result.url;
  }

  return {
    app, signal, verify, close, pause, resume, modelNotice,
    subscribeModel(notify: () => void) {
      listeners.add(notify);
      return () => { listeners.delete(notify); };
    },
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
      if (modelNotice()) return Promise.reject(new Error(modelNotice()));
      const payload: Record<string, unknown> = { input };
      if (session_id !== undefined) payload.session_id = session_id;
      if (context !== undefined) payload.context = context;
      if (output_type) payload.output_type = output_type;
      return send<{ session_id: string; run_id: string }>("runs", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
    },
    getThinking(rid: string, reply: string, index: number, after: number, through: number, signal: AbortSignal) {
      return send<ThinkingPage>(runUrl(rid) + "/thinking/" + encodeURIComponent(reply) + "/" + index
        + "?after=" + after + "&through=" + through, { signal, cache: "no-store" });
    },
    listSessions: () => send<SessionSummary[]>("sessions"),
    deleteSession: (sid: string) => send<void>(sessionUrl(sid), { method: "DELETE" }),
    getSession: (sid: string, signal: AbortSignal) => send<Session>(sessionUrl(sid), { signal }),
    getRun: (rid: string, signal: AbortSignal) => send<Run>(runUrl(rid), { signal }),
    controlRun(rid: string, action: "retry" | "stop") {
      if (action === "retry" && modelNotice()) return Promise.reject(new Error(modelNotice()));
      return send<{ run_id: string }>(runUrl(rid) + "/" + action, { method: "POST" });
    },
    openCitationOriginal,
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
