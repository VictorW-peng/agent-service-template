import type { Viewer } from "../context";
import type { Session } from "../types";

// One subscription owns the pending frame. Read the latest view only when publishing.
export function createPainter(viewer: Viewer, signal: AbortSignal, view: () => Session, publish: (session: Session) => void) {
  let frame: number | undefined;
  let lastRun: string | undefined;
  let waiting = false;

  function cancel() {
    if (frame !== undefined) cancelAnimationFrame(frame);
    frame = undefined;
  }
  signal.addEventListener("abort", cancel, { once: true });

  async function flush() {
    cancel();
    if (waiting) return;
    waiting = true;
    while (viewer.pending) await viewer.pending;
    waiting = false;
    if (!signal.aborted && !viewer.signal.aborted) publish(view());
  }

  return {
    answer(runId: string) {
      const first = runId !== lastRun;
      lastRun = runId;
      if (first || viewer.pending) void flush();
      else frame ??= requestAnimationFrame(flush);
    },
    flush,
  };
}
