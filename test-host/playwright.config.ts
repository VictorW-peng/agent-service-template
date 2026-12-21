import path from "node:path";
import { defineConfig } from "@playwright/test";

const port = Number(process.env.BROWSER_PORT ?? 18741);
const hostPort = Number(process.env.BROWSER_HOST_PORT ?? 18742);
const backend = "http://127.0.0.1:" + port;
const baseURL = "http://127.0.0.1:" + hostPort;
const api = process.env.AGENT_API_PREFIX ?? "/api/agent";

export default defineConfig({
  testDir: "./tests",
  testIgnore: "**/framework/contract.spec.ts",
  globalTeardown: "./tests/framework/teardown.ts",
  workers: 1,
  ...(process.env.BROWSER_TEST_POSTGRESQL_URL && {
    timeout: 180_000,
    expect: { timeout: 45_000 },
  }),
  use: { baseURL },
  webServer: [
    {
      command: `uv run --locked --directory ../backend python -m uvicorn browser_service:app --app-dir tests --host 127.0.0.1 --port ${port}`,
      url: backend + api + "/health",
      reuseExistingServer: false,
      env: {
        OPENAI_BASE_URL: backend + "/model",
        BROWSER_TEST_RESULTS_DIR: path.resolve("test-results"),
        APP_ENV: "test",
        AGENT_API_PREFIX: api,
        AGENT_AUTH_MODE: "required",
        AGENT_ACCESS_RECHECK_SECONDS: "0.5",
        OPENAI_MODEL: "browser-test",
        OPENAI_API_KEY: "browser-test-only",
        NACOS_MCP_POLICY_DATA_ID: "",
        NO_PROXY: "127.0.0.1,localhost",
        PYTHONDONTWRITEBYTECODE: "1",
        PYTHON_DOTENV_DISABLED: "1",
      },
    },
    {
      command: `npm run dev -- --host 127.0.0.1 --port ${hostPort} --strictPort`,
      url: baseURL,
      env: { AGENT_API_PREFIX: api, BROWSER_PORT: String(port) },
    },
  ],
});
