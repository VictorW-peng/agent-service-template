import { memo, useId, type ReactNode } from "react";
import { ChevronRight } from "lucide-react";
import { fromMarkdown } from "mdast-util-from-markdown";
import type { MdNode } from "./markdown/parseAst";
import type { Run, ThinkingBlock } from "../core";

function seconds(blocks: readonly ThinkingBlock[]): string {
  let total = 0;
  for (const { duration_ms } of blocks) {
    if (!duration_ms || duration_ms < 1 || !Number.isSafeInteger(duration_ms)) return "";
    total += duration_ms;
  }
  return "（用时 " + Math.max(1, Math.round(total / 1000)) + " 秒）";
}

export function thinkingTitle(run: Run): string {
  const blocks = run.thinking ?? [];
  const reasoning = blocks.filter(b => b.kind !== "outline");
  switch (run.status) {
    case "failed": return "运行失败";
    case "stopped": return "已停止";
    case "interrupted": return "已中断";
    case "completed": return blocks.every(b => b.status === "finished")
      ? (reasoning.length ? "已思考" + seconds(reasoning) : "处理思路")
      : reasoning.length ? "思考记录不完整" : "处理记录不完整";
    case "stopping": return "正在停止";
  }
  if (run.pending_confirmation) return "等待你的确认";
  const tools = run.tools.filter(t => t.status === "running");
  if (tools.length > 1) return "正在调用 " + tools.length + " 个工具…";
  if (tools.length) return "正在调用 " + (tools[0].name || "工具") + "…";
  if (blocks.some(b => b.status === "active" && b.kind === "outline")) return "处理思路";
  if (blocks.some(b => b.status === "active" && b.text)) return run.tools.length ? "处理思路" : "解题思路";
  return blocks.some(b => b.status === "active") ? "正在思考" : "正在生成回答";
}

// The answer renderer supports resources, citations and diagrams. Descriptions
// deliberately use only an allowlist of inert elements.
function description(node: MdNode, key: number): ReactNode {
  const children = node.children?.map(description);
  switch (node.type) {
    case "text": return node.value;
    case "strong": return <strong key={key}>{children}</strong>;
    case "emphasis": return <em key={key}>{children}</em>;
    case "paragraph": return <p key={key}>{children}</p>;
    case "inlineCode": return <code key={key}>{node.value}</code>;
    case "code": return <pre key={key}>{node.value}</pre>;
    case "break": return <br key={key} />;
    case "list": return <ul key={key}>{children}</ul>;
    case "listItem": return <li key={key}>{children}</li>;
    default: return children;
  }
}

interface StepProps {
  block: ThinkingBlock;
  hasTools: boolean;
  expanded: boolean;
  toggle: () => void;
  preview?: { text: string; notice?: string };
}

export const ThinkingStep = memo(function ThinkingStep({ block, hasTools, expanded, toggle, preview }: StepProps) {
  const id = useId();
  const text = preview?.text || block.text;
  const label = block.status === "interrupted" ? (block.kind === "outline" ? "处理中断" : "思考中断")
    : block.kind === "outline" ? "处理思路"
    : preview?.text ? (block.status === "active" ? "正在思考" : "思考" + seconds([block]))
    : block.text ? (hasTools ? "处理思路" : "解题思路") + seconds([block])
    : block.status === "active" ? "正在思考" : "思考结束" + seconds([block]);
  return (
    <div className="thinking-step">
      {!text ? <span>{label}</span> : <>
        <button type="button" className="thinking-toggle" aria-expanded={expanded} aria-controls={id}
          onClick={toggle}>
          <ChevronRight size={14} aria-hidden="true" />
          <span>{label}</span>
          {!expanded && <span className="thinking-excerpt">· {text.slice(0, 240).replace(/\s+/g, " ")}</span>}
        </button>
        <div id={id} hidden={!expanded}>
          {expanded && (preview?.text
            ? <div className="thinking-raw">{preview.text}</div>
            : <div className="thinking-description">{description(fromMarkdown(block.text), 0)}</div>)}
        </div>
      </>}
      {preview?.notice && <small className="thinking-notice">{preview.notice}</small>}
    </div>
  );
});
