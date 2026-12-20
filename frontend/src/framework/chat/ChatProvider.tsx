import { flushSync } from "react-dom";
import { useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { getAppInfo } from "../api";
import { chatApi } from "./api";
import { Bindings, Identity, ToolRenderers, type Entries, type Viewer } from "./context";
import type { ChatOptions } from "./types";

const resets = new EventTarget();

export function resetChatIdentity() {
  resets.dispatchEvent(new Event("reset"));
}

export function ChatProvider({ children, renderers = [] }: Pick<ChatOptions, "renderers"> & { children: ReactNode }) {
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
      const app = await getAppInfo(signal);
      if (!app.viewer_key) throw new Error("暂时无法核验权限。");
      if (!signal.aborted) setViewer(chatApi(app, signal, reset));
    } catch (e) {
      if (!signal.aborted) {
        current.current = undefined;
        setError((e as Error).message);
      }
    }
  }, [reset]);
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
    const check = () => {
      if (!document.hidden) void viewer.verify().catch(() => {
        // A network interruption is retried on the next focus or request.
      });
    };
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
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

export function ChatGate({ children }: { children: (viewer: Viewer) => ReactNode }) {
  const { viewer, error, open } = useContext(Identity)!;
  useEffect(() => { void open(); }, [open]);
  if (viewer) return children(viewer);
  if (!error) return <p role="status">正在打开助手…</p>;
  return (
    <div className="chat-access">
      <p role="alert">{error}</p>
      <button onClick={open}>重新打开助手</button>
    </div>
  );
}
