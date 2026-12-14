import { expect, test } from "@playwright/test";

test("equipment details survive direct navigation and browser history", async ({ page, request }) => {
  await page.goto("/");
  await page.getByRole("link", { name: /A08/ }).click({ timeout: 5000 });
  await expect(page).toHaveURL(/\/equipment\/A08$/);
  const devices = await (await request.get("/api/business/devices")).json();
  const device = devices.find((item: { device_id: string }) => item.device_id === "A08");
  expect(device).toMatchObject({ workshop_id: "W01", temperature: 86 });
  await page.goBack();
  await expect(page.getByRole("heading", { name: "设备列表" })).toBeVisible();
  await page.goForward();
  await expect(page.getByRole("heading", { name: /A08/ })).toBeVisible();
  await page.goto("/equipment/A08");
  await page.reload();
  await expect(page.getByRole("heading", { name: /A08/ })).toHaveText("设备 A08 · " + device.name);
  await expect(page.getByText(device.temperature + " °C", { exact: true })).toBeVisible();
  for (const path of ["health", "sessions", "app"]) {
    expect((await request.get("/api/" + path)).ok()).toBeTruthy();
  }
  expect((await request.get("/api/business/unknown")).status()).toBe(404);
});

test("full chat links and API follow-ups coexist with the equipment home", async ({ page, context, request }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  await page.getByRole("link", { name: "完整对话" }).click();
  const input = page.getByRole("textbox", { name: "本轮问题" });
  await expect(input).toBeVisible();
  for (const [question, answer] of [["device check", "received device check"], ["recall", "device check"]]) {
    await input.fill(question);
    await page.getByRole("button", { name: "发送" }).click();
    await expect(page.locator("article").last().locator(".answer")).toHaveText(answer);
  }
  await page.getByRole("button", { name: "打开提问目录" }).hover();
  await page.getByRole("button", { name: "第 1 轮：device check" }).click();
  await page.getByRole("button", { name: "运行详情" }).first().click();
  await expect(page.getByRole("complementary", { name: "运行详情" })).toBeVisible();
  await page.getByRole("button", { name: "关闭详情" }).click();
  const url = page.url();
  await page.getByRole("button", { name: "开启新对话" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await page.reload();
  await page.getByRole("button", { name: "搜索会话" }).click();
  await page.getByRole("searchbox").fill("device");
  await page.getByRole("dialog").getByRole("button", { name: "device check" }).click();
  await expect(page).toHaveURL(url);
  await page.getByRole("button", { name: "复制会话链接" }).click();
  await expect(page.getByText("已复制")).toBeVisible();
  const link = await page.evaluate(() => navigator.clipboard.readText());
  expect(link).toBe(url);
  const fresh = await context.newPage();
  await fresh.goto(link);
  await expect(fresh.locator("article")).toHaveCount(2);
  const session_id = new URL(link).pathname.split("/").at(-1);
  const run = await request.post("/api/runs", { data: { session_id, input: "recall" } });
  expect(run.status()).toBe(202);
  const answer = fresh.locator("article").last().locator(".answer");
  await expect(answer).toHaveText("device check / recall");
  await fresh.reload();
  await expect(fresh.locator("article")).toHaveCount(3);
  await expect(answer).toHaveText("device check / recall");
  const snapshot = await (await request.get("/api/sessions/" + session_id)).json();
  expect(snapshot.runs[2].run_id).toBe((await run.json()).run_id);
});
