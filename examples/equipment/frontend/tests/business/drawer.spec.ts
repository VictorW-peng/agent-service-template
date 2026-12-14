import { expect, test, type Page } from "@playwright/test";

const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });

async function open(page: Page) {
  await page.goto("/equipment/A08");
  await button(page, "打开助手").click({ timeout: 3000 });
}

async function ask(page: Page, input: string) {
  await page.getByRole("textbox", { name: "本轮问题" }).fill(input);
  await button(page, "发送").click();
}

test("closing the assistant leaves the run active and restores focus and progress", async ({ page, request }) => {
  const posts: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST") posts.push(new URL(r.url()).pathname);
  });
  await open(page);
  await ask(page, "HOLD_STREAM");
  await expect(page.locator(".answer")).toHaveText("first");
  await button(page, "收起助手").click();
  await expect(button(page, "打开助手")).toBeFocused();
  await button(page, "打开助手").click();
  await expect(page.locator(".answer")).toHaveText("first");
  await request.post("/model/release");
  await expect(page.locator(".answer")).toHaveText("first second");
  expect(posts).toEqual(["/api/runs"]);
});

for (const policy of ["device", "global", "new"]) {
  test(`A08 → B09 → A08 uses the ${policy} conversation policy`, async ({ page }) => {
    await open(page);
    await page.getByLabel("会话选择").selectOption(policy, { timeout: 2500 });
    const requests: { session_id?: string; context: { device_id: string } }[] = [];
    page.on("request", (r) => {
      if (r.url().endsWith("/api/runs")) requests.push(r.postDataJSON());
    });
    const accepted = page.waitForResponse("**/api/runs");
    await ask(page, "A");
    const { session_id, run_id } = await (await accepted).json();
    await expect(page.locator(".answer")).toHaveText("received A");
    await button(page, "B09").click();
    await expect(page).toHaveTitle("设备 B09");
    if (policy === "global") {
      const retry = page.waitForRequest("**/api/runs/" + run_id + "/retry");
      await button(page, "重新生成").click();
      expect((await retry).postData()).toBeNull();
      await expect(page.locator(".answer")).toHaveText(["received A", "received A"]);
    }
    await ask(page, "B");
    await expect(page.locator(".answer").last()).toHaveText("received B");
    await button(page, "A08").click();
    await expect(page.locator(".question")).toHaveText(
      policy === "global" ? ["A", "A", "B"] : policy === "device" ? ["A"] : [],
    );
    expect(requests).toHaveLength(2);
    await ask(page, "C");
    await expect(page.locator(".answer").last()).toHaveText("received C");
    expect(requests.map((r) => r.context.device_id)).toEqual(["A08", "B09", "A08"]);
    expect(requests.map((r) => r.session_id)).toEqual([
      undefined, policy === "global" ? session_id : undefined, policy === "new" ? undefined : session_id,
    ]);
  });
}

async function delayFirstQuestion(page: Page) {
  let resume!: () => void;
  const hold = new Promise<void>((resolve) => { resume = resolve; });
  let intercepted!: () => void;
  const waiting = new Promise<void>((resolve) => { intercepted = resolve; });
  await page.route("**/api/runs", async (route) => {
    const response = await route.fetch();
    intercepted();
    await hold;
    await route.fulfill({ response });
  }, { times: 1 });
  await ask(page, "delayed");
  await waiting;
  return async () => {
    const response = page.waitForResponse("**/api/runs");
    resume();
    expect((await response).status()).toBe(202);
  };
}

test("a delayed acceptance belongs to the original selection even across unmounts", async ({ page }) => {
  await open(page);
  const resume = await delayFirstQuestion(page);
  await button(page, "收起助手").click();
  await button(page, "打开助手").click();
  await page.getByLabel("本轮问题").fill("duplicate");
  await expect(button(page, "发送")).toBeDisabled({ timeout: 1200 });
  await button(page, "B09").click();
  await expect(page.getByLabel("本轮问题")).toHaveValue("");
  await resume();
  await ask(page, "B");
  await expect(page.locator(".answer")).toHaveText("received B");
  await button(page, "A08").click();
  await expect(page.locator(".answer")).toHaveText("received delayed");
});

test("a manual selection wins over an outstanding acceptance", async ({ page, request }) => {
  await open(page);
  const selected = await (await request.post("/api/runs", { data: { input: "manual" } })).json();
  const resume = await delayFirstQuestion(page);
  await button(page, "选择共享会话").click({ timeout: 2000 });
  await page.getByLabel("共享历史").selectOption(selected.session_id);
  await expect(page.locator(".answer")).toHaveText("received manual");
  await resume();
  await button(page, "收起助手").click();
  await button(page, "打开助手").click();
  await expect(page.locator(".answer")).toHaveText("received manual");
});

test("drawer details, follow-up, stop, retry, and deletion preserve the host", async ({ page, request }) => {
  await open(page);
  await page.addStyleTag({ content: ".equipment { min-height: 200vh }" });
  await page.evaluate(() => window.scrollTo(0, 50));
  const accepted = page.waitForResponse("**/api/runs");
  await ask(page, "LOOKUP_PAIR");
  const { session_id } = await (await accepted).json();
  await button(page, "运行详情").click();
  await expect(page.getByText("JADE", { exact: true })).toBeVisible();
  await button(page, "收起助手").click();
  await request.post("/model/release");
  await button(page, "B09").click();
  await button(page, "打开助手").click();
  await expect(page.locator(".question")).toHaveCount(0);
  await button(page, "A08").click();
  await expect(page.locator(".answer")).toHaveText("tools finished");
  await button(page, "运行详情").click();
  await expect(page.getByText("AMBER", { exact: true })).toBeVisible();
  await button(page, "关闭详情").click();
  await ask(page, "HOLD_STREAM");
  await expect(page.locator(".answer").last()).toHaveText("first");
  await button(page, "停止本轮").click();
  await button(page, "重试").click();
  await expect(page.locator(".answer")).toHaveText(["tools finished", "first", "first"]);
  await request.post("/model/release");
  await expect(page.locator(".answer").last()).toHaveText("first second");
  await expect(page).toHaveTitle("设备 A08");
  await expect(page).toHaveURL(/\/equipment\/A08$/);
  expect(await page.evaluate(() => window.scrollY)).toBe(50);
  await button(page, "收起助手").click();
  expect((await request.delete("/api/sessions/" + session_id)).status()).toBe(204);
  await button(page, "打开助手").click();
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  await button(page, "新建对话").click();
  await ask(page, "recall");
  await expect(page.locator(".answer")).toHaveText("fresh");
});
