import { useState, type KeyboardEvent } from "react";
import type { AppInfo } from "../../api";
import { Icon, IconButton } from "../../components/Icon";
import { Modal } from "../../components/Modal";
import type { SessionSummary } from "../types";

export const narrow = matchMedia("(max-width: 760px)");

export function drawerKeys(event: KeyboardEvent<HTMLElement>, close: () => void, overlay = narrow.matches) {
  if (!overlay) return;
  if (event.key === "Escape") {
    event.preventDefault();
    close();
  }
  if (event.key === "Tab") {
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>("button:enabled");
    const first = buttons[0];
    const last = buttons[buttons.length - 1];
    if ((event.shiftKey && event.target === first) || (!event.shiftKey && event.target === last)) {
      event.preventDefault();
      (event.shiftKey ? last : first)?.focus();
    }
  }
}

interface NavigationProps {
  app?: AppInfo;
  sessions: SessionSummary[];
  selected?: string;
  open: boolean;
  close: () => void;
  navigate: (id?: string) => void;
  search: () => void;
  remove: (item: SessionSummary) => void;
}
export function Sidebar({ app, sessions, selected, open, close, navigate, search, remove }: NavigationProps) {
  const [about, setAbout] = useState(false);
  if (!open) return null;
  return (
    <>
      <button className="shade sidebar-shade" aria-label="关闭会话栏" onClick={close} />
      <aside className="sidebar" aria-label="共享会话" onKeyDown={(e) => drawerKeys(e, close)}>
        <div className="brand">
          <span className="mark">
            <Icon name="mark" />
          </span>
          <strong>{app?.name}</strong>
          <IconButton label="搜索会话" name="search" onClick={search} />
          <IconButton autoFocus={narrow.matches} label="收起会话栏" name="sidebar" onClick={close} />
        </div>
        <button className="new" onClick={() => navigate()}>
          <Icon name="newChat" />
          开启新对话
        </button>
        <small>共享会话</small>
        <div className="history">
          {sessions.map((item) => (
            <div className="history-item" key={item.session_id}>
              <button
                className="history-row"
                aria-current={selected === item.session_id}
                onClick={() => navigate(item.session_id)}
              >
                <Icon name="chat" />
                <span>{item.title}</span>
                {item.active_run_id && <i aria-label="有活动运行" />}
              </button>
              {selected === item.session_id && (
                <IconButton
                  label="删除共享会话"
                  name="delete"
                  disabled={!!item.active_run_id}
                  onClick={() => remove(item)}
                />
              )}
            </div>
          ))}
        </div>
        <button className="current-app" onClick={() => setAbout(true)}>
          <span className="mark">
            <Icon name="mark" />
          </span>
          当前应用
        </button>
      </aside>
      {about && (
        <Modal title="当前应用" close={() => setAbout(false)}>
          <h3>{app?.name}</h3>
          <p>{app?.welcome}</p>
          {app?.tools.map((t) => (
            <p key={t.name}>
              <b>{t.name}</b>　{t.description}
            </p>
          ))}
        </Modal>
      )}
    </>
  );
}
export function Search({
  sessions,
  navigate,
  close,
}: {
  sessions: SessionSummary[];
  navigate: (id: string) => void;
  close: () => void;
}) {
  const [query, setQuery] = useState("");
  const matches = sessions.filter((s) =>
    s.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
  );
  return (
    <Modal title="搜索会话" close={close}>
      <input
        type="search"
        autoFocus
        aria-label="按标题搜索"
        placeholder="输入会话标题"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {matches.map((s) => (
        <button className="history-row" key={s.session_id} onClick={() => navigate(s.session_id)}>
          {s.title}
        </button>
      ))}
      {!matches.length && <p>没有匹配的会话</p>}
    </Modal>
  );
}
