import type { ChatTransportConfig } from "./types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code?: string,
  ) {
    super(message);
  }
}

interface SseFrame {
  type: string;
  data: string;
  lastEventId: string;
}

export interface Subscription {
  headers?: Record<string, string>;
  lastEventId?: string;
  signal: AbortSignal;
  onEvent: (frame: SseFrame) => void;
  onAuthError: (error: ApiError) => void;
  onError: (error: unknown) => void;
}

async function readEvents(body: ReadableStream<Uint8Array>, options: Subscription) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const { signal, onEvent } = options;
  let lastEventId = options.lastEventId ?? "";
  let type = "";
  let data: string[] = [];
  function line(text: string) {
    if (!text) {
      if (data.length) onEvent({ type: type || "message", data: data.join("\n"), lastEventId });
      type = "";
      data = [];
      return;
    }
    const colon = text.indexOf(":");
    const field = colon === -1 ? text : text.slice(0, colon);
    const value = colon === -1 ? "" : text.slice(colon + 1).replace(/^ /, "");
    if (field === "event") type = value;
    if (field === "data") data.push(value);
    if (field === "id" && !value.includes("\0")) lastEventId = value;
  }

  // UTF-8 characters and CRLF pairs may both span chunks. A final partial event is discarded.
  let partial = "";
  let afterCR = false;
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (signal.aborted) return;
      if (done) throw new Error("事件流已断开。");
      const chunk = decoder.decode(value, { stream: true });
      if (!chunk) continue;
      let start = afterCR && chunk.startsWith("\n") ? 1 : 0;
      for (let i = start; i < chunk.length; i++) {
        if (chunk[i] !== "\r" && chunk[i] !== "\n") continue;
        line(partial + chunk.slice(start, i));
        if (signal.aborted) return;
        partial = "";
        if (chunk[i] === "\r" && chunk[i + 1] === "\n") i++;
        start = i + 1;
      }
      afterCR = chunk.endsWith("\r");
      partial += chunk.slice(start);
    }
  } finally {
    reader.releaseLock();
  }
}

export function isAccessError(error: ApiError) {
  return error.status === 401 || error.code === "viewer_changed" ||
    error.code === "access_denied" || error.code === "access_unavailable";
}

export function createTransport({ baseUrl = "/api", credentials = "same-origin", getAuthHeaders }: ChatTransportConfig = {}) {
  const base = baseUrl.replace(/\/+$/, "");
  async function send(path: string, init: RequestInit) {
    const headers = new Headers(await getAuthHeaders?.());
    new Headers(init.headers).forEach((value, key) => headers.set(key, value));
    init.signal?.throwIfAborted();
    const url = base + "/" + path.replace(/^\/+/, "");
    if (headers.has("X-Local-Preview")) {
      if (new URL(url, location.href).origin !== location.origin) headers.delete("X-Local-Preview");
      else init = { ...init, redirect: "error", cache: "no-store" };
    }
    const result = await fetch(url, { ...init, headers, credentials });
    if (!result.ok) {
      const body = await result.json().catch(() => null);
      throw new ApiError(
        result.status,
        typeof body?.detail === "string" ? body.detail : "请求失败（HTTP " + result.status + "）",
        body?.code,
      );
    }
    return result;
  }

  async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const result = await send(path, init);
    return result.status === 204 ? (undefined as T) : result.json();
  }

  async function stream(path: string, options: Subscription) {
    const headers = new Headers(options.headers);
    headers.set("Accept", "text/event-stream");
    if (options.lastEventId) headers.set("Last-Event-ID", options.lastEventId);
    const response = await send(path, { method: "GET", headers, signal: options.signal });
    if (!response.body || response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() !== "text/event-stream")
      throw new Error("无法读取事件流。");
    await readEvents(response.body, options);
  }

  function subscribe(path: string, options: Subscription) {
    void stream(path, options).catch(error => {
      if (options.signal.aborted) return;
      if (error instanceof ApiError && (isAccessError(error) || error.status === 403 || error.status === 409)) options.onAuthError(error);
      else options.onError(error);
    });
  }
  return { request, subscribe };
}

export function previewKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), b => b.toString(16).padStart(2, "0")).join("");
}
