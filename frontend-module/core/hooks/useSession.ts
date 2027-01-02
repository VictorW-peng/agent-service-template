import { clearThinking, onThinkingExpiry, restoreThinking } from "../thinking";
import { useContext, useEffect, useRef, useState, useEffectEvent } from "react";
import { ApiError } from "../transport";
import { Identity } from "../context";
import { createStream, events, pruneThinking, thinkingLeft } from "../stream";
import type { Session } from "../types";
import { createPainter } from "./paint";

export function useSession(
  sid: string | undefined,
  revision: number,
  changed: () => void,
  enabled = true,
) {
  const viewer = useContext(Identity)!.viewer!;
  const { getRun, getSession } = viewer;
  const notify = useEffectEvent(changed);
  const [paused, setPaused] = useState(false);
  const [session, setSession] = useState<Session>();
  const hasThinking = useEffectEvent(() => session?.runs.some(r =>
    r.thinking?.some(b => b.body_status === "available")));
  const expire = useRef<((now: number) => void) | undefined>(undefined);
  useEffect(() => {
    if (!session) return;
    const now = performance.now();
    let deadline = Infinity;
    for (const run of session.runs) {
      for (const block of run.thinking ?? []) {
        if (block.body_status === "available") {
          deadline = Math.min(deadline, now + thinkingLeft(block, now));
        }
      }
    }
    if (!Number.isFinite(deadline)) return;
    return onThinkingExpiry(deadline, () => {
      const at = performance.now();
      expire.current?.(at);
      // Clear the visible copy even while verification is holding back new frames.
      setSession(current => current && { ...current, runs: current.runs.map(run => pruneThinking(run, at)) });
    });
  }, [session]);
  const [error, setError] = useState("");
  const [deleted, setDeleted] = useState(false);
  const accepted = useRef<(id: string, outputType?: string | null) => void>(undefined);
  useEffect(() => {
    setError("");
    setDeleted(false);
    setPaused(false);
    if (!sid || !enabled) return;
    const sessionId = sid;
    let timer: number | undefined;
    let disconnect: () => void;
    let retryDelay = 1000;
    function retry() {
      reload(retryDelay);
      retryDelay = Math.min(30000, retryDelay * 2);
    }

    function missing() {
      disconnect();
      setSession(undefined);
      setDeleted(true);
      notify();
    }

    function reload(delay = 0) {
      disconnect();
      setSession(current => current && clearThinking(current));
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void connect(true), delay);
    }

    async function connect(reconnecting = false) {
      // A new signal invalidates even a previous connection to the same session.
      const controller = new AbortController();
      const { signal } = controller;
      disconnect = () => controller.abort();
      try {
        if (reconnecting) await viewer.verify(signal);
        if (signal.aborted) return;
        const requestedAt = performance.now();
        const snapshot = await getSession(sessionId, signal);
        if (signal.aborted) return;
        // Revocation restores only the authoritative answer captured before this subscription.
        const baseline = clearThinking(snapshot);
        await restoreThinking(viewer, snapshot, signal, requestedAt);
        if (signal.aborted) return;
        setSession(snapshot);
        setError("");
        const failure = snapshot.runs.at(-1)?.error_code;
        if (reconnecting && !snapshot.active_run_id &&
            (failure === "access_revoked" || failure === "access_unavailable")) {
          // A lost control frame must not start a new stream. A user action can.
          accepted.current = () => reload();
          return;
        }
        const stream = createStream(snapshot);
        const feed = new AbortController();
        const painter = createPainter(viewer, signal, stream.view, setSession);
        expire.current = stream.expire;
        accepted.current = (id, outputType) => {
          if (outputType && stream.seedOutputType(id, outputType)) {
            painter.flush();
          }
          if (!stream.follows(id)) reload();
        };
        let closed = false;
        function closeFeed() {
          closed = true;
          accepted.current = undefined;
          feed.abort();
        }
        disconnect = () => {
          expire.current = undefined;
          controller.abort();
          // A closed feed may already have been replaced by the final run.
          if (!closed) {
            closeFeed();
            setSession(clearThinking(viewer.pending ? stream.publishedPrefix() : stream.view(false)));
          }
        };
        function revoked(data: string) {
          const { code } = JSON.parse(data);
          closeFeed();
          controller.abort();
          if (code === "access_revoked") {
            setSession(baseline);
            setError("无权继续访问。");
            setPaused(true);
          } else {
            viewer.close(code === "access_denied" ? "无权使用助手。" : "暂时无法核验权限。");
          }
        }

        async function finish(runId: string) {
          // Keep the final stream update pending until verification or connection abort.
          closeFeed();
          try {
            const final = await getRun(runId, signal);
            if (signal.aborted) return;
            const terminal = !["accepted", "running", "stopping"].includes(final.status);
            setSession(s => s && {
              ...s,
              active_run_id: terminal && s.active_run_id === final.run_id ? null : s.active_run_id,
              runs: s.runs.map(r => (r.run_id === final.run_id ? final : r)),
            });
          } catch {
            if (!signal.aborted) setSession(stream.view(false));
          }
          if (!signal.aborted) {
            notify();
            reload();
          }
        }

        async function syncConfirmations(runId: string) {
          try {
            const latest = await getRun(runId, signal);
            if (signal.aborted || closed || !latest.confirmations?.length) return;
            if (stream.mergeConfirmations(runId, latest.confirmations)) {
              painter.flush();
            }
          } catch {
            // Best-effort mid-run refresh; run.ended performs authoritative sync.
          }
        }

        viewer.subscribe(sessionId, snapshot.cursor, {
          signal: feed.signal,
          onError: retry,
          onEvent(event) {
            if (closed || signal.aborted) return;
            if (event.type === "access.closed") return revoked(event.data);
            if (!events.includes(event.type)) return;
            const action = stream.accept(event);
            if (action.type === "ignore") return;
            if (action.type === "deleted") return missing();
            if (action.type === "accepted" || action.type === "reset") notify();
            if (action.type === "reset") return reload();
            // A ready frame or duplicate alone does not mean the stream has recovered.
            retryDelay = 1000;
            if (action.type === "answer") return painter.answer(action.runId);
            painter.flush();
            if (action.type === "ended") void finish(action.runId);
            else if (action.type === "update" && action.syncRunId) void syncConfirmations(action.syncRunId);
          },
        });
      } catch (e) {
        if (signal.aborted) return;
        if (e instanceof ApiError && e.status === 404) return missing();
        setError("读取会话失败，正在重新连接。");
        retry();
      }
    }
    function recheck() {
      if (!document.hidden && hasThinking()) reload();
    }
    function resume() {
      if (document.visibilityState !== "hidden") reload();
    }
    function hide() {
      disconnect();
      window.clearTimeout(timer);
      setSession(current => current && clearThinking(current));
    }
    window.addEventListener("focus", recheck);
    document.addEventListener("visibilitychange", recheck);
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", resume);
    void connect();
    return () => {
      window.removeEventListener("focus", recheck);
      document.removeEventListener("visibilitychange", recheck);
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", resume);
      accepted.current = undefined;
      disconnect();
      window.clearTimeout(timer);
    };
  }, [sid, revision, viewer, enabled]);
  return {
    session: session?.session_id === sid ? session : undefined,
    error,
    deleted,
    paused,
    onAccepted: (id: string, outputType?: string | null) => accepted.current?.(id, outputType),
  };
}
