import { useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import Markdown from "react-markdown";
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

export function MessageList({ turns, name, sticky, welcome, children, copy, retry, disabled, showDetail }: Props) {
  const [reading, setReading] = useState<string>();
  const [atEnd, setAtEnd] = useState(true);
  const scroll = useRef<HTMLDivElement>(null);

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
  return (
    <>
      <div className="scroll" ref={scroll} onScroll={measure}>
        {welcome ?? (
          <div className="wrap feed" aria-label="对话记录">
            {turns?.map((r) => (
              <article key={r.run_id} id={r.run_id}>
                <p className="question">{r.input}</p>
                <div className="speaker">
                  <span className="mark">
                    <Icon name="mark" />
                  </span>
                  {name}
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
                  <button onClick={(e) => showDetail(r.run_id, e.currentTarget)}>
                    运行详情
                  </button>
                  {r.answer && <button onClick={() => copy(r.answer)}>复制回答</button>}
                  {!["accepted", "running", "stopping"].includes(r.status) && (
                    <button disabled={disabled} onClick={() => retry(r.run_id)}>
                      {r.status === "completed" ? "重新生成" : "重试"}
                    </button>
                  )}
                </div>
              </article>
            ))}
            {children}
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
    </>
  );
}
