import { useContext, useLayoutEffect } from "react";
import { Bindings } from "../context";
import { controlRun, startRun } from "../api";

type Selection = { key: string; context?: object; sessionId?: string };

export function useChatBinding({ key, context, sessionId }: Selection) {
  const state = useContext(Bindings);
  if (!state) throw new Error("useChatBinding requires ChatProvider");
  const [entries, update] = state;
  const { sid, pending, deleted, generation = 0 } = entries.get(key) ?? {};
  function select(id?: string) {
    update((previous) => {
      const current = previous.get(key);
      // Rebinding an explicit session must not drop its pending request.
      // A manual reset (no id) always invalidates even a pending first turn.
      if (id !== undefined && current?.sid === id) return previous;
      return new Map(previous).set(key, { sid: id, generation: (current?.generation ?? 0) + 1 });
    });
  }
  useLayoutEffect(() => {
    if (sessionId !== undefined) select(sessionId);
  }, [key, sessionId]);
  async function submit<T extends { run_id: string; session_id?: string }>(request: () => Promise<T>) {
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
  const start = (input: string) => submit(() => startRun(input, sid, context));
  const retry = (id: string) => submit(() => controlRun(id, "retry"));
  function invalidate() {
    update((previous) => previous.get(key)?.sid === sid
      ? new Map(previous).set(key, { deleted: true, generation: generation + 1 })
      : previous);
  }
  return { key, sid, generation, select, start, retry, pending: !!pending, deleted, invalidate };
}

export type ChatBinding = ReturnType<typeof useChatBinding>;
