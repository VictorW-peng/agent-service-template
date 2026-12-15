import { Input } from "antd";

interface Props {
  draft: string;
  setDraft: (value: string) => void;
  send: (input: string) => void;
  pending: boolean;
  active?: string | null;
  isStopping: boolean;
  stop: (id: string) => void;
}

export function MessageInput({ draft, setDraft, send, pending, active, isStopping, stop }: Props) {
  return (
    <form
      className="composer wrap"
      onSubmit={(e) => {
        e.preventDefault();
        void send(draft);
      }}
    >
      <Input.TextArea
        aria-label="本轮问题"
        placeholder="输入你的问题…"
        variant="borderless"
        autoSize={{ minRows: 2, maxRows: 5 }}
        maxLength={16000}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onPressEnter={(e) => {
          if (!e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void send(draft);
          }
        }}
      />
      <footer>
        <small>Enter 发送 · Shift + Enter 换行</small>
        {active ? (
          <button type="button" disabled={pending || isStopping} onClick={() => stop(active)}>
            {isStopping ? "正在停止" : "停止本轮"}
          </button>
        ) : (
          <button className="primary" disabled={!draft.trim() || pending}>
            发送
          </button>
        )}
      </footer>
    </form>
  );
}
