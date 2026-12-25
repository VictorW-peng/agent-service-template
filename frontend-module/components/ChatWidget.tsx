import { useCallback, useLayoutEffect, useRef, useState } from "react";
import clsx from "clsx";
import { Sparkles } from "lucide-react";
import type { ChatBinding, WidgetLayout } from "../core";
import { EmbeddedSurface, type EmbeddedActivity } from "./ChatPanel";
import { useDrawerResize } from "./useDrawerResize";
import { useEmbeddedTheme } from "./useEmbeddedTheme";

export interface ChatWidgetProps {
  binding: ChatBinding;
  defaultLayout?: WidgetLayout;
  defaultOpen?: boolean;
}

export function ChatWidget({
  binding,
  defaultLayout = "floating",
  defaultOpen = false,
}: ChatWidgetProps) {
  const anchorRef = useRef<HTMLDivElement>(null);
  const asideRef = useRef<HTMLElement>(null);
  const fabRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const [open, setOpen] = useState(defaultOpen);
  const [layout, setLayout] = useState<WidgetLayout>(defaultLayout);
  const resolvedTheme = useEmbeddedTheme(anchorRef, open);
  const { customWidth, startResize, resetWidth, resizeByKey } = useDrawerResize(asideRef);
  const [appName, setAppName] = useState("");
  const [activity, setActivity] = useState<EmbeddedActivity>({
    activeRunCount: 0,
    pendingConfirmationCount: 0,
  });
  const didMount = useRef(false);

  useLayoutEffect(() => {
    if (!didMount.current) {
      didMount.current = true;
      return;
    }
    if (open) {
      closeRef.current?.focus({ preventScroll: true });
    } else {
      const target = fabRef.current ?? triggerRef.current;
      if (target && target.isConnected) {
        target.focus({ preventScroll: true });
      }
    }
  }, [open]);

  function handleOpen() {
    triggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setOpen(true);
  }

  function handleMinimize() {
    setOpen(false);
  }

  function handleToggleLayout() {
    setLayout((prev) => (prev === "floating" ? "drawer" : "floating"));
  }

  const handleActivityChange = useCallback((next: EmbeddedActivity) => {
    setActivity((prev) =>
      prev.activeRunCount === next.activeRunCount &&
      prev.pendingConfirmationCount === next.pendingConfirmationCount
        ? prev
        : next,
    );
  }, []);

  const pendingCount = activity.pendingConfirmationCount;
  const activeCount = activity.activeRunCount;
  const fabLabel =
    pendingCount > 0
      ? `展开 AI 助手（${pendingCount} 项待确认）`
      : activeCount > 0
        ? "展开 AI 助手（运行中）"
        : "展开 AI 助手";
  const fabTooltip =
    pendingCount > 0
      ? `有 ${pendingCount} 项操作待你确认 · 点击展开`
      : activeCount > 0
        ? "AI 助手正在运行中 · 点击展开"
        : `点击展开${appName ? ` ${appName}` : " AI 助手"}`;

  return (
    <div ref={anchorRef} className="emb-widget-anchor">
      <aside
        ref={asideRef}
        className={clsx(
          "agent-chat-root",
          layout === "drawer" ? "chat-drawer emb-drawer-frame" : "emb-floating-frame",
        )}
        data-ag-theme={resolvedTheme}
        data-widget-layout={layout}
        aria-label="对话助手"
        hidden={!open}
        style={layout === "drawer" && customWidth ? { width: `${customWidth}px` } : undefined}
      >
        {layout === "drawer" && (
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
        )}
        <EmbeddedSurface
          binding={binding}
          resolvedTheme={resolvedTheme}
          open={open}
          layout={layout}
          onToggleLayout={handleToggleLayout}
          onClose={handleMinimize}
          closeButtonRef={closeRef}
          closeTitle="收起至右下角悬浮球"
          onActivityChange={handleActivityChange}
          onAppNameChange={setAppName}
        />
      </aside>

      {!open && (
        <button
          ref={fabRef}
          type="button"
          className={clsx(
            "ag-launcher-fab",
            pendingCount > 0 && "has-pending",
            pendingCount === 0 && activeCount > 0 && "is-running",
          )}
          data-ag-theme={resolvedTheme}
          data-active-runs={activeCount}
          data-pending-confirmations={pendingCount}
          aria-label={fabLabel}
          onClick={handleOpen}
        >
          <span className="fab-tooltip" aria-hidden="true">
            {fabTooltip}
          </span>
          <Sparkles size={24} aria-hidden="true" />
          {pendingCount > 0 ? (
            <span className="fab-badge fab-badge-confirm" aria-hidden="true">
              {pendingCount}
            </span>
          ) : activeCount > 0 ? (
            <span className="fab-badge fab-badge-running" aria-hidden="true">
              {activeCount}
            </span>
          ) : null}
        </button>
      )}
    </div>
  );
}
