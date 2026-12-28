import {
  toolKey,
  type ConfirmationRecord,
  type PendingConfirmation,
  type Run,
  type Session,
  type ThinkingBlock,
  type ToolCall,
} from "./types";

export const events = [
  "reset", "session.deleted", "stream.ready", "answer.preview", "answer.delta",
  "run.accepted", "run.started", "run.stopping", "run.ended",
  "tool.started", "tool.output", "tool.finished",
  "thinking.preview", "thinking.started", "thinking.delta", "thinking.finished",
  "confirmation.requested", "confirmation.resolved",
];

type Action =
  | { type: "reset" | "deleted" | "ignore" | "accepted" }
  | { type: "update"; syncRunId?: string }
  | { type: "answer" | "ended"; runId: string };

interface Change extends Partial<ToolCall> {
  session_id: string;
  run_id: string;
  input?: string;
  original_run_id?: string;
  base_run_id?: string | null;
  retry_of_run_id?: string | null;
  output_type?: string | null;
  active_run_id?: string | null;
  cursor?: string;
  n?: number;
  first?: number;
  through?: number;
  text?: string;
  kind?: "reasoning" | "outline";
  truncated?: boolean;
  progress_text?: string;
  block_index?: number;
  duration_ms?: number;
  confirmation?: PendingConfirmation | ConfirmationRecord;
}

function applyChange(run: Run, type: string, change: Change, seq: number): Run | null {
  if (type === "run.started") return { ...run, status: "running" };
  if (type === "run.stopping") return { ...run, status: "stopping" };
  if (type.startsWith("thinking.")) {
    const blocks = run.thinking ?? [];
    const { reply_id, block_index, duration_ms, text } = change;
    if (!identifier(reply_id) || !(block_index === 0 || positive(block_index))) return null;
    if (type === "thinking.delta" && text === "") return run;
    const sameReply = blocks.filter(b => b.reply_id === reply_id);
    const block = sameReply.find(b => b.block_index === block_index);
    if (type === "thinking.started") {
      if (block || block_index !== sameReply.length) return null;
      if (change.kind !== undefined && change.kind !== "outline" && change.kind !== "reasoning") return null;
      return { ...run, thinking: [...blocks, {
        reply_id, block_index, kind: change.kind, start_seq: seq, status: "active", text: "",
      }] };
    }
    if (block?.status !== "active") return null;
    if (type === "thinking.delta") {
      if (typeof text !== "string") return null;
      return { ...run, thinking: blocks.map(b => b === block ? { ...b, text: b.text + text } : b) };
    }
    return { ...run, thinking: blocks.map(b => b === block
      ? { ...b, status: "finished", duration_ms: block.kind !== "outline" && positive(duration_ms) ? duration_ms : undefined } : b) };
  }
  if (type === "confirmation.requested") {
    const confirmation = change.confirmation as PendingConfirmation | undefined;
    if (!confirmation || !identifier(confirmation.confirmation_id)) return run;
    return { ...run, pending_confirmation: { ...confirmation, start_seq: seq } };
  }
  if (type === "confirmation.resolved") {
    const resolved = change.confirmation as ConfirmationRecord | undefined;
    if (!resolved || !identifier(resolved.confirmation_id)) return null;
    const previous = run.confirmations?.find(c => c.confirmation_id === resolved.confirmation_id);
    const requested = run.pending_confirmation?.confirmation_id === resolved.confirmation_id
      ? run.pending_confirmation : null;
    const record = { ...resolved, start_seq: previous?.start_seq ?? requested?.start_seq ?? seq };
    const pending =
      run.pending_confirmation?.confirmation_id === record.confirmation_id
        ? null
        : (run.pending_confirmation ?? null);
    const existing = run.confirmations ?? [];
    const found = existing.some((item) => item.confirmation_id === record.confirmation_id);
    const confirmations = found
      ? existing.map((item) => (item.confirmation_id === record.confirmation_id ? record : item))
      : [...existing, record];
    return { ...run, pending_confirmation: pending, confirmations };
  }
  if (!change.tool_call_id) return change.progress_text === undefined ? run : null;
  const key = toolKey(change);
  const previous = run.tools.find((tool) => toolKey(tool) === key);
  if (change.progress_text !== undefined) {
    const text = change.progress_text;
    if (type !== "tool.output" || previous?.status !== "running" || !identifier(change.invocation_id)
        || previous.tool_call_id !== change.tool_call_id || change.output !== undefined || change.text !== undefined
        || typeof text !== "string" || !text.trim() || new TextEncoder().encode(text).length > 1024
        || (previous.progress?.length ?? 0) >= 64) return null;
    const progress = [...(previous.progress ?? []), { seq, text }];
    return { ...run, tools: run.tools.map(item => item === previous ? { ...item, progress } : item) };
  }
  const hasOutput = change.output !== undefined || change.text !== undefined;
  const output = change.output !== undefined ? change.output : change.text;
  const [identity, fallback] = type === "tool.started" ? [change, previous] : [previous, change];
  const tool: ToolCall = {
    start_seq: previous?.start_seq ?? seq,
    progress: previous?.progress,
    invocation_id: change.invocation_id ?? previous?.invocation_id,
    initiator: identity?.initiator ?? fallback?.initiator,
    reply_id: change.reply_id ?? previous?.reply_id,
    tool_call_id: change.tool_call_id,
    name: identity?.name || fallback?.name || "",
    source: identity?.source || fallback?.source || "",
    status: change.status ?? (type === "tool.finished" ? "succeeded" : previous?.status ?? "running"),
    output:
      type === "tool.output" && typeof output === "string"
        ? (typeof previous?.output === "string" ? previous.output : "") + output
        : (hasOutput ? output : previous?.output),
    output_status: change.output_status !== undefined ? change.output_status : (previous?.output_status ?? null),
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

interface PreviewSink {
  connected(sid: string): void;
  append(run: Run, block: ThinkingBlock, n: number, text: string, truncated: boolean): void;
  ended(rid: string): void;
}

export function createStream(snapshot: Session, preview?: PreviewSink) {
  const sid = snapshot.session_id;
  let seq = Number(snapshot.cursor.split(":").at(-1));
  let index = snapshot.runs.findIndex(r => r.run_id === snapshot.active_run_id);
  let run: Run | undefined = snapshot.runs[index];
  let ready = false;
  let through = 0;
  const pending: string[] = [];
  const hintedOutputTypes = new Map<string, string>();
  let published: { run?: Run; index: number; seq: number } = { run, index, seq };

  // Only the active run can change. Keep the committed answer separate from
  // the unconfirmed suffix, and copy the run list only when publishing a view.
  function render(current: Run | undefined, position: number, cursor: number): Session {
    const runs = snapshot.runs.slice();
    if (current) runs[position] = current;
    return { ...snapshot, runs, active_run_id: current?.run_id ?? null, cursor: sid + ":" + cursor };
  }

  function view(includePreviews = true) {
    published = { run, index, seq };
    const current = run && includePreviews && pending.length ? { ...run, answer: run.answer + pending.join("") } : run;
    return render(current, index, seq);
  }

  // During identity verification, even a committed delta may not have been shown yet.
  function publishedPrefix() {
    return render(published.run, published.index, published.seq);
  }

  function accept(frame: { type: string; lastEventId: string; data: string }): Action {
    const { type, lastEventId: id } = frame;
    if (type === "thinking.preview") {
      if (ready && run && preview) {
        let frameData: Change;
        try { frameData = JSON.parse(frame.data); } catch { return { type: "ignore" }; }
        if (frameData?.session_id === sid && frameData.run_id === run.run_id) {
          const { reply_id, block_index, n, text, truncated } = frameData;
          const block = run.thinking?.find(b => b.reply_id === reply_id && b.block_index === block_index);
          if (block && positive(n) && typeof text === "string" && (text || truncated === true)) {
            preview.append(run, block, n, text, truncated === true);
          }
        }
      }
      return { type: "ignore" };
    }
    let data: Change;
    try {
      data = JSON.parse(frame.data);
    } catch {
      return { type: "reset" };
    }
    if (!data || data.session_id !== sid) return { type: "reset" };
    if (type === "reset") return { type: "reset" };
    if (type === "session.deleted") return { type: "deleted" };
    // Both kinds of ID-less frame can inherit lastEventId from a prior event.
    if (type === "stream.ready") {
      if (ready || data.cursor !== sid + ":" + seq || data.active_run_id !== (run?.run_id ?? null) ||
          !(data.through === 0 || positive(data.through))) return { type: "reset" };
      through = data.through;
      ready = true;
      preview?.connected(sid);
      return { type: "ignore" };
    }
    if (type === "answer.preview") {
      const { n, text } = data;
      if (!ready || !run || run.run_id !== data.run_id || !positive(n) || typeof text !== "string" || !text)
        return { type: "reset" };
      if (n <= through) return { type: "ignore" };
      const offset = n - through - 1;
      if (offset < pending.length) return { type: pending[offset] === text ? "ignore" : "reset" };
      if (offset !== pending.length) return { type: "reset" };
      pending.push(text);
      return { type: "answer", runId: run.run_id };
    }

    const next = Number(id.slice(sid.length + 1));
    if (!positive(next) || id !== sid + ":" + next) return { type: "reset" };
    if (next <= seq) return { type: "ignore" };
    if (next !== seq + 1) return { type: "reset" };
    seq = next;
    if (type === "run.accepted") {
      const { run_id, input, base_run_id, retry_of_run_id, original_run_id, output_type } = data;
      // Older servers omit run relationships. Recover those from a snapshot.
      if (run || !identifier(run_id) || typeof input !== "string" || !identifier(original_run_id) ||
          (base_run_id !== null && !identifier(base_run_id)) ||
          (retry_of_run_id !== null && !identifier(retry_of_run_id))) return { type: "reset" };
      const resolvedOutputType = identifier(output_type)
        ? output_type
        : hintedOutputTypes.get(run_id) ??
          (retry_of_run_id ? snapshot.runs.find((r) => r.run_id === retry_of_run_id)?.output_type ?? null : null);
      index = snapshot.runs.length;
      run = {
        session_id: sid, run_id, input, base_run_id, retry_of_run_id, original_run_id,
        status: "accepted", answer: "", error: null,
        output_type: resolvedOutputType, structured_output: null, citations: [],
        pending_confirmation: null, confirmations: [], thinking: [], tools: [],
      };
      through = 0;
      return { type: "accepted" };
    }
    if (!run || run.run_id !== data.run_id) return { type: "reset" };
    if (type === "run.ended") {
      preview?.ended(run.run_id);
      return { type: "ended", runId: run.run_id };
    }
    if (type === "answer.delta") {
      const { first, through: last, text } = data;
      if (typeof text !== "string") return { type: "reset" };
      // Backfill and older servers only require a contiguous session cursor.
      if (ready) {
        if (first !== through + 1 || !positive(last) || last < first) return { type: "reset" };
        const count = last - through;
        const covered = pending.splice(0, count);
        const prefix = covered.join("");
        if (covered.length === count ? text !== prefix : !text.startsWith(prefix)) return { type: "reset" };
        through = last;
      }
      run = { ...run, answer: run.answer + text };
      return { type: "answer", runId: run.run_id };
    }
    if ((type === "confirmation.requested" || type === "confirmation.resolved") &&
        (!data.confirmation || !identifier(data.confirmation.confirmation_id))) {
      return { type: "reset" };
    }
    const updated = applyChange(run, type, data, seq);
    if (!updated) return { type: "reset" };
    run = updated;
    const needsConfirmationSync =
      type === "tool.finished" &&
      !!run.confirmations?.some((item) => item.resolution === "approved" && item.execution === "pending");
    return needsConfirmationSync ? { type: "update", syncRunId: run.run_id } : { type: "update" };
  }

  function mergeConfirmations(runId: string, records: readonly ConfirmationRecord[]): boolean {
    if (!run || run.run_id !== runId || !records.length) return false;
    const byId = new Map(records.map((item) => [item.confirmation_id, item]));
    const existing = run.confirmations ?? [];
    let updated = false;
    const nextConfirmations = existing.map((item) => {
      const latest = byId.get(item.confirmation_id);
      if (
        latest &&
        (latest.execution !== item.execution ||
          latest.executed_at !== item.executed_at ||
          latest.result_summary !== item.result_summary ||
          latest.resolution !== item.resolution ||
          latest.reason !== item.reason)
      ) {
        updated = true;
        return { ...latest, start_seq: item.start_seq ?? latest.start_seq };
      }
      return item;
    });
    if (!updated) return false;
    run = { ...run, confirmations: nextConfirmations };
    return true;
  }

  function seedOutputType(runId: string, outputType: string | null): boolean {
    if (!identifier(outputType)) return false;
    hintedOutputTypes.set(runId, outputType);
    if (run && run.run_id === runId && !run.output_type) {
      run = { ...run, output_type: outputType };
      return true;
    }
    return false;
  }

  function follows(id: string) {
    return ready || run?.run_id === id || snapshot.runs.some(r => r.run_id === id);
  }

  return { accept, view, publishedPrefix, follows, mergeConfirmations, seedOutputType };
}
