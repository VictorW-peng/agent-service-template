import { memo, type ReactNode, type RefObject } from "react";
import { ChevronLeft, ChevronRight, Copy, RotateCcw, Sparkles } from "lucide-react";
import type { Run, TurnBranchGroup } from "../core";
import { Answer } from "./Answer";
import { statusLabel } from "./RunDetails";

export interface TurnActions {
  copy: (text: string) => void;
  retry: (id: string) => void;
  showDetail?: (id: string, button: HTMLButtonElement) => void;
  selectBranch: (originalRunId: string, index: number, attemptCount: number) => void;
}

export interface TurnItemProps {
  group: TurnBranchGroup;
  name?: string;
  disabled: boolean;
  actions: RefObject<TurnActions>;
  beforeAnswer?: (run: Run) => ReactNode;
  afterAnswer?: (run: Run) => ReactNode;
  extraActions?: (run: Run) => ReactNode;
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
  disabled,
  actions,
  beforeAnswer,
  afterAnswer,
  extraActions,
}: TurnItemProps) {
  const { selectedRun: r, selectedIndex, attempts, original_run_id } = group;
  const streaming = r.status === "running" || r.status === "stopping";
  const waiting = isWaitingForOutput(r);
  const terminal = !["accepted", "running", "stopping"].includes(r.status);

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
        {r.error && (
          <p role="alert" className="error-banner">
            {r.error} · {r.run_id}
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
          {actions.current.showDetail && (
            <button
              type="button"
              className="action-btn"
              onClick={(e) => actions.current.showDetail?.(r.run_id, e.currentTarget)}
            >
              运行详情
            </button>
          )}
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
          {extraActions?.(r)}
        </div>
      </div>
    </article>
  );
});
