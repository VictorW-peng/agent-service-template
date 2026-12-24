import { useContext, useLayoutEffect } from "react";
import { Bindings, Identity } from "../context";
import type { ChatBindingSelection } from "../types";

export function useChatBinding({ key, context, contextLabel, sessionId, outputType }: ChatBindingSelection) {
  const state = useContext(Bindings);
  if (!state) throw new Error("useChatBinding requires ChatProvider");
  const { viewer } = useContext(Identity)!;
  const [entries, update] = state;
  const { sid, pending, deleted, generation = 0 } = entries.get(key) ?? {};
  function select(id?: string) {
    if (viewer?.signal.aborted) return;
    update((previous) => {
      const current = previous.get(key);
      // Rebinding an explicit session must not drop its pending request.
      // A manual reset (no id) always invalidates even a pending first turn.
      if (id !== undefined && current?.sid === id) return previous;
      return new Map(previous).set(key, { sid: id, generation: (current?.generation ?? 0) + 1 });
    });
  }
  useLayoutEffect(() => {
    if (viewer && sessionId !== undefined) select(sessionId);
  }, [key, sessionId, viewer]);
  async function submit<T extends { run_id: string; session_id?: string }>(request: () => Promise<T>) {
    if (!viewer || viewer.signal.aborted) throw new Error("请重新打开助手。");
    // Selecting a session replaces the entry and invalidates any earlier acceptance.
    const token = Symbol();
    update((previous) => new Map(previous).set(key, { sid, generation, pending: token }));
    let selected = sid;
    try {
      const result = await request();
      selected = result.session_id ?? sid;
      return result;
    } finally {
      update((previous) => previous.get(key)?.pending === token
        ? new Map(previous).set(key, { sid: selected, generation })
        : previous);
    }
  }
  const start = (input: string) => submit(() => viewer!.startRun(input, sid, context));
  const retry = (id: string) => submit(() => viewer!.controlRun(id, "retry"));
  function invalidate() {
    update((previous) => previous.get(key)?.sid === sid
      ? new Map(previous).set(key, { deleted: true, generation: generation + 1 })
      : previous);
  }
  return { key, sid, generation, contextLabel, outputType, select, start, retry, pending: !!pending, deleted, invalidate };
}

export type ChatBinding = ReturnType<typeof useChatBinding>;
