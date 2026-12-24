import { useCallback, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import {
  useTurnBranches,
  type ConfirmationRecord,
  type ConfirmingState,
  type OutputTypeInfo,
  type Run,
} from "../core";
import { Outline } from "./Outline";
import type { StepTraceEntry } from "./StepTrace";
import { TurnItem, type TurnActions } from "./TurnItem";

export interface MessageListProps {
  turns?: Run[];
  name?: string;
  outputTypes?: readonly OutputTypeInfo[];
  contextHeadRunId?: string | null;
  activeRunId?: string | null;
  isStopping?: boolean;
  paused?: boolean;
  confirming?: ConfirmingState | null;
  sticky: RefObject<boolean>;
  welcome?: ReactNode;
  children: ReactNode;
  copy: (text: string) => void;
  retry: (id: string) => void;
  openOriginal: (runId: string, citationNumber: number) => Promise<void> | void;
  sourcesMode?: "side" | "inline";
  activeSourcesRunId?: string | null;
  toggleSideSources?: (run: Run, highlightNumber?: number) => void;
  decideConfirmation?: (runId: string, confirmationId: string, decision: "approve" | "reject") => void;
  disabled: boolean;
  beforeAnswer?: (run: Run) => ReactNode;
  afterAnswer?: (run: Run) => ReactNode;
  extraActions?: (run: Run) => ReactNode;
  stepTraceEntries?: (run: Run) => readonly StepTraceEntry[] | undefined;
  renderConfirmation?: (record: ConfirmationRecord) => ReactNode;
}

export function MessageList({
  turns,
  name,
  outputTypes,
  contextHeadRunId = null,
  activeRunId = null,
  isStopping = false,
  paused = false,
  confirming = null,
  sticky,
  welcome,
  children,
  copy,
  retry,
  openOriginal,
  sourcesMode = "inline",
  activeSourcesRunId = null,
  toggleSideSources,
  decideConfirmation,
  disabled,
  beforeAnswer,
  afterAnswer,
  extraActions,
  stepTraceEntries,
  renderConfirmation,
}: MessageListProps) {
  const { groups, selectBranch } = useTurnBranches(turns);
  const [reading, setReading] = useState<string>();
  const [atEnd, setAtEnd] = useState(true);
  const scroll = useRef<HTMLDivElement>(null);
  const feed = useRef<HTMLDivElement>(null);
  const followedTop = useRef(0);
  const latest = groups.at(-1)?.selectedRun.run_id;
  const count = groups.length;

  // At most one active ConfirmCard is expanded at a time.
  const activeConfirmRunId = (() => {
    const activeMatch = activeRunId
      ? groups.find((g) => g.selectedRun.run_id === activeRunId && g.selectedRun.pending_confirmation != null)
      : undefined;
    if (activeMatch) return activeMatch.selectedRun.run_id;
    for (let i = groups.length - 1; i >= 0; i--) {
      if (groups[i].selectedRun.pending_confirmation != null) {
        return groups[i].selectedRun.run_id;
      }
    }
    return null;
  })();

  // Button actions must use the latest conversation even when a historical row is reused.
  const actions = useRef<TurnActions>({ copy, retry, selectBranch, openOriginal, toggleSideSources, decideConfirmation });
  useLayoutEffect(() => {
    actions.current = { copy, retry, selectBranch, openOriginal, toggleSideSources, decideConfirmation };
  });

  const jump = useCallback(
    (id: string) => {
      const area = scroll.current;
      const target = area?.querySelector("#" + CSS.escape(id));
      if (!area || !target) return;
      sticky.current = false;
      area.scrollTop += target.getBoundingClientRect().top - area.getBoundingClientRect().top;
      setReading(id);
    },
    [sticky],
  );

  function measure() {
    const area = scroll.current;
    if (!area || !feed.current) return;
    sticky.current = area.scrollHeight - area.scrollTop - area.clientHeight < 32;
    setAtEnd(sticky.current);
    if (sticky.current) {
      setReading(latest);
      return;
    }
    // Articles are ordered vertically. Find the first one crossing the reading line.
    const top = area.getBoundingClientRect().top + Math.min(100, area.clientHeight / 4);
    const articles = feed.current.children;
    let low = 0;
    let high = count;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (articles[mid].getBoundingClientRect().bottom > top) high = mid;
      else low = mid + 1;
    }
    setReading(articles[low]?.id);
  }

  useLayoutEffect(() => {
    const area = scroll.current;
    if (!area || !feed.current) return;
    const resize = () => {
      if (!sticky.current) return measure();
      area.scrollTop = area.scrollHeight;
      followedTop.current = area.scrollTop;
      setAtEnd(true);
      setReading(latest);
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(area);
    observer.observe(feed.current);
    return () => observer.disconnect();
  }, [latest, count, sticky]);

  return (
    <>
      <div
        className="scroll feed-scroll"
        ref={scroll}
        onScroll={(e) => {
          // A programmatic scroll can arrive after more content has already changed height.
          if (!sticky.current || e.currentTarget.scrollTop !== followedTop.current) measure();
        }}
      >
        {welcome ?? (
          <div className="wrap feed feed-inner" aria-label="对话记录" ref={feed}>
            {groups.map((group) => (
              <TurnItem
                key={group.original_run_id}
                group={group}
                actions={actions}
                name={name}
                outputTypes={outputTypes}
                contextHeadRunId={contextHeadRunId}
                showConfirmCard={group.selectedRun.run_id === activeConfirmRunId}
                isStopping={isStopping && group.selectedRun.run_id === activeRunId}
                paused={paused}
                confirming={group.selectedRun.run_id === activeConfirmRunId ? confirming : null}
                disabled={disabled}
                sourcesMode={sourcesMode}
                activeSourcesRunId={activeSourcesRunId}
                beforeAnswer={beforeAnswer}
                afterAnswer={afterAnswer}
                extraActions={extraActions}
                stepTraceEntries={stepTraceEntries}
                renderConfirmation={renderConfirmation}
              />
            ))}
            {children}
          </div>
        )}
      </div>
      {groups.length > 0 && <Outline groups={groups} current={reading} jump={jump} />}
      {!atEnd && (
        <button
          type="button"
          className="jump jump-bottom"
          onClick={() => {
            if (scroll.current) {
              scroll.current.scrollTop = scroll.current.scrollHeight;
              followedTop.current = scroll.current.scrollTop;
              measure();
            }
          }}
        >
          返回最新回答 ↓
        </button>
      )}
    </>
  );
}
