import { useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { Trash2 } from "lucide-react";
import type { SessionSummary } from "../core";
import { groupSessionsByDate } from "./Sider";

export interface HistoryOverlayProps {
  sessions: SessionSummary[];
  currentSid?: string;
  loading?: boolean;
  error?: string;
  onSelect: (sid: string) => void;
  onDelete: (item: SessionSummary) => void;
  onClose: () => void;
}

export function HistoryOverlay({
  sessions,
  currentSid,
  loading = false,
  error = "",
  onSelect,
  onDelete,
  onClose,
}: HistoryOverlayProps) {
  const [query, setQuery] = useState("");
  const [nowTick, setNowTick] = useState(() => Date.now());

  useEffect(() => {
    const refreshDate = () => setNowTick(Date.now());
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("focus", refreshDate);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("focus", refreshDate);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [onClose]);

  const filtered = useMemo(() => {
    const q = query.trim().toLocaleLowerCase();
    if (!q) return sessions;
    return sessions.filter((s) => s.title.toLocaleLowerCase().includes(q));
  }, [sessions, query]);

  const groups = useMemo(() => groupSessionsByDate(filtered, new Date(nowTick)), [filtered, nowTick]);

  return (
    <div className="history-panel" role="region" aria-label="历史记录">
      <div className="history-top">
        <div className="history-bar">
          <span>历史记录（{sessions.length}）</span>
          <button type="button" className="tool-pill" onClick={onClose}>
            返回当前对话
          </button>
        </div>
        <input
          type="search"
          autoFocus
          className="history-search"
          aria-label="搜索历史会话"
          placeholder="搜索历史会话标题…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      <div className="history-list" aria-label="历史会话列表">
        {error && (
          <p role="alert" className="error-banner">
            {error}
          </p>
        )}
        {loading && !sessions.length ? (
          <p className="history-empty">正在加载历史记录…</p>
        ) : groups.length ? (
          groups.map((group) => (
            <section className="hist-group" key={group.label} aria-label={group.label}>
              <div className="hist-group-title">{group.label}</div>
              {group.items.map((item) => {
                const isCurrent = currentSid === item.session_id;
                const isLive = !!item.active_run_id;
                return (
                  <div className={clsx("hist-row", isCurrent && "active")} key={item.session_id}>
                    <button
                      type="button"
                      className="hist-pick"
                      aria-current={isCurrent}
                      onClick={() => onSelect(item.session_id)}
                    >
                      <span className="hist-title">{item.title}</span>
                      {isLive && (
                        <small className="hist-live">
                          <i className="live-dot" aria-hidden="true" />
                          运行中
                        </small>
                      )}
                    </button>
                    <button
                      type="button"
                      className="hist-del"
                      aria-label="删除会话"
                      title={isLive ? "会话存在活动运行，暂不可删除" : "删除会话"}
                      disabled={isLive}
                      onClick={(e) => {
                        e.stopPropagation();
                        onDelete(item);
                      }}
                    >
                      <Trash2 size={14} aria-hidden="true" />
                    </button>
                  </div>
                );
              })}
            </section>
          ))
        ) : (
          <p className="history-empty">{query.trim() ? "没有匹配的对话记录" : "暂无历史对话记录"}</p>
        )}
      </div>
    </div>
  );
}
