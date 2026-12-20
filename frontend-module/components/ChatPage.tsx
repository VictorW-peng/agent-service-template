import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ChatGate, type Viewer, useSession, type ChatOptions, type SessionSummary } from "../core";
import { IconButton } from "./Icon";
import { Modal } from "./Modal";
import { useCopy } from "./useCopy";
import { renderAccess } from "./ChatAccess";
import { Conversation } from "./Conversation";
import { narrow, Sidebar, Search } from "./Navigation";

function resolveChatRoutes(home: string) {
  const root = home.replace(/\/+$/, "") || "/";
  return { root, prefix: (root === "/" ? "/chat" : root) + "/" };
}

function sessionAtLocation(prefix: string) {
  if (!location.pathname.startsWith(prefix)) return undefined;
  const id = location.pathname.slice(prefix.length).replace(/\/$/, "");
  if (id.includes("/")) return undefined;
  if (!id) return undefined;
  try {
    return decodeURIComponent(id);
  } catch {
    return id;
  }
}

export function ChatPage({ home = "/" }: Pick<ChatOptions, "home">) {
  return (
    <ChatGate fallback={renderAccess}>
      {viewer => <Page key={home} home={home} viewer={viewer} />}
    </ChatGate>
  );
}

function Page({ home, viewer }: { home: string; viewer: Viewer }) {
  const { app, listSessions, deleteSession } = viewer;
  const { root, prefix } = resolveChatRoutes(home);
  const [sid, setSid] = useState(() => sessionAtLocation(prefix));
  const [openingInput, setOpeningInput] = useState<string>();
  const [revision, setRevision] = useState(0);
  const [draftKey, setDraftKey] = useState(0);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [side, setSide] = useState(!narrow.matches);
  const expandButton = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(side);
  useLayoutEffect(() => {
    if (wasOpen.current && !side && narrow.matches) expandButton.current?.focus();
    wasOpen.current = side;
  }, [side]);
  const [search, setSearch] = useState(false);
  const { notice, setNotice, copy } = useCopy();
  const [listError, setListError] = useState("");
  const [deleting, setDeleting] = useState<SessionSummary>();
  const [deletePending, setDeletePending] = useState(false);
  const deleteLock = useRef(false);
  const listInFlight = useRef(false);
  const listRefreshQueued = useRef(false);
  const loadList = useCallback(async () => {
    if (viewer.signal.aborted) return;
    if (listInFlight.current) {
      listRefreshQueued.current = true;
      return;
    }
    listInFlight.current = true;
    do {
      listRefreshQueued.current = false;
      try {
        setSessions(await listSessions());
        setListError("");
      } catch {
        setListError("会话列表加载失败");
      }
    } while (!viewer.signal.aborted && listRefreshQueued.current);
    listInFlight.current = false;
  }, [viewer, listSessions]);
  const { session, error, deleted, paused, onAccepted } = useSession(sid, revision, loadList);
  useEffect(() => {
    if (session?.session_id || deleted) setOpeningInput(undefined);
  }, [session?.session_id, deleted]);
  useEffect(() => {
    const title = document.title;
    document.title = app.name;
    loadList();
    const back = () => {
      setOpeningInput(undefined);
      setSid(sessionAtLocation(prefix));
      setSearch(false);
      if (narrow.matches) setSide(false);
    };
    const resize = () => setSide(!narrow.matches);
    const poll = window.setInterval(() => {
      if (!document.hidden) loadList();
    }, 10000);
    window.addEventListener("popstate", back);
    narrow.addEventListener("change", resize);
    return () => {
      document.title = title;
      clearInterval(poll);
      window.removeEventListener("popstate", back);
      narrow.removeEventListener("change", resize);
    };
  }, [loadList, prefix]);
  function navigate(id?: string, replace = false, input?: string) {
    if (viewer.signal.aborted) return;
    if (id !== sid) {
      const url = id ? prefix + encodeURIComponent(id) : root;
      if (replace) history.replaceState(null, "", url);
      else history.pushState(null, "", url);
      setOpeningInput(input);
      setSid(id);
    }
    if (!id) setDraftKey((n) => n + 1);
    setSearch(false);
    if (narrow.matches) setSide(false);
    setNotice("");
    loadList();
  }
  async function confirmDelete() {
    if (!deleting || deleteLock.current) return;
    deleteLock.current = true;
    setDeletePending(true);
    try {
      await deleteSession(deleting.session_id);
      if (sessionAtLocation(prefix) === deleting.session_id) navigate();
    } catch (e) {
      setNotice((e as Error).message);
      setRevision((n) => n + 1);
    } finally {
      deleteLock.current = false;
      setDeletePending(false);
      setDeleting(undefined);
      loadList();
    }
  }
  const openSearch = () => {
    loadList();
    setSearch(true);
  };
  return (
    <div className="agent-chat-root shell">
      <Sidebar
        app={app}
        sessions={sessions}
        selected={sid}
        open={side}
        close={() => setSide(false)}
        navigate={navigate}
        search={openSearch}
        remove={setDeleting}
      />
      <main>
        <header>
          {!side && (
            <div className="quick">
              <IconButton
                ref={expandButton}
                label="展开会话栏"
                name="sidebar"
                onClick={() => {
                  setSide(true);
                  loadList();
                }}
              />
              <IconButton label="搜索会话" name="search" onClick={openSearch} />
              <IconButton label="开启新对话" name="newChat" onClick={() => navigate()} />
            </div>
          )}
          <strong>{sid ? session?.title : "新对话"}</strong>
          {session && (
            <IconButton label="复制会话链接" name="share" onClick={() => void copy(location.href)} />
          )}
        </header>
        {listError && <p role="alert">{listError}</p>}
        <Conversation
          key={sid ?? "draft-" + draftKey}
          app={app}
          sid={sid}
          openingInput={openingInput}
          session={session}
          onAccepted={onAccepted}
          readError={error}
          paused={paused}
          deleted={deleted}
          navigate={navigate}
          refresh={() => setRevision((n) => n + 1)}
          changed={loadList}
          copy={copy}
        />
      </main>
      {search && <Search sessions={sessions} navigate={navigate} close={() => setSearch(false)} />}
      {deleting && (
        <Modal
          title="删除会话"
          close={() => {
            if (!deletePending) setDeleting(undefined);
          }}
        >
          <p>删除「{deleting.title}」会移除该会话的历史记录和运行详情。</p>
          <button disabled={deletePending} onClick={() => setDeleting(undefined)}>
            取消
          </button>
          <button disabled={deletePending} onClick={() => void confirmDelete()}>
            确认删除
          </button>
        </Modal>
      )}
      {notice && (
        <div role="status" className="notice">
          {notice}
        </div>
      )}
    </div>
  );
}
