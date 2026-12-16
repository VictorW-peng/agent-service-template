import { useEffect, useState } from "react";
import { ApiError } from "../../api";
import { getRun, getSession, subscribe } from "../api";
import { createPainter } from "./paint";
import { toolKey, type Session, type Run, type ToolCall } from "../types";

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
  const key = toolKey(change);
  const previous = run.tools.find((tool) => toolKey(tool) === key);
  const output = change.output ?? change.text;
  const [identity, fallback] = type === "tool.started" ? [change, previous] : [previous, change];
  const tool: ToolCall = {
    invocation_id: change.invocation_id,
    initiator: identity?.initiator ?? fallback?.initiator,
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
  const [deleted, setDeleted] = useState(false);
  useEffect(() => {
    setError("");
    setDeleted(false);
    if (!sid) return;
    const sessionId = sid;
    const controller = new AbortController();
    const { signal } = controller;
    let disconnect: (() => void) | undefined;
    let timer: number | undefined;
    function reload(delay = 0) {
      disconnect?.();
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void connect(), delay);
    }
    async function connect() {
      try {
        const snapshot = await getSession(sessionId, signal);
        if (signal.aborted) return;
        setSession(snapshot);
        setError("");
        const runs = snapshot.runs.slice();
        const index = new Map(runs.map((run, i) => [run.run_id, i]));
        let cursor = snapshot.cursor;
        let seq = Number(cursor.split(":").at(-1));
        const feed = subscribe(sessionId, cursor);
        const painter = createPainter(() => ({ ...snapshot, cursor, runs: runs.slice() }), setSession);
        let closed = false;
        disconnect = () => {
          closed = true;
          painter.dispose();
          feed.close();
        };
        feed.onerror = () => { if (!closed) reload(1000); };
        feed.addEventListener("reset", () => { if (!closed) reload(); });
        feed.addEventListener("session.deleted", () => {
          if (closed) return;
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
            if (closed) return;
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
              painter.flush();
              disconnect?.();
              void getRun(data.run_id, signal)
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
            const position = index.get(data.run_id);
            if (position === undefined) return reload();
            cursor = event.lastEventId;
            runs[position] = applyChange(runs[position], type, data);
            if (type === "answer.delta" && data.text) painter.answer(data.run_id);
            else painter.flush();
          });
        }
      } catch (e) {
        if (signal.aborted) return;
        if (e instanceof ApiError && e.status === 404) {
          setSession(undefined);
          setDeleted(true);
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
      disconnect?.();
      window.clearTimeout(timer);
    };
  }, [sid, revision, changed]);
  return { session: session?.session_id === sid ? session : undefined, error, deleted };
}
