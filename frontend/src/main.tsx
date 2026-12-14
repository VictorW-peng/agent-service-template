import { ChatBindings } from "./ChatPanel";
import { createRoot } from "react-dom/client";
import App, { chatOptions } from "./business/App";
import { ToolRenderers } from "./RunDetails";
import { ChatPage, type ChatOptions } from "./chat";
import "./style.css";

const chatRoute = /^\/chat(?:\/[^/]+)?\/?$/.test(location.pathname);
const options: ChatOptions = chatOptions;
createRoot(document.getElementById("root")!).render(
  <ToolRenderers value={options.renderers ?? []}>
    {chatRoute ? <ChatPage home={options.home} /> : <ChatBindings><App /></ChatBindings>}
  </ToolRenderers>,
);
