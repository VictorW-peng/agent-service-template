import { useRef, useState } from "react";
import type { AppInfo } from "../../api";
import { Icon } from "../../components/Icon";
import { useConversation, type ConversationActions } from "../hooks/useConversation";
import { MessageInput } from "./MessageInput";
import { MessageList } from "./MessageList";
import { RunDetails } from "./RunDetails";

interface Props extends ConversationActions {
  app?: AppInfo;
  openingInput?: string;
  readError: string;
  deleted: boolean;
  paused: boolean;
  copy: (text: string) => void;
}

export function Conversation(props: Props) {
  const { app, sid, session, readError, deleted, paused, navigate, copy } = props;
  const { draft, setDraft, pending, awaitingInput, active, isStopping, error, sticky, send, control } = useConversation(props);
  const submitted = session ? awaitingInput : props.openingInput;
  const [detail, setDetail] = useState<string>();
  const detailButton = useRef<HTMLButtonElement>(null);
  function closeDetail() {
    setDetail(undefined);
    detailButton.current?.focus({ preventScroll: true });
  }
  const selected = session?.runs.find((r) => r.run_id === detail);
  const composer = (
    <MessageInput
      draft={draft}
      setDraft={setDraft}
      send={send}
      pending={pending}
      active={active}
      isStopping={isStopping}
      stop={(id) => void control(id, "stop")}
    />
  );
  const welcome = sid ? null : (
    <section className="welcome wrap">
      <h1>
        <span className="mark">
          <Icon name="mark" />
        </span>
        {app?.welcome}
      </h1>
      {composer}
      <div className="prompts">
        {app?.suggestions.map((q) => (
          <button key={q} disabled={pending} onClick={() => void send(q)}>
            {q}
          </button>
        ))}
      </div>
    </section>
  );
  return (
    <div className="review">
      <div className="conversation">
        <MessageList
          turns={session?.runs}
          name={app?.name}
          sticky={sticky}
          welcome={welcome}
          copy={copy}
          retry={(id) => void control(id, "retry")}
          disabled={paused || pending || !!active}
          showDetail={(id, button) => {
            detailButton.current = button;
            setDetail(id);
          }}
        >
          {sid && (!session || submitted) && !deleted && !readError && !paused && (
            <>
              {submitted && <p className="question">{submitted}</p>}
              <p role="status">{submitted ? "消息已发送，正在加载对话…" : "正在加载对话…"}</p>
            </>
          )}
          {(deleted || readError) && (
            <div role="alert">
              <p>{deleted ? "会话不存在或已删除" : readError}</p>
              {paused && <button onClick={props.refresh}>重新读取会话</button>}
              {deleted && <button onClick={() => navigate()}>新建对话</button>}
            </div>
          )}
        </MessageList>
        {error && (
          <p role="alert" className="wrap">
            {error}
          </p>
        )}
        {session && !paused && composer}
      </div>
      {selected && (
        <>
          <button
            className="shade details-shade"
            aria-label="收起详情"
            onClick={closeDetail}
          />
          <RunDetails
            run={selected}
            head={session?.context_head_run_id ?? null}
            close={closeDetail}
            copy={copy}
          />
        </>
      )}
    </div>
  );
}
