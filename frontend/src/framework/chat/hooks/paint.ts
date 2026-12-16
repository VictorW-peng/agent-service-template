import type { Session } from "../types";

// One subscription owns the pending frame. Read the latest view only when publishing.
export function createPainter(view: () => Session, publish: (session: Session) => void) {
  let frame: number | undefined;
  let lastRun: string | undefined;
  let pending = false;

  function cancel() {
    if (frame !== undefined) cancelAnimationFrame(frame);
    frame = undefined;
  }

  function flush() {
    cancel();
    pending = false;
    publish(view());
  }

  function visibility() {
    if (document.hidden) cancel();
    else if (pending) flush();
  }
  document.addEventListener("visibilitychange", visibility);

  return {
    answer(runId: string) {
      pending = true;
      const first = runId !== lastRun;
      lastRun = runId;
      if (document.hidden) return;
      if (first) flush();
      else frame ??= requestAnimationFrame(flush);
    },
    flush,
    dispose() {
      cancel();
      document.removeEventListener("visibilitychange", visibility);
    },
  };
}
