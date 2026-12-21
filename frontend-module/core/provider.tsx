import { flushSync } from "react-dom";
import { useCallback, useContext, useMemo, useLayoutEffect, useEffect, useRef, useState, type ReactNode } from "react";
import { createTransport } from "./transport";
import { getAppInfo, chatApi } from "./api";
import { Bindings, Identity, ToolRenderers, type Entries, type Viewer } from "./context";
import type { ChatOptions } from "./types";

const resets = new EventTarget();

export function resetChatIdentity() {
  resets.dispatchEvent(new Event("reset"));
}

type ProviderProps = Omit<ChatOptions, "home"> & { children: ReactNode };

export function ChatProvider(props: ProviderProps) {
  return <Provider key={JSON.stringify([props.baseUrl, props.credentials])} {...props} />;
}

function Provider({ children, renderers = [], baseUrl, credentials, getAuthHeaders }: ProviderProps) {
  const auth = useRef(getAuthHeaders);
  useLayoutEffect(() => { auth.current = getAuthHeaders; }, [getAuthHeaders]);
  const transport = useMemo(() => createTransport({
    baseUrl, credentials, getAuthHeaders: () => auth.current?.() ?? {},
  }), [baseUrl, credentials]);
  const [entries, update] = useState<Entries>(() => new Map());
  const [viewer, setViewer] = useState<Viewer>();
  const [error, setError] = useState("");
  const current = useRef<AbortController>(undefined);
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
    <ToolRenderers value={renderers}>
      <Identity value={{ viewer, error, open }}>
        <Bindings value={[entries, update]}>{children}</Bindings>
      </Identity>
    </ToolRenderers>
  );
}

export function ChatGate({ children, fallback }: {
  children: (viewer: Viewer) => ReactNode;
  fallback: (error: string, open: () => void) => ReactNode;
}) {
  const { viewer, error, open } = useContext(Identity)!;
  useEffect(() => { void open(); }, [open]);
  return viewer ? children(viewer) : fallback(error, open);
}
