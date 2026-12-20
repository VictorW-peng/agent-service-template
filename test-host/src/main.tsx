import { createRoot } from "react-dom/client";
import { ChatPage, ChatProvider, businessToolRenderers } from "../../frontend-module";
import { Host, render, config } from "./Host";
import "./base.css";

const home = location.pathname.startsWith("/tools/chat") ? "/tools/chat/" : "/";
const embedded = location.pathname === "/embedded";
if (embedded) document.title = "Test host";
createRoot(document.getElementById("root")!).render(
  <ChatProvider {...config} renderers={embedded ? [...businessToolRenderers, render] : businessToolRenderers}>
    {embedded ? <Host /> : <ChatPage home={home} />}
  </ChatProvider>,
);
