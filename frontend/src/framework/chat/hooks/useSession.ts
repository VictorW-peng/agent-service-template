import { useEffect, useRef, useState } from "react";
import { ApiError } from "../../api";
import { getRun, getSession, subscribe } from "../api";
import { createStream, events } from "../stream";
import type { Session } from "../types";

export function useSession(sid: string | undefined, revision: number, changed: () => void) {
  const [session, setSession] = useState<Session>();
  const [error, setError] = useState("");
  const [deleted, setDeleted] = useState(false);
  const accepted = useRef<(id: string) => void>(undefined);
  useEffect(() => {
    setError("");
    setDeleted(false);
    if (!sid) return;
    const sessionId = sid;
    let timer: number | undefined;
    let disconnect: () => void;

    function missing() {
      disconnect();
      setSession(undefined);
      setDeleted(true);
      changed();
    }

    function reload(delay = 0) {
      disconnect();
      timer = window.setTimeout(() => void connect(), delay);
    }

    async function connect() {
      // A new signal invalidates even a previous connection to the same session.
      const controller = new AbortController();
      const { signal } = controller;
      let feed: EventSource | undefined;
      function closeFeed() {
        feed?.close();
        feed = undefined;
        accepted.current = undefined;
      }
      disconnect = () => {
        controller.abort();
        closeFeed();
      };
      try {
        const snapshot = await getSession(sessionId, signal);
        if (signal.aborted) return;
        setSession(snapshot);
        setError("");
        const stream = createStream(snapshot);
        accepted.current = id => {
          if (!stream.follows(id)) reload();
        };
        feed = subscribe(sessionId, snapshot.cursor);
        feed.onerror = () => {
          if (feed) reload(1000);
        };

        async function finish(latest: Session) {
          closeFeed();
          try {
            const final = await getRun(latest.active_run_id!, signal);
            if (signal.aborted) return;
            setSession({
              ...latest, runs: latest.runs.map((r) => (r.run_id === final.run_id ? final : r)),
            });
          } catch {
            // Keep the visible answer until the authoritative snapshot arrives.
          }
          if (!signal.aborted) {
            changed();
            reload();
          }
        }

        for (const type of events) {
          feed.addEventListener(type, (event: MessageEvent<string>) => {
            if (!feed) return;
            const action = stream.accept(event);
            if (action === "ignore") return;
            if (action === "deleted") return missing();
            if (action === "accepted" || action === "reset") changed();
            if (action === "reset") return reload();
            const latest = stream.view();
            setSession(latest);
            if (action === "ended") void finish(latest);
          });
        }
      } catch (e) {
        if (signal.aborted) return;
        if (e instanceof ApiError && e.status === 404) return missing();
        setError("读取会话失败，正在重新连接。");
        reload(2000);
      }
    }
    void connect();
    return () => {
      disconnect();
      window.clearTimeout(timer);
    };
  }, [sid, revision, changed]);
  return {
    session: session?.session_id === sid ? session : undefined,
    error,
    deleted,
    onAccepted: (id: string) => accepted.current?.(id),
  };
}
