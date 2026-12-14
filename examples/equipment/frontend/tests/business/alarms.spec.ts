import { expect, test } from "@playwright/test";

test("alarm view uses public MCP results and keeps unmatched tools readable", async ({ page }) => {
  const summary = { session_id: "S1", title: "设备巡检", active_run_id: null, updated_at: "2026-12-11" };
  const alarm = {
    name: "alarms", initiator: "model", source: "mcp", status: "success",
    output: { code: "TEMP_HIGH", device_id: "A08", temperature: 86, alarms: ["spindle high"] },
  };
  const tools = [
    alarm,
    { ...alarm, source: "local" },
    { ...alarm, initiator: "business" },
    { ...alarm, output: { ...alarm.output, alarms: [null] } },
    { ...alarm, output: "设备离线" },
    { ...alarm, name: "status", initiator: "business", output: { state: "idle" } },
  ].map((tool, i) => ({ ...tool, invocation_id: "I" + i, tool_call_id: "C" + i }));
  const run = { session_id: "S1", run_id: "R1", input: "告警", answer: "过热", status: "completed", tools };
  await page.route("**/api/app", (r) => r.fulfill({ json: { name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/sessions", (r) => r.fulfill({ json: [summary] }));
  let saved = false;
  const pending = { ...run, status: "running", tools: [{ ...tools[0], status: "running", output: null }, ...tools.slice(1)] };
  await page.route("**/api/sessions/S1", (r) => r.fulfill({
    json: { ...summary, cursor: saved ? "S1:2" : "S1:1", context_head_run_id: "R1", runs: [saved ? run : pending] },
  }));
  const result = { session_id: "S1", run_id: "R1", ...tools[0] };
  await page.route("**/events?*", (r) => r.fulfill({
    contentType: "text/event-stream",
    body: saved ? ": ping\n\n" : "id: S1:2\nevent: tool.finished\ndata: " + JSON.stringify(result) + "\n\n",
  }));
  await page.goto("/chat/S1");
  for (const refresh of [false, true]) {
    if (refresh) {
      saved = true;
      await page.reload();
    }
    await page.getByRole("button", { name: "运行详情" }).click();
    const cards = page.locator(".details .tool");
    await expect(cards.first()).toContainText("A08 · 86 °C");
    await expect(cards.first().getByRole("listitem")).toHaveText("spindle high");
    await expect(cards.locator("pre")).toHaveText([/TEMP_HIGH/, /TEMP_HIGH/, /null/, "设备离线", /idle/]);
  }
});
