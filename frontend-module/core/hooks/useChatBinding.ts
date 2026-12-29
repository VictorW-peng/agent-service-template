import { useContext, useLayoutEffect, useRef } from "react";
import { Bindings, Identity } from "../context";
import type { ChatBindingSelection } from "../types";

export interface StartBindingOptions {
  includeContext?: boolean;
  outputType?: string;
}

export function useChatBinding({ key, context, contextLabel, sessionId, outputType }: ChatBindingSelection) {
  const state = useContext(Bindings);
  if (!state) throw new Error("useChatBinding requires ChatProvider");
  const { viewer } = useContext(Identity)!;
  const [entries, update] = state;
  const entry = entries.get(key);
  const { sid, pending, deleted, generation = 0 } = entry ?? {};
  const hasContext = context !== undefined;
  const includeContext = entry?.includeContext ?? true;
  const normalizedPreset = outputType ?? "";
  const selectedOutputType = entry?.outputType !== undefined ? entry.outputType : normalizedPreset;
  const prevRef = useRef({ key, outputType: normalizedPreset });

  useLayoutEffect(() => {
    const keyChanged = prevRef.current.key !== key;
    const presetChanged = prevRef.current.outputType !== normalizedPreset;
    if (keyChanged || presetChanged) {
      prevRef.current = { key, outputType: normalizedPreset };
      update((previous) => {
        const current = previous.get(key);
        if (!current) return previous;
        const resetContext = keyChanged && current.includeContext !== undefined;
        const resetOutputType = current.outputType !== undefined;
        if (!resetContext && !resetOutputType) return previous;
        return new Map(previous).set(key, {
          ...current,
          ...(resetContext ? { includeContext: undefined } : {}),
          ...(resetOutputType ? { outputType: undefined } : {}),
        });
      });
    }
  }, [key, normalizedPreset, update]);

  function select(id?: string) {
    if (viewer?.signal.aborted) return;
    update((previous) => {
      const current = previous.get(key);
      // Rebinding an explicit session must not drop its pending request.
      // A manual reset (no id) always invalidates even a pending first turn.
      if (id !== undefined && current?.sid === id) return previous;
      return new Map(previous).set(key, {
        sid: id,
        generation: (current?.generation ?? 0) + 1,
        includeContext: current?.includeContext,
        outputType: current?.outputType,
      });
    });
  }

  function setIncludeContext(next: boolean) {
    if (viewer?.signal.aborted) return;
    update((previous) => {
      const current = previous.get(key);
      if ((current?.includeContext ?? true) === next) return previous;
      return new Map(previous).set(key, { ...current, includeContext: next });
    });
  }

  function setOutputType(next: string) {
    if (viewer?.signal.aborted) return;
    update((previous) => {
      const current = previous.get(key);
      if (current?.outputType === next) return previous;
      return new Map(previous).set(key, { ...current, outputType: next });
    });
  }

  useLayoutEffect(() => {
    if (viewer && sessionId !== undefined) select(sessionId);
  }, [key, sessionId, viewer]);

  async function submit<T extends { run_id: string; session_id?: string }>(request: () => Promise<T>) {
    if (!viewer || viewer.signal.aborted) throw new Error("请重新打开助手。");
    if (viewer.modelNotice()) throw new Error(viewer.modelNotice());
    // Selecting a session replaces the entry and invalidates any earlier acceptance.
    const token = Symbol();
    update((previous) => {
      const current = previous.get(key);
      return new Map(previous).set(key, {
        sid,
        generation,
        pending: token,
        includeContext: current?.includeContext,
        outputType: current?.outputType,
      });
    });
    let selected = sid;
    try {
      const result = await request();
      selected = result.session_id ?? sid;
      return result;
    } finally {
      update((previous) => {
        const current = previous.get(key);
        return current?.pending === token
          ? new Map(previous).set(key, {
              sid: selected,
              generation,
              includeContext: current.includeContext,
              outputType: current.outputType,
            })
          : previous;
      });
    }
  }

  const start = (input: string, options?: StartBindingOptions) =>
    submit(() => {
      const attachContext = options?.includeContext ?? includeContext;
      const resolvedOutputType =
        options?.outputType !== undefined ? options.outputType : selectedOutputType;
      return viewer!.startRun(
        input,
        sid,
        attachContext ? context : undefined,
        resolvedOutputType || undefined,
      );
    });
  const retry = (id: string) => submit(() => viewer!.controlRun(id, "retry"));

  function invalidate() {
    update((previous) => {
      const current = previous.get(key);
      return current?.sid === sid
        ? new Map(previous).set(key, {
            deleted: true,
            generation: generation + 1,
            includeContext: current?.includeContext,
            outputType: current?.outputType,
          })
        : previous;
    });
  }

  return {
    key,
    sid,
    generation,
    hasContext,
    contextLabel,
    includeContext,
    setIncludeContext,
    outputType,
    selectedOutputType,
    setOutputType,
    select,
    start,
    retry,
    pending: !!pending,
    deleted,
    invalidate,
  };
}

export type ChatBinding = ReturnType<typeof useChatBinding>;
