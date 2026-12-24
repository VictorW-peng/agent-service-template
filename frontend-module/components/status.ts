import type { Run, Status } from "../core";

const statusLabels: Record<Status, string> = {
  accepted: "已受理",
  running: "正在回答",
  stopping: "正在停止",
  completed: "已完成",
  failed: "失败",
  stopped: "已停止",
  interrupted: "已中断",
};

export function statusLabel(run: Run): string {
  if (run.status === "running" && run.pending_confirmation) return "等待操作确认";
  return run.status === "running" && run.answer ? "执行中，结果尚未确认" : statusLabels[run.status];
}

export interface ToolStatusMeta {
  label: string;
  tone: "ok" | "warn" | "err" | "neutral";
}

const toolStatusTable: Record<string, ToolStatusMeta> = {
  running: { label: "执行中", tone: "warn" },
  success: { label: "成功", tone: "ok" },
  succeeded: { label: "成功", tone: "ok" },
  completed: { label: "成功", tone: "ok" },
  error: { label: "失败", tone: "err" },
  failed: { label: "失败", tone: "err" },
  invalid_arguments: { label: "失败", tone: "err" },
  timeout: { label: "超时", tone: "err" },
  denied: { label: "调用被拒绝", tone: "err" },
  interrupted: { label: "已中断", tone: "warn" },
  unknown: { label: "结果未知", tone: "warn" },
};

export function toolStatusMeta(status: string): ToolStatusMeta {
  return toolStatusTable[status] ?? { label: status, tone: "neutral" };
}
