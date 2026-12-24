import { useLayoutEffect, useRef } from "react";
import { useChatConfig, type ChatBinding } from "../core";
import { ChatPanel } from "./ChatPanel";

export function ChatDrawer({ binding, open, onClose }: {
  binding: ChatBinding;
  open: boolean;
  onClose: () => void;
}) {
  const { resolveTheme } = useChatConfig();
  const resolvedTheme = resolveTheme("embedded");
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
    <aside className="agent-chat-root chat-drawer" data-ag-theme={resolvedTheme} aria-label="对话助手">
      <button type="button" ref={close} onClick={onClose}>
        收起助手
      </button>
      <ChatPanel binding={binding} />
    </aside>
  );
}
