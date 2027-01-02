import type { ChatBinding } from "../core";
import { EmbeddedSurface } from "./ChatPanel";
import { useChatOverlay } from "./useChatOverlay";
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
  const { mounted, asideRef, closeButtonRef, close } = useChatOverlay(open, onClose);
  const resolvedTheme = useEmbeddedTheme(asideRef, open);
  const { customWidth, startResize, resetWidth, resizeByKey } = useDrawerResize(asideRef);

  if (!mounted) return null;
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
        live={open}
        onClose={close}
        closeButtonRef={closeButtonRef}
        closeTitle="收起助手"
      />
    </aside>
  );
}
