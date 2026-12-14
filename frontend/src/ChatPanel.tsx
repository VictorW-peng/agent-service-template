import { createContext, useContext, useEffect, type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { Conversation } from "./Conversation";
import { request, startRun, type AppInfo } from "./run";
import { useCopy } from "./useCopy";
import { useSession } from "./useSession";

type Entries = Map<string, { sid?: string; pending?: symbol; deleted?: boolean; generation?: number }>;
function useEntries() {
  return useState<Entries>(() => new Map());
}
const Bindings = createContext<ReturnType<typeof useEntries> | null>(null);

export function ChatBindings({ children }: { children: ReactNode }) {
  return <Bindings value={useEntries()}>{children}</Bindings>;
}

type Selection = { key: string; context?: object; sessionId?: string };

export function useChatBinding({ key, context, sessionId }: Selection) {
  const state = useContext(Bindings);
  if (!state) throw new Error("useChatBinding requires ChatBindings");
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

function unchanged() {}

export function ChatPanel({ binding }: { binding: ChatBinding }) {
  return <Panel key={JSON.stringify([binding.key, binding.sid, binding.generation])} binding={binding} />;
}

function Panel({ binding }: { binding: ChatBinding }) {
  const [app, setApp] = useState<AppInfo>();
  const [appError, setAppError] = useState("");
  const [revision, setRevision] = useState(0);
  const { notice, copy } = useCopy();
  const { session, error, deleted } = useSession(binding.sid, revision, unchanged);
  useEffect(() => {
    if (deleted) binding.invalidate();
  }, [deleted]);
  useEffect(() => {
    request<AppInfo>("app").then(setApp).catch((e) => setAppError(e.message));
  }, []);
  return (
    <div className="chat-panel">
      {appError && <p role="alert">{appError}</p>}
      {binding.deleted ? (
        <div role="alert">
          <p>会话不存在或已删除</p>
          <button onClick={() => binding.select()}>新建对话</button>
        </div>
      ) : <Conversation
        app={app}
        sid={binding.sid}
        start={binding.start}
        sending={binding.pending}
        session={session}
        readError={error}
        deleted={deleted}
        navigate={binding.select}
        refresh={() => setRevision((n) => n + 1)}
        changed={unchanged}
        copy={copy}
      />}
      {notice && <div role="status" className="notice">{notice}</div>}
    </div>
  );
}

export function ChatDrawer({ binding, open, onClose }: {
  binding: ChatBinding;
  open: boolean;
  onClose: () => void;
}) {
  const close = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (!open) return;
    const trigger = document.activeElement;
    close.current?.focus({ preventScroll: true });
    return () => {
      if (trigger instanceof HTMLElement) trigger.focus({ preventScroll: true });
    };
  }, [open]);
  if (!open) return null;
  return (
    <aside className="chat-drawer" aria-label="对话助手">
      <button ref={close} onClick={onClose}>收起助手</button>
      <ChatPanel binding={binding} />
    </aside>
  );
}
