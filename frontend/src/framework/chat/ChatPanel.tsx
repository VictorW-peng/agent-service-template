import { useEffect, useState } from "react";
import { ChatGate } from "./ChatProvider";
import type { AppInfo } from "../api";
import { useCopy } from "../hooks/useCopy";
import { Conversation } from "./components/Conversation";
import type { ChatBinding } from "./hooks/useChatBinding";
import { useSession } from "./hooks/useSession";

function unchanged() {}

export function ChatPanel({ binding }: { binding: ChatBinding }) {
  return <ChatGate>{viewer => <Panel app={viewer.app} key={JSON.stringify([binding.key, binding.sid, binding.generation])} binding={binding} />}</ChatGate>;
}

function Panel({ binding, app }: { binding: ChatBinding; app: AppInfo }) {
  const [revision, setRevision] = useState(0);
  const { notice, copy } = useCopy();
  const { session, error, deleted, paused, onAccepted } = useSession(binding.sid, revision, unchanged);
  useEffect(() => {
    if (deleted) binding.invalidate();
  }, [deleted]);
  return (
    <div className="chat-panel">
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
        paused={paused}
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
