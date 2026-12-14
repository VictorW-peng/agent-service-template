import { ChatBindings } from "./ChatPanel";
import { createRoot } from "react-dom/client";
import App, { chatOptions } from "./business/App";
import { ChatPage } from "./chat";
import "./style.css";

const chatRoute = /^\/chat(?:\/[^/]+)?\/?$/.test(location.pathname);
createRoot(document.getElementById("root")!).render(
  chatRoute ? <ChatPage home={chatOptions.home} /> : <ChatBindings><App /></ChatBindings>,
);
