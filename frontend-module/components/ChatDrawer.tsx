import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import type { ChatBinding } from "../core";
import { EmbeddedSurface } from "./ChatPanel";
import { useEmbeddedTheme } from "./useEmbeddedTheme";

const MIN_DRAWER_WIDTH = 360;
const MAX_DRAWER_WIDTH = 720;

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
  const resolvedTheme = useEmbeddedTheme(asideRef);
  const [customWidth, setCustomWidth] = useState<number | null>(null);
  const dragging = useRef(false);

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

  const clampWidth = useCallback((raw: number) => {
    const max = Math.min(MAX_DRAWER_WIDTH, Math.max(MIN_DRAWER_WIDTH, window.innerWidth - 28));
    return Math.round(Math.min(max, Math.max(MIN_DRAWER_WIDTH, raw)));
  }, []);

  useEffect(() => {
    const onMouseMove = (e: globalThis.MouseEvent) => {
      if (!dragging.current) return;
      setCustomWidth(clampWidth(window.innerWidth - e.clientX - 14));
    };
    const onMouseUp = () => {
      if (!dragging.current) return;
      dragging.current = false;
      document.body.style.userSelect = "";
    };
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
    };
  }, [clampWidth]);

  function startResize(e: MouseEvent<HTMLDivElement>) {
    e.preventDefault();
    dragging.current = true;
    document.body.style.userSelect = "none";
  }

  function resizeByKey(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const current = customWidth ?? asideRef.current?.getBoundingClientRect().width ?? 460;
    const delta = e.key === "ArrowLeft" ? 24 : -24;
    setCustomWidth(clampWidth(current + delta));
  }

  if (!open) return null;

  return (
    <aside
      ref={asideRef}
      className="agent-chat-root chat-drawer emb-drawer-frame"
      data-ag-theme={resolvedTheme}
      aria-label="对话助手"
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
        onDoubleClick={() => setCustomWidth(null)}
        onKeyDown={resizeByKey}
      />
      <EmbeddedSurface
        binding={binding}
        resolvedTheme={resolvedTheme}
        onClose={onClose}
        closeButtonRef={closeRef}
        closeTitle="收起助手"
      />
    </aside>
  );
}
