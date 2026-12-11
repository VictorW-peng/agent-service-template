import { useEffect, useState } from "react";
import { ApiError, request, runUrl, sessionUrl, type Session, type Run, type ToolCall } from "./run";

interface Change extends Partial<ToolCall> {
  session_id: string;
  run_id: string;
  text?: string;
}

function applyChange(run: Run, type: string, change: Change): Run {
  if (type === "answer.delta") return { ...run, answer: run.answer + (change.text ?? "") };
  if (type === "run.started") return { ...run, status: "running" };
  if (type === "run.stopping") return { ...run, status: "stopping" };
  if (!change.tool_call_id) return run;
  const calls = run.tools.filter((tool) => tool.tool_call_id === change.tool_call_id);
  let previous = calls.find((tool) => (tool.reply_id ?? null) === (change.reply_id ?? null));
  if (!previous && calls.length === 1 && (change.reply_id == null || calls[0].reply_id == null)) {
    previous = calls[0];
  }
  const output = change.output ?? change.text;
  const [identity, fallback] = type === "tool.started" ? [change, previous] : [previous, change];
  const tool: ToolCall = {
    reply_id: change.reply_id ?? previous?.reply_id,
    tool_call_id: change.tool_call_id,
    name: identity?.name || fallback?.name || "",
    source: identity?.source || fallback?.source || "",
    status: change.status ?? (type === "tool.finished" ? "succeeded" : previous?.status ?? "running"),
    output:
      type === "tool.output" && typeof output === "string"
        ? (typeof previous?.output === "string" ? previous.output : "") + output
        : (output ?? previous?.output),
  };
  return {
    ...run,
    tools: previous ? run.tools.map((item) => (item === previous ? tool : item)) : [...run.tools, tool],
  };
}

export function useSession(sid: string | undefined, revision: number, changed: () => void) {
  const [session, setSession] = useState<Session>();
  const [error, setError] = useState("");
  useEffect(() => {
    setError("");
    if (!sid) return;
    const url = sessionUrl(sid);
    const controller = new AbortController();
    const { signal } = controller;
    let feed: EventSource | undefined;
    let timer: number | undefined;
    function reload(delay = 0) {
      feed?.close();
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void connect(), delay);
    }
    async function connect() {
      try {
        const snapshot = await request<Session>(url, { signal });
        if (signal.aborted) return;
        setSession(snapshot);
        setError("");
        let seq = Number(snapshot.cursor.split(":").at(-1));
        feed = new EventSource("/api/" + url + "/events?after=" + encodeURIComponent(snapshot.cursor));
        feed.onerror = () => reload(1000);
        feed.addEventListener("reset", () => reload());
        feed.addEventListener("session.deleted", () => {
          changed();
          reload();
        });
        for (const type of [
          "run.accepted",
          "run.started",
          "answer.delta",
          "tool.started",
          "tool.output",
          "tool.finished",
          "run.stopping",
          "run.ended",
        ]) {
          feed.addEventListener(type, (event: MessageEvent<string>) => {
            let data: Change;
            try {
              data = JSON.parse(event.data);
            } catch {
              reload();
              return;
            }
            if (data.session_id !== sid) return;
            const next = Number(event.lastEventId.split(":").at(-1));
            if (next <= seq) return;
            if (next !== seq + 1 || type === "run.accepted") {
              changed();
              reload();
              return;
            }
            seq = next;
            if (type === "run.ended") {
              feed?.close();
              void request<Run>(runUrl(data.run_id), { signal })
                .then((final) => {
                  if (signal.aborted) return;
                  setSession(
                    (s) => s && { ...s, runs: s.runs.map((r) => (r.run_id === final.run_id ? final : r)) },
                  );
                })
                .catch(() => {})
                .finally(() => {
                  if (!signal.aborted) {
                    changed();
                    reload();
                  }
                });
              return;
            }
            setSession((s) =>
              s?.session_id === sid && s
                ? {
                    ...s,
                    cursor: event.lastEventId,
                    runs: s.runs.map((r) => (r.run_id === data.run_id ? applyChange(r, type, data) : r)),
                  }
                : s,
            );
          });
        }
      } catch (e) {
        if (signal.aborted) return;
        if (e instanceof ApiError && e.status === 404) {
          setSession(undefined);
          setError("会话不存在或已删除");
          changed();
        } else {
          setError("读取会话失败，正在重新连接。");
          reload(2000);
        }
      }
    }
    void connect();
    return () => {
      controller.abort();
      feed?.close();
      window.clearTimeout(timer);
    };
  }, [sid, revision, changed]);
  return { session: session?.session_id === sid ? session : undefined, error };
}
