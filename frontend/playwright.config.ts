import { defineConfig } from "@playwright/test";

const port = Number(process.env.BROWSER_PORT ?? 18741);
const hostPort = Number(process.env.BROWSER_HOST_PORT ?? 18742);
const baseURL = `http://127.0.0.1:${port}`;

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
      url: baseURL + "/api/health",
      reuseExistingServer: false,
      env: {
        OPENAI_BASE_URL: baseURL + "/model",
        AGENT_SITE: "",
        AGENT_AUTH_MODE: "required",
        AGENT_ACCESS_RECHECK_SECONDS: "0.5",
        OPENAI_MODEL: "browser-test",
        OPENAI_API_KEY: "browser-test-only",
        NACOS_MCP_POLICY_DATA_ID: "",
        NO_PROXY: "127.0.0.1,localhost",
        PYTHONDONTWRITEBYTECODE: "1",
      },
    },
    {
      command: `npm run dev -- --config tests/framework/host.config.ts --host 127.0.0.1 --port ${hostPort} --strictPort`,
      url: `http://127.0.0.1:${hostPort}/tests/framework/host.html`,
    },
  ],
});
