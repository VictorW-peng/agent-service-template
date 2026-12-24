import { useEffect, useMemo, useState, type KeyboardEvent, type RefObject } from "react";
import clsx from "clsx";
import {
  Info,
  MessageSquare,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Search as SearchIcon,
  Sparkles,
  SquarePen,
  Sun,
  Trash2,
} from "lucide-react";
import { type AppInfo, type ResolvedTheme, type SessionSummary, type StandaloneTheme } from "../core";
import { Modal } from "./ui/Modal";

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

export type SessionGroupLabel = "今天" | "昨天" | "7 天内" | "更早";

export interface SessionGroup {
  label: SessionGroupLabel;
  items: SessionSummary[];
}

function parseSessionTimestamp(raw: string): number {
  const trimmed = raw.trim();
  // SQLite CURRENT_TIMESTAMP emits naive UTC ("YYYY-MM-DD HH:MM:SS") without a timezone suffix.
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(trimmed)) {
    return Date.parse(trimmed.replace(" ", "T") + "Z");
  }
  return Date.parse(trimmed);
}

export function groupSessionsByDate(sessions: readonly SessionSummary[], now = new Date()): SessionGroup[] {
  const year = now.getFullYear();
  const month = now.getMonth();
  const day = now.getDate();
  const todayStart = new Date(year, month, day).getTime();
  const yesterdayStart = new Date(year, month, day - 1).getTime();
  const sevenDaysStart = new Date(year, month, day - 6).getTime();

  const buckets: Record<SessionGroupLabel, SessionSummary[]> = {
    "今天": [],
    "昨天": [],
    "7 天内": [],
    "更早": [],
  };

  for (const item of sessions) {
    const ts = parseSessionTimestamp(item.updated_at);
    if (Number.isNaN(ts)) {
      buckets["更早"].push(item);
    } else if (ts >= todayStart) {
      buckets["今天"].push(item);
    } else if (ts >= yesterdayStart) {
      buckets["昨天"].push(item);
    } else if (ts >= sevenDaysStart) {
      buckets["7 天内"].push(item);
    } else {
      buckets["更早"].push(item);
    }
  }

  const order: SessionGroupLabel[] = ["今天", "昨天", "7 天内", "更早"];
  return order.filter((label) => buckets[label].length > 0).map((label) => ({ label, items: buckets[label] }));
}

export interface SiderProps {
  app?: AppInfo;
  sessions: SessionSummary[];
  selected?: string;
  open: boolean;
  close: () => void;
  navigate: (id?: string) => void;
  search: () => void;
  remove: (item: SessionSummary) => void;
  themeChoice: StandaloneTheme;
  onThemeChange: (next: StandaloneTheme) => void;
  resolvedTheme: ResolvedTheme;
  themeLocked?: boolean;
}

export function Sider({
  app,
  sessions,
  selected,
  open,
  close,
  navigate,
  search,
  remove,
  themeChoice,
  onThemeChange,
  resolvedTheme,
  themeLocked,
}: SiderProps) {
  const [about, setAbout] = useState(false);
  const [nowTick, setNowTick] = useState(() => Date.now());

  useEffect(() => {
    const refreshDate = () => setNowTick(Date.now());
    const onVisibility = () => {
      if (!document.hidden) refreshDate();
    };
    window.addEventListener("focus", refreshDate);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("focus", refreshDate);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  const groups = useMemo(() => groupSessionsByDate(sessions, new Date(nowTick)), [sessions, nowTick]);

  if (!open) return null;

  return (
    <>
      <button type="button" className="shade sidebar-shade" aria-label="关闭会话栏" onClick={close} />
      <aside className="sidebar sider" aria-label="我的会话" onKeyDown={(e) => drawerKeys(e, close)}>
        <div className="sider-top brand">
          <div className="brand-title">
            <span className="mark brand-mark" aria-hidden="true">
              <Sparkles size={15} />
            </span>
            <strong>{app?.name}</strong>
          </div>
          <div className="sider-actions">
            <button type="button" className="icon-btn" aria-label="搜索会话" title="搜索会话" onClick={search}>
              <SearchIcon size={16} aria-hidden="true" />
            </button>
            <button
              type="button"
              className="icon-btn"
              autoFocus={narrow.matches}
              aria-label="收起会话栏"
              title="收起会话栏"
              onClick={close}
            >
              <PanelLeftClose size={16} aria-hidden="true" />
            </button>
          </div>
        </div>

        <button type="button" className="new new-chat-pill" onClick={() => navigate()}>
          <SquarePen size={15} aria-hidden="true" />
          开启新对话
        </button>

        <div className="history session-list" aria-label="会话历史列表">
          {groups.map((group) => (
            <section className="session-group" key={group.label} aria-label={group.label}>
              <div className="session-group-label">{group.label}</div>
              {group.items.map((item) => {
                const isSelected = selected === item.session_id;
                return (
                  <div
                    className={clsx("history-item", "session-item", isSelected && "active")}
                    key={item.session_id}
                  >
                    <button
                      type="button"
                      className="history-row session-select"
                      aria-current={isSelected}
                      onClick={() => navigate(item.session_id)}
                    >
                      <MessageSquare size={14} className="session-icon" aria-hidden="true" />
                      <span className="session-title">{item.title}</span>
                      {item.active_run_id && <i className="live-dot" aria-label="有活动运行" />}
                    </button>
                    <button
                      type="button"
                      className="icon-btn session-del"
                      aria-label="删除会话"
                      title={item.active_run_id ? "会话存在活动运行，暂不可删除" : "删除会话"}
                      disabled={!!item.active_run_id}
                      onClick={(e) => {
                        e.stopPropagation();
                        remove(item);
                      }}
                    >
                      <Trash2 size={14} aria-hidden="true" />
                    </button>
                  </div>
                );
              })}
            </section>
          ))}
        </div>

        <div className="sider-footer">
          {!themeLocked && (
            <div className="theme-seg" role="group" aria-label="外观主题">
              <button
                type="button"
                aria-pressed={themeChoice === "light"}
                onClick={() => onThemeChange("light")}
              >
                <Sun size={13} aria-hidden="true" />
                浅色
              </button>
              <button
                type="button"
                aria-pressed={themeChoice === "dark"}
                onClick={() => onThemeChange("dark")}
              >
                <Moon size={13} aria-hidden="true" />
                深色
              </button>
              <button
                type="button"
                aria-pressed={themeChoice === "auto"}
                onClick={() => onThemeChange("auto")}
              >
                <Monitor size={13} aria-hidden="true" />
                系统
              </button>
            </div>
          )}
          <button type="button" className="current-app" onClick={() => setAbout(true)}>
            <Info size={15} aria-hidden="true" />
            当前应用
          </button>
        </div>
      </aside>
      {about && (
        <Modal title="当前应用" theme={resolvedTheme} close={() => setAbout(false)}>
          <div className="about-app">
            <h3>{app?.name}</h3>
            {app?.welcome && <p>{app.welcome}</p>}
            {app?.tools.map((t) => (
              <p key={t.name}>
                <b>{t.name}</b>　{t.description}
              </p>
            ))}
          </div>
        </Modal>
      )}
    </>
  );
}

export function CollapsedRail({
  expandButton,
  onExpand,
  onSearch,
  onNewChat,
}: {
  expandButton: RefObject<HTMLButtonElement | null>;
  onExpand: () => void;
  onSearch: () => void;
  onNewChat: () => void;
}) {
  return (
    <div className="quick collapsed-rail" role="toolbar" aria-label="快捷导航">
      <button
        ref={expandButton}
        type="button"
        className="icon-btn"
        aria-label="展开会话栏"
        title="展开会话栏"
        onClick={onExpand}
      >
        <PanelLeftOpen size={16} aria-hidden="true" />
      </button>
      <button type="button" className="icon-btn" aria-label="搜索会话" title="搜索会话" onClick={onSearch}>
        <SearchIcon size={16} aria-hidden="true" />
      </button>
      <button type="button" className="icon-btn" aria-label="开启新对话" title="开启新对话" onClick={onNewChat}>
        <SquarePen size={16} aria-hidden="true" />
      </button>
    </div>
  );
}

export function SearchModal({
  sessions,
  navigate,
  close,
  theme,
}: {
  sessions: SessionSummary[];
  navigate: (id: string) => void;
  close: () => void;
  theme?: ResolvedTheme;
}) {
  const [query, setQuery] = useState("");
  const matches = sessions.filter((s) =>
    s.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
  );
  return (
    <Modal title="搜索会话" theme={theme} close={close}>
      <input
        type="search"
        autoFocus
        className="search-input"
        aria-label="按标题搜索"
        placeholder="输入会话标题"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="search-results">
        {matches.map((s) => (
          <button
            type="button"
            className="history-row search-hit"
            key={s.session_id}
            onClick={() => navigate(s.session_id)}
          >
            <MessageSquare size={14} aria-hidden="true" />
            <span>{s.title}</span>
          </button>
        ))}
        {!matches.length && <p className="search-empty">没有匹配的会话</p>}
      </div>
    </Modal>
  );
}
