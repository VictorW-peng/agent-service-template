import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Sparkles } from "lucide-react";
import {
  type AppInfo,
  type ConfirmationRecord,
  type Run,
  useConversation,
  type ConversationActions,
} from "../core";
import { SourcesPanel } from "./Citations";
import { Composer } from "./Composer";
import { ResolvedConfirmationRow } from "./ConfirmCard";
import { MessageList } from "./MessageList";
import type { StepTraceEntry } from "./StepTrace";
import { Toast } from "./ui/Toast";
import type { NoticeTone } from "./useCopy";

const defaultRenderConfirmation = (record: ConfirmationRecord) => (
  <ResolvedConfirmationRow record={record} />
);

export interface ConversationProps extends ConversationActions {
  app?: AppInfo;
  openingInput?: string;
  readError: string;
  deleted: boolean;
  paused: boolean;
  copy: (text: string) => void;
  notify?: (message: string, tone?: NoticeTone) => void;
  sourcesMode?: "side" | "inline";
  toolbarSlot?: ReactNode;
  outputType?: string;
  onOutputTypeChange?: (next: string) => void;
  beforeAnswer?: (run: Run) => ReactNode;
  afterAnswer?: (run: Run) => ReactNode;
  extraActions?: (run: Run) => ReactNode;
  stepTraceEntries?: (run: Run) => readonly StepTraceEntry[] | undefined;
  renderConfirmation?: (record: ConfirmationRecord) => ReactNode;
}

export function Conversation(props: ConversationProps) {
  const {
    app,
    sid,
    session,
    readError,
    deleted,
    paused,
    navigate,
    copy,
    notify,
    sourcesMode = "inline",
    toolbarSlot,
    outputType: controlledOutputType,
    onOutputTypeChange,
    beforeAnswer,
    afterAnswer,
    extraActions,
    stepTraceEntries,
    renderConfirmation = defaultRenderConfirmation,
  } = props;
  const [localToast, setLocalToast] = useState<{ message: string; tone: NoticeTone }>({
    message: "",
    tone: "info",
  });
  useEffect(() => {
    if (!localToast.message) return;
    const timer = window.setTimeout(
      () => setLocalToast({ message: "", tone: "info" }),
      localToast.tone === "error" ? 4500 : 3500,
    );
    return () => window.clearTimeout(timer);
  }, [localToast]);

  const noticeHandler = notify ?? props.onNotice;
  const emitNotice = useCallback(
    (message: string, tone: NoticeTone = "info") => {
      if (noticeHandler) noticeHandler(message, tone);
      else setLocalToast({ message, tone });
    },
    [noticeHandler],
  );

  const [localOutputType, setLocalOutputType] = useState("");
  const availableOutputTypes = app?.output_types ?? [];
  const rawOutputType =
    onOutputTypeChange !== undefined ? (controlledOutputType ?? "") : localOutputType;
  const effectiveOutputType =
    availableOutputTypes.length > 0 &&
    availableOutputTypes.some((item) => item.name === rawOutputType)
      ? rawOutputType
      : "";
  const handleOutputTypeChange = useCallback(
    (next: string) => {
      if (onOutputTypeChange) onOutputTypeChange(next);
      else setLocalOutputType(next);
    },
    [onOutputTypeChange],
  );

  const {
    draft,
    setDraft,
    pending,
    awaitingInput,
    active,
    isStopping,
    error,
    sticky,
    send,
    control,
    openCitationOriginal,
    confirming,
    decide,
  } = useConversation({ ...props, outputType: effectiveOutputType, onNotice: emitNotice });

  const [sideSources, setSideSources] = useState<{ runId: string; highlight: number | null } | null>(null);
  const toggleSideSources = useCallback((run: Run, highlightNumber?: number) => {
    setSideSources((prev) => {
      if (prev?.runId === run.run_id && highlightNumber === undefined) return null;
      return { runId: run.run_id, highlight: highlightNumber ?? null };
    });
  }, []);

  const sideRun =
    sourcesMode === "side" && sideSources
      ? session?.runs.find((item) => item.run_id === sideSources.runId)
      : undefined;
  const sideCitations = sideRun?.citations ?? [];
  const activeSideRunId = sideRun && sideCitations.length > 0 ? sideRun.run_id : null;
  const submitted = session ? awaitingInput : props.openingInput;
  const composer = (
    <Composer
      draft={draft}
      setDraft={setDraft}
      send={send}
      pending={pending}
      active={active}
      isStopping={isStopping}
      stop={(id) => void control(id, "stop")}
      toolbarSlot={toolbarSlot}
      outputTypes={availableOutputTypes}
      outputType={effectiveOutputType}
      onOutputTypeChange={handleOutputTypeChange}
    />
  );
  const welcome = sid ? null : (
    <section className="welcome welcome-stage wrap">
      <div className="welcome-hero">
        <h1>
          <span className="mark brand-mark" aria-hidden="true">
            <Sparkles size={18} />
          </span>
          {app?.welcome || app?.name}
        </h1>
      </div>
      {composer}
      {!!app?.suggestions?.length && (
        <div className="prompts suggestions">
          {app.suggestions.map((q) => (
            <button
              type="button"
              className="suggestion-chip"
              key={q}
              disabled={pending}
              onClick={() => void send(q)}
            >
              {q}
            </button>
          ))}
        </div>
      )}
    </section>
  );
  return (
    <div className="review workspace">
      <div className="conversation chat-stage">
        <MessageList
          turns={session?.runs}
          name={app?.name}
          outputTypes={availableOutputTypes}
          contextHeadRunId={session?.context_head_run_id ?? null}
          activeRunId={active ?? null}
          isStopping={isStopping}
          paused={paused}
          confirming={confirming}
          sticky={sticky}
          welcome={welcome}
          copy={copy}
          retry={(id) => void control(id, "retry")}
          openOriginal={openCitationOriginal}
          sourcesMode={sourcesMode}
          activeSourcesRunId={activeSideRunId}
          toggleSideSources={sourcesMode === "side" ? toggleSideSources : undefined}
          decideConfirmation={(rid, cid, decision) => void decide(rid, cid, decision)}
          disabled={paused || pending || !!active}
          beforeAnswer={beforeAnswer}
          afterAnswer={afterAnswer}
          extraActions={extraActions}
          stepTraceEntries={stepTraceEntries}
          renderConfirmation={renderConfirmation}
        >
          {sid && (!session || submitted) && !deleted && !readError && !paused && (
            <div className="pending-turn">
              {submitted && (
                <div className="user-row">
                  <p className="question user-bubble">{submitted}</p>
                </div>
              )}
              <p role="status" className="waiting-box">
                <span className="dots" aria-hidden="true">
                  <i />
                  <i />
                  <i />
                </span>
                {submitted ? "消息已发送，正在加载对话…" : "正在加载对话…"}
              </p>
            </div>
          )}
          {(deleted || readError) && (
            <div role="alert" className="state-banner">
              <p>{deleted ? "会话不存在或已删除" : readError}</p>
              <div className="state-actions">
                {paused && (
                  <button type="button" className="btn-secondary" onClick={props.refresh}>
                    重新读取会话
                  </button>
                )}
                {deleted && (
                  <button type="button" className="btn-secondary" onClick={() => navigate()}>
                    新建对话
                  </button>
                )}
              </div>
            </div>
          )}
        </MessageList>
        {error && (
          <p role="alert" className="wrap error-banner">
            {error}
          </p>
        )}
        {session && !paused && <div className="composer-dock">{composer}</div>}
      </div>
      {activeSideRunId && (
        <SourcesPanel
          runId={activeSideRunId}
          citations={sideCitations}
          highlightedNumber={sideSources?.highlight ?? null}
          variant="side"
          onOpenOriginal={openCitationOriginal}
          onClose={() => setSideSources(null)}
        />
      )}
      {!noticeHandler && <Toast message={localToast.message} tone={localToast.tone} />}
    </div>
  );
}
