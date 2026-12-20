import { useContext, useLayoutEffect, useRef, useState } from "react";
import { Identity, type Viewer } from "../context";
import type { Session } from "../types";

export interface ConversationActions {
  sid?: string;
  start?: (input: string) => ReturnType<Viewer["startRun"]>;
  retry?: (id: string) => ReturnType<Viewer["controlRun"]>;
  sending?: boolean;
  session?: Session;
  navigate: (id?: string, replace?: boolean, input?: string) => void;
  refresh: () => void;
  onAccepted: (id: string) => void;
  changed: () => void;
}

export function useConversation({
  sid, start, retry, sending, session, navigate, refresh, changed, onAccepted,
}: ConversationActions) {
  const { startRun, controlRun } = useContext(Identity)!.viewer!;
  const [draft, setDraft] = useState("");
  const [busy, setPending] = useState(false);
  const pending = busy || sending;
  const [error, setError] = useState("");
  const sticky = useRef(true);
  const posting = useRef(false);
  const alive = useRef(true);
  useLayoutEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const turns = session?.runs;
  const [accepted, setAccepted] = useState<{ id: string; input?: string }>();
  const [stopping, setStopping] = useState<string>();
  const awaitingRun = !!accepted && !turns?.some((r) => r.run_id === accepted.id);
  async function control(id: string, action: "retry" | "stop") {
    if (sending || posting.current || awaitingRun) return;
    posting.current = true;
    setPending(true);
    setError("");
    try {
      const result = await (action === "retry" && retry ? retry(id) : controlRun(id, action));
      if (alive.current) {
        if (action === "retry") {
          setAccepted({ id: result.run_id });
          onAccepted(result.run_id);
          sticky.current = true;
        } else {
          setStopping(id);
          refresh();
        }
      }
    } catch (e) {
      if (alive.current) {
        setError((e as Error).message);
        refresh();
      }
    } finally {
      posting.current = false;
      changed();
      if (alive.current) setPending(false);
    }
  }
  async function send(value: string) {
    const input = value.trim();
    if (!input || sending || posting.current || awaitingRun || session?.active_run_id) return;
    posting.current = true;
    setPending(true);
    setError("");
    try {
      const result = await (start ? start(input) : startRun(input, sid));
      changed();
      if (!alive.current) return;
      setDraft("");
      sticky.current = true;
      if (!sid) {
        if (!start) navigate(result.session_id, true, input);
      } else {
        setAccepted({ id: result.run_id, input });
        onAccepted(result.run_id);
      }
    } catch (e) {
      if (alive.current) {
        setError((e as Error).message);
        refresh();
      }
      changed();
    } finally {
      posting.current = false;
      if (alive.current) setPending(false);
    }
  }
  const active = session?.active_run_id;
  const isStopping = !!active && (stopping === active || !!turns?.some((run) => run.status === "stopping"));
  const awaitingInput = awaitingRun ? accepted.input : undefined;
  return { draft, setDraft, pending: !!pending || awaitingRun, awaitingInput, error, sticky, send, control, active, isStopping };
}
