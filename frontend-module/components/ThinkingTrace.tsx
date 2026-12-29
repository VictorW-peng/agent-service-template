import { memo, useId, useContext, useEffect, useReducer, useState } from "react";
import { ChevronRight } from "lucide-react";
import { Identity, onThinkingExpiry, readPage, thinkingLeft } from "../core";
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
  return blocks.some(b => b.status === "active") ? "正在思考" : "正在生成回答";
}

interface StepProps {
  block: ThinkingBlock;
  runId: string;
  expanded: boolean;
  toggle: () => void;
}

function HistoryPage({ runId, block, onDeadline }: Pick<StepProps, "block" | "runId"> & {
  onDeadline: (deadline: number) => void;
}) {
  const viewer = useContext(Identity)!.viewer!;
  const [offsets, setOffsets] = useState([0]);
  const [page, setPage] = useState<Awaited<ReturnType<typeof readPage>>>();
  const [failed, setFailed] = useState(false);
  const after = offsets.at(-1)!;
  useEffect(() => {
    const controller = new AbortController();
    setPage(undefined);
    setFailed(false);
    void readPage(viewer, runId, block, after, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      if (result.body_status === "expired") onDeadline(0);
      else if (result.deadline !== undefined) onDeadline(result.deadline);
      setPage(result);
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [viewer, runId, block, after, onDeadline]);
  if (failed) return <small>思考正文读取中断，请重新展开。</small>;
  if (!page) return <small>正在读取…</small>;
  if (page.body_status !== "available") {
    return <small>{page.body_status === "expired" ? "思考正文已过期" : "思考正文不可用"}</small>;
  }
  return <>
    {after > 0 && <button type="button" onClick={() => setOffsets(offsets.slice(0, -1))}>上一页</button>}
    <div className="thinking-raw">{page.text}</div>
    {page.next_after < page.through &&
      <button type="button" onClick={() => setOffsets([...offsets, page.next_after])}>下一页</button>}
  </>;
}

export const ThinkingStep = memo(function ThinkingStep({ block, runId, expanded, toggle }: StepProps) {
  const id = useId();
  const [history, setHistory] = useState<ThinkingBlock>();
  const [expired, setExpired] = useState(false);
  const [pageDeadline, shortenDeadline] = useReducer((previous: number, next: number) => Math.min(previous, next), Infinity);
  const { deadline, expires_at } = block;
  useEffect(() => {
    const now = performance.now();
    const end = Math.min(pageDeadline, now + thinkingLeft({ deadline, expires_at }, now));
    setExpired(false);
    return onThinkingExpiry(end, () => setExpired(true));
  }, [deadline, expires_at, pageDeadline]);
  const expiredNow = block.body_status === "expired" || (block.body_status === "available" &&
    (expired || thinkingLeft(block) <= 0 || pageDeadline <= performance.now()));
  const readable = !expiredNow && block.body_status === "available" && !!block.through;
  const label = block.status === "interrupted" ? "思考中断"
    : block.kind === "outline" ? "处理思路"
    : block.status === "active" ? "正在思考" : (readable ? "思考" : "思考结束") + seconds([block]);
  return <div className="thinking-step">
    {!readable ? <span>{label}</span> : <>
      <button type="button" className="thinking-toggle" aria-expanded={expanded} aria-controls={id} onClick={toggle}>
        <ChevronRight size={14} aria-hidden="true" /><span>{label}</span>
        {!expanded && block.text &&
          <span className="thinking-excerpt">· {block.text.slice(0, 240).replace(/\s+/g, " ")}</span>}
      </button>
      <div id={id} hidden={!expanded}>
        {expanded && (history || !block.text ? <>
          {history && <button type="button" onClick={() => setHistory(undefined)}>返回最新片段</button>}
          <HistoryPage runId={runId} block={history ?? block} onDeadline={shortenDeadline} />
        </> : <>
          {block.windowed && <button type="button" onClick={() => setHistory({ ...block, text: "" })}>从头阅读</button>}
          <div className="thinking-raw">{block.text}</div>
        </>)}
      </div>
    </>}
    {expiredNow && <small className="thinking-notice">思考正文已过期</small>}
  </div>;
});
