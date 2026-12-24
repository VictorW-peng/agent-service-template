import { createRoot } from "react-dom/client";
import { ChatPage, ChatProvider, businessToolRenderers, type ThemeMode } from "../../frontend-module";
import { Host, render, config } from "./Host";
import "./base.css";

const home = location.pathname.startsWith("/tools/chat") ? "/tools/chat/" : "/";
const embedded = location.pathname === "/embedded";
const themeQuery = new URLSearchParams(location.search).get("theme");
const providerTheme: ThemeMode | undefined =
  themeQuery === "light" || themeQuery === "dark" || themeQuery === "auto" || themeQuery === "inherit"
    ? themeQuery
    : undefined;
if (embedded) document.title = "Test host";
createRoot(document.getElementById("root")!).render(
  <ChatProvider
    {...config}
    theme={providerTheme}
    renderers={embedded ? [...businessToolRenderers, render] : businessToolRenderers}
  >
    {embedded ? <Host /> : <ChatPage home={home} />}
  </ChatProvider>,
);
