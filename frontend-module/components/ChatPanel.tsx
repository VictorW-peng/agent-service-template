import { useEffect, useState } from "react";
import { ChatGate, type AppInfo, type ChatBinding, useChatConfig, useSession } from "../core";
import { useCopy } from "./useCopy";
import { renderAccess } from "./ChatAccess";
import { Conversation } from "./Conversation";
import { Toast } from "./ui/Toast";

function unchanged() {}

export function ChatPanel({ binding }: { binding: ChatBinding }) {
  const key = JSON.stringify([binding.key, binding.sid, binding.generation]);
  return (
    <ChatGate fallback={renderAccess}>
      {(viewer) => <Panel app={viewer.app} key={key} binding={binding} />}
    </ChatGate>
  );
}

function Panel({ binding, app }: { binding: ChatBinding; app: AppInfo }) {
  const { resolveTheme } = useChatConfig();
  const resolvedTheme = resolveTheme("embedded");
  const [revision, setRevision] = useState(0);
  const { notice, copy } = useCopy();
  const { session, error, deleted, paused, onAccepted } = useSession(binding.sid, revision, unchanged);
  useEffect(() => {
    if (deleted) binding.invalidate();
  }, [deleted]);
  return (
    <div className="agent-chat-root chat-panel" data-ag-theme={resolvedTheme}>
      {binding.deleted ? (
        <div role="alert" className="state-banner">
          <p>会话不存在或已删除</p>
          <button type="button" className="btn-secondary" onClick={() => binding.select()}>
            新建对话
          </button>
        </div>
      ) : (
        <Conversation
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
        />
      )}
      <Toast message={notice} />
    </div>
  );
}
