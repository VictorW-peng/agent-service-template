import { test, expect, type Page } from "@playwright/test";

const host = `http://127.0.0.1:${process.env.BROWSER_HOST_PORT ?? 18742}/tests/framework/host.html`;

function button(page: Page, name: string) {
  return page.getByRole("button", { name, exact: true });
}

async function ask(page: Page, input: string) {
  await page.getByRole("textbox", { name: "本轮问题" }).fill(input);
  await button(page, "发送").click();
}

for (const entry of ["page", "panel", "drawer"]) {
  test(entry + " streams, stops and retries the intended turn", async ({ page, request }) => {
    const url = entry === "page" ? "/chat" : host + "?" + entry;
    await page.goto(url);
    if (entry !== "page") await page.evaluate(() => window.scrollTo(0, 530));
    if (entry === "drawer") await button(page, "Open").click();
    await ask(page, entry);
    const last = page.locator("article").last();
    await expect(last.locator(".answer")).toHaveText("received " + entry);
    await expect(last).toContainText("已完成");
    await ask(page, "recall");
    await expect(last.locator(".answer")).toHaveText(entry);
    await expect(last).toContainText("已完成");
    await ask(page, "HOLD_STREAM");
    await expect(last.locator(".answer")).toHaveText("first");
    if (entry === "drawer") {
      await button(page, "收起助手").click();
      await expect(button(page, "Open")).toBeFocused();
      await button(page, "Health").click();
      await expect(button(page, "Health ok")).toBeVisible();
      await button(page, "Open").click();
      await expect(last.locator(".answer")).toHaveText("first");
    }
    const stopped = await last.getAttribute("id");
    await button(page, "停止本轮").click();
    await expect(last).toContainText("已停止");
    await button(page, "重试").click();
    await expect(page.locator("article")).toHaveCount(4);
    await expect(last.locator(".answer")).toHaveText("first");
    await request.post("/model/release");
    await expect(last.locator(".answer")).toHaveText("first second");
    await last.getByRole("button", { name: "运行详情" }).click();
    const details = page.getByRole("complementary", { name: "运行详情" });
    await expect(details.getByText("重试来源").locator("..")).toContainText(stopped!);
    if (entry !== "page") {
      await expect(button(page, "关闭详情")).toBeFocused();
      await button(page, "关闭详情").click();
      await expect(page).toHaveURL(url);
      await expect(page).toHaveTitle("Test host");
      expect(await page.evaluate(() => window.scrollY)).toBe(530);
      expect(await page.locator(".chat-panel").evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    }
  });
}

test("a late acceptance stays with the original key and fresh keys start empty", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/runs", async (route) => {
    const response = await route.fetch();
    if (route.request().postDataJSON().input === "alpha") await gate;
    await route.fulfill({ response });
  });
  await page.goto(host);
  await ask(page, "alpha");
  await button(page, "B").click();
  await ask(page, "beta");
  await expect(page.locator(".answer")).toHaveText("received beta");
  release();
  await button(page, "A").click();
  await expect(page.locator(".answer")).toHaveText("received alpha");
  await button(page, "B").click();
  await expect(page.locator(".answer")).toHaveText("received beta");
  await button(page, "Fresh").click();
  await ask(page, "recall");
  await expect(page.locator(".answer")).toHaveText("fresh");
  await button(page, "Fresh").click();
  await expect(page.getByRole("textbox")).toHaveValue("");
  await expect(page.locator("article")).toHaveCount(0);
});

test("an explicit session supports custom tool views and fallback after renderer failure", async ({ page, request }) => {
  const response = await request.post("/api/runs", { data: { input: "LOOKUP_PAIR" } });
  const { session_id } = await response.json();
  await page.goto(host + "?sid=" + session_id);
  await button(page, "运行详情").click();
  await expect(page.getByText("Custom jade")).toBeVisible();
  await request.post("/model/release");
  await expect(page.locator("section.tool pre")).toHaveText("AMBER");
});

test("a manual reset defeats a late first acceptance and deleted sessions can start over", async ({ page, request }) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/runs", async (route) => {
    const response = await route.fetch();
    await gate;
    await route.fulfill({ response });
  }, { times: 1 });
  await page.goto(host);
  const sent = page.waitForRequest("**/api/runs");
  await ask(page, "discarded");
  await sent;
  await button(page, "Clear").click();
  const accepted = page.waitForResponse("**/api/runs");
  await ask(page, "kept");
  const { session_id } = await (await accepted).json();
  await expect(page.locator(".answer")).toHaveText("received kept");
  const late = page.waitForResponse("**/api/runs");
  release();
  await late;
  await ask(page, "recall");
  await expect(page.locator(".answer")).toHaveText(["received kept", "kept"]);
  await expect(page.locator("article").last()).toContainText("已完成");
  expect((await request.delete("/api/sessions/" + session_id)).ok()).toBeTruthy();
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  await button(page, "新建对话").click();
  await ask(page, "recall");
  await expect(page.locator(".answer")).toHaveText("fresh");
});

test("returning to an explicit session keeps its pending retry", async ({ page, request }) => {
  const response = await request.post("/api/runs", { data: { input: "explicit" } });
  const { session_id } = await response.json();
  await page.goto(host + "?sid=" + session_id);
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/runs/*/retry", async (route) => {
    await gate;
    await route.continue();
  });
  const retry = button(page, "重新生成");
  const sent = page.waitForRequest("**/api/runs/*/retry");
  await retry.click();
  await sent;
  try {
    await button(page, "B").click();
    await expect(page.locator("article")).toHaveCount(0);
    await button(page, "A").click();
    await expect(retry).toBeDisabled();
  } finally {
    release();
  }
  await expect(page.locator(".answer")).toHaveText(["received explicit", "received explicit"]);
  await expect(retry.last()).toBeEnabled();
});

test("reopening a drawer keeps a retry pending until acceptance", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let attempts = 0;
  await page.route("**/api/runs/*/retry", async (route) => {
    attempts++;
    await gate;
    await route.continue();
  });
  await page.goto(host + "?drawer");
  await button(page, "Open").click();
  await ask(page, "once");
  const retry = button(page, "重新生成");
  const sent = page.waitForRequest("**/api/runs/*/retry");
  await retry.click();
  await sent;
  try {
    await button(page, "收起助手").click();
    await button(page, "Open").click();
    await expect(retry).toBeDisabled();
  } finally {
    release();
  }
  await expect(page.locator(".answer")).toHaveText(["received once", "received once"]);
  await expect(retry.last()).toBeEnabled();
  expect(attempts).toBe(1);
});
