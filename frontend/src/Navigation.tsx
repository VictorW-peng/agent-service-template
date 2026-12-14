import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode, type Ref } from "react";
import { type AppInfo, type SessionSummary } from "./run";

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

const paths = {
  mark: "M3 7 12 2l9 5-9 5z M3 12l9 5 9-5 M3 17l9 5 9-5",
  sidebar: "M3 4h18v16H3z M9 4v16",
  search: "M16 16l5 5 M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0",
  newChat: "M4 17a8.5 8.5 0 1 1 4 3l-5 1z M8 11.5h7 M11.5 8v7",
  share: "M13 4l8 7-8 7v-4c-5 0-8 1-11 5 1-7 5-10 11-10z",
  close: "M6 6l12 12 M18 6 6 18",
  delete: "M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15",
  chat: "M3 4h18v13H9l-5 4v-4H3z",
};
export function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d={paths[name]} />
    </svg>
  );
}
export function IconButton({
  name,
  label,
  onClick,
  disabled = false,
  autoFocus = false,
  ref,
}: {
  name: keyof typeof paths;
  label: string;
  onClick: () => void;
  disabled?: boolean;
  autoFocus?: boolean;
  ref?: Ref<HTMLButtonElement>;
}) {
  return (
    <button
      ref={ref}
      autoFocus={autoFocus}
      className="icon-btn"
      type="button"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
    >
      <Icon name={name} />
    </button>
  );
}
export function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  return (
    <dialog ref={dialog} aria-label={title} onCancel={close}>
      <div className="section-head">
        <h2>{title}</h2>
        <IconButton label="关闭" name="close" onClick={close} />
      </div>
      {children}
    </dialog>
  );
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
