import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import clsx from "clsx";
import { Sparkles } from "lucide-react";
import type { ChatBinding, WidgetLayout } from "../core";
import { EmbeddedSurface, type EmbeddedActivity } from "./ChatPanel";
import { useEmbeddedTheme } from "./useEmbeddedTheme";

const MIN_DRAWER_WIDTH = 360;
const MAX_DRAWER_WIDTH = 720;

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
  const resolvedTheme = useEmbeddedTheme(anchorRef);

  const [open, setOpen] = useState(defaultOpen);
  const [layout, setLayout] = useState<WidgetLayout>(defaultLayout);
  const [customWidth, setCustomWidth] = useState<number | null>(null);
  const [appName, setAppName] = useState("");
  const [activity, setActivity] = useState<EmbeddedActivity>({
    activeRunCount: 0,
    pendingConfirmationCount: 0,
  });
  const dragging = useRef(false);
  const didMount = useRef(false);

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
            onDoubleClick={() => setCustomWidth(null)}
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
