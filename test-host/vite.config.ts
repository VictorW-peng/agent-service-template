import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", ["AGENT_PROXY_PREFIX", "AGENT_API_PREFIX", "BROWSER_PORT", "BROWSER_HOST_PORT"]);
  const rawHostPort = env.BROWSER_HOST_PORT ?? "15001";
  const port = /^[1-9][0-9]*$/.test(rawHostPort) ? Number(rawHostPort) : NaN;
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error("BROWSER_HOST_PORT must be an integer between 1 and 65535");
  }
  const rawBackendPort = env.BROWSER_PORT ?? "15002";
  const backendPort = /^[1-9][0-9]*$/.test(rawBackendPort) ? Number(rawBackendPort) : NaN;
  if (!Number.isInteger(backendPort) || backendPort < 1 || backendPort > 65535) {
    throw new Error("BROWSER_PORT must be an integer between 1 and 65535");
  }
  const proxy = env.AGENT_PROXY_PREFIX ?? "/api/agent";
  const api = env.AGENT_API_PREFIX ?? "/api";
  const target = "http://127.0.0.1:" + backendPort;
  return {
    plugins: [react()],
    define: { "import.meta.env.AGENT_PROXY_PREFIX": JSON.stringify(proxy) },
    resolve: {
      dedupe: [
        "react",
        "react-dom",
        "clsx",
        "lucide-react",
        "mdast-util-find-and-replace",
        "mdast-util-from-markdown",
        "mdast-util-gfm",
        "mdast-util-math",
        "micromark-extension-gfm",
        "micromark-extension-llm-math",
        "prismjs",
        "katex",
        "mermaid",
      ],
    },
    server: {
      host: "127.0.0.1",
      fs: { allow: [".", "../frontend-module"] },
      port,
      strictPort: true,
      proxy: {
        [proxy + "/"]: { target, rewrite: path => api + path.slice(proxy.length) },
        "/model/": target,
      },
    },
  };
});
