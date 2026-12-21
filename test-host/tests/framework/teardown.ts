import { expect, request, type FullConfig } from "@playwright/test";

// All spec files share one browser service with its own randomly generated principal.
// Run before Playwright terminates the web server, even when only one file ran.
export default async function teardown(config: FullConfig) {
  const api = await request.newContext({ baseURL: config.projects[0].use.baseURL, failOnStatusCode: true });
  const sessions = async () => (await api.get("/api/agent/sessions")).json();
  try {
    await api.post("/model/release");
    await api.post("/model/archive/release");
    for (const { session_id, active_run_id } of await sessions()) {
      const url = "/api/agent/sessions/" + session_id;
      if (active_run_id) {
        await api.post("/api/agent/runs/" + active_run_id + "/stop");
        await expect.poll(async () => {
          const response = await api.get(url);
          return (await response.json()).active_run_id;
        }, { timeout: 45_000 }).toBeNull();
      }
      expect((await api.delete(url)).status()).toBe(204);
    }
    expect(await sessions()).toEqual([]);
  } finally {
    await api.dispose();
  }
}
