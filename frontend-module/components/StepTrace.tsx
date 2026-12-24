import { Component, useContext, useState, type ReactNode } from "react";
import clsx from "clsx";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  EyeOff,
  Loader2,
  PackageX,
  Scissors,
  XCircle,
} from "lucide-react";
import {
  ToolRenderers,
  toolKey,
  type ConfirmationRecord,
  type Run,
  type ToolCall,
} from "../core";
import { toolStatusMeta } from "./status";

export interface StepTraceEntry {
  key: string;
  node: ReactNode;
}

export interface StepTraceProps {
  run: Run;
  /** Optional chronological extra trace entries (e.g. resolved confirmations from Ticket 07). */
  extraEntries?: readonly StepTraceEntry[];
  /** Optional renderer for resolved confirmations on run.confirmations (Ticket 07 slot). */
  renderConfirmation?: (record: ConfirmationRecord) => ReactNode;
}

function isEmptyCollection(value: unknown): "array" | "object" | null {
  if (Array.isArray(value) && value.length === 0) return "array";
  if (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    Object.keys(value as Record<string, unknown>).length === 0
  ) {
    return "object";
  }
  return null;
}

function DefaultToolOutput({ output }: { output: unknown }) {
  const empty = isEmptyCollection(output);
  if (empty) {
    const literal = empty === "array" ? "[]" : "{}";
    return (
      <div className="tool-empty-result">
        <div className="output-notice output-notice-empty">
          <CheckCircle2 size={13} aria-hidden="true" />
          <span>有效空结果（{literal}）</span>
        </div>
        <pre className="tool-pre">{literal}</pre>
      </div>
    );
  }
  return (
    <pre className="tool-pre">
      {typeof output === "string" ? output : JSON.stringify(output, null, 2)}
    </pre>
  );
}

function RenderCustomToolOutput({ tool }: { tool: ToolCall }) {
  const renderers = useContext(ToolRenderers);
  const { initiator, source, name, status, output, output_status } = tool;
  for (const render of renderers) {
    const view = render({
      initiator,
      source,
      name,
      status,
      output: structuredClone(output),
      output_status: output_status ?? null,
    });
    if (view != null) return <div className="tool-custom-body">{view}</div>;
  }
  return <DefaultToolOutput output={output} />;
}

interface ToolBoundaryProps {
  tool: ToolCall;
  resetKey: string;
}

interface ToolBoundaryState {
  failed: boolean;
  resetKey: string;
}

class ToolOutputBoundary extends Component<ToolBoundaryProps, ToolBoundaryState> {
  state: ToolBoundaryState = { failed: false, resetKey: this.props.resetKey };

  static getDerivedStateFromError(): Partial<ToolBoundaryState> {
    return { failed: true };
  }

  static getDerivedStateFromProps(
    props: ToolBoundaryProps,
    state: ToolBoundaryState,
  ): Partial<ToolBoundaryState> | null {
    if (props.resetKey !== state.resetKey) {
      return { failed: false, resetKey: props.resetKey };
    }
    return null;
  }

  render() {
    const { tool } = this.props;
    return this.state.failed ? (
      <DefaultToolOutput output={tool.output} />
    ) : (
      <RenderCustomToolOutput tool={tool} />
    );
  }
}

function ToolPublicBody({ tool }: { tool: ToolCall }) {
  const outputStatus = tool.output_status ?? null;
  const hasPublicOutput = tool.output !== null && tool.output !== undefined;

  if (outputStatus === "hidden") {
    return (
      <div className="output-notice">
        <EyeOff size={13} aria-hidden="true" />
        <span>结果已按业务规则隐藏</span>
      </div>
    );
  }

  if (outputStatus === "too_large") {
    return (
      <div className="output-notice">
        <PackageX size={13} aria-hidden="true" />
        <span>结果数据量过大，未在对话中展示</span>
      </div>
    );
  }

  if (outputStatus === "conversion_failed") {
    return (
      <div className="output-notice output-notice-err">
        <AlertTriangle size={13} aria-hidden="true" />
        <span>公开结果转换失败，无法展示</span>
      </div>
    );
  }

  if (outputStatus === "truncated") {
    const resetKey = JSON.stringify([tool.output_status, tool.output]);
    return (
      <div className="tool-truncated-wrap">
        <div className="output-notice output-notice-warn">
          <Scissors size={13} aria-hidden="true" />
          <span>内容已截断，仅展示部分公开结果</span>
        </div>
        {hasPublicOutput && <ToolOutputBoundary tool={tool} resetKey={resetKey} />}
      </div>
    );
  }

  if (outputStatus === "available" || (outputStatus === null && hasPublicOutput)) {
    if (!hasPublicOutput) return null;
    const resetKey = JSON.stringify([tool.output_status, tool.output]);
    return <ToolOutputBoundary tool={tool} resetKey={resetKey} />;
  }

  return null;
}

function originLabel(tool: ToolCall): string | null {
  const parts: string[] = [];
  if (tool.initiator === "business") parts.push("业务预查");
  else if (tool.initiator === "model") parts.push("模型");
  if (tool.source) parts.push(tool.source);
  return parts.length > 0 ? parts.join(" · ") : null;
}

export function StepTrace({ run, extraEntries, renderConfirmation }: StepTraceProps) {
  const confirmationEntries: StepTraceEntry[] = [];
  if (renderConfirmation && run.confirmations?.length) {
    for (const record of run.confirmations) {
      const node = renderConfirmation(record);
      if (node != null) {
        confirmationEntries.push({ key: "confirm:" + record.confirmation_id, node });
      }
    }
  }
  const mergedExtras = [...(extraEntries ?? []), ...confirmationEntries];
  const totalCount = run.tools.length + mergedExtras.length;

  const isActiveRun =
    run.status === "accepted" || run.status === "running" || run.status === "stopping";
  const runningTool = run.tools.find((t) => t.status === "running");
  const isExecuting = isActiveRun && Boolean(runningTool);
  const hasStableAnswer = run.answer.trim().length > 0;
  const phase = isExecuting && !hasStableAnswer ? "executing" : "settled";
  const hasConfirmations = confirmationEntries.length > 0;
  const defaultOpen = phase === "executing" || hasConfirmations;

  const [manual, setManual] = useState<{ key: string; open: boolean } | null>(null);
  const phaseKey = `${run.run_id}:${phase}:${hasConfirmations ? 1 : 0}`;
  const open = manual && manual.key === phaseKey ? manual.open : defaultOpen;

  if (totalCount === 0) return null;

  let failedCount = 0;
  let deniedCount = 0;
  let interruptedCount = 0;
  for (const tool of run.tools) {
    if (tool.status === "denied") deniedCount++;
    else if (
      tool.status === "error" ||
      tool.status === "failed" ||
      tool.status === "timeout" ||
      tool.status === "invalid_arguments"
    ) {
      failedCount++;
    } else if (tool.status === "interrupted") {
      interruptedCount++;
    }
  }

  const summaryText = isExecuting
    ? `正在调用 ${runningTool?.name || "工具"}…`
    : `已执行 ${totalCount} 项步骤`;

  let issueBadge: { label: string; tone: "err" | "warn" } | null = null;
  if (!isExecuting) {
    if (deniedCount > 0 && failedCount > 0) {
      issueBadge = { label: "含失败/被拒步骤", tone: "err" };
    } else if (deniedCount > 0) {
      issueBadge = { label: "含被拒调用", tone: "err" };
    } else if (failedCount > 0) {
      issueBadge = { label: "含失败步骤", tone: "err" };
    } else if (interruptedCount > 0) {
      issueBadge = { label: "含中断步骤", tone: "warn" };
    }
  }

  return (
    <section className={clsx("step-trace", open && "open")} aria-label="工具执行步骤">
      <button
        type="button"
        className="step-trigger"
        aria-expanded={open}
        onClick={() => setManual({ key: phaseKey, open: !open })}
      >
        <span className="step-trigger-icon" aria-hidden="true">
          {isExecuting ? (
            <Loader2 size={14} className="step-spinner" />
          ) : issueBadge?.tone === "err" ? (
            <XCircle size={14} className="step-icon-err" />
          ) : (
            <CheckCircle2 size={14} className="step-icon-ok" />
          )}
        </span>
        <span className={clsx("step-summary-text", isExecuting && "shimmer-text")}>
          {summaryText}
        </span>
        {issueBadge && (
          <span className={clsx("badge", issueBadge.tone === "err" ? "badge-err" : "badge-warn")}>
            {issueBadge.label}
          </span>
        )}
        <ChevronRight size={14} className="step-chevron" aria-hidden="true" />
      </button>
      {open && (
        <div className="step-list">
          {run.tools.map((tool) => {
            const meta = toolStatusMeta(tool.status);
            const origin = originLabel(tool);
            return (
              <div
                className="tool-item"
                key={JSON.stringify([run.run_id, toolKey(tool)])}
              >
                <div className="tool-head">
                  <strong className="tool-name">{tool.name || "未归属工具片段"}</strong>
                  <span className={clsx("badge", `badge-${meta.tone}`)}>{meta.label}</span>
                  {origin && <span className="badge badge-neutral">{origin}</span>}
                </div>
                <ToolPublicBody tool={tool} />
              </div>
            );
          })}
          {mergedExtras.map((entry) => (
            <div className="step-extra-item" key={entry.key}>
              {entry.node}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
