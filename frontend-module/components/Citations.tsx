import { useCallback, useEffect, useRef, useState } from "react";
import clsx from "clsx";
import { BookOpen, ExternalLink, X } from "lucide-react";
import type { Citation, ResolvedTheme } from "../core";
import { AnchoredLayer } from "./ui/AnchoredLayer";

let activeBadgeClose: (() => void) | null = null;

function formatMs(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

export function formatCitationLocation(location?: Citation["location"]): string | null {
  if (!location) return null;
  const record = location as Record<string, string | number | undefined>;
  if (typeof record.page === "number") return `第 ${record.page} 页`;
  if (typeof record.section === "number") return `第 ${record.section} 节`;
  if (typeof record.block === "number") return `第 ${record.block} 段`;
  if (typeof record.slide === "number") return `第 ${record.slide} 页幻灯片`;
  if (typeof record.sheet === "string" && typeof record.row_start === "number") {
    const end = typeof record.row_end === "number" ? record.row_end : record.row_start;
    return end === record.row_start
      ? `${record.sheet} 第 ${record.row_start} 行`
      : `${record.sheet} 第 ${record.row_start}-${end} 行`;
  }
  if (typeof record.start_ms === "number" || typeof record.end_ms === "number") {
    const start = typeof record.start_ms === "number" ? record.start_ms : 0;
    const end = typeof record.end_ms === "number" ? record.end_ms : start;
    return `${formatMs(start)}-${formatMs(end)}`;
  }
  if (typeof record.start === "number" || typeof record.end === "number") {
    const start = typeof record.start === "number" ? record.start : 0;
    const end = typeof record.end === "number" ? record.end : start;
    return `位置 ${start}-${end}`;
  }
  const entries = Object.entries(record).filter(([, value]) => value !== undefined && value !== null && value !== "");
  if (entries.length === 0) return null;
  return entries.map(([k, v]) => `${k}: ${v}`).join(" · ");
}

function detectTheme(el: HTMLElement | null, explicit?: ResolvedTheme): ResolvedTheme {
  if (explicit) return explicit;
  const attr = el?.closest("[data-ag-theme]")?.getAttribute("data-ag-theme");
  return attr === "dark" ? "dark" : "light";
}

export interface CitationBadgeProps {
  citation: Citation;
  onOpenOriginal: (citationNumber: number) => Promise<void> | void;
  onSelectSource?: (citationNumber: number) => void;
  theme?: ResolvedTheme;
  className?: string;
}

export function CitationBadge({
  citation,
  onOpenOriginal,
  onSelectSource,
  theme,
  className,
}: CitationBadgeProps) {
  const buttonRef = useRef<HTMLButtonElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [opening, setOpening] = useState(false);

  const cancelClose = useCallback(() => {
    if (closeTimer.current !== undefined) {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = undefined;
    }
  }, []);

  const closeImmediately = useCallback(() => {
    cancelClose();
    setPinned(false);
    setOpen(false);
    if (activeBadgeClose === closeImmediately) {
      activeBadgeClose = null;
    }
  }, [cancelClose]);

  const openCard = useCallback(() => {
    cancelClose();
    if (activeBadgeClose && activeBadgeClose !== closeImmediately) {
      activeBadgeClose();
    }
    activeBadgeClose = closeImmediately;
    setOpen(true);
  }, [cancelClose, closeImmediately]);

  const scheduleClose = useCallback(() => {
    if (pinned) return;
    cancelClose();
    closeTimer.current = window.setTimeout(() => {
      closeTimer.current = undefined;
      setOpen(false);
      if (activeBadgeClose === closeImmediately) {
        activeBadgeClose = null;
      }
    }, 180);
  }, [pinned, cancelClose, closeImmediately]);

  useEffect(() => {
    return () => {
      cancelClose();
      if (activeBadgeClose === closeImmediately) {
        activeBadgeClose = null;
      }
    };
  }, [cancelClose, closeImmediately]);

  const handleOpenOriginal = async () => {
    if (opening) return;
    setOpening(true);
    try {
      await onOpenOriginal(citation.number);
    } finally {
      setOpening(false);
    }
  };

  const resolvedTheme = detectTheme(buttonRef.current, theme);
  const locationText = formatCitationLocation(citation.location);

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        className={clsx("cite-badge", open && "active", className)}
        data-citation={citation.number}
        aria-label={`引用 ${citation.number}：${citation.title}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        onMouseEnter={openCard}
        onMouseLeave={scheduleClose}
        onFocus={openCard}
        onBlur={(e) => {
          const next = e.relatedTarget;
          if (next instanceof Node && (cardRef.current?.contains(next) || buttonRef.current?.contains(next))) {
            return;
          }
          scheduleClose();
        }}
        onClick={(e) => {
          e.stopPropagation();
          if (open && pinned) {
            closeImmediately();
          } else {
            openCard();
            setPinned(true);
          }
        }}
      >
        {citation.number}
      </button>
      <AnchoredLayer
        anchor={buttonRef.current}
        open={open}
        placement="top"
        align="center"
        offset={8}
        theme={resolvedTheme}
        onClose={closeImmediately}
        className="cite-hover-card"
        role="dialog"
        ariaLabel={`引用 ${citation.number} 出处预览`}
      >
        <div
          ref={cardRef}
          className="cite-hover-body"
          onMouseEnter={cancelClose}
          onMouseLeave={scheduleClose}
          onBlur={(e) => {
            const next = e.relatedTarget;
            if (next instanceof Node && (cardRef.current?.contains(next) || buttonRef.current?.contains(next))) {
              return;
            }
            if (!pinned) scheduleClose();
          }}
        >
          <div className="cite-card-meta">
            <span className="cite-card-num">[{citation.number}]</span>
            <span className="badge badge-neutral">{citation.library}</span>
            {citation.version && <span className="badge badge-neutral">{citation.version}</span>}
            {locationText && <span className="cite-card-loc">{locationText}</span>}
          </div>
          <div className="cite-card-title">{citation.title}</div>
          <div className="cite-card-actions">
            <button
              type="button"
              className="source-open"
              disabled={opening}
              onClick={() => void handleOpenOriginal()}
            >
              <ExternalLink size={12} aria-hidden="true" />
              <span>{opening ? "正在鉴权…" : "打开原文"}</span>
            </button>
            {onSelectSource && (
              <button
                type="button"
                className="cite-card-all"
                onClick={() => {
                  closeImmediately();
                  onSelectSource(citation.number);
                }}
              >
                查看全部资料
              </button>
            )}
          </div>
        </div>
      </AnchoredLayer>
    </>
  );
}

export interface CitationSummaryPillProps {
  citations: readonly Citation[];
  active?: boolean;
  onClick: () => void;
}

export function CitationSummaryPill({ citations, active = false, onClick }: CitationSummaryPillProps) {
  if (citations.length === 0) return null;
  return (
    <button
      type="button"
      className={clsx("sources-pill", active && "active")}
      aria-expanded={active}
      onClick={onClick}
    >
      <BookOpen size={14} aria-hidden="true" />
      <span>已参考 {citations.length} 份资料</span>
    </button>
  );
}

export interface SourcesPanelProps {
  runId: string;
  citations: readonly Citation[];
  highlightedNumber?: number | null;
  variant: "side" | "inline";
  onOpenOriginal: (runId: string, citationNumber: number) => Promise<void> | void;
  onClose: () => void;
}

export function SourcesPanel({
  runId,
  citations,
  highlightedNumber = null,
  variant,
  onOpenOriginal,
  onClose,
}: SourcesPanelProps) {
  const [openingNumber, setOpeningNumber] = useState<number | null>(null);

  if (citations.length === 0) return null;

  const handleOpen = async (citationNumber: number) => {
    if (openingNumber !== null) return;
    setOpeningNumber(citationNumber);
    try {
      await onOpenOriginal(runId, citationNumber);
    } finally {
      setOpeningNumber(null);
    }
  };

  const list = (
    <div className="sources-body">
      {citations.map((citation) => {
        const locationText = formatCitationLocation(citation.location);
        const isOpening = openingNumber === citation.number;
        return (
          <div
            key={`${citation.number}:${citation.document_id}:${citation.chunk_id}`}
            className={clsx("source-card", highlightedNumber === citation.number && "highlighted")}
            data-citation={citation.number}
          >
            <div className="source-meta">
              <span className="cite-card-num">[{citation.number}]</span>
              <span className="badge badge-neutral">{citation.library}</span>
              {citation.version && <span className="badge badge-neutral">{citation.version}</span>}
              {locationText && <span className="source-loc">{locationText}</span>}
            </div>
            <div className="source-title">{citation.title}</div>
            <button
              type="button"
              className="source-open"
              disabled={isOpening}
              onClick={() => void handleOpen(citation.number)}
            >
              <ExternalLink size={12} aria-hidden="true" />
              <span>{isOpening ? "正在鉴权…" : "打开原文"}</span>
            </button>
          </div>
        );
      })}
    </div>
  );

  if (variant === "side") {
    return (
      <>
        <button
          type="button"
          className="sources-shade"
          aria-label="关闭参考资料"
          tabIndex={-1}
          onClick={onClose}
        />
        <aside className="sources-panel" aria-label="参考资料">
          <div className="sources-head">
            <span>参考资料（{citations.length}）</span>
            <button
              type="button"
              className="icon-btn"
              aria-label="关闭参考资料"
              title="关闭参考资料"
              onClick={onClose}
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>
          {list}
        </aside>
      </>
    );
  }

  return (
    <section className="inline-sources" aria-label="参考资料">
      <div className="inline-sources-head">
        <span>参考资料（{citations.length}）</span>
        <button
          type="button"
          className="icon-btn inline-sources-close"
          aria-label="收起参考资料"
          title="收起参考资料"
          onClick={onClose}
        >
          <X size={14} aria-hidden="true" />
        </button>
      </div>
      {list}
    </section>
  );
}
