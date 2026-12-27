import { createRoot } from "react-dom/client";
import {
  ChatPage,
  ChatProvider,
  businessOutputRenderers,
  businessToolRenderers,
  type ChatOptions,
  type OutputRenderer,
  type ThemeMode,
  type ToolRenderer,
} from "../../frontend-module";
import { Host, render, config, foundation } from "./Host";
import "./base.css";

const home = location.pathname.startsWith("/tools/chat") ? "/tools/chat/" : "/";
const embedded = location.pathname === "/embedded" || location.pathname === "/tools/embedded";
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

const testOutputRenderer: OutputRenderer = ({ output_type, output, citations, openOriginal }) => {
  if (output_type !== "risk_analysis") return null;
  if (output.mode === "throw_card") {
    throw new Error("Simulated custom OutputRenderer failure");
  }
  if (output.mode === "custom_card") {
    const device = String(output.device ?? "unknown");
    const riskLevel = String(output.risk_level ?? "");
    // Mutate cloned payload to verify StructuredCard passes a structuredClone isolated copy.
    output.device = "MUTATED_BY_RENDERER";
    return (
      <div data-testid="custom-output-card">
        <strong>Custom Risk Card: {device}</strong>
        <span> ({riskLevel})</span>
        {citations.length > 0 && (
          <button type="button" onClick={() => openOriginal(citations[0].number)}>
            自定义卡片查看原文
          </button>
        )}
      </div>
    );
  }
  return null;
};

const renderers = embedded
  ? [...businessToolRenderers, render, probeRenderer]
  : [...businessToolRenderers, probeRenderer];

const outputRenderers = [...businessOutputRenderers, testOutputRenderer];

if (embedded) document.title = "Test host";
const root = document.getElementById("root")!;
const invalidate: ChatOptions["onIdentityInvalidated"] = reason => {
  root.dataset.invalidations = (root.dataset.invalidations ?? "") + reason;
};
createRoot(root).render(
  <ChatProvider
    {...config}
    theme={foundation ? "light" : providerTheme}
    onIdentityInvalidated={embedded ? invalidate : undefined}
    debug={debugProp}
    renderers={renderers}
    outputRenderers={outputRenderers}
  >
    {embedded ? <Host /> : <ChatPage home={home} onIdentityInvalidated={invalidate} />}
  </ChatProvider>,
);
