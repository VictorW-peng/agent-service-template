import { useRef, useState } from "react";
import { Bug, Copy, X } from "lucide-react";
import { toolKey, useChatConfig, type Run } from "../core";
import { statusLabel } from "./status";
import { AnchoredLayer } from "./ui/AnchoredLayer";

export interface DebugPopoverProps {
  run: Run;
  contextHeadRunId: string | null;
  copy: (text: string) => void;
}

export function DebugPopover({ run, contextHeadRunId, copy }: DebugPopoverProps) {
  const { debug } = useChatConfig();
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  if (!debug) return null;

  const close = () => {
    setOpen(false);
    triggerRef.current?.focus({ preventScroll: true });
  };

  const fields: Array<{ key: string; label: string; value: string; copyable?: boolean }> = [
    { key: "run_id", label: "run_id", value: run.run_id, copyable: true },
    { key: "session_id", label: "session_id", value: run.session_id, copyable: true },
    { key: "status", label: "运行状态", value: `${run.status} (${statusLabel(run)})` },
    {
      key: "base_run_id",
      label: "base_run_id",
      value: run.base_run_id ?? "初始状态",
      copyable: Boolean(run.base_run_id),
    },
    {
      key: "context_head_run_id",
      label: "context_head_run_id",
      value: contextHeadRunId ?? "初始状态",
      copyable: Boolean(contextHeadRunId),
    },
  ];
  if (run.retry_of_run_id) {
    fields.push({
      key: "retry_of_run_id",
      label: "retry_of_run_id",
      value: run.retry_of_run_id,
      copyable: true,
    });
  }

  const anchorTheme = triggerRef.current
    ?.closest<HTMLElement>("[data-ag-theme]")
    ?.getAttribute("data-ag-theme");
  const resolvedTheme = anchorTheme === "dark" || anchorTheme === "light" ? anchorTheme : undefined;

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className="action-btn debug-trigger-btn"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <Bug size={13} aria-hidden="true" />
        调试信息
      </button>
      <AnchoredLayer
        anchor={triggerRef.current}
        open={open}
        placement="top"
        align="end"
        offset={8}
        theme={resolvedTheme}
        onClose={close}
        role="dialog"
        ariaLabel="调试信息"
        className="debug-popover"
      >
        <div className="debug-popover-head">
          <strong>研发调试信息</strong>
          <button
            type="button"
            className="icon-btn"
            aria-label="关闭调试信息"
            onClick={close}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
        <dl className="debug-meta">
          {fields.map((field) => (
            <div className="debug-meta-row" key={field.key}>
              <dt>{field.label}</dt>
              <dd>
                <code>{field.value}</code>
                {field.copyable && (
                  <button
                    type="button"
                    className="debug-copy-btn"
                    aria-label={`复制 ${field.label}`}
                    onClick={() => copy(field.value)}
                  >
                    <Copy size={12} aria-hidden="true" />
                    复制
                  </button>
                )}
              </dd>
            </div>
          ))}
        </dl>
        {run.tools.length > 0 && (
          <div className="debug-tools">
            <h3>工具调用标识</h3>
            <ul>
              {run.tools.map((tool) => (
                <li
                  className="debug-tool-row"
                  key={JSON.stringify([run.run_id, toolKey(tool)])}
                >
                  <div className="debug-tool-title">
                    <strong>{tool.name || "未归属工具片段"}</strong>
                    <span className="debug-tool-source">{tool.source || "-"}</span>
                  </div>
                  <div className="debug-tool-id-line">
                    <span>tool_call_id:</span>
                    <code>{tool.tool_call_id}</code>
                    <button
                      type="button"
                      className="debug-copy-btn"
                      aria-label={`复制 tool_call_id ${tool.tool_call_id}`}
                      onClick={() => copy(tool.tool_call_id)}
                    >
                      <Copy size={11} aria-hidden="true" />
                      复制
                    </button>
                  </div>
                  {tool.invocation_id && (
                    <div className="debug-tool-id-line">
                      <span>invocation_id:</span>
                      <code>{tool.invocation_id}</code>
                      <button
                        type="button"
                        className="debug-copy-btn"
                        aria-label={`复制 invocation_id ${tool.invocation_id}`}
                        onClick={() => copy(tool.invocation_id!)}
                      >
                        <Copy size={11} aria-hidden="true" />
                        复制
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
      </AnchoredLayer>
    </>
  );
}
