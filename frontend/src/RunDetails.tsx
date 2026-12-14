import { Component, createContext, useContext, useLayoutEffect, useRef, type ReactElement } from "react";
import { drawerKeys, IconButton } from "./Navigation";
import { toolKey, type Run, type Status, type ToolCall } from "./run";

const statusLabels: Record<Status, string> = {
  accepted: "已受理",
  running: "正在回答",
  stopping: "正在停止",
  completed: "已完成",
  failed: "失败",
  stopped: "已停止",
  interrupted: "已中断",
};

export function statusLabel(run: Run) {
  return run.status === "running" && run.answer ? "执行中，结果尚未确认" : statusLabels[run.status];
}

const toolLabels: Record<string, string> = {
  running: "执行中",
  success: "成功",
  succeeded: "成功",
  completed: "成功",
  error: "失败",
  denied: "调用被拒绝",
  interrupted: "已中断",
  failed: "失败",
  unknown: "结果未知",
};

export type ToolRenderer = (result: Readonly<Pick<ToolCall, "initiator" | "source" | "name" | "status" | "output">>) => ReactElement | null;
export const ToolRenderers = createContext<readonly ToolRenderer[]>([]);

function DefaultOutput({ output }: { output: unknown }) {
  return <pre>{typeof output === "string" ? output : JSON.stringify(output, null, 2)}</pre>;
}

function RenderOutput({ tool }: { tool: ToolCall }) {
  const { initiator, source, name, status, output } = tool;
  for (const render of useContext(ToolRenderers)) {
    const view = render({ initiator, source, name, status, output: structuredClone(output) });
    if (view != null) return view;
  }
  return <DefaultOutput output={output} />;
}

class ToolOutput extends Component<{ tool: ToolCall }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    const { tool } = this.props;
    return this.state.failed ? <DefaultOutput output={tool.output} /> : <RenderOutput tool={tool} />;
  }
}

export function RunDetails({
  run,
  head,
  close,
  copy,
}: {
  run: Run;
  head: string | null;
  close: () => void;
  copy: (value: string) => void;
}) {
  const button = useRef<HTMLButtonElement>(null);
  function overlay() {
    const details = button.current?.closest("aside");
    return !!details && getComputedStyle(details).position === "absolute";
  }
  useLayoutEffect(() => {
    if (overlay()) button.current?.focus({ preventScroll: true });
  }, []);
  const fields = [
    ["运行 ID", run.run_id],
    ["会话 ID", run.session_id],
    ["状态", statusLabel(run)],
    ["本轮上下文起点", run.base_run_id || "初始状态"],
    ["下次追问起点", head || "初始状态"],
  ];
  if (run.retry_of_run_id) fields.push(["重试来源", run.retry_of_run_id]);
  return (
    <aside className="details" aria-label="运行详情" onKeyDown={(e) => drawerKeys(e, close, overlay())}>
      <div className="section-head">
        <h2>运行详情</h2>
        <IconButton ref={button} label="关闭详情" name="close" onClick={close} />
      </div>
      <dl>
        {fields.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>
              {value}
              {(label === "运行 ID" || label === "会话 ID") && (
                <button onClick={() => copy(value)} aria-label={"复制" + label}>
                  复制
                </button>
              )}
            </dd>
          </div>
        ))}
      </dl>
      <h3>工具调用</h3>
      {!run.tools.length && <p>本轮没有工具调用</p>}
      {run.tools.map((tool) => (
        <section className="tool" key={JSON.stringify([run.run_id, toolKey(tool)])}>
          <strong>{tool.name || "未归属工具片段"}</strong> · {toolLabels[tool.status] ?? tool.status}
          <p>
            {tool.tool_call_id}{tool.source && " · " + tool.source}
            {tool.initiator === "business" && " · 业务预查"}
            {tool.initiator === "model" && " · 模型"}
            {tool.invocation_id && " · " + tool.invocation_id}
          </p>
          {tool.output != null && <ToolOutput tool={tool} />}
        </section>
      ))}
      {run.error && <p role="alert">{run.error}</p>}
    </aside>
  );
}
