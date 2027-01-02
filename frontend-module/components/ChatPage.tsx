import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Share2 } from "lucide-react";
import {
  ChatGate,
  type Viewer,
  useChatConfig,
  useSession,
  type ChatOptions,
} from "../core";
import { Toast } from "./ui/Toast";
import { useCopy } from "./useCopy";
import { renderAccess } from "./ChatAccess";
import { Conversation } from "./Conversation";
import { CollapsedRail, narrow, SearchModal, Sider } from "./Sider";
import { SessionDeleteModal, useSessionActions } from "./useSessionActions";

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

export function ChatPage({ home = "/", onIdentityInvalidated }: Pick<ChatOptions, "home" | "onIdentityInvalidated">) {
  return (
    <ChatGate fallback={renderAccess} onIdentityInvalidated={onIdentityInvalidated}>
      {(viewer) => <Page key={home} home={home} viewer={viewer} />}
    </ChatGate>
  );
}

function Page({ home, viewer }: { home: string; viewer: Viewer }) {
  const { app } = viewer;
  const { theme: providerTheme, standaloneTheme, setStandaloneTheme, resolveTheme } = useChatConfig();
  const resolvedTheme = resolveTheme("page");
  const themeLocked = providerTheme === "light" || providerTheme === "dark";

  const { root, prefix } = resolveChatRoutes(home);
  const [sid, setSid] = useState(() => sessionAtLocation(prefix));
  const [openingInput, setOpeningInput] = useState<string>();
  const [revision, setRevision] = useState(0);
  const [draftKey, setDraftKey] = useState(0);
  const [outputType, setOutputType] = useState("");
  const [side, setSide] = useState(!narrow.matches);
  const expandButton = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(side);
  useLayoutEffect(() => {
    if (wasOpen.current && !side && narrow.matches) expandButton.current?.focus();
    wasOpen.current = side;
  }, [side]);

  const [search, setSearch] = useState(false);
  const { notice, tone, setNotice, notify, copy } = useCopy();
  const {
    sessions,
    listError,
    loadList,
    deleting,
    setDeleting,
    deletePending,
    confirmDelete,
    cancelDelete,
  } = useSessionActions({
    viewer,
    listErrorMessage: "会话列表加载失败",
    onDeleted: (deletedSession) => {
      if (sessionAtLocation(prefix) === deletedSession.session_id) navigate();
    },
    onDeleteError: (e) => {
      setNotice(e.message);
      setRevision((n) => n + 1);
    },
  });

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
      setOutputType("");
      setSearch(false);
      if (narrow.matches) setSide(false);
    };
    const resize = () => setSide(!narrow.matches);
    const onVisibility = () => {
      if (!document.hidden) loadList();
    };
    const poll = window.setInterval(() => {
      if (!document.hidden) loadList();
    }, 60000);
    window.addEventListener("popstate", back);
    document.addEventListener("visibilitychange", onVisibility);
    narrow.addEventListener("change", resize);
    return () => {
      document.title = title;
      clearInterval(poll);
      window.removeEventListener("popstate", back);
      document.removeEventListener("visibilitychange", onVisibility);
      narrow.removeEventListener("change", resize);
    };
  }, [loadList, prefix, app.name]);

  function navigate(id?: string, replace = false, input?: string) {
    if (viewer.signal.aborted) return;
    if (id !== sid) {
      const url = id ? prefix + encodeURIComponent(id) : root;
      if (replace) history.replaceState(null, "", url);
      else history.pushState(null, "", url);
      setOpeningInput(input);
      setSid(id);
      if (!replace) setOutputType("");
    }
    if (!id) {
      setDraftKey((n) => n + 1);
      setOutputType("");
    }
    setSearch(false);
    if (narrow.matches) setSide(false);
    setNotice("");
    loadList();
  }

  const openSearch = () => {
    loadList();
    setSearch(true);
  };

  return (
    <div className="agent-chat-root shell" data-ag-theme={resolvedTheme}>
      <Sider
        app={app}
        sessions={sessions}
        selected={sid}
        open={side}
        close={() => setSide(false)}
        navigate={navigate}
        search={openSearch}
        remove={setDeleting}
        themeChoice={standaloneTheme}
        onThemeChange={setStandaloneTheme}
        resolvedTheme={resolvedTheme}
        themeLocked={themeLocked}
      />
      <main>
        <header className="topbar">
          {!side && (
            <CollapsedRail
              expandButton={expandButton}
              onExpand={() => {
                setSide(true);
                loadList();
              }}
              onSearch={openSearch}
              onNewChat={() => navigate()}
            />
          )}
          <strong className="topbar-title">{sid ? session?.title : "新对话"}</strong>
          <div className="topbar-right">
            {session && (
              <button
                type="button"
                className="icon-btn"
                aria-label="复制会话链接"
                title="复制会话链接"
                onClick={() => void copy(location.href)}
              >
                <Share2 size={16} aria-hidden="true" />
              </button>
            )}
          </div>
        </header>
        {listError && (
          <p role="alert" className="list-error">
            {listError}
          </p>
        )}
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
          onNotice={notify}
          sourcesMode="side"
          outputType={outputType}
          onOutputTypeChange={setOutputType}
        />
      </main>
      {search && (
        <SearchModal
          sessions={sessions}
          navigate={navigate}
          close={() => setSearch(false)}
          theme={resolvedTheme}
        />
      )}
      <SessionDeleteModal
        session={deleting}
        theme={resolvedTheme}
        pending={deletePending}
        onCancel={cancelDelete}
        onConfirm={() => void confirmDelete()}
      />
      <Toast message={notice} tone={tone} />
    </div>
  );
}
