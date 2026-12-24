import { memo, useCallback, useState, type ReactNode, type RefObject } from "react";
import { Braces, ChevronLeft, ChevronRight, Copy, RotateCcw, Sparkles } from "lucide-react";
import type {
  Citation,
  ConfirmationRecord,
  ConfirmingState,
  OutputTypeInfo,
  Run,
  TurnBranchGroup,
} from "../core";
import { Answer } from "./Answer";
import { CitationBadge, CitationSummaryPill, SourcesPanel } from "./Citations";
import { ConfirmCard } from "./ConfirmCard";
import { DebugPopover } from "./DebugPopover";
import { StepTrace, type StepTraceEntry } from "./StepTrace";
import { StructuredCard } from "./StructuredCard";
import { statusLabel } from "./status";

export interface TurnActions {
  copy: (text: string) => void;
  retry: (id: string) => void;
  selectBranch: (originalRunId: string, index: number, attemptCount: number) => void;
  openOriginal: (runId: string, citationNumber: number) => Promise<void> | void;
  toggleSideSources?: (run: Run, highlightNumber?: number) => void;
  decideConfirmation?: (runId: string, confirmationId: string, decision: "approve" | "reject") => void;
}

export interface TurnItemProps {
  group: TurnBranchGroup;
  name?: string;
  outputTypes?: readonly OutputTypeInfo[];
  contextHeadRunId?: string | null;
  disabled: boolean;
  actions: RefObject<TurnActions>;
  sourcesMode?: "side" | "inline";
  activeSourcesRunId?: string | null;
  showConfirmCard?: boolean;
  isStopping?: boolean;
  paused?: boolean;
  confirming?: ConfirmingState | null;
  beforeAnswer?: (run: Run) => ReactNode;
  afterAnswer?: (run: Run) => ReactNode;
  extraActions?: (run: Run) => ReactNode;
  stepTraceEntries?: (run: Run) => readonly StepTraceEntry[] | undefined;
  renderConfirmation?: (record: ConfirmationRecord) => ReactNode;
}

function getWaitingMessage(run: Run): string | null {
  if (run.status !== "accepted" && run.status !== "running") return null;
  if (run.answer || run.structured_output || run.pending_confirmation) return null;
  if (run.tools.some((t) => t.status === "running")) return null;
  if (run.tools.some((t) => t.source === "knowledge" || t.name === "search_knowledge")) {
    return "正在核验依据并准备回答…";
  }
  if (run.tools.length > 0) {
    return "正在整理结果并准备回答…";
  }
  return "正在处理并核验请求…";
}

export const TurnItem = memo(function TurnItem({
  group,
  name,
  outputTypes,
  contextHeadRunId = null,
  disabled,
  actions,
  sourcesMode = "inline",
  activeSourcesRunId = null,
  showConfirmCard = false,
  isStopping = false,
  paused = false,
  confirming = null,
  beforeAnswer,
  afterAnswer,
  extraActions,
  stepTraceEntries,
  renderConfirmation,
}: TurnItemProps) {
  const { selectedRun: r, selectedIndex, attempts, original_run_id } = group;
  const streaming = r.status === "running" || r.status === "stopping";
  const waitingMessage = getWaitingMessage(r);
  const terminal = !["accepted", "running", "stopping"].includes(r.status);
  const citations = r.citations ?? [];
  const hasStructuredOutput = r.status === "completed" && r.structured_output != null;
  const showTargetFormatBadge = Boolean(r.output_type) && !hasStructuredOutput;
  const activeConfirmation = showConfirmCard ? r.pending_confirmation ?? null : null;

  const [inlineSources, setInlineSources] = useState<{ runId: string; highlight: number | null } | null>(null);
  const inlineOpen = sourcesMode === "inline" && inlineSources?.runId === r.run_id && citations.length > 0;
  const sourcesActive = sourcesMode === "side" ? activeSourcesRunId === r.run_id : inlineOpen;

  const handleToggleSources = useCallback(
    (highlightNumber?: number) => {
      if (sourcesMode === "side" && actions.current.toggleSideSources) {
        actions.current.toggleSideSources(r, highlightNumber);
        return;
      }
      setInlineSources((prev) => {
        if (prev?.runId === r.run_id && highlightNumber === undefined) return null;
        return { runId: r.run_id, highlight: highlightNumber ?? null };
      });
    },
    [sourcesMode, actions, r],
  );

  const renderCitation = useCallback(
    (_num: number, citation: Citation) => (
      <CitationBadge
        citation={citation}
        onOpenOriginal={(n) => actions.current.openOriginal(r.run_id, n)}
        onSelectSource={(n) => handleToggleSources(n)}
      />
    ),
    [actions, r.run_id, handleToggleSources],
  );

  return (
    <article id={r.run_id} className="turn">
      <div className="user-row">
        <p className="question user-bubble">{r.input}</p>
      </div>
      <div className="assistant-row">
        {name && (
          <div className="speaker">
            <span className="mark" aria-hidden="true">
              <Sparkles size={13} />
            </span>
            <span>{name}</span>
          </div>
        )}
        <StepTrace
          run={r}
          extraEntries={stepTraceEntries?.(r)}
          renderConfirmation={renderConfirmation}
        />
        {beforeAnswer?.(r)}
        {showTargetFormatBadge && (
          <div className="target-format-row">
            <span className="target-format-badge">
              <Braces size={12} aria-hidden="true" />
              <span>目标格式：{r.output_type}</span>
              <span className="target-format-sep" aria-hidden="true">·</span>
              <span>{statusLabel(r)}</span>
            </span>
          </div>
        )}
        {waitingMessage && (
          <div className="waiting-box" role="status" aria-live="polite">
            <span className="dots" aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
            <span>{waitingMessage}</span>
          </div>
        )}
        <Answer
          text={r.answer}
          streaming={streaming}
          citations={citations}
          renderCitation={renderCitation}
        />
        {hasStructuredOutput && (
          <StructuredCard
            runId={r.run_id}
            outputType={r.output_type || "structured"}
            outputTypes={outputTypes}
            output={r.structured_output!}
            citations={citations}
            copy={(text) => actions.current.copy(text)}
            onOpenOriginal={(num) => actions.current.openOriginal(r.run_id, num)}
            onSelectSource={(num) => handleToggleSources(num)}
          />
        )}
        {afterAnswer?.(r)}
        {citations.length > 0 && (
          <div className="citations-summary-row">
            <CitationSummaryPill
              citations={citations}
              active={sourcesActive}
              onClick={() => handleToggleSources()}
            />
          </div>
        )}
        {inlineOpen && (
          <SourcesPanel
            runId={r.run_id}
            citations={citations}
            highlightedNumber={inlineSources?.highlight ?? null}
            variant="inline"
            onOpenOriginal={(rid, num) => actions.current.openOriginal(rid, num)}
            onClose={() => setInlineSources(null)}
          />
        )}
        {activeConfirmation && (
          <ConfirmCard
            confirmation={activeConfirmation}
            runStatus={r.status}
            isStopping={isStopping}
            paused={paused}
            submittingDecision={
              confirming?.id === activeConfirmation.confirmation_id ? confirming.decision : null
            }
            onDecide={(decision) =>
              actions.current.decideConfirmation?.(r.run_id, activeConfirmation.confirmation_id, decision)
            }
          />
        )}
        {r.error && (
          <p role="alert" className="error-banner">
            {r.error}
          </p>
        )}
        <div className="actions turn-footer">
          {attempts.length > 1 && (
            <div className="branch-switcher" role="group" aria-label="重试版本切换">
              <button
                type="button"
                aria-label="上一版本"
                disabled={selectedIndex <= 0}
                onClick={() => actions.current.selectBranch(original_run_id, selectedIndex - 1, attempts.length)}
              >
                <ChevronLeft size={14} aria-hidden="true" />
              </button>
              <span aria-live="polite">
                {selectedIndex + 1} / {attempts.length}
              </span>
              <button
                type="button"
                aria-label="下一版本"
                disabled={selectedIndex >= attempts.length - 1}
                onClick={() => actions.current.selectBranch(original_run_id, selectedIndex + 1, attempts.length)}
              >
                <ChevronRight size={14} aria-hidden="true" />
              </button>
            </div>
          )}
          <small className="turn-status">{statusLabel(r)}</small>
          {r.answer ? (
            <button
              type="button"
              className="action-btn"
              onClick={() => actions.current.copy(r.answer)}
            >
              <Copy size={13} aria-hidden="true" />
              复制回答
            </button>
          ) : hasStructuredOutput ? (
            <button
              type="button"
              className="action-btn"
              onClick={() => actions.current.copy(JSON.stringify(r.structured_output, null, 2))}
            >
              <Copy size={13} aria-hidden="true" />
              复制 JSON
            </button>
          ) : null}
          {terminal && (
            <button
              type="button"
              className="action-btn"
              disabled={disabled}
              onClick={() => actions.current.retry(r.run_id)}
            >
              <RotateCcw size={13} aria-hidden="true" />
              {r.status === "completed" ? "重新生成" : "重试"}
            </button>
          )}
          <DebugPopover
            run={r}
            contextHeadRunId={contextHeadRunId}
            copy={(text) => actions.current.copy(text)}
          />
          {extraActions?.(r)}
        </div>
      </div>
    </article>
  );
});
