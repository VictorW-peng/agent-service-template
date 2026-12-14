import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Input } from "antd";
import Markdown from "react-markdown";
import { Icon } from "./Navigation";
import { Outline } from "./Outline";
import { RunDetails, statusLabel } from "./RunDetails";
import { request, runUrl, startRun, type AppInfo, type Session } from "./run";

interface Props {
  app?: AppInfo;
  sid?: string;
  start?: (input: string) => ReturnType<typeof startRun>;
  sending?: boolean;
  session?: Session;
  readError: string;
  deleted: boolean;
  navigate: (id?: string, replace?: boolean) => void;
  refresh: () => void;
  changed: () => void;
  copy: (text: string) => void;
}

export function Conversation({ app, sid, start, sending, session, readError, deleted, navigate, refresh, changed, copy }: Props) {
  const [draft, setDraft] = useState("");
  const [busy, setPending] = useState(false);
  const pending = busy || sending;
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<string>();
  const detailButton = useRef<HTMLButtonElement>(null);
  function closeDetail() {
    setDetail(undefined);
    detailButton.current?.focus({ preventScroll: true });
  }
  const [reading, setReading] = useState<string>();
  const [atEnd, setAtEnd] = useState(true);
  const sticky = useRef(true);
  const posting = useRef(false);
  const alive = useRef(true);
  const scroll = useRef<HTMLDivElement>(null);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const turns = session?.runs;
  const selected = turns?.find((r) => r.run_id === detail);

  function measure() {
    const area = scroll.current;
    if (!area) return;
    sticky.current = area.scrollHeight - area.scrollTop - area.clientHeight < 32;
    setAtEnd(sticky.current);
    const top = area.getBoundingClientRect().top + Math.min(100, area.clientHeight / 4);
    const articles = Array.from(area.querySelectorAll<HTMLElement>("article"));
    const item = sticky.current
      ? articles.at(-1)
      : articles.find((el) => el.getBoundingClientRect().bottom > top);
    setReading(item?.id);
  }
  useLayoutEffect(() => {
    if (sticky.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
    measure();
  }, [turns]);
  const [accepted, setAccepted] = useState<string>();
  const [stopping, setStopping] = useState<string>();
  const awaitingRun = !!accepted && !turns?.some((r) => r.run_id === accepted);
  async function control(id: string, action: "retry" | "stop") {
    if (posting.current || awaitingRun) return;
    posting.current = true;
    setPending(true);
    setError("");
    try {
      const result = await request<{ run_id: string }>(runUrl(id) + "/" + action, { method: "POST" });
      if (alive.current) {
        if (action === "retry") {
          setAccepted(result.run_id);
          sticky.current = true;
        } else setStopping(id);
      }
    } catch (e) {
      if (alive.current) setError((e as Error).message);
    } finally {
      posting.current = false;
      changed();
      if (alive.current) {
        setPending(false);
        refresh();
      }
    }
  }
  async function send(value: string) {
    const input = value.trim();
    if (!input || sending || posting.current || awaitingRun || session?.active_run_id) return;
    posting.current = true;
    setPending(true);
    setError("");
    try {
      const result = await (start ? start(input) : startRun(input, sid));
      changed();
      if (!alive.current) return;
      setDraft("");
      sticky.current = true;
      if (!sid) {
        if (!start) navigate(result.session_id, true);
      } else {
        setAccepted(result.run_id);
        refresh();
      }
    } catch (e) {
      if (alive.current) {
        setError((e as Error).message);
        refresh();
      }
      changed();
    } finally {
      posting.current = false;
      if (alive.current) setPending(false);
    }
  }
  const composer = (
    <form
      className="composer wrap"
      onSubmit={(e) => {
        e.preventDefault();
        void send(draft);
      }}
    >
      <Input.TextArea
        aria-label="本轮问题"
        placeholder="输入你的问题…"
        variant="borderless"
        autoSize={{ minRows: 2, maxRows: 5 }}
        maxLength={16000}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onPressEnter={(e) => {
          if (!e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void send(draft);
          }
        }}
      />
      <footer>
        <small>Enter 发送 · Shift + Enter 换行</small>
        {session?.active_run_id ? (
          <button
            type="button"
            disabled={
              pending || stopping === session.active_run_id || turns?.some((r) => r.status === "stopping")
            }
            onClick={() => void control(session.active_run_id!, "stop")}
          >
            {stopping === session.active_run_id || turns?.some((r) => r.status === "stopping")
              ? "正在停止"
              : "停止本轮"}
          </button>
        ) : (
          <button className="primary" disabled={!draft.trim() || pending || awaitingRun}>
            发送
          </button>
        )}
      </footer>
    </form>
  );
  return (
    <div className="review">
      <div className="conversation">
        <div className="scroll" ref={scroll} onScroll={measure}>
          {!sid ? (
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
          ) : (
            <div className="wrap feed" aria-label="对话记录">
              {turns?.map((r) => (
                <article key={r.run_id} id={r.run_id}>
                  <p className="question">{r.input}</p>
                  <div className="speaker">
                    <span className="mark">
                      <Icon name="mark" />
                    </span>
                    {app?.name}
                  </div>
                  <div className="answer">
                    <Markdown>{r.answer}</Markdown>
                  </div>
                  {r.error && (
                    <p role="alert">
                      {r.error} · {r.run_id}
                    </p>
                  )}
                  <div className="actions">
                    <small>{statusLabel(r)}</small>
                    <button
                      onClick={(e) => {
                        detailButton.current = e.currentTarget;
                        setDetail(r.run_id);
                      }}
                    >
                      运行详情
                    </button>
                    {r.answer && <button onClick={() => copy(r.answer)}>复制回答</button>}
                    {!["accepted", "running", "stopping"].includes(r.status) && (
                      <button
                        disabled={pending || awaitingRun || !!session?.active_run_id}
                        onClick={() => void control(r.run_id, "retry")}
                      >
                        {r.status === "completed" ? "重新生成" : "重试"}
                      </button>
                    )}
                  </div>
                </article>
              ))}
              {(deleted || readError) && (
                <div role="alert">
                  <p>{deleted ? "会话不存在或已删除" : readError}</p>
                  {deleted && <button onClick={() => navigate()}>新建对话</button>}
                </div>
              )}
            </div>
          )}
        </div>
        {turns && (
          <Outline
            runs={turns}
            current={reading}
            jump={(id) => {
              sticky.current = false;
              const area = scroll.current;
              const target = area?.querySelector("#" + CSS.escape(id));
              if (area && target) {
                area.scrollTop += target.getBoundingClientRect().top - area.getBoundingClientRect().top;
              }
              setReading(id);
            }}
          />
        )}
        {!atEnd && (
          <button
            className="jump"
            onClick={() => {
              if (scroll.current) {
                scroll.current.scrollTop = scroll.current.scrollHeight;
                measure();
              }
            }}
          >
            返回最新回答 ↓
          </button>
        )}
        {error && (
          <p role="alert" className="wrap">
            {error}
          </p>
        )}
        {session && composer}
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
