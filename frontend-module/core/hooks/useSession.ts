import { useContext, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ApiError } from "../transport";
import { Identity } from "../context";
import { createStream, events } from "../stream";
import type { Session } from "../types";
import { createPainter } from "./paint";

export function useSession(sid: string | undefined, revision: number, changed: () => void) {
  const viewer = useContext(Identity)!.viewer!;
  const { getRun, getSession, preview, thinkingChoice } = viewer;
  const local = useSyncExternalStore(thinkingChoice.subscribe, thinkingChoice.localPreview, thinkingChoice.localPreview);
  const [paused, setPaused] = useState(false);
  const [session, setSession] = useState<Session>();
  const [error, setError] = useState("");
  const [deleted, setDeleted] = useState(false);
  // This page owns the preview across reconnects, but not across conversation changes.
  useEffect(() => {
    if (sid) return () => preview.leave(sid);
  }, [sid, preview]);
  const accepted = useRef<(id: string, outputType?: string | null) => void>(undefined);
  useEffect(() => {
    setError("");
    setDeleted(false);
    setPaused(false);
    preview.enter(sid, local);
    if (!sid) return;
    const sessionId = sid;
    let timer: number | undefined;
    let disconnect: () => void;
    let retryDelay = 1000;
    function retry() {
      reload(retryDelay);
      retryDelay = Math.min(30000, retryDelay * 2);
    }

    function missing() {
      preview.clear();
      disconnect();
      setSession(undefined);
      setDeleted(true);
      changed();
    }

    function reload(delay = 0) {
      disconnect();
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
        const snapshot = await getSession(sessionId, signal);
        if (signal.aborted) return;
        setSession(snapshot);
        setError("");
        const failure = snapshot.runs.at(-1)?.error_code;
        if (reconnecting && !snapshot.active_run_id &&
            (failure === "access_revoked" || failure === "access_unavailable")) {
          // A lost control frame must not start a new stream. A user action can.
          preview.clear();
          accepted.current = () => reload();
          return;
        }
        const stream = createStream(snapshot, local ? preview : undefined);
        const feed = new AbortController();
        const painter = createPainter(viewer, signal, stream.view, setSession);
        accepted.current = (id, outputType) => {
          if (outputType && stream.seedOutputType(id, outputType)) {
            painter.flush();
          }
          if (!stream.follows(id)) reload();
        };
        let closed = false;
        function closeFeed() {
          closed = true;
          preview.offline();
          accepted.current = undefined;
          feed.abort();
        }
        disconnect = () => {
          controller.abort();
          // A closed feed may already have been replaced by the final run.
          if (!closed) {
            preview.disconnected();
            closeFeed();
            setSession(viewer.pending ? stream.publishedPrefix() : stream.view(false));
          }
        };
        function revoked(data: string) {
          preview.clear();
          const { code } = JSON.parse(data);
          closeFeed();
          controller.abort();
          if (code === "access_revoked") {
            setSession(snapshot);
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
            if (final.error_code === "access_revoked" || final.error_code === "access_unavailable") preview.clear();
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
            changed();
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
            if (action.type === "accepted" || action.type === "reset") changed();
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
    void connect();
    return () => {
      accepted.current = undefined;
      disconnect();
      window.clearTimeout(timer);
    };
  }, [sid, revision, changed, viewer, local, preview]);
  return {
    session: session?.session_id === sid ? session : undefined,
    error,
    deleted,
    paused,
    onAccepted: (id: string, outputType?: string | null) => accepted.current?.(id, outputType),
  };
}
