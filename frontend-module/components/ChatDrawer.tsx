import { useLayoutEffect, useRef } from "react";
import type { ChatBinding } from "../core";
import { EmbeddedSurface } from "./ChatPanel";
import { useDrawerResize } from "./useDrawerResize";
import { useEmbeddedTheme } from "./useEmbeddedTheme";

export function ChatDrawer({
  binding,
  open,
  onClose,
}: {
  binding: ChatBinding;
  open: boolean;
  onClose: () => void;
}) {
  const asideRef = useRef<HTMLElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const resolvedTheme = useEmbeddedTheme(asideRef, open);
  const { customWidth, startResize, resetWidth, resizeByKey } = useDrawerResize(asideRef);

  useLayoutEffect(() => {
    if (!open) return;
    const trigger = document.activeElement;
    closeRef.current?.focus({ preventScroll: true });
    return () => {
      if (trigger instanceof HTMLElement && trigger.isConnected) {
        trigger.focus({ preventScroll: true });
      }
    };
  }, [open]);

  return (
    <aside
      ref={asideRef}
      className="agent-chat-root chat-drawer emb-drawer-frame"
      data-ag-theme={resolvedTheme}
      aria-label="对话助手"
      hidden={!open}
      style={customWidth ? { width: `${customWidth}px` } : undefined}
    >
      <div
        className="drawer-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="拖拽调整侧栏宽度"
        title="拖拽可微调侧栏宽度（双击恢复默认）"
        tabIndex={0}
        onMouseDown={startResize}
        onDoubleClick={resetWidth}
        onKeyDown={resizeByKey}
      />
      <EmbeddedSurface
        binding={binding}
        resolvedTheme={resolvedTheme}
        open={open}
        onClose={onClose}
        closeButtonRef={closeRef}
        closeTitle="收起助手"
      />
    </aside>
  );
}
