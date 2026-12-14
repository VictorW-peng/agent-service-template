import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Conversation } from "./Conversation";
import { request, type AppInfo } from "./run";
import { useCopy } from "./useCopy";
import { useSession } from "./useSession";

type Selection = { key: string; context?: object; sessionId?: string };

export function useChatBinding({ key, context, sessionId }: Selection) {
  const [sid, select] = useState(sessionId);
  useEffect(() => select(sessionId), [key, sessionId]);
  return { key, context, sid, select };
}

export type ChatBinding = ReturnType<typeof useChatBinding>;

function unchanged() {}

export function ChatPanel({ binding }: { binding: ChatBinding }) {
  const [app, setApp] = useState<AppInfo>();
  const [appError, setAppError] = useState("");
  const [revision, setRevision] = useState(0);
  const { notice, copy } = useCopy();
  const { session, error } = useSession(binding.sid, revision, unchanged);
  useEffect(() => {
    request<AppInfo>("app").then(setApp).catch((e) => setAppError(e.message));
  }, []);
  return (
    <div className="chat-panel">
      {appError && <p role="alert">{appError}</p>}
      <Conversation
        key={JSON.stringify([binding.key, binding.sid])}
        app={app}
        sid={binding.sid}
        context={binding.context}
        session={session}
        readError={error}
        navigate={binding.select}
        refresh={() => setRevision((n) => n + 1)}
        changed={unchanged}
        copy={copy}
      />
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
