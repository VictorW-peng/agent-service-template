import type { ReactNode } from "react";
import { Sparkles } from "lucide-react";
import {
  type AppInfo,
  type ConfirmationRecord,
  type Run,
  useConversation,
  type ConversationActions,
} from "../core";
import { Composer } from "./Composer";
import { ResolvedConfirmationRow } from "./ConfirmCard";
import { MessageList } from "./MessageList";
import type { StepTraceEntry } from "./StepTrace";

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
  toolbarSlot?: ReactNode;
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
    toolbarSlot,
    beforeAnswer,
    afterAnswer,
    extraActions,
    stepTraceEntries,
    renderConfirmation = defaultRenderConfirmation,
  } = props;
  const {
    draft, setDraft, pending, awaitingInput, active, isStopping, error, sticky,
    send, control, confirming, decide,
  } = useConversation(props);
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
          contextHeadRunId={session?.context_head_run_id ?? null}
          activeRunId={active ?? null}
          isStopping={isStopping}
          paused={paused}
          confirming={confirming}
          sticky={sticky}
          welcome={welcome}
          copy={copy}
          retry={(id) => void control(id, "retry")}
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
    </div>
  );
}
