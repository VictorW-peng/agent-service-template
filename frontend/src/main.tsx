import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Alert, Button, ConfigProvider, Input } from "antd";
import { sendRun, type Message } from "./run";
import "./style.css";

type Turn = { question: string; answer: string; tools: string; runId: string; error: string; done: boolean };

function Chat() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const tail = useRef<HTMLDivElement>(null);
  useEffect(() => { tail.current?.scrollIntoView({ block: "end" }); }, [turns]);

  async function send(question: string) {
    const content = question.trim();
    if (!content || pending.current) return;
    pending.current = true;
    setBusy(true);
    const messages: Message[] = turns.filter(turn => turn.done).slice(-20).flatMap(turn => [
      { role: "user", content: turn.question }, { role: "assistant", content: turn.answer },
    ]);
    messages.push({ role: "user", content });
    const index = turns.length;
    setTurns(previous => [...previous, { question: content, answer: "", tools: "", runId: "", error: "", done: false }]);
    setDraft("");
    const update = (change: (turn: Turn) => Turn) =>
      setTurns(previous => previous.map((turn, i) => i === index ? change(turn) : turn));
    try {
      await sendRun(messages, event => update(turn => {
        const next = { ...turn, runId: event.run_id };
        switch (event.type) {
          case "text": next.answer += event.text; break;
          case "tool": next.tools += `\n${event.name} `; break;
          case "tool_output": next.tools += event.text; break;
          case "done": next.answer = event.answer; next.done = true; break;
          case "error": next.error = event.error; break;
        }
        return next;
      }));
    } catch (error) {
      update(turn => ({ ...turn, error: error instanceof Error ? error.message : "请求失败。" }));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return <div className="shell">
    <header><div className="brand"><span className="mark" aria-hidden="true">a</span>Agent Service</div>
      <Button disabled={busy || !turns.length} onClick={() => { setTurns([]); setDraft(""); }}>新对话</Button></header>
    <main aria-label="对话记录">
      {turns.length === 0 ? <section className="welcome">
        <span className="mark large" aria-hidden="true">a</span>
        <h1>开始对话</h1><p>输入问题，或试试调用时间工具。</p>
        <Button onClick={() => void send("现在的 UTC 时间是多少？")}>查询当前 UTC 时间 ↗</Button>
      </section> : turns.map((turn, i) => <article key={i}>
        <p className="question">{turn.question}</p>
        <div className="speaker">Agent</div>
        {turn.tools && <details><summary>工具调用</summary><pre>{turn.tools.trim()}</pre></details>}
        <p className="answer">{turn.answer || (!turn.error && !turn.done ? "正在回答…" : "")}</p>
        {turn.error && <Alert type="error" title={turn.error} />}
        {turn.runId && <small>运行 ID · {turn.runId}</small>}
      </article>)}
      <div ref={tail} />
    </main>
    <form onSubmit={event => { event.preventDefault(); void send(draft); }}>
      <Input.TextArea value={draft} onChange={event => setDraft(event.target.value)}
        maxLength={16000} autoSize={{ minRows: 1, maxRows: 6 }} variant="borderless"
        aria-label="问题" placeholder="输入问题…" onPressEnter={event => {
          if (!event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send(draft); }
        }} />
      <Button type="primary" htmlType="submit" aria-label="发送" loading={busy} disabled={!draft.trim() || busy}>发送</Button>
    </form>
  </div>;
}

createRoot(document.getElementById("root")!).render(
  <ConfigProvider theme={{ token: { colorPrimary: "#236653", borderRadius: 10 } }}><Chat /></ConfigProvider>
);
