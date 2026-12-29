import { useCallback, useContext, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { CitationOriginalError } from "../api";
import { Identity, type Viewer } from "../context";
import { ApiError, isAccessError } from "../transport";
import type { Session } from "../types";

export interface ConversationActions {
  sid?: string;
  start?: (input: string, options?: { outputType?: string }) => ReturnType<Viewer["startRun"]>;
  retry?: (id: string) => ReturnType<Viewer["controlRun"]>;
  outputType?: string;
  sending?: boolean;
  session?: Session;
  navigate: (id?: string, replace?: boolean, input?: string) => void;
  refresh: () => void;
  onAccepted: (id: string, outputType?: string | null) => void;
  changed: () => void;
  onNotice?: (message: string, tone?: "info" | "success" | "error") => void;
}

export interface ConfirmingState {
  id: string;
  decision: "approve" | "reject";
}

export function useConversation({
  sid, start, retry, outputType, sending, session, navigate, refresh, changed, onAccepted, onNotice,
}: ConversationActions) {
  const viewer = useContext(Identity)!.viewer!;
  const { startRun, controlRun, decideConfirmation } = viewer;
  const modelNotice = useSyncExternalStore(viewer.subscribeModel, viewer.modelNotice, viewer.modelNotice);
  const [draft, setDraft] = useState("");
  const [busy, setPending] = useState(false);
  const pending = busy || sending;
  const [error, setError] = useState("");
  const sticky = useRef(true);
  const posting = useRef(false);
  const confirmingRef = useRef<string | null>(null);
  const [confirming, setConfirming] = useState<ConfirmingState | null>(null);
  const alive = useRef(true);
  const noticeRef = useRef(onNotice);
  useLayoutEffect(() => {
    noticeRef.current = onNotice;
  });
  useLayoutEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const turns = session?.runs;
  const [accepted, setAccepted] = useState<{ id: string; input?: string }>();
  const [stopping, setStopping] = useState<string>();
  const awaitingRun = !!accepted && !turns?.some((r) => r.run_id === accepted.id);
  const activePendingId = turns?.find((r) => r.pending_confirmation != null)?.pending_confirmation?.confirmation_id ?? null;
  const effectiveConfirming = confirming && confirming.id === activePendingId ? confirming : null;

  async function decide(runId: string, confirmationId: string, decision: "approve" | "reject") {
    if (confirmingRef.current === confirmationId) return;
    confirmingRef.current = confirmationId;
    setConfirming({ id: confirmationId, decision });
    setError("");
    let keepLocked = false;
    try {
      await decideConfirmation(runId, confirmationId, decision);
      keepLocked = true;
      changed();
    } catch (e) {
      if (!alive.current) return;
      if (e instanceof ApiError && isAccessError(e)) return;
      if (e instanceof ApiError && e.status === 409) {
        refresh();
        changed();
        onNotice?.("该确认请求已在其他入口处理或已过期，已自动同步最新状态。");
        return;
      }
      if (e instanceof ApiError && e.status === 503) {
        refresh();
        changed();
        onNotice?.("确认提交结果待核实，已刷新最新状态，请勿重复提交。");
        return;
      }
      refresh();
      onNotice?.((e as Error).message || "提交确认决定失败，已刷新最新状态。");
    } finally {
      if (!keepLocked) {
        if (confirmingRef.current === confirmationId) confirmingRef.current = null;
        if (alive.current) setConfirming((prev) => (prev?.id === confirmationId ? null : prev));
      }
    }
  }

  async function control(id: string, action: "retry" | "stop") {
    if (action === "retry" && viewer.modelNotice()) return;
    if (sending || posting.current || awaitingRun) return;
    posting.current = true;
    setPending(true);
    setError("");
    const retriedOutputType =
      action === "retry" ? (turns?.find((r) => r.run_id === id)?.output_type ?? null) : null;
    try {
      const result = await (action === "retry" && retry ? retry(id) : controlRun(id, action));
      if (alive.current) {
        if (action === "retry") {
          setAccepted({ id: result.run_id });
          onAccepted(result.run_id, retriedOutputType);
          sticky.current = true;
        } else {
          setStopping(id);
          refresh();
        }
      }
    } catch (e) {
      if (alive.current) {
        if (e instanceof ApiError && isAccessError(e)) return;
        if (action === "retry" && e instanceof ApiError && e.status === 409) {
          noticeRef.current?.(e.message || "原输出类型已下线或不可用，请重新选择输出类型。", "error");
          refresh();
          return;
        }
        if (e instanceof ApiError && e.status === 503 && e.code === "model_not_configured") return;
        setError((e as Error).message);
        refresh();
      }
    } finally {
      posting.current = false;
      changed();
      if (alive.current) setPending(false);
    }
  }
  async function send(value: string) {
    const input = value.trim();
    if (viewer.modelNotice() || !input || sending || posting.current || awaitingRun || session?.active_run_id) return;
    posting.current = true;
    setPending(true);
    setError("");
    const selectedOutputType = outputType?.trim() || "";
    try {
      const result = await (start
        ? start(input, { outputType: selectedOutputType })
        : startRun(input, sid, undefined, selectedOutputType || undefined));
      changed();
      if (!alive.current) return;
      setDraft("");
      sticky.current = true;
      if (!sid) {
        if (!start) navigate(result.session_id, true, input);
      } else {
        setAccepted({ id: result.run_id, input });
        onAccepted(result.run_id, selectedOutputType || null);
      }
    } catch (e) {
      if (alive.current) {
        if (e instanceof ApiError && e.status === 503 && e.code === "model_not_configured") return;
        setError((e as Error).message);
        refresh();
      }
      changed();
    } finally {
      posting.current = false;
      if (alive.current) setPending(false);
    }
  }
  const openCitationOriginal = useCallback(async (runId: string, citationNumber: number) => {
    try {
      const url = await viewer.openCitationOriginal(runId, citationNumber);
      if (!alive.current || viewer.signal.aborted) return;
      window.open(url, "_blank", "noopener,noreferrer");
    } catch (e) {
      if (!alive.current || viewer.signal.aborted) return;
      if (e instanceof CitationOriginalError) {
        noticeRef.current?.(e.message, "error");
        return;
      }
      if (e instanceof Error && e.name !== "AbortError") {
        noticeRef.current?.(e.message || "无法打开原文，请稍后再试。", "error");
      }
    }
  }, [viewer]);
  const active = session?.active_run_id;
  const isStopping = !!active && (stopping === active || !!turns?.some((run) => run.status === "stopping"));
  const awaitingInput = awaitingRun ? accepted.input : undefined;
  return {
    draft, setDraft, modelNotice, pending: !!pending || awaitingRun, awaitingInput, error, sticky,
    send, control, openCitationOriginal, active, isStopping,
    confirming: effectiveConfirming,
    decide,
  };
}
