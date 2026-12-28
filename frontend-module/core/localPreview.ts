import type { Run, ThinkingBlock } from "./types";
import { previewKey } from "./transport";

type Entry = { text: string; n: number; notice?: string };
type RecordOfRun = { blocks: Map<string, Entry>; bytes: number; ended: boolean; lost?: boolean };
const key = (b: ThinkingBlock) => JSON.stringify([b.reply_id, b.block_index]);
const encoder = new TextEncoder();

// Per viewer, in memory only. Never decorate a Run or a persisted session with this text.
export function createLocalPreview(signal: AbortSignal, available: boolean) {
  const runs = new Map<string, RecordOfRun>();
  const listeners = new Set<() => void>();
  let revision = 0;
  let token = "";
  let sid: string | undefined;
  let ready = false;
  let hidden = false;
  let verifying = false;
  let active: string | undefined;
  let sending = false;
  let early: string | undefined;
  let bytes = 0;
  function notify() {
    revision++;
    listeners.forEach(fn => fn());
  }
  function forget(id: string) {
    const record = runs.get(id);
    if (!record) return;
    bytes -= record.bytes;
    runs.delete(id);
    notify();
  }
  function clear() {
    runs.clear();
    hidden = ready = false;
    sid = active = early = undefined;
    sending = false;
    token = "";
    bytes = 0;
    notify();
  }
  if (available) {
    signal.addEventListener("abort", clear, { once: true });
    window.addEventListener("pagehide", clear, { signal });
  }
  return {
    subscribe(fn: () => void) {
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    },
    revision: () => revision,
    enabled: () => !!token,
    clear, forget,
    enter(session: string | undefined, enabled: boolean) {
      if ((sid && sid !== session) || (!enabled && token)) clear();
      sid = session;
      // A first question creates its session after the POST. Keep that page key
      // for the first subscription, then rotate it when leaving the session.
      if (enabled && available && !signal.aborted) token ||= previewKey();
    },
    leave(session: string) {
      if (sid === session) clear();
    },
    headers(): Record<string, string> {
      return token ? { "X-Local-Preview": token } : {};
    },
    async forSubmission(existing: boolean) {
      const original = token;
      if (original && existing && !ready) {
        await new Promise<void>(resolve => {
          const done = () => {
            if (token === original && !ready) return;
            finish();
          };
          const finish = () => {
            listeners.delete(done);
            clearTimeout(timeout);
            resolve();
          };
          const timeout = setTimeout(finish, 3000);
          listeners.add(done);
        });
      }
      return original && token === original && (!existing || ready) ? original : "";
    },
    async submit<T extends { run_id: string }>(page: string, send: () => Promise<T>, previous?: string) {
      if (!page || page !== token) {
        const result = await send();
        if (previous) forget(previous);
        return result;
      }
      sending = true;
      try {
        const result = await send();
        if (page !== token) return result;
        if (previous) forget(previous);
        const id = result.run_id;
        if (!runs.has(id)) runs.set(id, { blocks: new Map(), bytes: 0, ended: false });
        active = id;
        return result;
      } finally {
        if (page === token) {
          sending = false;
          if (early && early !== active) forget(early);
          early = undefined;
          notify();
        }
      }
    },
    connected(session: string) {
      if (!token || session !== sid) return;
      ready = true;
      hidden = false;
      notify();
    },
    offline() { ready = false; },
    verify(value: boolean) {
      verifying = value;
      if (token) notify();
    },
    disconnected() {
      ready = false;
      if (!token) return;
      hidden = true;
      const record = active && runs.get(active);
      if (record && !record.ended) {
        record.lost = true;
        for (const block of record.blocks.values()) {
          if (!block.notice) block.notice = "实时预览已中断";
        }
      }
      notify();
    },
    ended(id: string) {
      const record = runs.get(id);
      if (record) record.ended = true;
      if (active === id) active = undefined;
    },
    append(run: Run, block: ThinkingBlock, n: number, text: string, truncated: boolean) {
      // The SSE stream may beat the POST response. Hold one candidate invisibly
      // until the response confirms its run id, subject to the same quotas.
      if (sending && !early && ready && !runs.has(run.run_id) && sid === run.session_id) {
        early = run.run_id;
        runs.set(early, { blocks: new Map(), bytes: 0, ended: false });
      }
      const record = runs.get(run.run_id);
      if (!token || !ready || !record || record.lost || record.ended ||
          (run.run_id !== active && run.run_id !== early) ||
          sid !== run.session_id || run.status === "stopping" || block.status !== "active" ||
          block.kind === "outline") return;
      const id = key(block);
      const entry = record.blocks.get(id) ?? { n: 0, text: "" };
      if (entry.notice || n <= entry.n) return;
      const size = encoder.encode(text).length;
      if (n !== entry.n + 1) entry.notice = "预览不完整";
      else if (size > 4096 || record.bytes + size > 1024 * 1024) entry.notice = "预览已截断";
      else {
        for (const old of runs.values()) {
          if (bytes + size <= 4 * 1024 * 1024) break;
          if (!old.ended || !old.bytes) continue;
          bytes -= old.bytes;
          old.bytes = 0;
          for (const b of old.blocks.values()) {
            b.text = "";
            b.notice = "预览已释放";
          }
        }
        if (bytes + size <= 4 * 1024 * 1024) {
          entry.text += text;
          entry.n = n;
          bytes += size;
          record.bytes += size;
        } else truncated = true;
        if (truncated) entry.notice = "预览已截断";
      }
      record.blocks.set(id, entry);
      notify();
    },
    read(run: Run, block: ThinkingBlock) {
      if (verifying || hidden || run.run_id === early || sid !== run.session_id || block.kind === "outline") return;
      const record = runs.get(run.run_id);
      if (!record) return;
      return record.blocks.get(key(block)) ?? (block.status !== "active" || record.lost
        ? { text: "", notice: "未接收到实时预览" } : undefined);
    },
  };
}
