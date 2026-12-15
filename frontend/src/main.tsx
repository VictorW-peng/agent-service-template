import { createRoot } from "react-dom/client";
import "./base.css";
import App, { chatOptions } from "./business/App";
import { ChatPage, ChatProvider, type ChatOptions } from "./framework/chat";

const chatRoute = /^\/chat(?:\/[^/]+)?\/?$/.test(location.pathname);
const options: ChatOptions = chatOptions;
createRoot(document.getElementById("root")!).render(
  <ChatProvider renderers={options.renderers}>
    {chatRoute ? <ChatPage home={options.home} /> : <App />}
  </ChatProvider>,
);
