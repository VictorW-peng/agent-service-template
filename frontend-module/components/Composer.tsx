import { useLayoutEffect, useRef, type ReactNode } from "react";
import { ArrowUp, Square } from "lucide-react";

export interface ComposerProps {
  draft: string;
  setDraft: (value: string) => void;
  send: (input: string) => void;
  pending: boolean;
  active?: string | null;
  isStopping: boolean;
  stop: (id: string) => void;
  toolbarSlot?: ReactNode;
  placeholder?: string;
}

const MAX_HEIGHT = 160;

export function Composer({
  draft,
  setDraft,
  send,
  pending,
  active,
  isStopping,
  stop,
  toolbarSlot,
  placeholder = "输入你的问题…",
}: ComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
  }, [draft]);

  return (
    <form
      className="composer composer-box wrap"
      onSubmit={(e) => {
        e.preventDefault();
        void send(draft);
      }}
    >
      <textarea
        ref={textareaRef}
        className="composer-textarea"
        aria-label="本轮问题"
        placeholder={placeholder}
        rows={2}
        maxLength={16000}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void send(draft);
          }
        }}
      />
      <footer className="composer-bar">
        <div className="composer-toggles">
          {toolbarSlot}
          <small className="composer-hint">Enter 发送 · Shift + Enter 换行</small>
        </div>
        {active ? (
          <button
            type="button"
            className="stop-circle"
            disabled={pending || isStopping}
            onClick={() => stop(active)}
          >
            <Square size={13} fill="currentColor" aria-hidden="true" />
            <span className="sr-only">{isStopping ? "正在停止" : "停止本轮"}</span>
          </button>
        ) : (
          <button
            type="submit"
            className="primary send-circle"
            disabled={!draft.trim() || pending}
          >
            <ArrowUp size={17} strokeWidth={2.2} aria-hidden="true" />
            <span className="sr-only">发送</span>
          </button>
        )}
      </footer>
    </form>
  );
}
