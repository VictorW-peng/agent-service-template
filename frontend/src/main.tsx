import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Conversation } from "./Conversation";
import { IconButton, narrow, Modal, Sidebar, Search } from "./Navigation";
import { useSession } from "./useSession";
import { request, sessionUrl, type AppInfo, type SessionSummary } from "./run";
import "./style.css";

function sessionAtLocation() {
  const id = /^\/chat\/([^/]+)\/?$/.exec(location.pathname)?.[1];
  if (!id) return undefined;
  try {
    return decodeURIComponent(id);
  } catch {
    return id;
  }
}


function Chat() {
  const [app, setApp] = useState<AppInfo>();
  const [sid, setSid] = useState(sessionAtLocation);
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
  const [notice, setNotice] = useState("");
  const [appError, setAppError] = useState("");
  const [listError, setListError] = useState("");
  const [deleting, setDeleting] = useState<SessionSummary>();
  const [deletePending, setDeletePending] = useState(false);
  const deleteLock = useRef(false);
  const listInFlight = useRef(false);
  const listRefreshQueued = useRef(false);
  const loadList = useCallback(async () => {
    if (listInFlight.current) {
      listRefreshQueued.current = true;
      return;
    }
    listInFlight.current = true;
    do {
      listRefreshQueued.current = false;
      try {
        setSessions(await request<SessionSummary[]>("sessions"));
        setListError("");
      } catch {
        setListError("共享会话列表加载失败");
      }
    } while (listRefreshQueued.current);
    listInFlight.current = false;
  }, []);
  const { session, error } = useSession(sid, revision, loadList);
  useEffect(() => {
    void request<AppInfo>("app")
      .then((info) => {
        setApp(info);
        document.title = info.name;
      })
      .catch((e) => setAppError(e.message));
    loadList();
    const back = () => {
      setSid(sessionAtLocation());
      setSearch(false);
      if (narrow.matches) setSide(false);
    };
    const resize = () => setSide(!narrow.matches);
    const poll = window.setInterval(() => {
      if (!document.hidden) loadList();
    }, 10000);
    window.addEventListener("popstate", back);
    window.addEventListener("focus", loadList);
    narrow.addEventListener("change", resize);
    return () => {
      clearInterval(poll);
      window.removeEventListener("popstate", back);
      window.removeEventListener("focus", loadList);
      narrow.removeEventListener("change", resize);
    };
  }, [loadList]);
  useEffect(() => {
    if (notice) {
      const timer = setTimeout(() => setNotice(""), 2200);
      return () => clearTimeout(timer);
    }
  }, [notice]);
  function navigate(id?: string, replace = false) {
    if (id !== sid) {
      const url = id ? "/chat/" + encodeURIComponent(id) : "/";
      if (replace) history.replaceState(null, "", url);
      else history.pushState(null, "", url);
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
      await request(sessionUrl(deleting.session_id), { method: "DELETE" });
      if (sessionAtLocation() === deleting.session_id) navigate();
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
  async function copy(text: string) {
    try {
      if (navigator.clipboard) await navigator.clipboard.writeText(text);
      else {
        const field = document.createElement("textarea");
        field.value = text;
        document.body.append(field);
        field.select();
        try {
          if (!document.execCommand("copy")) throw new Error();
        } finally {
          field.remove();
        }
      }
      setNotice("已复制");
    } catch {
      setNotice("复制失败");
    }
  }
  const openSearch = () => {
    loadList();
    setSearch(true);
  };
  return (
    <div className="shell">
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
        {(appError || listError) && <p role="alert">{appError || listError}</p>}
        <Conversation
          key={sid ?? "draft-" + draftKey}
          app={app}
          sid={sid}
          session={session}
          readError={error}
          navigate={navigate}
          refresh={() => setRevision((n) => n + 1)}
          changed={loadList}
          copy={copy}
        />
      </main>
      {search && <Search sessions={sessions} navigate={navigate} close={() => setSearch(false)} />}
      {deleting && (
        <Modal
          title="删除共享会话"
          close={() => {
            if (!deletePending) setDeleting(undefined);
          }}
        >
          <p>删除「{deleting.title}」会移除当前应用所有使用者可见的共享历史和运行详情。</p>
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
createRoot(document.getElementById("root")!).render(<Chat />);
