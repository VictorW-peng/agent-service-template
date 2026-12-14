import { useEffect, useState } from "react";
import { ChatDrawer, ChatPanel, useChatBinding, request, type ChatOptions } from "../chat";
import "./equipment.css";

export const chatOptions = { home: "/chat" } satisfies ChatOptions;

type Device = { workshop_id: string; device_id: string; name: string; temperature: number };

function DevicePage({ device }: { device: Device }) {
  const [mode, setMode] = useState<"panel" | "open" | "closed">("panel");
  const { workshop_id, device_id } = device;
  const binding = useChatBinding({
    key: JSON.stringify([workshop_id, device_id]),
    context: { workshop_id, device_id },
  });
  return (
    <div className="device-layout">
      <section>
        <h1>设备 {device.device_id} · {device.name}</h1>
        <button onClick={() => setMode("open")}>打开助手</button>
        {mode !== "panel" && <button onClick={() => setMode("panel")}>内嵌显示</button>}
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
        device ? <DevicePage device={device} /> :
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
