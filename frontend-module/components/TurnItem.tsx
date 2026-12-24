import { memo, type ReactNode, type RefObject } from "react";
import { ChevronLeft, ChevronRight, Copy, RotateCcw, Sparkles } from "lucide-react";
import type { ConfirmationRecord, ConfirmingState, Run, TurnBranchGroup } from "../core";
import { Answer } from "./Answer";
import { ConfirmCard } from "./ConfirmCard";
import { DebugPopover } from "./DebugPopover";
import { StepTrace, type StepTraceEntry } from "./StepTrace";
import { statusLabel } from "./status";

export interface TurnActions {
  copy: (text: string) => void;
  retry: (id: string) => void;
  selectBranch: (originalRunId: string, index: number, attemptCount: number) => void;
  decideConfirmation?: (runId: string, confirmationId: string, decision: "approve" | "reject") => void;
}

export interface TurnItemProps {
  group: TurnBranchGroup;
  name?: string;
  contextHeadRunId?: string | null;
  disabled: boolean;
  actions: RefObject<TurnActions>;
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

function isWaitingForOutput(run: Run): boolean {
  return (
    (run.status === "accepted" || run.status === "running") &&
    !run.answer &&
    !run.structured_output &&
    !run.pending_confirmation &&
    run.tools.length === 0
  );
}

export const TurnItem = memo(function TurnItem({
  group,
  name,
  contextHeadRunId = null,
  disabled,
  actions,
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
  const waiting = isWaitingForOutput(r);
  const terminal = !["accepted", "running", "stopping"].includes(r.status);
  const activeConfirmation = showConfirmCard ? r.pending_confirmation ?? null : null;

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
        {waiting && (
          <div className="waiting-box" role="status" aria-live="polite">
            <span className="dots" aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
            <span>正在处理请求…</span>
          </div>
        )}
        <Answer text={r.answer} streaming={streaming} />
        {afterAnswer?.(r)}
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
          {r.answer && (
            <button
              type="button"
              className="action-btn"
              onClick={() => actions.current.copy(r.answer)}
            >
              <Copy size={13} aria-hidden="true" />
              复制回答
            </button>
          )}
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
