import { appendThinking, pruneThinking, thinkingDeadline, thinkingLeft } from "./stream";
import type { Viewer } from "./context";
import type { Session, ThinkingBlock } from "./types";

export interface ThinkingPage {
  body_status: NonNullable<ThinkingBlock["body_status"]>;
  expires_at?: number;
  remaining_ms?: number;
  through: number;
  next_after: number;
  parts: { n: number; seq: number; text: string }[];
}

// The default 30-day lifetime exceeds the browser's maximum single timeout.
export function onThinkingExpiry(deadline: number, expire: () => void) {
  let timer: number;
  function check() {
    const left = deadline - performance.now();
    if (left <= 0) expire();
    else if (Number.isFinite(left)) timer = window.setTimeout(check, Math.min(Math.ceil(left), 2147483647));
  }
  check();
  return () => window.clearTimeout(timer);
}

export function clearThinking(session: Session): Session {
  return { ...session, runs: session.runs.map(run => ({
    ...run, thinking: run.thinking?.map(block => ({
      ...block, text: "", body_status: "status_only", through: 0, expires_at: undefined,
      remaining_ms: undefined, deadline: undefined, windowed: false,
    })),
  })) };
}

export async function readPage(viewer: Viewer, rid: string, block: ThinkingBlock, after: number, signal: AbortSignal) {
  const start = performance.now();
  const page = await viewer.getThinking(rid, block.reply_id, block.block_index, after, block.through!, signal);
  signal.throwIfAborted();
  const deadline = thinkingDeadline(page.remaining_ms, start, block.deadline);
  const timing = { deadline, expires_at: page.expires_at ?? block.expires_at };
  if (page.body_status !== "available" || thinkingLeft(block) <= 0 || thinkingLeft(timing) <= 0) {
    const body_status = page.body_status === "status_only" ? "status_only" as const : "expired" as const;
    return { body_status, through: 0, next_after: 0, parts: [], text: "", deadline: undefined };
  }
  if (page.through !== block.through || !page.parts.length || page.next_after > page.through ||
      page.next_after !== after + page.parts.length ||
      page.parts.some((part, index) => part.n !== after + index + 1 || typeof part.text !== "string")) {
    throw new Error("思考正文不连续");
  }
  return { ...page, deadline, parts: [], text: page.parts.map(part => part.text).join("") };
}

export async function restoreThinking(viewer: Viewer, session: Session, signal: AbortSignal, start = performance.now()) {
  for (const run of session.runs) {
    for (const block of run.thinking ?? []) {
      block.text = "";
      block.windowed = false;
      block.deadline = thinkingDeadline(block.remaining_ms, start, block.deadline);
      if (["access_denied", "access_revoked", "access_unavailable"].includes(run.error_code ?? "")) {
        block.body_status = "status_only";
        block.through = 0;
      }
      if (block.body_status === "available" && thinkingLeft(block) <= 0) {
        block.body_status = "expired";
        block.through = 0;
      }
      if (run.run_id !== session.active_run_id || block.status !== "active" ||
          block.body_status !== "available" || !block.through) continue;
      let after = 0;
      while (after < block.through) {
        const page = await readPage(viewer, run.run_id, block, after, signal);
        block.deadline = page.deadline ?? block.deadline;
        if (page.body_status !== "available" || thinkingLeft(block) <= 0) {
          block.body_status = page.body_status === "status_only" ? "status_only" : "expired";
          block.text = "";
          block.through = 0;
          block.windowed = false;
          break;
        }
        Object.assign(block, appendThinking(block, page.text, block.through));
        after = page.next_after;
      }
    }
  }
  // Other blocks may have expired while a later page was in flight.
  const now = performance.now();
  session.runs = session.runs.map(run => pruneThinking(run, now));
}
