import { useEffect, useState } from "react";
import { getAppInfo, type AppInfo } from "../api";
import { useCopy } from "../hooks/useCopy";
import { Conversation } from "./components/Conversation";
import type { ChatBinding } from "./hooks/useChatBinding";
import { useSession } from "./hooks/useSession";

function unchanged() {}

export function ChatPanel({ binding }: { binding: ChatBinding }) {
  return <Panel key={JSON.stringify([binding.key, binding.sid, binding.generation])} binding={binding} />;
}

function Panel({ binding }: { binding: ChatBinding }) {
  const [app, setApp] = useState<AppInfo>();
  const [appError, setAppError] = useState("");
  const [revision, setRevision] = useState(0);
  const { notice, copy } = useCopy();
  const { session, error, deleted, onAccepted } = useSession(binding.sid, revision, unchanged);
  useEffect(() => {
    if (deleted) binding.invalidate();
  }, [deleted]);
  useEffect(() => {
    getAppInfo().then(setApp).catch((e) => setAppError(e.message));
  }, []);
  return (
    <div className="chat-panel">
      {appError && <p role="alert">{appError}</p>}
      {binding.deleted ? (
        <div role="alert">
          <p>会话不存在或已删除</p>
          <button onClick={() => binding.select()}>新建对话</button>
        </div>
      ) : <Conversation
        app={app}
        sid={binding.sid}
        start={binding.start}
        retry={binding.retry}
        sending={binding.pending}
        session={session}
        onAccepted={onAccepted}
        readError={error}
        deleted={deleted}
        navigate={binding.select}
        refresh={() => setRevision((n) => n + 1)}
        changed={unchanged}
        copy={copy}
      />}
      {notice && <div role="status" className="notice">{notice}</div>}
    </div>
  );
}
