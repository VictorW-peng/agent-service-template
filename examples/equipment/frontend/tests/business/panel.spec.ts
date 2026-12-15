import { test, expect, type Page } from "@playwright/test";

async function ask(page: Page, input: string) {
  await page.getByRole("textbox", { name: "本轮问题" }).fill(input, { timeout: 5000 });
  await page.getByRole("button", { name: "发送" }).click();
}

test("a narrow panel keeps the equipment page in place through follow-ups and details", async ({ page, request }) => {
  await page.setViewportSize({ width: 1400, height: 800 });
  await page.goto("/equipment/A08");
  await expect(page).toHaveTitle("设备 A08");
  await page.addStyleTag({ content: ".equipment { min-height: 200vh }" });
  await page.evaluate(() => window.scrollTo(0, 50));
  const url = page.url();
  await ask(page, "LOOKUP_PAIR");
  await page.getByRole("button", { name: "运行详情" }).click();
  const details = page.getByRole("complementary", { name: "运行详情" });
  await expect(details.getByText("JADE", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "关闭详情" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(details).toBeHidden();
  await request.post("/model/release");
  await expect(page.locator(".answer")).toHaveText("tools finished");
  await ask(page, "recall");
  await expect(page.locator(".answer").last()).toHaveText("LOOKUP_PAIR");
  await page.getByRole("article").last().getByRole("button", { name: "重新生成" }).click();
  await expect(page.locator(".answer")).toHaveText(["tools finished", "LOOKUP_PAIR", "LOOKUP_PAIR"]);
  await page.getByRole("button", { name: "打开提问目录" }).hover();
  await page.getByRole("button", { name: "第 1 轮：LOOKUP_PAIR" }).click();
  await expect(page).toHaveURL(url);
  await expect(page).toHaveTitle("设备 A08");
  expect(await page.evaluate(() => window.scrollY)).toBe(50);
});

test("stopping a panel run leaves a concurrent API run intact, and deletion allows a fresh question", async ({ page, request }) => {
  const other = await (await request.post("/api/runs", { data: { input: "HOLD_STREAM" } })).json();
  const stops: string[] = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/stop")) stops.push(new URL(r.url()).pathname);
  });
  await page.goto("/equipment/A08");
  const accepted = page.waitForResponse("**/api/runs");
  await ask(page, "HOLD_STREAM");
  const { session_id, run_id } = await (await accepted).json();
  await expect(page.locator(".answer")).toHaveText("first");
  const conflict = await request.post("/api/runs", { data: { session_id, input: "duplicate" } });
  expect(conflict.status()).toBe(409);
  expect(await conflict.json()).toMatchObject({ active_run_id: run_id, detail: "会话已有活动运行。" });
  const read = async (id: string) => (await request.get("/api/runs/" + id)).json();
  await expect.poll(async () => (await read(other.run_id)).answer).toBe("first");
  await page.getByRole("button", { name: "停止本轮" }).click();
  await expect(page.getByText("已停止", { exact: true })).toBeVisible();
  expect(stops).toEqual(["/api/runs/" + run_id + "/stop"]);
  expect((await read(run_id)).status).toBe("stopped");
  expect((await read(other.run_id)).status).toBe("running");
  await request.post("/model/release");
  await expect.poll(() => read(other.run_id)).toMatchObject({ status: "completed", answer: "first second" });
  const url = "/api/sessions/" + session_id;
  expect((await request.delete(url)).status()).toBe(204);
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  expect((await request.get(url)).status()).toBe(404);
  expect((await request.get("/api/runs/" + run_id)).status()).toBe(404);
  await page.getByRole("button", { name: "新建对话" }).click();
  await ask(page, "recall");
  await expect(page.locator(".answer")).toHaveText("fresh");
});

test("the panel sends the current reference only for new questions", async ({ page }) => {
  await page.goto("/equipment/A08");
  const accepted = page.waitForResponse("**/api/runs");
  await ask(page, "它为什么报警");
  const response = await accepted;
  expect(response.request().postDataJSON()).toEqual({
    input: "它为什么报警", context: { workshop_id: "W01", device_id: "A08" },
  });
  const { run_id } = await response.json();
  const retry = page.waitForRequest("**/api/runs/" + run_id + "/retry");
  await page.getByRole("button", { name: "重新生成" }).click();
  expect((await retry).postData()).toBeNull();
});
