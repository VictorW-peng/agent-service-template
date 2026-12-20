import { useState } from "react";
import { createRoot } from "react-dom/client";
import { ChatDrawer, ChatPanel, ChatProvider, resetChatIdentity, useChatBinding, type ToolRenderer } from "../../src/framework/chat";
import { getHealth } from "../../src/framework/api";
import "../../src/base.css";

const query = new URLSearchParams(location.search);
const render: ToolRenderer = ({ initiator, name, source, output }) => {
  if (initiator !== "model" || name !== "lookup" || source !== "local") return null;
  if (output === "AMBER") throw new Error("Renderer failed");
  return output === "JADE" ? <strong>Custom jade</strong> : null;
};

function Host() {
  const [key, setKey] = useState("A");
  const [open, setOpen] = useState(false);
  const [health, setHealth] = useState("");
  const binding = useChatBinding({ key, sessionId: key === "A" ? query.get("sid") ?? undefined : undefined });
  return (
    <div style={{ paddingTop: 600, paddingBottom: 800 }}>
      <button onClick={() => setKey("A")}>A</button>
      <button onClick={() => setKey("B")}>B</button>
      <button onClick={() => setKey(crypto.randomUUID())}>Fresh</button>
      <button onClick={() => binding.select()}>Clear</button>
      <button onClick={() => {
        resetChatIdentity();
        document.cookie = "session=web-bob; Path=/";
      }}>Switch</button>
      <button onClick={async () => setHealth((await getHealth()).status)}>Health {health}</button>
      {query.has("drawer") ? (
        <>
          <button onClick={() => setOpen(true)}>Open</button>
          <ChatDrawer binding={binding} open={open} onClose={() => setOpen(false)} />
        </>
      ) : (
        <div style={{ width: 340, height: 460 }}><ChatPanel binding={binding} /></div>
      )}
    </div>
  );
}

createRoot(document.getElementById("host")!).render(
  <ChatProvider renderers={[render]}><Host /></ChatProvider>,
);
