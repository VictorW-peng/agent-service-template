import { memo, useCallback, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Answer } from "./Answer";
import { Icon } from "../../components/Icon";
import { Outline } from "./Outline";
import { statusLabel } from "./RunDetails";
import type { Run } from "../types";

interface Props {
  turns?: Run[];
  name?: string;
  sticky: RefObject<boolean>;
  welcome?: ReactNode;
  children: ReactNode;
  copy: (text: string) => void;
  retry: (id: string) => void;
  disabled: boolean;
  showDetail: (id: string, button: HTMLButtonElement) => void;
}

type MessageProps = Pick<Props, "name" | "disabled"> & {
  run: Run;
  actions: RefObject<Pick<Props, "copy" | "retry" | "showDetail">>;
};

const Message = memo(function Message({ run: r, actions, name, disabled }: MessageProps) {
  return (
    <article id={r.run_id}>
      <p className="question">{r.input}</p>
      <div className="speaker">
        <span className="mark">
          <Icon name="mark" />
        </span>
        {name}
      </div>
      <Answer text={r.answer} streaming={r.status === "running" || r.status === "stopping"} />
      {r.error && (
        <p role="alert">
          {r.error} · {r.run_id}
        </p>
      )}
      <div className="actions">
        <small>{statusLabel(r)}</small>
        <button onClick={(e) => actions.current.showDetail(r.run_id, e.currentTarget)}>
          运行详情
        </button>
        {r.answer && <button onClick={() => actions.current.copy(r.answer)}>复制回答</button>}
        {!["accepted", "running", "stopping"].includes(r.status) && (
          <button disabled={disabled} onClick={() => actions.current.retry(r.run_id)}>
            {r.status === "completed" ? "重新生成" : "重试"}
          </button>
        )}
      </div>
    </article>
  );
});

export function MessageList({ turns, name, sticky, welcome, children, copy, retry, disabled, showDetail }: Props) {
  const [reading, setReading] = useState<string>();
  const [atEnd, setAtEnd] = useState(true);
  const scroll = useRef<HTMLDivElement>(null);
  const feed = useRef<HTMLDivElement>(null);
  const followedTop = useRef(0);
  const latest = turns?.at(-1)?.run_id;
  const count = turns?.length ?? 0;

  // Button actions must use the latest conversation even when a historical row is reused.
  const actions = useRef({ copy, retry, showDetail });
  useLayoutEffect(() => {
    actions.current = { copy, retry, showDetail };
  });

  const jump = useCallback((id: string) => {
    const area = scroll.current;
    const target = area?.querySelector("#" + CSS.escape(id));
    if (!area || !target) return;
    sticky.current = false;
    area.scrollTop += target.getBoundingClientRect().top - area.getBoundingClientRect().top;
    setReading(id);
  }, [sticky]);

  function measure() {
    const area = scroll.current;
    if (!area || !feed.current) return;
    sticky.current = area.scrollHeight - area.scrollTop - area.clientHeight < 32;
    setAtEnd(sticky.current);
    if (sticky.current) {
      setReading(latest);
      return;
    }
    // Articles are ordered vertically. Find the first one crossing the reading line.
    const top = area.getBoundingClientRect().top + Math.min(100, area.clientHeight / 4);
    const articles = feed.current.children;
    let low = 0;
    let high = count;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (articles[mid].getBoundingClientRect().bottom > top) high = mid;
      else low = mid + 1;
    }
    setReading(articles[low]?.id);
  }
  useLayoutEffect(() => {
    const area = scroll.current;
    if (!area || !feed.current) return;
    const resize = () => {
      if (!sticky.current) return measure();
      area.scrollTop = area.scrollHeight;
      followedTop.current = area.scrollTop;
      setAtEnd(true);
      setReading(latest);
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(area);
    observer.observe(feed.current);
    return () => observer.disconnect();
  }, [latest, count, sticky]);
  return (
    <>
      <div className="scroll" ref={scroll} onScroll={(e) => {
        // A programmatic scroll can arrive after more content has already changed height.
        if (!sticky.current || e.currentTarget.scrollTop !== followedTop.current) measure();
      }}>
        {welcome ?? (
          <div className="wrap feed" aria-label="对话记录" ref={feed}>
            {turns?.map((r) => (
              <Message key={r.run_id} run={r} actions={actions} name={name} disabled={disabled} />
            ))}
            {children}
          </div>
        )}
      </div>
      {turns && <Outline runs={turns} current={reading} jump={jump} />}
      {!atEnd && (
        <button
          className="jump"
          onClick={() => {
            if (scroll.current) {
              scroll.current.scrollTop = scroll.current.scrollHeight;
              followedTop.current = scroll.current.scrollTop;
              measure();
            }
          }}
        >
          返回最新回答 ↓
        </button>
      )}
    </>
  );
}
