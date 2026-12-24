import { createRoot } from "react-dom/client";
import { ChatPage, ChatProvider, businessToolRenderers, type ThemeMode, type ToolRenderer } from "../../frontend-module";
import { Host, render, config } from "./Host";
import "./base.css";

const home = location.pathname.startsWith("/tools/chat") ? "/tools/chat/" : "/";
const embedded = location.pathname === "/embedded";
const query = new URLSearchParams(location.search);
const themeQuery = query.get("theme");
const providerTheme: ThemeMode | undefined =
  themeQuery === "light" || themeQuery === "dark" || themeQuery === "auto" || themeQuery === "inherit"
    ? themeQuery
    : undefined;
const debugProp = query.get("debug") === "prop" ? true : undefined;

const probeRenderer: ToolRenderer = ({ name, output, output_status }) => {
  if (name !== "probe_public") return null;
  if (output === "CUSTOM_OK") {
    return (
      <strong data-testid="custom-tool-ok">
        Custom probe ({output_status ?? "none"})
      </strong>
    );
  }
  if (output === "CUSTOM_THROW") {
    throw new Error("Simulated custom ToolRenderer failure");
  }
  if (output_status === "hidden" || output_status === "too_large" || output_status === "conversion_failed") {
    return <strong>SHOULD_NEVER_RENDER</strong>;
  }
  return null;
};

const renderers = embedded
  ? [...businessToolRenderers, render, probeRenderer]
  : [...businessToolRenderers, probeRenderer];

if (embedded) document.title = "Test host";
createRoot(document.getElementById("root")!).render(
  <ChatProvider {...config} theme={providerTheme} debug={debugProp} renderers={renderers}>
    {embedded ? <Host /> : <ChatPage home={home} />}
  </ChatProvider>,
);
