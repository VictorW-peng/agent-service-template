import { createLocalPreview } from "./localPreview";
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
  local_thinking_preview?: boolean;
  thinking_preference_key?: string;
  thinking_control?: { supported: boolean; default_enabled: boolean | null };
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
  const preview = createLocalPreview(signal, app.local_thinking_preview === true);
  const control = app.thinking_control;
  const preferenceKey = "agent-chat-thinking:" + (app.thinking_preference_key ?? app.viewer_key);
  let thinking = control?.supported ? control.default_enabled : null;
  if (control?.supported) {
    try {
      const saved = localStorage.getItem(preferenceKey);
      if (saved === "true" || saved === "false") thinking = saved === "true";
    } catch {
      // Restricted storage falls back to this viewer's in-memory choice.
    }
  }
  const listeners = new Set<() => void>();
  const thinkingChoice = {
    read: () => thinking,
    localPreview: () => app.local_thinking_preview === true && thinking === true,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    toggle() {
      if (!control?.supported || signal.aborted) return;
      thinking = !thinking;
      try {
        localStorage.setItem(preferenceKey, String(thinking));
      } catch {
        // The in-memory choice still applies to subsequent conversations.
      }
      listeners.forEach(listener => listener());
    },
  };

  // All requests and painters for this viewer share one pause across overlapping checks.
  let pending: Promise<void> | undefined;
  let release: () => void;
  function pause() {
    preview.verify(true);
    pending ??= new Promise<void>(resolve => { release = resolve; });
  }
  function resume() {
    if (!pending) return;
    pending = undefined;
    preview.verify(false);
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
    app, signal, verify, close, pause, resume, thinkingChoice, preview,
    get pending() { return pending; },
    subscribe(sid: string, cursor: string, handlers: Pick<Subscription, "signal" | "onEvent" | "onError">) {
      transport.subscribe(sessionUrl(sid) + "/events?after=" + encodeURIComponent(cursor) + "&live=1", {
        ...handlers,
        headers: { "X-Chat-Viewer": app.viewer_key, ...preview.headers() },
        lastEventId: cursor,
        signal: AbortSignal.any([signal, handlers.signal]),
        onAuthError: denied,
      });
    },
    async startRun(input: string, session_id?: string, context?: object, output_type?: string) {
      const payload: Record<string, unknown> = { input };
      if (typeof thinking === "boolean") payload.thinking_enabled = thinking;
      if (session_id !== undefined) payload.session_id = session_id;
      if (context !== undefined) payload.context = context;
      if (output_type) payload.output_type = output_type;
      const page = thinking && preview.enabled() ? await preview.forSubmission(!!session_id) : "";
      return preview.submit(page, () => send<{ session_id: string; run_id: string }>("runs", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(page && { "X-Local-Preview": page }) },
        body: JSON.stringify(payload),
      }));
    },
    listSessions: () => send<SessionSummary[]>("sessions"),
    deleteSession: (sid: string) => send<void>(sessionUrl(sid), { method: "DELETE" }),
    getSession: (sid: string, signal: AbortSignal) => send<Session>(sessionUrl(sid), { signal }),
    getRun: (rid: string, signal: AbortSignal) => send<Run>(runUrl(rid), { signal }),
    async controlRun(rid: string, action: "retry" | "stop") {
      const page = action === "retry" && thinking && preview.enabled() ? await preview.forSubmission(true) : "";
      return preview.submit(page, () => send<{ run_id: string }>(runUrl(rid) + "/" + action, {
        method: "POST",
        ...(action === "retry" && typeof thinking === "boolean" ? {
          headers: { "Content-Type": "application/json", ...(page && { "X-Local-Preview": page }) },
          body: JSON.stringify({ thinking_enabled: thinking }),
        } : {}),
      }), action === "retry" ? rid : undefined);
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
