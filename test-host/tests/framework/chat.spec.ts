import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

async function ask(page: Page, question: string) {
  await page.getByRole("textbox", { name: "本轮问题" }).fill(question);
  await page.getByRole("button", { name: "发送" }).click();
}

async function start(request: APIRequestContext, input: string, session_id?: string) {
  const response = await request.post("/api/agent/runs", { data: { input, session_id } });
  expect(response.status()).toBe(202);
  return await response.json() as { session_id: string; run_id: string };
}

async function completed(page: Page, answer: string) {
  // The previous turn can still be last when a follow-up is submitted.
  const turn = page.locator("article").last().filter({ has: page.getByText("已完成", { exact: true }) });
  await expect(turn.locator(".answer")).toHaveText(answer);
  await expect(turn.getByText("已完成", { exact: true })).toBeVisible();
}

test("a changed login rejects an old browser submission before creating a run", async ({ page, request }) => {
  await page.goto("/chat");
  await expect(page.getByRole("textbox", { name: "本轮问题" })).toBeVisible();
  await page.evaluate(() => { document.cookie = "session=web-bob; Path=/"; });
  const posted = page.waitForResponse(r => r.url().endsWith("/api/agent/runs"));
  await ask(page, "wrong owner");
  const response = await posted;
  expect(response.status()).toBe(409);
  expect((await response.json()).code).toBe("viewer_changed");
  await expect(page.getByRole("alert")).toContainText("身份已变更");
  expect(await (await page.request.get("/api/agent/sessions")).json()).toEqual([]);
  const original = await (await request.get("/api/agent/sessions")).json();
  expect(JSON.stringify(original)).not.toContain("wrong owner");
});

test("direct links serve the application and missing resources remain 404", async ({ page, request }) => {
  await page.goto("/chat/missing-session");
  await expect(page.getByRole("alert")).toHaveText(/会话不存在或已删除/);
  expect((await request.get("/api/agent/missing")).status()).toBe(404);
  expect((await request.get("/assets/missing.js", { headers: { Accept: "application/javascript" } })).status()).toBe(404);
  const health = await (await request.get("/api/agent/health")).json();
  expect(health.template_version).toMatch(/^\d+\.\d+\.\d+$/);
});

test("browser and script continue each other's turns and share deletion", async ({ page, request }) => {
  await page.goto("/");
  await ask(page, "browser seed");
  await completed(page, "received browser seed");
  const path = new URL(page.url()).pathname;
  const sid = path.split("/").at(-1)!;
  const second = await start(request, "recall", sid);
  await completed(page, "browser seed");
  await page.reload();
  await expect(page.locator("article")).toHaveCount(2);
  await completed(page, "browser seed");
  await page.getByRole("button", { name: "打开提问目录" }).hover();
  await page.getByRole("button", { name: "第 1 轮：browser seed" }).click();
  expect(new URL(page.url()).pathname).toBe(path);
  expect((await (await request.get("/api/agent/sessions/" + sid)).json()).runs).toHaveLength(2);
  await ask(page, "recall");
  await completed(page, "browser seed / recall");
  const snapshot = await (await request.get("/api/agent/sessions/" + sid)).json();
  expect(snapshot.runs).toHaveLength(3);
  expect(snapshot.runs[2].base_run_id).toBe(second.run_id);
  expect(snapshot.runs[2].answer).toBe("browser seed / recall");
  await page.getByRole("button", { name: "删除会话" }).click();
  await page.getByRole("button", { name: "确认删除" }).click();
  await expect(page).toHaveURL(/\/$/);
  expect((await request.get("/api/agent/runs/" + second.run_id)).status()).toBe(404);
  await page.goto(path);
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
});

test("a fresh browser opens a script session from shared history and continues it", async ({ browser, request }) => {
  const seed = await start(request, "script marker B");
  const context = await browser.newContext({ permissions: ["clipboard-read", "clipboard-write"] });
  try {
    const page = await context.newPage();
    await page.goto("/");
    await page.getByRole("button", { name: "script marker B" }).click();
    await completed(page, "received script marker B");
    await ask(page, "recall");
    await completed(page, "script marker B");
    await page.getByRole("button", { name: "复制会话链接" }).click();
    const link = await page.evaluate(() => navigator.clipboard.readText());
    expect(new URL(link).pathname).toBe("/chat/" + seed.session_id);
    const fresh = await context.newPage();
    await fresh.goto(link);
    await fresh.reload();
    await completed(fresh, "script marker B");
    await fresh.getByRole("button", { name: "开启新对话" }).click();
    await fresh.goBack();
    await completed(fresh, "script marker B");
    await fresh.goForward();
    await expect(fresh).toHaveURL(/\/$/);
    const snapshot = await (await request.get("/api/agent/sessions/" + seed.session_id)).json();
    expect(snapshot.runs).toHaveLength(2);
    expect(snapshot.runs[1]).toMatchObject({ input: "recall", answer: "script marker B", base_run_id: seed.run_id });
    expect(await page.locator("article").last().getAttribute("id")).toBe(snapshot.runs[1].run_id);
  } finally {
    await context.close();
  }
});
test("switching and reloading while streaming preserve isolated conversations", async ({ page, request }) => {
  const a = await start(request, "HOLD_STREAM");
  await page.goto("/chat/" + a.session_id);
  await expect(page.locator(".answer")).toHaveText("first");
  const conflict = await request.post("/api/agent/runs", { data: { input: "duplicate", session_id: a.session_id } });
  expect(conflict.status()).toBe(409);
  expect((await conflict.json()).active_run_id).toBe(a.run_id);
  await page.getByRole("button", { name: "开启新对话" }).click();
  await ask(page, "recall");
  await completed(page, "fresh");
  const bPath = new URL(page.url()).pathname;
  await page.getByRole("button", { name: "HOLD_STREAM" }).click();
  await expect(page.locator(".answer")).toHaveText("first");
  await page.reload();
  await expect(page.locator(".answer")).toHaveText("first");
  await request.post("/model/release");
  await completed(page, "first second");
  await expect(page.locator("article")).toHaveCount(1);
  await page.goto(bPath);
  await completed(page, "fresh");
  await expect(page.locator("article")).toHaveCount(1);
});

test("truncated responses stay readable and retries preserve their context", async ({ page, request }) => {
  await page.goto("/");
  await ask(page, "TRUNCATE_STREAM");
  await expect(page.getByRole("alert")).toContainText("未完整");
  const first = page.locator("article").first();
  await expect(first.locator(".answer")).toHaveText("partial");
  const failed = await first.getAttribute("id");
  await first.getByRole("button", { name: "重试" }).click();
  await expect(page.locator("article")).toHaveCount(1);
  const switcher = first.getByRole("group", { name: "重试版本切换" });
  await expect(switcher).toContainText("2 / 2");
  await expect(first.getByRole("alert")).toContainText("未完整");
  const retried = await first.getAttribute("id");
  expect(retried).not.toBe(failed);
  await switcher.getByRole("button", { name: "上一版本" }).click();
  await expect(switcher).toContainText("1 / 2");
  await expect(first).toHaveAttribute("id", failed!);
  await switcher.getByRole("button", { name: "下一版本" }).click();
  await expect(switcher).toContainText("2 / 2");
  await expect(first).toHaveAttribute("id", retried!);
  await first.getByRole("button", { name: "运行详情" }).click();
  const details = page.getByRole("complementary", { name: "运行详情" });
  await expect(details.getByText("重试来源").locator("..")).toContainText(failed!);
  await details.getByRole("button", { name: "关闭详情" }).click();
  await ask(page, "recall");
  await expect(page.locator("article")).toHaveCount(2);
  await completed(page, "fresh");
  const sid = new URL(page.url()).pathname.split("/").at(-1);
  const view = await (await request.get("/api/agent/sessions/" + sid)).json();
  expect(view.runs.map((r: { status: string }) => r.status)).toEqual(["failed", "failed", "completed"]);
  expect(view.runs[2].base_run_id).toBeNull();
});

test("retrying groups attempts in-place with auto-focus while re-sending identical text appends a new turn", async ({ page, request }) => {
  await page.goto("/");
  await ask(page, "identical prompt");
  await completed(page, "received identical prompt");
  const turn = page.locator("article").first();
  const firstId = await turn.getAttribute("id");

  await turn.getByRole("button", { name: "重新生成" }).click();
  await expect(page.locator("article")).toHaveCount(1);
  const switcher = turn.getByRole("group", { name: "重试版本切换" });
  await expect(switcher).toContainText("2 / 2");
  await expect(turn.getByText("已完成", { exact: true })).toBeVisible();
  const secondId = await turn.getAttribute("id");
  expect(secondId).not.toBe(firstId);

  // Manually inspect attempt 1, then trigger regenerate -> newly accepted attempt auto-focuses 3 / 3.
  await switcher.getByRole("button", { name: "上一版本" }).click();
  await expect(switcher).toContainText("1 / 2");
  await expect(turn).toHaveAttribute("id", firstId!);
  await turn.getByRole("button", { name: "重新生成" }).click();
  await expect(switcher).toContainText("3 / 3");
  await expect(turn.getByText("已完成", { exact: true })).toBeVisible();
  await expect(page.locator("article")).toHaveCount(1);

  // Sending identical text from the composer creates an independent second turn at the bottom.
  await ask(page, "identical prompt");
  await expect(page.locator("article")).toHaveCount(2);
  await completed(page, "received identical prompt");
  await expect(page.locator("article").last().getByRole("group", { name: "重试版本切换" })).toHaveCount(0);

  const sid = new URL(page.url()).pathname.split("/").at(-1);
  const view = await (await request.get("/api/agent/sessions/" + sid)).json();
  expect(view.runs).toHaveLength(4);
  expect(new Set(view.runs.slice(0, 3).map((r: { original_run_id: string }) => r.original_run_id)).size).toBe(1);
  expect(view.runs[3].original_run_id).toBe(view.runs[3].run_id);
  expect(view.runs[3].original_run_id).not.toBe(firstId);
});

test("subpath home deep-links survive reload and browser history navigation", async ({ page }) => {
  await page.goto("/tools/chat/");
  await ask(page, "subpath hello");
  await completed(page, "received subpath hello");
  await expect(page).toHaveURL(/\/tools\/chat\/[^/]+$/);
  const sessionUrl = page.url();
  await page.reload();
  await completed(page, "received subpath hello");
  await page.getByRole("button", { name: "开启新对话" }).click();
  await expect(page).toHaveURL(/\/tools\/chat\/?$/);
  await page.goBack();
  await expect(page).toHaveURL(sessionUrl);
  await completed(page, "received subpath hello");
  await page.goForward();
  await expect(page).toHaveURL(/\/tools\/chat\/?$/);
});

test("paired calls of the same tool retain distinct outputs after reopening", async ({ page, request }) => {
  const ids = await start(request, "LOOKUP_PAIR");
  await page.goto("/chat/" + ids.session_id);
  await page.getByRole("button", { name: "运行详情" }).click();
  const live = page.getByRole("complementary", { name: "运行详情" });
  await expect(live.locator("section.tool").filter({ hasText: "jade · local" })).toContainText("JADE");
  await expect(live.locator("section.tool").filter({ hasText: "amber · local" })).toContainText("执行中");
  await page.reload();
  expect((await request.post("/model/release")).ok()).toBeTruthy();
  await completed(page, "tools finished");
  await page.getByRole("button", { name: "运行详情" }).click();
  const tools = page.getByRole("complementary", { name: "运行详情" }).locator("section.tool");
  await expect(tools).toHaveCount(2);
  for (const [id, output] of [["amber", "AMBER"], ["jade", "JADE"]]) {
    const tool = tools.filter({ hasText: id + " · local" });
    await expect(tool.locator("strong")).toHaveText("lookup");
    await expect(tool.locator("pre")).toHaveText(output);
  }
});

test("a long answer can be used in the next turn", async ({ page }) => {
  await page.goto("/");
  await ask(page, "LONG_ANSWER");
  await completed(page, "x".repeat(16001));
  await ask(page, "continue");
  await completed(page, "continued");
});

test("archive confirmation gates success and keeps failed answers readable", async ({ page, request }) => {
  await page.goto("/");
  await ask(page, "ARCHIVE_HOLD");
  const turn = page.locator("article").last();
  await expect(turn.locator(".answer")).toHaveText("received ARCHIVE_HOLD");
  await expect(turn).toContainText("执行中，结果尚未确认");
  await expect(turn.getByText("已完成")).toHaveCount(0);
  await request.post("/model/archive/release");
  await completed(page, "received ARCHIVE_HOLD");
  await ask(page, "ARCHIVE_FAIL");
  await expect(turn.getByRole("alert")).toContainText("报告归档未确认，请核对后重试");
  await expect(turn.locator(".answer")).toHaveText("received ARCHIVE_FAIL");
  await expect(turn).not.toContainText("private upstream detail");
  await ask(page, "ARCHIVE_OPTIONAL");
  await completed(page, "received ARCHIVE_OPTIONAL");
  await ask(page, "recall");
  await completed(page, "ARCHIVE_HOLD / ARCHIVE_OPTIONAL");
});
