import { useContext, useLayoutEffect } from "react";
import { Bindings } from "../context";
import { startRun } from "../api";

type Selection = { key: string; context?: object; sessionId?: string };

export function useChatBinding({ key, context, sessionId }: Selection) {
  const state = useContext(Bindings);
  if (!state) throw new Error("useChatBinding requires ChatProvider");
  const [entries, update] = state;
  const { sid, pending, deleted, generation = 0 } = entries.get(key) ?? {};
  function select(id?: string) {
    update((previous) => new Map(previous).set(key, { sid: id, generation: generation + 1 }));
  }
  useLayoutEffect(() => {
    if (sessionId !== undefined) select(sessionId);
  }, [key, sessionId]);
  async function start(input: string) {
    // Selecting a session replaces the entry and invalidates any earlier acceptance.
    const token = Symbol();
    update((previous) => new Map(previous).set(key, { sid, generation, pending: token }));
    let selected = sid;
    try {
      const result = await startRun(input, sid, context);
      selected = result.session_id;
      return result;
    } finally {
      update((previous) => previous.get(key)?.pending === token
        ? new Map(previous).set(key, { sid: selected, generation })
        : previous);
    }
  }
  function invalidate() {
    update((previous) => previous.get(key)?.sid === sid
      ? new Map(previous).set(key, { deleted: true, generation: generation + 1 })
      : previous);
  }
  return { key, sid, generation, select, start, pending: !!pending, deleted, invalidate };
}

export type ChatBinding = ReturnType<typeof useChatBinding>;
