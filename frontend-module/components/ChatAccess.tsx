export function renderAccess(error: string, open: () => void) {
  if (!error) return <p className="agent-chat-root" role="status">正在打开助手…</p>;
  return (
    <div className="agent-chat-root chat-access">
      <p role="alert">{error}</p>
      <button onClick={open}>重新打开助手</button>
    </div>
  );
}
