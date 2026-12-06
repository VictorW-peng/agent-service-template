export type Message = { role: "user" | "assistant"; content: string };

type RunEvent = { run_id: string } & (
  | { type: "text" | "tool_output"; text: string }
  | { type: "tool"; name: string }
  | { type: "done"; answer: string }
  | { type: "error"; error: string }
);

export async function sendRun(messages: Message[], onEvent: (event: RunEvent) => void) {
  const response = await fetch("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ messages }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = body.error ?? `请求失败（HTTP ${response.status}）`;
    throw new Error(body.run_id ? `${detail} · ${body.run_id}` : detail);
  }
  if (!response.body) throw new Error("浏览器没有收到响应流。");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let finished = false;
  try {
    while (!finished) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += value;
      let end: number;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        const frame = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        if (!frame.startsWith("data: ")) continue;
        const event: RunEvent = JSON.parse(frame.slice(6));
        onEvent(event);
        finished = event.type === "done" || event.type === "error";
        if (finished) break;
      }
    }
    if (!finished) throw new Error("连接已中断，请重新发送问题。");
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
