import { useEffect, useState } from "react";
import { ChatDrawer, ChatPanel, useChatBinding, request, type ChatOptions, type ToolRenderer } from "../chat";
import "./equipment.css";

const alarmRenderer: ToolRenderer = ({ initiator, source, name, output }) => {
  if (initiator !== "model" || source !== "mcp" || name !== "alarms") return null;
  if (!output || typeof output !== "object") return null;
  const { device_id, temperature, code, alarms } = output as Record<string, unknown>;
  if (typeof device_id !== "string" || typeof temperature !== "number" || typeof code !== "string" ||
      !Array.isArray(alarms) || !alarms.every((item) => typeof item === "string")) return null;
  return (
    <>
      <b>{device_id} · {temperature} °C · {code}</b>
      <ul>{alarms.map((item, i) => <li key={i}>{item}</li>)}</ul>
    </>
  );
};

export const chatOptions = { home: "/chat", renderers: [alarmRenderer] } satisfies ChatOptions;

type Device = { workshop_id: string; device_id: string; name: string; temperature: number };

function SessionPicker({ select }: { select: (id?: string) => void }) {
  type Summary = { session_id: string; title: string };
  const [sessions, setSessions] = useState<Summary[]>();
  const [error, setError] = useState(false);
  function load() {
    setError(false);
    request<Summary[]>("sessions").then(setSessions).catch(() => setError(true));
  }
  return (
    <>
      <button onClick={load}>选择共享会话</button>
      {error && <span role="alert">无法加载会话</span>}
      {sessions && (
        <select aria-label="共享历史" defaultValue="" onChange={(e) => {
          select(e.target.value === "new" ? undefined : e.target.value);
          setSessions(undefined);
        }}>
          <option value="" disabled>请选择会话</option>
          <option value="new">开启新对话</option>
          {sessions.map((s) => <option key={s.session_id} value={s.session_id}>{s.title}</option>)}
        </select>
      )}
    </>
  );
}

function DevicePage({ devices, device, visit, enter }: {
  devices: Device[];
  device: Device;
  visit: number;
  enter: (id: string) => void;
}) {
  const [policy, setPolicy] = useState("device");
  const [mode, setMode] = useState<"panel" | "open" | "closed">("panel");
  const { workshop_id, device_id } = device;
  const binding = useChatBinding({
    key: policy === "global" ? "global" : policy === "new" ? "visit:" + visit :
      JSON.stringify([workshop_id, device_id]),
    context: { workshop_id, device_id },
  });
  return (
    <div className="device-layout">
      <section>
        <h1><img src="/business/equipment.svg" width="24" height="24" alt="" /> 设备 {device.device_id} · {device.name}</h1>
        <div className="device-actions">
          {devices.map(({ device_id: id }) => (
            <button key={id} aria-pressed={id === device_id} onClick={() => enter(id)}>{id}</button>
          ))}
          <select aria-label="会话选择" value={policy} onChange={(e) => setPolicy(e.target.value)}>
            <option value="device">按设备关联</option>
            <option value="global">全局会话</option>
            <option value="new">每次新建</option>
          </select>
          <SessionPicker key={binding.key} select={binding.select} />
          <button onClick={() => setMode("open")}>打开助手</button>
          {mode !== "panel" && <button onClick={() => setMode("panel")}>内嵌显示</button>}
        </div>
        <div className="reading">
          <p>主轴温度 · 模拟数据</p>
          <strong>{device.temperature} °C</strong>
          <p>告警上限 80 °C</p>
        </div>
      </section>
      {mode === "panel" ? (
        <div className="device-chat">
          <ChatPanel binding={binding} />
        </div>
      ) : (
        <ChatDrawer binding={binding} open={mode === "open"} onClose={() => setMode("closed")} />
      )}
    </div>
  );
}

export default function App() {
  const [devices, setDevices] = useState<Device[]>();
  const [error, setError] = useState(false);
  useEffect(() => {
    request<Device[]>("business/devices").then(setDevices).catch(() => setError(true));
  }, []);
  const [visit, setVisit] = useState(0);
  useEffect(() => {
    const change = () => setVisit((n) => n + 1);
    window.addEventListener("popstate", change);
    return () => window.removeEventListener("popstate", change);
  }, []);
  function enter(id: string) {
    const path = "/equipment/" + id;
    if (path === location.pathname) return;
    history.pushState(null, "", path);
    setVisit((n) => n + 1);
  }
  const device = devices?.find((item) => location.pathname === "/equipment/" + item.device_id);
  useEffect(() => {
    document.title = device ? "设备 " + device.device_id : "设备巡检";
  }, [device]);
  return (
    <main className="equipment">
      <nav aria-label="业务导航">
        <a href="/">一车间 · 设备巡检</a>
        <a href={chatOptions.home}>完整对话</a>
      </nav>
      {error ? <p role="alert">无法加载设备列表</p> :
        !devices ? <p>正在加载设备…</p> :
        device ? <DevicePage devices={devices} device={device} visit={visit} enter={enter} /> :
        location.pathname !== "/" ? <p role="alert">页面不存在</p> : (
          <section>
            <h1>设备列表</h1>
            {devices.map((item) => (
              <a className="device-row" key={item.device_id} href={"/equipment/" + item.device_id}>
                <strong>{item.device_id} · {item.name}</strong>
                <span>主轴温度 {item.temperature} °C</span>
              </a>
            ))}
          </section>
        )}
    </main>
  );
}
