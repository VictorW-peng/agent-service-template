import { flushSync } from "react-dom";
import { useCallback, useContext, useMemo, useLayoutEffect, useEffect, useRef, useState, type ReactNode } from "react";
import { createTransport } from "./transport";
import { getAppInfo, chatApi } from "./api";
import {
  Bindings,
  ChatConfig,
  Identity,
  OutputRenderers,
  ToolRenderers,
  type Entries,
  type ResolvedTheme,
  type StandaloneTheme,
  type Viewer,
} from "./context";
import type { ChatOptions, ThemeMode } from "./types";

const resets = new EventTarget();
const THEME_STORAGE_KEY = "agent-chat-theme";

export function resetChatIdentity() {
  resets.dispatchEvent(new Event("reset"));
}

function readStoredTheme(): StandaloneTheme {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (stored === "light" || stored === "dark" || stored === "auto") return stored;
  } catch {
    // Ignore restricted storage environments.
  }
  return "auto";
}

function readSystemTheme(): ResolvedTheme {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return "light";
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function readUrlDebugFlag(): boolean {
  if (typeof window === "undefined") return false;
  const local = window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1";
  return local && new URLSearchParams(window.location.search).get("debug") === "1";
}

type ProviderProps = Omit<ChatOptions, "home"> & { children: ReactNode };

export function ChatProvider(props: ProviderProps) {
  return <Provider key={JSON.stringify([props.baseUrl, props.credentials])} {...props} />;
}

function Provider({
  children,
  renderers = [],
  outputRenderers = [],
  theme,
  debug,
  baseUrl,
  credentials,
  getAuthHeaders,
}: ProviderProps) {
  const auth = useRef(getAuthHeaders);
  useLayoutEffect(() => { auth.current = getAuthHeaders; }, [getAuthHeaders]);
  const transport = useMemo(() => createTransport({
    baseUrl, credentials, getAuthHeaders: () => auth.current?.() ?? {},
  }), [baseUrl, credentials]);
  const [entries, update] = useState<Entries>(() => new Map());
  const [viewer, setViewer] = useState<Viewer>();
  const [error, setError] = useState("");
  const [standaloneTheme, setStandaloneState] = useState<StandaloneTheme>(readStoredTheme);
  const [systemTheme, setSystemTheme] = useState<ResolvedTheme>(readSystemTheme);
  const [urlDebug] = useState<boolean>(readUrlDebugFlag);
  const current = useRef<AbortController>(undefined);

  const setStandaloneTheme = useCallback((next: StandaloneTheme) => {
    setStandaloneState(next);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      // Ignore storage quota or privacy-mode failures.
    }
  }, []);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => setSystemTheme(mq.matches ? "dark" : "light");
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const resolveTheme = useCallback(
    (entry: "page" | "embedded", hostDark = false): ResolvedTheme => {
      if (theme === "light" || theme === "dark") return theme;
      if (entry === "page") {
        return standaloneTheme === "auto" ? systemTheme : standaloneTheme;
      }
      if (theme === "auto") return systemTheme;
      return hostDark ? "dark" : "light";
    },
    [theme, standaloneTheme, systemTheme],
  );

  const configValue = useMemo(
    () => ({
      theme,
      debug: typeof debug === "boolean" ? debug : urlDebug,
      standaloneTheme,
      setStandaloneTheme,
      systemTheme,
      resolveTheme,
    }),
    [theme, debug, urlDebug, standaloneTheme, setStandaloneTheme, systemTheme, resolveTheme],
  );

  const reset = useCallback((reason: string) => {
    current.current?.abort();
    current.current = undefined;
    flushSync(() => {
      setViewer(undefined);
      update(new Map());
      setError(reason);
    });
  }, []);
  const open = useCallback(async () => {
    if (current.current) return;
    const controller = current.current = new AbortController();
    const { signal } = controller;
    setError("");
    try {
      const app = await getAppInfo(signal, transport);
      if (!app.viewer_key) throw new Error("暂时无法核验权限。");
      if (!signal.aborted) setViewer(chatApi(transport, app, signal, reset));
    } catch (e) {
      if (!signal.aborted) {
        current.current = undefined;
        setError((e as Error).message);
      }
    }
  }, [reset, transport]);
  useEffect(() => {
    const clear = () => reset("身份已变更，请重新打开助手。");
    resets.addEventListener("reset", clear);
    return () => {
      resets.removeEventListener("reset", clear);
      current.current?.abort();
      current.current = undefined;
    };
  }, [reset]);
  useEffect(() => {
    if (!viewer) return;
    let revision = 0;
    let retry: number | undefined;
    const check = async () => {
      const attempt = ++revision;
      window.clearTimeout(retry);
      viewer.pause();
      if (document.hidden) return;
      try {
        await viewer.verify();
        if (attempt === revision) viewer.resume();
      } catch (e) {
        // A transient disconnect must not release queued updates or freeze them forever.
        if (attempt !== revision || viewer.signal.aborted) return;
        if (e instanceof TypeError) retry = window.setTimeout(check, 2000);
        else viewer.close("暂时无法核验权限。");
      }
    };
    if (document.hidden) viewer.pause();
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      ++revision;
      window.clearTimeout(retry);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [viewer]);
  return (
    <ChatConfig value={configValue}>
      <ToolRenderers value={renderers}>
        <OutputRenderers value={outputRenderers}>
          <Identity value={{ viewer, error, open }}>
            <Bindings value={[entries, update]}>{children}</Bindings>
          </Identity>
        </OutputRenderers>
      </ToolRenderers>
    </ChatConfig>
  );
}

export function useChatConfig() {
  return useContext(ChatConfig);
}

export function ChatGate({ children, fallback }: {
  children: (viewer: Viewer) => ReactNode;
  fallback: (error: string, open: () => void) => ReactNode;
}) {
  const { viewer, error, open } = useContext(Identity)!;
  useEffect(() => { void open(); }, [open]);
  return viewer ? children(viewer) : fallback(error, open);
}

export type { ThemeMode };
