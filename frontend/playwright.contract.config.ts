import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:18741";
export default defineConfig({
  testDir: "./tests",
  workers: 1,
  use: { baseURL },
  webServer: {
    command: "npm run dev -- --host 127.0.0.1 --port 18741 --strictPort",
    url: baseURL,
    reuseExistingServer: false,
  },
});
