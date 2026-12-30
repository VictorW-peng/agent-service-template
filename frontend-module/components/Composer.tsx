import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import clsx from "clsx";
import { ArrowUp, Check, ChevronDown, FileJson, Square } from "lucide-react";
import type { OutputTypeInfo } from "../core";
import { AnchoredLayer } from "./ui/AnchoredLayer";
import { getAnchorTheme } from "./ui/theme";

export interface ComposerProps {
  draft: string;
  modelNotice?: string;
  setDraft: (value: string) => void;
  send: (input: string) => void;
  pending: boolean;
  active?: string | null;
  isStopping: boolean;
  stop: (id: string) => void;
  toolbarSlot?: ReactNode;
  outputTypes?: readonly OutputTypeInfo[];
  outputType?: string;
  onOutputTypeChange?: (next: string) => void;
  placeholder?: string;
}

const MAX_HEIGHT = 160;

export function Composer({
  draft,
  modelNotice,
  setDraft,
  send,
  pending,
  active,
  isStopping,
  stop,
  toolbarSlot,
  outputTypes,
  outputType = "",
  onOutputTypeChange,
  placeholder = "输入你的问题…",
}: ComposerProps) {
  const noticeId = useId();
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const formatBtnRef = useRef<HTMLButtonElement>(null);
  const [formatOpen, setFormatOpen] = useState(false);

  const hasOutputTypes = Boolean(outputTypes && outputTypes.length > 0);
  const selectedType = hasOutputTypes
    ? outputTypes!.find((item) => item.name === outputType)
    : undefined;
  const formatDisabled = pending || !!active;

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
  }, [draft]);

  const closeFormatMenu = (restoreFocus = false) => {
    setFormatOpen(false);
    if (restoreFocus) formatBtnRef.current?.focus();
  };

  const selectFormat = (next: string) => {
    onOutputTypeChange?.(next);
    closeFormatMenu(true);
  };

  return (
    <form
      className="composer composer-box wrap"
      onSubmit={(e) => {
        e.preventDefault();
        if (!modelNotice) void send(draft);
      }}
    >
      {modelNotice && <div id={noticeId} className="model-notice" role="status">{modelNotice}</div>}
      <textarea
        ref={textareaRef}
        className="composer-textarea"
        aria-label="本轮问题"
        aria-describedby={modelNotice ? noticeId : undefined}
        placeholder={placeholder}
        rows={2}
        maxLength={16000}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (!modelNotice) void send(draft);
          }
        }}
      />
      <footer className="composer-bar">
        <div className="composer-toggles">
          {hasOutputTypes && (
            <>
              <button
                ref={formatBtnRef}
                type="button"
                className={clsx("format-pill", Boolean(selectedType) && "selected")}
                aria-label={`回答格式：${selectedType ? selectedType.name : "普通回答"}`}
                aria-haspopup="listbox"
                aria-expanded={formatOpen && !formatDisabled}
                disabled={formatDisabled}
                title={selectedType ? selectedType.description : "切换本次回答的输出格式"}
                onClick={() => setFormatOpen((prev) => !prev)}
              >
                <FileJson size={13} aria-hidden="true" />
                <span className="format-pill-label">
                  回答格式：{selectedType ? selectedType.name : "普通回答"}
                </span>
                <ChevronDown size={13} aria-hidden="true" />
              </button>
              <AnchoredLayer
                anchor={formatBtnRef.current}
                open={formatOpen && !formatDisabled}
                placement="top"
                align="start"
                offset={8}
                theme={getAnchorTheme(formatBtnRef.current)}
                onClose={() => closeFormatMenu(true)}
                className="format-popover"
                role="listbox"
                ariaLabel="选择回答格式"
              >
                <div className="format-menu">
                  <button
                    type="button"
                    role="option"
                    aria-selected={!selectedType}
                    className={clsx("format-option", !selectedType && "active")}
                    onClick={() => selectFormat("")}
                  >
                    <div className="format-option-head">
                      <span className="format-option-name">普通回答</span>
                      {!selectedType && <Check size={14} aria-hidden="true" />}
                    </div>
                    <small className="format-option-desc">自然语言自由回答（默认）</small>
                  </button>
                  {outputTypes!.map((item) => {
                    const activeOption = selectedType?.name === item.name;
                    return (
                      <button
                        key={item.name}
                        type="button"
                        role="option"
                        aria-selected={activeOption}
                        className={clsx("format-option", activeOption && "active")}
                        onClick={() => selectFormat(item.name)}
                      >
                        <div className="format-option-head">
                          <span className="format-option-name">{item.name}</span>
                          {activeOption && <Check size={14} aria-hidden="true" />}
                        </div>
                        {item.description && (
                          <small className="format-option-desc">{item.description}</small>
                        )}
                      </button>
                    );
                  })}
                </div>
              </AnchoredLayer>
            </>
          )}
          {toolbarSlot}
          {!modelNotice && <small className="composer-hint">Enter 发送 · Shift + Enter 换行</small>}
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
            disabled={!!modelNotice || !draft.trim() || pending}
          >
            <ArrowUp size={17} strokeWidth={2.2} aria-hidden="true" />
            <span className="sr-only">发送</span>
          </button>
        )}
      </footer>
    </form>
  );
}
