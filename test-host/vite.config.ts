import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", ["AGENT_PROXY_PREFIX", "AGENT_API_PREFIX", "BROWSER_PORT"]);
  const proxy = env.AGENT_PROXY_PREFIX ?? "/api/agent";
  const api = env.AGENT_API_PREFIX ?? "/api";
  const target = "http://127.0.0.1:" + (env.BROWSER_PORT ?? "15002");
  return {
    plugins: [react()],
    define: { "import.meta.env.AGENT_PROXY_PREFIX": JSON.stringify(proxy) },
    resolve: { dedupe: ["react", "react-dom", "antd", "react-markdown"] },
    server: {
      fs: { allow: [".", "../frontend-module"] },
      port: 15001,
      strictPort: true,
      proxy: {
        [proxy + "/"]: { target, rewrite: path => api + path.slice(proxy.length) },
        "/model/": target,
      },
    },
  };
});
