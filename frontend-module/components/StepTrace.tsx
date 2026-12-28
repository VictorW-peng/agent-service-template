import { useContext, useState, useSyncExternalStore } from "react";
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
  Identity,
  ToolRenderers,
  toolKey,
  type Run,
  type ToolCall,
} from "../core";
import { ThinkingStep, thinkingTitle } from "./ThinkingTrace";
import { ResolvedConfirmationRow } from "./ConfirmCard";
import { toolStatusMeta } from "./status";
import { ErrorBoundary } from "./ui/ErrorBoundary";

export interface StepTraceProps {
  run: Run;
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
        {hasPublicOutput && (
          <ErrorBoundary resetKey={resetKey} fallback={<DefaultToolOutput output={tool.output} />}>
            <RenderCustomToolOutput tool={tool} />
          </ErrorBoundary>
        )}
      </div>
    );
  }

  if (outputStatus === "available" || (outputStatus === null && hasPublicOutput)) {
    if (!hasPublicOutput) return null;
    const resetKey = JSON.stringify([tool.output_status, tool.output]);
    return (
      <ErrorBoundary resetKey={resetKey} fallback={<DefaultToolOutput output={tool.output} />}>
        <RenderCustomToolOutput tool={tool} />
      </ErrorBoundary>
    );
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

export function StepTrace({ run }: StepTraceProps) {
  const preview = useContext(Identity)!.viewer!.preview;
  useSyncExternalStore(preview.subscribe, preview.revision, preview.revision);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const confirmations = run.confirmations ?? [];
  const blocks = run.thinking ?? [];
  const mixed = blocks.length > 0;
  const entries = [...run.tools, ...confirmations, ...blocks].map(item => ({ item, seq: item.start_seq ?? Infinity }));
  if (mixed) entries.sort((a, b) => a.seq - b.seq);
  const totalCount = entries.length;

  const isActiveRun =
    run.status === "accepted" || run.status === "running" || run.status === "stopping";
  const runningTool = run.tools.find((t) => t.status === "running");
  const isExecuting = isActiveRun && Boolean(runningTool);
  const hasStableAnswer = run.answer.trim().length > 0;
  const phase = isExecuting && !hasStableAnswer ? "executing" : "settled";
  const hasConfirmations = confirmations.length > 0;
  const thinking = blocks.some(b => b.status === "active");
  const defaultOpen = mixed
    ? isActiveRun && Boolean(thinking || isExecuting || run.pending_confirmation || !hasStableAnswer)
    : phase === "executing" || hasConfirmations;

  const [manual, setManual] = useState<{ key: string; open: boolean } | null>(null);
  const phaseKey = `${run.run_id}:${phase}:${hasConfirmations ? 1 : 0}`;
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const open = mixed ? (overrides[run.run_id] ?? defaultOpen)
    : manual && manual.key === phaseKey ? manual.open : defaultOpen;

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

  const summaryText = mixed ? thinkingTitle(run) : isExecuting
    ? `正在调用 ${runningTool?.name || "工具"}…`
    : `已执行 ${totalCount} 项步骤`;

  let issueBadge: { label: string; tone: "err" | "warn" } | null = null;
  if (mixed || !isExecuting) {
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

  const busy = mixed ? isActiveRun && !run.pending_confirmation : isExecuting;
  return (
    <section className={clsx("step-trace", mixed && "mixed-steps", open && "open")} aria-label={mixed ? "思考与执行步骤" : "工具执行步骤"}>
      <button
        type="button"
        className="step-trigger"
        aria-expanded={open}
        onClick={() => mixed
          ? setOverrides(previous => ({ ...previous, [run.run_id]: !open }))
          : setManual({ key: phaseKey, open: !open })}
      >
        <span className="step-trigger-icon" aria-hidden="true">
          {busy ? (
            <Loader2 size={14} className="step-spinner" />
          ) : issueBadge?.tone === "err" ? (
            <XCircle size={14} className="step-icon-err" />
          ) : (
            <CheckCircle2 size={14} className="step-icon-ok" />
          )}
        </span>
        <span className={clsx("step-summary-text", busy && "shimmer-text")}>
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
          {entries.map(({ item }) => {
            if ("block_index" in item) {
              const key = JSON.stringify([run.session_id, run.run_id, item.reply_id, item.block_index]);
              const visible = expanded[key] ?? (isActiveRun && item.status === "active");
              return <ThinkingStep key={key} block={item} hasTools={run.tools.length > 0}
                preview={preview.read(run, item)} expanded={visible}
                toggle={() => setExpanded(old => ({ ...old, [key]: !visible }))} />;
            }
            if ("confirmation_id" in item) return (
              <div className="step-extra-item" key={"confirm:" + item.confirmation_id}>
                <ResolvedConfirmationRow record={item} />
              </div>
            );
            const tool = item;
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
                {Boolean(tool.progress?.length) && (
                  <ul className="tool-progress" aria-label="执行进度">
                    {tool.progress?.map(step => <li key={step.seq}>{step.text}</li>)}
                  </ul>
                )}
                <ToolPublicBody tool={tool} />
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
