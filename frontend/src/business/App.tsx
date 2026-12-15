import { ChatPage, type ChatOptions } from "../framework/chat";

export const chatOptions = { home: "/" } satisfies ChatOptions;

export default function App() {
  return <ChatPage />;
}
