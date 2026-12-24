import type { RefObject } from "react";
import { History, Minus, PanelRight, PictureInPicture2, Sparkles, SquarePen } from "lucide-react";
import type { WidgetLayout } from "../core";

export interface EmbeddedHeaderProps {
  appName: string;
  subtitle: string;
  historyOpen: boolean;
  onNewChat: () => void;
  onToggleHistory: () => void;
  layout?: WidgetLayout;
  onToggleLayout?: () => void;
  onClose?: () => void;
  closeButtonRef?: RefObject<HTMLButtonElement | null>;
  closeTitle?: string;
  disabled?: boolean;
}

export function EmbeddedHeader({
  appName,
  subtitle,
  historyOpen,
  onNewChat,
  onToggleHistory,
  layout,
  onToggleLayout,
  onClose,
  closeButtonRef,
  closeTitle = "收起助手",
  disabled = false,
}: EmbeddedHeaderProps) {
  return (
    <header className="emb-header">
      <div className="agent-identity">
        <span className="agent-logo" aria-hidden="true">
          <Sparkles size={16} />
        </span>
        <div className="agent-titles">
          <div className="agent-name-row">
            <span className="agent-name">{appName}</span>
            <span className="ai-tag">AI</span>
          </div>
          <span className="agent-subtitle" title={subtitle}>
            {subtitle}
          </span>
        </div>
      </div>

      <div className="header-actions">
        <button
          type="button"
          className="hdr-icon-btn"
          aria-label="新建对话"
          title="新建对话"
          disabled={disabled}
          onClick={onNewChat}
        >
          <SquarePen size={16} aria-hidden="true" />
        </button>

        <button
          type="button"
          className="hdr-icon-btn"
          aria-label="历史记录"
          title="历史记录"
          aria-pressed={historyOpen}
          disabled={disabled}
          onClick={onToggleHistory}
        >
          <History size={16} aria-hidden="true" />
        </button>

        {onToggleLayout && layout && (
          <button
            type="button"
            className="hdr-icon-btn"
            aria-label={layout === "floating" ? "切换为侧边栏停靠" : "切换为悬浮窗"}
            title={layout === "floating" ? "切换为右侧边栏停靠" : "切换为右下悬浮窗"}
            onClick={onToggleLayout}
          >
            {layout === "floating" ? (
              <PanelRight size={16} aria-hidden="true" />
            ) : (
              <PictureInPicture2 size={16} aria-hidden="true" />
            )}
          </button>
        )}

        {onClose && (
          <button
            ref={closeButtonRef}
            type="button"
            className="hdr-icon-btn"
            aria-label="收起助手"
            title={closeTitle}
            onClick={onClose}
          >
            <Minus size={16} aria-hidden="true" />
          </button>
        )}
      </div>
    </header>
  );
}
