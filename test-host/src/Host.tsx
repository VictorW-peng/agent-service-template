import { useState } from "react";
import {
  ChatDrawer, ChatPanel, createTransport, getHealth, resetChatIdentity, useChatBinding,
  type ChatTransportConfig, type ToolRenderer,
} from "../../frontend-module";

const query = new URLSearchParams(location.search);
let user = "alice";
// Page navigation replaces the URL. Remember the selected test mode, never a credential.
if (query.has("auth")) sessionStorage.setItem("auth-mode", query.get("auth") === "bearer" ? "bearer" : "cookie");
const bearer = sessionStorage.getItem("auth-mode") === "bearer";
export const config: ChatTransportConfig = {
  baseUrl: import.meta.env.AGENT_PROXY_PREFIX ?? "/api/agent",
  ...(bearer && {
    credentials: "omit",
    getAuthHeaders: async () => ({ Authorization: "Bearer delegated-" + user }),
  }),
};
const transport = createTransport(config);

export const render: ToolRenderer = ({ initiator, name, source, output }) => {
  if (initiator !== "model" || name !== "lookup" || source !== "local") return null;
  if (output === "AMBER") throw new Error("Renderer failed");
  return output === "JADE" ? <strong>Custom jade</strong> : null;
};

export function Host() {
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
        if (bearer) user = "bob";
        else document.cookie = "session=web-bob; Path=/";
      }}>Switch</button>
      <button onClick={async () => setHealth((await getHealth(transport)).status)}>Health {health}</button>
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
