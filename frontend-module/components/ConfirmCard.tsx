import { useEffect, useMemo, useRef, useState } from "react";
import clsx from "clsx";
import { AlertTriangle, Check, Clock, Loader2, ShieldAlert, X } from "lucide-react";
import type {
  ConfirmationExecution,
  ConfirmationRecord,
  ConfirmationResolution,
  PendingConfirmation,
  Status,
} from "../core";

export interface ConfirmCardProps {
  confirmation: PendingConfirmation;
  runStatus: Status;
  isStopping?: boolean;
  paused?: boolean;
  submittingDecision?: "approve" | "reject" | null;
  onDecide: (decision: "approve" | "reject") => void;
}

function remainingSeconds(expiresAt: string): number {
  const target = Date.parse(expiresAt);
  if (!Number.isFinite(target)) return 0;
  return Math.max(0, Math.ceil((target - Date.now()) / 1000));
}

function formatParameters(parameters: Record<string, unknown>): string {
  try {
    return JSON.stringify(parameters ?? {}, null, 2);
  } catch {
    return "{}";
  }
}

export function ConfirmCard({
  confirmation,
  runStatus,
  isStopping = false,
  paused = false,
  submittingDecision = null,
  onDecide,
}: ConfirmCardProps) {
  const [remaining, setRemaining] = useState(() => remainingSeconds(confirmation.expires_at));
  const clickedRef = useRef<string | null>(null);

  useEffect(() => {
    clickedRef.current = null;
    const sync = () => setRemaining(remainingSeconds(confirmation.expires_at));
    sync();
    const timer = window.setInterval(sync, 1000);
    return () => window.clearInterval(timer);
  }, [confirmation.confirmation_id, confirmation.expires_at]);

  const paramsText = useMemo(() => formatParameters(confirmation.parameters), [confirmation.parameters]);
  const stopping = isStopping || runStatus === "stopping";
  const ended = runStatus !== "running" && runStatus !== "accepted";
  const expired = remaining <= 0;
  const submitting = submittingDecision !== null;
  const disabled = submitting || stopping || ended || expired || paused;

  useEffect(() => {
    if (!submitting) {
      clickedRef.current = null;
    }
  }, [submitting]);

  let statusPill = `剩余 ${remaining}s`;
  let statusNotice = "";
  if (stopping) {
    statusPill = "正在停止";
    statusNotice = "正在停止本轮运行，当前确认请求已锁定，无法继续操作。";
  } else if (paused) {
    statusPill = "已暂停";
    statusNotice = "当前访问权限已暂停，无法提交确认决定。";
  } else if (ended) {
    statusPill = "已结束";
    statusNotice = "本轮运行已结束，该确认请求已失效。";
  } else if (expired) {
    statusPill = "已超时";
    statusNotice = "该确认请求已超过有效时间，操作按钮已锁定。";
  }

  function handleClick(decision: "approve" | "reject") {
    if (disabled || clickedRef.current === confirmation.confirmation_id) return;
    clickedRef.current = confirmation.confirmation_id;
    onDecide(decision);
  }

  return (
    <section
      className={clsx("confirm-card", (stopping || ended || expired || paused) && "is-locked")}
      role="region"
      aria-label="操作确认"
      data-confirmation-id={confirmation.confirmation_id}
    >
      <div className="confirm-top">
        <div className="confirm-heading">
          <ShieldAlert size={16} className="confirm-heading-icon" aria-hidden="true" />
          <span>待确认业务操作</span>
        </div>
        <span
          className={clsx("countdown-pill", (stopping || ended || expired || paused) && "is-expired")}
          data-remaining-seconds={remaining}
        >
          <Clock size={12} aria-hidden="true" />
          <span>{statusPill}</span>
        </span>
      </div>

      <dl className="confirm-meta">
        <dt>操作动作</dt>
        <dd>
          <strong>{confirmation.action}</strong>
        </dd>
        <dt>目标对象</dt>
        <dd>{confirmation.target}</dd>
      </dl>

      <div className="confirm-params-wrap">
        <div className="confirm-params-label">参数摘要</div>
        <pre className="confirm-params" tabIndex={0}>
          {paramsText}
        </pre>
      </div>

      <div className="confirm-impact">
        <AlertTriangle size={14} className="confirm-impact-icon" aria-hidden="true" />
        <span>{confirmation.impact}</span>
      </div>

      {statusNotice && (
        <p className="confirm-lock-notice" role="status">
          {statusNotice}
        </p>
      )}

      <div className="confirm-actions">
        <button
          type="button"
          className="btn-approve"
          disabled={disabled}
          onClick={() => handleClick("approve")}
        >
          {submittingDecision === "approve" ? (
            <>
              <Loader2 size={14} className="step-spinner" aria-hidden="true" />
              <span>提交同意中…</span>
            </>
          ) : (
            <>
              <Check size={14} aria-hidden="true" />
              <span>同意</span>
            </>
          )}
        </button>
        <button
          type="button"
          className="btn-reject"
          disabled={disabled}
          onClick={() => handleClick("reject")}
        >
          {submittingDecision === "reject" ? (
            <>
              <Loader2 size={14} className="step-spinner" aria-hidden="true" />
              <span>提交拒绝中…</span>
            </>
          ) : (
            <>
              <X size={14} aria-hidden="true" />
              <span>拒绝</span>
            </>
          )}
        </button>
      </div>
    </section>
  );
}

interface FactMeta {
  label: string;
  tone: "ok" | "warn" | "err" | "neutral";
}

const resolutionTable: Record<ConfirmationResolution, FactMeta> = {
  approved: { label: "已同意", tone: "ok" },
  rejected: { label: "已拒绝", tone: "neutral" },
  expired: { label: "确认超时", tone: "warn" },
  invalidated: { label: "请求已失效", tone: "warn" },
};

const reasonTable: Record<string, string> = {
  stopped: "已停止运行",
  changed: "操作条件已变化",
  unnecessary: "当前无需执行",
  verification_failed: "前置核验未通过",
  cancelled: "请求已取消",
};

const executionTable: Record<ConfirmationExecution, FactMeta> = {
  pending: { label: "执行中", tone: "warn" },
  completed: { label: "业务已完成", tone: "ok" },
  not_sent: { label: "未发出", tone: "neutral" },
  rejected: { label: "业务系统拒绝", tone: "err" },
  failed: { label: "执行失败", tone: "err" },
  unknown: { label: "结果待核实，请勿重复提交", tone: "warn" },
};

export function ResolvedConfirmationRow({ record }: { record: ConfirmationRecord }) {
  const decision = resolutionTable[record.resolution] ?? { label: record.resolution, tone: "neutral" };
  const execution = executionTable[record.execution] ?? { label: record.execution, tone: "neutral" };
  const reasonText = record.reason ? (reasonTable[record.reason] ?? record.reason) : null;

  return (
    <div
      className="confirm-resolved-bar"
      data-confirmation-id={record.confirmation_id}
      data-resolution={record.resolution}
      data-execution={record.execution}
    >
      <div className="confirm-resolved-head">
        <strong className="confirm-resolved-action">{record.action}</strong>
        <span className="confirm-resolved-target">{record.target}</span>
      </div>
      <div className="confirm-resolved-facts">
        <span className="confirm-fact-group">
          <span className="confirm-fact-label">我的决定</span>
          <span className={clsx("badge", `badge-${decision.tone}`)}>{decision.label}</span>
          {reasonText && <span className="confirm-fact-reason">（{reasonText}）</span>}
        </span>
        <span className="confirm-fact-sep" aria-hidden="true">
          ·
        </span>
        <span className="confirm-fact-group">
          <span className="confirm-fact-label">业务执行结果</span>
          <span className={clsx("badge", `badge-${execution.tone}`)}>{execution.label}</span>
        </span>
      </div>
      {record.result_summary && (
        <p className="confirm-resolved-summary">{record.result_summary}</p>
      )}
    </div>
  );
}
