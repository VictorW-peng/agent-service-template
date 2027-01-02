import { useState } from "react";
import {
  ChatDrawer, ChatPanel, ChatWidget, createTransport, getHealth, resetChatIdentity, useChatBinding,
  type ChatTransportConfig, type ToolRenderer, type WidgetLayout,
} from "../../frontend-module";

const query = new URLSearchParams(location.search);
let user = "alice";
// Page navigation replaces the URL. Remember the selected test mode, never a credential.
const requested = query.get("auth");
if (requested !== null) sessionStorage.setItem("auth-mode", requested === "bearer" || requested === "foundation" ? requested : "cookie");
const mode = sessionStorage.getItem("auth-mode");
const bearer = mode === "bearer";
export const foundation = mode === "foundation";
const resets = foundation ? new BroadcastChannel("test-host-identity") : undefined;
if (resets) resets.onmessage = () => resetChatIdentity();

export const config: ChatTransportConfig = {
  baseUrl: foundation
    ? (location.pathname.startsWith("/tools/") ? "/tools/api/agent" : "/api/agent")
    : import.meta.env.AGENT_PROXY_PREFIX ?? "/api/agent",
  ...(foundation && { getAuthHeaders: () => ({ "X-App-Client": "browser" }) }),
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
  const [closeCount, setCloseCount] = useState(0);
  const [health, setHealth] = useState("");
  const [presetOutputType, setPresetOutputType] = useState<string | undefined>(
    () => query.get("outputType") ?? undefined,
  );
  const withContext = query.get("context") === "1";
  const showOutputPresetControls = query.has("outputType");
  const showPanelActiveControl = query.has("active");
  const [panelActive, setPanelActive] = useState(() => query.get("active") !== "0");
  const hostTheme = query.get("hostTheme") ?? undefined;
  const hostBrand = query.get("hostBrand") ?? undefined;
  const binding = useChatBinding({
    key,
    sessionId: !foundation && key === "A" ? query.get("sid") ?? undefined : undefined,
    ...(withContext && { context: { device_id: key }, contextLabel: "设备 " + key }),
    ...(presetOutputType !== undefined && { outputType: presetOutputType }),
  });
  const hostStyle: Record<string, string | number> = { paddingTop: 600, paddingBottom: 800 };
  if (hostBrand) hostStyle["--app-color-brand"] = hostBrand;
  return (
    <div data-theme={hostTheme} style={hostStyle}>
      {foundation && <style>{`#root .agent-chat-root.chat-drawer { top: 64px; }`}</style>}
      <button onClick={() => setKey("A")}>A</button>
      <button onClick={() => setKey("B")}>B</button>
      <button onClick={() => setKey(crypto.randomUUID())}>Fresh</button>
      <button onClick={() => binding.select()}>Clear</button>
      <button onClick={() => {
        resetChatIdentity();
        if (resets) resets.postMessage("reset");
        else if (bearer) user = "bob";
        else document.cookie = "session=web-bob; Path=/";
      }}>Switch</button>
      <button onClick={async () => setHealth((await getHealth(transport)).status)}>Health {health}</button>
      {showOutputPresetControls && (
        <>
          <button onClick={() => setPresetOutputType("risk_analysis")}>Preset risk_analysis</button>
          <button onClick={() => setPresetOutputType("daily_brief")}>Preset daily_brief</button>
          <button onClick={() => setPresetOutputType("")}>Preset none</button>
        </>
      )}
      {query.has("widget") ? (
        <ChatWidget
          binding={binding}
          defaultLayout={(query.get("layout") === "drawer" ? "drawer" : "floating") as WidgetLayout}
          defaultOpen={query.get("open") === "1"}
        />
      ) : query.has("drawer") ? (
        <>
          <button data-close-count={closeCount} onClick={() => setOpen(true)}>Open</button>
          <ChatDrawer binding={binding} open={open} onClose={() => {
            setCloseCount(count => count + 1);
            setOpen(false);
          }} />
        </>
      ) : (
        <>
          {showPanelActiveControl && (
            <button onClick={() => setPanelActive((prev) => !prev)}>
              {panelActive ? "Pause panel" : "Resume panel"}
            </button>
          )}
          <div style={{ width: query.get("wide") === "1" ? 480 : 340, height: query.get("wide") === "1" ? 600 : 460 }}>
            <ChatPanel binding={binding} {...(showPanelActiveControl ? { active: panelActive } : {})} />
          </div>
        </>
      )}
    </div>
  );
}
