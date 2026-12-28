import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Brain, Sparkles } from "lucide-react";
import {
  type AppInfo,
  type Run,
  useConversation,
  useTurnBranches,
  type ConversationActions,
} from "../core";
import { SourcesPanel } from "./Citations";
import { Composer } from "./Composer";
import { MessageList } from "./MessageList";
import { Toast } from "./ui/Toast";
import type { NoticeTone } from "./useCopy";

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
    thinkingEnabled,
    toggleThinking,
    previewEnabled,
    preview,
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

  const { groups: turnGroups, selectBranch } = useTurnBranches(session?.runs);
  const [sideSources, setSideSources] = useState<{
    originalRunId: string;
    highlight: number | null;
    highlightRunId: string | null;
  } | null>(null);
  const toggleSideSources = useCallback((run: Run, highlightNumber?: number) => {
    const originalRunId = run.original_run_id || run.run_id;
    setSideSources((prev) => {
      if (prev?.originalRunId === originalRunId && highlightNumber === undefined) return null;
      return { originalRunId, highlight: highlightNumber ?? null, highlightRunId: run.run_id };
    });
  }, []);

  const sideRun =
    sourcesMode === "side" && sideSources
      ? turnGroups.find((group) => group.original_run_id === sideSources.originalRunId)?.selectedRun
      : undefined;
  const sideCitations = sideRun?.citations ?? [];
  const activeSideRunId = sideRun && sideCitations.length > 0 ? sideRun.run_id : null;

  useEffect(() => {
    if (sideSources && !activeSideRunId) {
      setSideSources(null);
    }
  }, [sideSources, activeSideRunId]);
  const submitted = session ? awaitingInput : props.openingInput;
  const supported = app?.thinking_control?.supported;
  const hint = !supported ? "当前模型不支持切换" : thinkingEnabled === null ? "跟随服务端" : "";
  const thinkingHint = hint || (previewEnabled ? "本机实时预览，仅本页可见" : "用于下一次提问或重新生成");
  const composer = (
    <Composer
      draft={draft}
      setDraft={setDraft}
      send={send}
      pending={pending}
      active={active}
      isStopping={isStopping}
      stop={(id) => void control(id, "stop")}
      toolbarSlot={<>
        <button
          type="button"
          className={thinkingEnabled ? "tool-pill active" : "tool-pill"}
          disabled={!supported}
          aria-label="深度思考"
          aria-pressed={thinkingEnabled ?? (supported ? "mixed" : false)}
          aria-description={thinkingHint}
          title={thinkingHint}
          onClick={toggleThinking}
        >
          <Brain size={14} aria-hidden="true" />
          <span>深度思考{hint && (supported ? " · 跟随服务端" : " · 模型不支持")}</span>
        </button>
        {toolbarSlot}
      </>}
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
          groups={turnGroups}
          selectBranch={(id, index, count) => {
            const group = turnGroups.find(g => g.original_run_id === id);
            if (group) preview.forget(group.selectedRun.run_id);
            selectBranch(id, index, count);
          }}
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
          highlightedNumber={
            sideSources?.highlightRunId === activeSideRunId ? (sideSources.highlight ?? null) : null
          }
          variant="side"
          onOpenOriginal={openCitationOriginal}
          onClose={() => setSideSources(null)}
        />
      )}
      {!noticeHandler && <Toast message={localToast.message} tone={localToast.tone} />}
    </div>
  );
}
