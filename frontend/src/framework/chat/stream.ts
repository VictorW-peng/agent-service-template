import { toolKey, type Session, type Run, type ToolCall } from "./types";

export const events = [
  "reset", "session.deleted", "stream.ready", "answer.preview", "answer.delta",
  "run.accepted", "run.started", "run.stopping", "run.ended",
  "tool.started", "tool.output", "tool.finished",
];

interface Change extends Partial<ToolCall> {
  session_id: string;
  run_id: string;
  input?: string;
  original_run_id?: string;
  base_run_id?: string | null;
  retry_of_run_id?: string | null;
  active_run_id?: string | null;
  cursor?: string;
  n?: number;
  first?: number;
  through?: number;
  text?: string;
}

function applyChange(run: Run, type: string, change: Change): Run {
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

function positive(n: unknown): n is number {
  return typeof n === "number" && Number.isSafeInteger(n) && n > 0;
}

function identifier(id: unknown): id is string {
  return typeof id === "string" && id.length > 0;
}

export function createStream(snapshot: Session) {
  const sid = snapshot.session_id;
  let seq = Number(snapshot.cursor.split(":").at(-1));
  let index = snapshot.runs.findIndex(r => r.run_id === snapshot.active_run_id);
  let run: Run | undefined = snapshot.runs[index];
  let ready = false;
  let through = 0;
  const pending: string[] = [];

  // Only the active run can change. Keep the committed answer separate from
  // the unconfirmed suffix, and copy the run list only when publishing a view.
  function view(): Session {
    const runs = snapshot.runs.slice();
    if (run) runs[index] = pending.length ? { ...run, answer: run.answer + pending.join("") } : run;
    return { ...snapshot, runs, active_run_id: run?.run_id ?? null, cursor: sid + ":" + seq };
  }

  function accept(frame: { type: string; lastEventId: string; data: string }) {
    const { type, lastEventId: id } = frame;
    let data: Change;
    try {
      data = JSON.parse(frame.data);
    } catch {
      return "reset";
    }
    if (!data || data.session_id !== sid) return "reset";
    if (type === "reset") return "reset";
    if (type === "session.deleted") return "deleted";
    // Both kinds of ID-less frame can inherit lastEventId from a prior event.
    if (type === "stream.ready") {
      if (ready || data.cursor !== sid + ":" + seq || data.active_run_id !== (run?.run_id ?? null) ||
          !(data.through === 0 || positive(data.through))) return "reset";
      through = data.through;
      ready = true;
      return "ignore";
    }
    if (type === "answer.preview") {
      const { n, text } = data;
      if (!ready || !run || run.run_id !== data.run_id || !positive(n) || typeof text !== "string" || !text)
        return "reset";
      if (n <= through) return "ignore";
      const offset = n - through - 1;
      if (offset < pending.length) return pending[offset] === text ? "ignore" : "reset";
      if (offset !== pending.length) return "reset";
      pending.push(text);
      return "answer";
    }

    const next = Number(id.slice(sid.length + 1));
    if (!positive(next) || id !== sid + ":" + next) return "reset";
    if (next <= seq) return "ignore";
    if (next !== seq + 1) return "reset";
    seq = next;
    if (type === "run.accepted") {
      const { run_id, input, base_run_id, retry_of_run_id, original_run_id } = data;
      // Older servers omit run relationships. Recover those from a snapshot.
      if (run || !identifier(run_id) || typeof input !== "string" || !identifier(original_run_id) ||
          (base_run_id !== null && !identifier(base_run_id)) ||
          (retry_of_run_id !== null && !identifier(retry_of_run_id))) return "reset";
      index = snapshot.runs.length;
      run = {
        session_id: sid, run_id, input, base_run_id, retry_of_run_id, original_run_id,
        status: "accepted", answer: "", error: null, tools: [],
      };
      through = 0;
      return "accepted";
    }
    if (!run || run.run_id !== data.run_id) return "reset";
    if (type === "run.ended") return "ended";
    if (type === "answer.delta") {
      const { first, through: last, text } = data;
      if (typeof text !== "string") return "reset";
      // Backfill and older servers only require a contiguous session cursor.
      if (ready) {
        if (first !== through + 1 || !positive(last) || last < first) return "reset";
        const count = last - through;
        const covered = pending.splice(0, count);
        const prefix = covered.join("");
        if (covered.length === count ? text !== prefix : !text.startsWith(prefix)) return "reset";
        through = last;
      }
      run = { ...run, answer: run.answer + text };
      return "answer";
    }
    run = applyChange(run, type, data);
    return "update";
  }

  function follows(id: string) {
    return ready || run?.run_id === id || snapshot.runs.some(r => r.run_id === id);
  }

  return { accept, view, follows };
}
