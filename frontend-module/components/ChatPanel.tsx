import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import clsx from "clsx";
import { Box } from "lucide-react";
import {
  ChatGate,
  type ChatBinding,
  type ResolvedTheme,
  type SessionSummary,
  type Viewer,
  type WidgetLayout,
  useSession,
} from "../core";
import { useCopy, type NoticeTone } from "./useCopy";
import { renderAccess } from "./ChatAccess";
import { Conversation } from "./Conversation";
import { EmbeddedHeader } from "./EmbeddedHeader";
import { HistoryOverlay } from "./HistoryOverlay";
import { Modal } from "./ui/Modal";
import { Toast } from "./ui/Toast";
import { useEmbeddedTheme } from "./useEmbeddedTheme";

export interface EmbeddedActivity {
  activeRunCount: number;
  pendingConfirmationCount: number;
}

export interface EmbeddedSurfaceProps {
  binding: ChatBinding;
  resolvedTheme: ResolvedTheme;
  open?: boolean;
  className?: string;
  layout?: WidgetLayout;
  onToggleLayout?: () => void;
  onClose?: () => void;
  closeButtonRef?: RefObject<HTMLButtonElement | null>;
  closeTitle?: string;
  onActivityChange?: (status: EmbeddedActivity) => void;
  onAppNameChange?: (name: string) => void;
}

export function ChatPanel({ binding }: { binding: ChatBinding }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const resolvedTheme = useEmbeddedTheme(hostRef);
  return (
    <div ref={hostRef} className="emb-panel-host">
      <EmbeddedSurface
        binding={binding}
        resolvedTheme={resolvedTheme}
        className="emb-panel-card"
      />
    </div>
  );
}

export function EmbeddedSurface({
  binding,
  resolvedTheme,
  open = true,
  className,
  layout,
  onToggleLayout,
  onClose,
  closeButtonRef,
  closeTitle,
  onActivityChange,
  onAppNameChange,
}: EmbeddedSurfaceProps) {
  return (
    <ChatGate
      fallback={(error, open) => (
        <EmbeddedFallback
          error={error}
          open={open}
          resolvedTheme={resolvedTheme}
          className={className}
          layout={layout}
          onToggleLayout={onToggleLayout}
          onClose={onClose}
          closeButtonRef={closeButtonRef}
          closeTitle={closeTitle}
          onActivityChange={onActivityChange}
        />
      )}
    >
      {(viewer) => (
        <EmbeddedWorkspace
          viewer={viewer}
          binding={binding}
          resolvedTheme={resolvedTheme}
          open={open}
          className={className}
          layout={layout}
          onToggleLayout={onToggleLayout}
          onClose={onClose}
          closeButtonRef={closeButtonRef}
          closeTitle={closeTitle}
          onActivityChange={onActivityChange}
          onAppNameChange={onAppNameChange}
        />
      )}
    </ChatGate>
  );
}

function EmbeddedFallback({
  error,
  open,
  resolvedTheme,
  className,
  layout,
  onToggleLayout,
  onClose,
  closeButtonRef,
  closeTitle,
  onActivityChange,
}: {
  error: string;
  open: () => void;
  resolvedTheme: ResolvedTheme;
  className?: string;
  layout?: WidgetLayout;
  onToggleLayout?: () => void;
  onClose?: () => void;
  closeButtonRef?: RefObject<HTMLButtonElement | null>;
  closeTitle?: string;
  onActivityChange?: (status: EmbeddedActivity) => void;
}) {
  useEffect(() => {
    onActivityChange?.({ activeRunCount: 0, pendingConfirmationCount: 0 });
  }, [onActivityChange]);

  return (
    <div
      className={clsx("agent-chat-root chat-panel emb-surface", className)}
      data-ag-theme={resolvedTheme}
    >
      {(onClose || onToggleLayout) && (
        <EmbeddedHeader
          appName="对话助手"
          subtitle={error ? "需要重新连接" : "正在连接…"}
          historyOpen={false}
          onNewChat={() => {}}
          onToggleHistory={() => {}}
          layout={layout}
          onToggleLayout={onToggleLayout}
          onClose={onClose}
          closeButtonRef={closeButtonRef}
          closeTitle={closeTitle}
          disabled
        />
      )}
      {renderAccess(error, open)}
    </div>
  );
}

function EmbeddedWorkspace({
  viewer,
  binding,
  resolvedTheme,
  open = true,
  className,
  layout,
  onToggleLayout,
  onClose,
  closeButtonRef,
  closeTitle,
  onActivityChange,
  onAppNameChange,
}: {
  viewer: Viewer;
  binding: ChatBinding;
  resolvedTheme: ResolvedTheme;
  open?: boolean;
  className?: string;
  layout?: WidgetLayout;
  onToggleLayout?: () => void;
  onClose?: () => void;
  closeButtonRef?: RefObject<HTMLButtonElement | null>;
  closeTitle?: string;
  onActivityChange?: (status: EmbeddedActivity) => void;
  onAppNameChange?: (name: string) => void;
}) {
  const { app, listSessions, deleteSession } = viewer;
  const [historyOpen, setHistoryOpen] = useState(false);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState("");
  const [deleting, setDeleting] = useState<SessionSummary>();
  const [deletePending, setDeletePending] = useState(false);
  const [sessionTitle, setSessionTitle] = useState<string>();
  const deleteLock = useRef(false);
  const listInFlight = useRef(false);
  const listRefreshQueued = useRef(false);
  const { notice, tone, setNotice, notify, copy } = useCopy();

  useEffect(() => {
    onAppNameChange?.(app.name);
  }, [app.name, onAppNameChange]);

  useEffect(() => {
    setHistoryOpen(false);
  }, [binding.key]);

  useEffect(() => {
    if (!open) setHistoryOpen(false);
  }, [open]);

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
        setListError("历史记录加载失败");
      }
    } while (!viewer.signal.aborted && listRefreshQueued.current);
    listInFlight.current = false;
    setListLoading(false);
  }, [viewer, listSessions]);

  const handleChanged = useCallback(() => {
    if (historyOpen) void loadList();
  }, [historyOpen, loadList]);

  const handleNewChat = useCallback(() => {
    setHistoryOpen(false);
    setSessionTitle(undefined);
    binding.select();
  }, [binding]);

  const handleToggleHistory = useCallback(() => {
    setHistoryOpen((prev) => {
      const next = !prev;
      if (next) void loadList();
      return next;
    });
  }, [loadList]);

  const handleSelectSession = useCallback(
    (sid: string) => {
      setHistoryOpen(false);
      binding.select(sid);
    },
    [binding],
  );

  async function confirmDelete() {
    if (!deleting || deleteLock.current) return;
    deleteLock.current = true;
    setDeletePending(true);
    try {
      await deleteSession(deleting.session_id);
      if (binding.sid === deleting.session_id) {
        setSessionTitle(undefined);
        binding.select();
      }
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      deleteLock.current = false;
      setDeletePending(false);
      setDeleting(undefined);
      void loadList();
    }
  }

  const sessionKey = JSON.stringify([binding.key, binding.sid, binding.generation]);
  const subtitle = binding.deleted
    ? "会话已删除"
    : binding.sid
      ? sessionTitle || "当前会话"
      : "新对话";

  return (
    <div
      className={clsx("agent-chat-root chat-panel emb-surface", className)}
      data-ag-theme={resolvedTheme}
    >
      <EmbeddedHeader
        appName={app.name}
        subtitle={subtitle}
        historyOpen={historyOpen}
        onNewChat={handleNewChat}
        onToggleHistory={handleToggleHistory}
        layout={layout}
        onToggleLayout={onToggleLayout}
        onClose={onClose}
        closeButtonRef={closeButtonRef}
        closeTitle={closeTitle}
      />

      {historyOpen && (
        <HistoryOverlay
          sessions={sessions}
          currentSid={binding.sid}
          loading={listLoading}
          error={listError}
          onSelect={handleSelectSession}
          onDelete={setDeleting}
          onClose={() => setHistoryOpen(false)}
        />
      )}

      <EmbeddedSession
        key={sessionKey}
        app={app}
        binding={binding}
        copy={copy}
        onNotice={notify}
        onChanged={handleChanged}
        onTitleChange={setSessionTitle}
        onActivityChange={onActivityChange}
      />

      {deleting && (
        <Modal
          title="删除会话"
          theme={resolvedTheme}
          close={() => {
            if (!deletePending) setDeleting(undefined);
          }}
        >
          <p className="modal-desc">删除「{deleting.title}」会移除该会话的历史记录和运行详情。</p>
          <div className="modal-actions">
            <button
              type="button"
              className="btn-secondary"
              disabled={deletePending}
              onClick={() => setDeleting(undefined)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn-danger"
              disabled={deletePending}
              onClick={() => void confirmDelete()}
            >
              确认删除
            </button>
          </div>
        </Modal>
      )}

      <Toast message={notice} tone={tone} />
    </div>
  );
}

function EmbeddedSession({
  binding,
  app,
  copy,
  onNotice,
  onChanged,
  onTitleChange,
  onActivityChange,
}: {
  binding: ChatBinding;
  app: Viewer["app"];
  copy: (text: string) => void;
  onNotice: (message: string, tone?: NoticeTone) => void;
  onChanged: () => void;
  onTitleChange: (title?: string) => void;
  onActivityChange?: (status: EmbeddedActivity) => void;
}) {
  const [revision, setRevision] = useState(0);
  const { session, error, deleted, paused, onAccepted } = useSession(binding.sid, revision, onChanged);

  useEffect(() => {
    if (deleted) binding.invalidate();
  }, [deleted]);

  useEffect(() => {
    onTitleChange(session?.title);
  }, [session?.title, onTitleChange]);

  useEffect(() => {
    if (!onActivityChange) return;
    if (paused) {
      onActivityChange({ activeRunCount: 0, pendingConfirmationCount: 0 });
      return;
    }
    const runs = session?.runs ?? [];
    const pendingConfirmationCount = runs.filter(
      (r) => r.pending_confirmation != null && (r.status === "running" || r.status === "accepted"),
    ).length;
    const liveRuns = runs.filter(
      (r) => r.status === "accepted" || r.status === "running" || r.status === "stopping",
    ).length;
    const activeRunCount = Math.max(liveRuns, session?.active_run_id || binding.pending ? 1 : 0);
    onActivityChange({ activeRunCount, pendingConfirmationCount });
  }, [session, binding.pending, paused, onActivityChange]);

  if (binding.deleted) {
    return (
      <div className="emb-deleted-wrap">
        <div role="alert" className="state-banner">
          <p>会话不存在或已删除</p>
          <button type="button" className="btn-secondary" onClick={() => binding.select()}>
            开启新对话
          </button>
        </div>
      </div>
    );
  }

  const contextToggle = binding.hasContext ? (
    <button
      type="button"
      className={clsx("tool-pill", "context-pill", binding.includeContext && "active")}
      aria-pressed={binding.includeContext}
      title="点击可开关本次提问是否携带当前页面业务对象上下文"
      onClick={() => binding.setIncludeContext(!binding.includeContext)}
    >
      <Box size={13} aria-hidden="true" />
      <span>
        {binding.includeContext
          ? `携带页面：${binding.contextLabel || "当前对象"}`
          : "不携带页面对象"}
      </span>
    </button>
  ) : null;

  return (
    <Conversation
      app={app}
      sid={binding.sid}
      start={binding.start}
      retry={binding.retry}
      sending={binding.pending}
      session={session}
      onAccepted={onAccepted}
      readError={error}
      paused={paused}
      deleted={deleted}
      navigate={binding.select}
      refresh={() => setRevision((n) => n + 1)}
      changed={onChanged}
      copy={copy}
      onNotice={onNotice}
      sourcesMode="inline"
      toolbarSlot={contextToggle}
      outputType={binding.selectedOutputType}
      onOutputTypeChange={binding.setOutputType}
    />
  );
}
