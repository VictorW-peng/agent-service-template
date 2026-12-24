import { useCallback, useRef, useState } from "react";
import type { ResolvedTheme, SessionSummary, Viewer } from "../core";
import { Modal } from "./ui/Modal";

export interface UseSessionActionsOptions {
  viewer: Viewer;
  listErrorMessage: string;
  onDeleted: (session: SessionSummary) => void;
  onDeleteError: (error: Error) => void;
}

export function useSessionActions({
  viewer,
  listErrorMessage,
  onDeleted,
  onDeleteError,
}: UseSessionActionsOptions) {
  const { listSessions, deleteSession } = viewer;
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState("");
  const [deleting, setDeleting] = useState<SessionSummary>();
  const [deletePending, setDeletePending] = useState(false);
  const deleteLock = useRef(false);
  const listInFlight = useRef(false);
  const listRefreshQueued = useRef(false);
  const callbacksRef = useRef({ onDeleted, onDeleteError });
  callbacksRef.current = { onDeleted, onDeleteError };

  const loadList = useCallback(async () => {
    if (viewer.signal.aborted) return;
    if (listInFlight.current) {
      listRefreshQueued.current = true;
      return;
    }
    listInFlight.current = true;
    setListLoading(true);
    do {
      listRefreshQueued.current = false;
      try {
        setSessions(await listSessions());
        setListError("");
      } catch {
        setListError(listErrorMessage);
      }
    } while (!viewer.signal.aborted && listRefreshQueued.current);
    listInFlight.current = false;
    setListLoading(false);
  }, [viewer, listSessions, listErrorMessage]);

  const confirmDelete = useCallback(async () => {
    if (!deleting || deleteLock.current) return;
    deleteLock.current = true;
    setDeletePending(true);
    try {
      await deleteSession(deleting.session_id);
      callbacksRef.current.onDeleted(deleting);
    } catch (e) {
      callbacksRef.current.onDeleteError(e as Error);
    } finally {
      deleteLock.current = false;
      setDeletePending(false);
      setDeleting(undefined);
      void loadList();
    }
  }, [deleting, deleteSession, loadList]);

  const cancelDelete = useCallback(() => {
    if (!deletePending) setDeleting(undefined);
  }, [deletePending]);

  return {
    sessions,
    listLoading,
    listError,
    loadList,
    deleting,
    setDeleting,
    deletePending,
    confirmDelete,
    cancelDelete,
  };
}

export function SessionDeleteModal({
  session,
  theme,
  pending,
  onCancel,
  onConfirm,
}: {
  session?: SessionSummary;
  theme: ResolvedTheme;
  pending: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  if (!session) return null;
  return (
    <Modal title="删除会话" theme={theme} close={onCancel}>
      <p className="modal-desc">删除「{session.title}」会移除该会话的历史记录和运行详情。</p>
      <div className="modal-actions">
        <button type="button" className="btn-secondary" disabled={pending} onClick={onCancel}>
          取消
        </button>
        <button type="button" className="btn-danger" disabled={pending} onClick={onConfirm}>
          确认删除
        </button>
      </div>
    </Modal>
  );
}
