import { test, expect, type Page } from "@playwright/test";
import { positionHost } from "./host-navigation";

const host = "/embedded";
const active = {
  session_id: "S", run_id: "R", status: "running", input: "最新问题", answer: "", tools: [],
  base_run_id: null, retry_of_run_id: null, error: null,
};
const history = Array.from({ length: 40 }, (_, i) => ({
  ...active, run_id: "H" + i, status: "completed", input: "历史问题 " + i, answer: "**分步操作**\n\n" + "资料".repeat(60),
}));
const summary = { session_id: "S", title: "会话", updated_at: "2026-01-01", active_run_id: "R" };
const snapshot = { ...summary, runs: [...history, active], cursor: "S:100", context_head_run_id: "H39" };

declare global {
  interface Window {
    emit: (event: string, fields: object) => void;
  }
}

async function open(page: Page, entry = "page") {
  await page.route("**/api/agent/app", r => r.fulfill({ json: { viewer_key: "one", name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S", r => r.fulfill({ json: snapshot }));
  // Replay the public, committed stream one event at a time between controlled browser frames.
  await page.addInitScript(() => {
    const fetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      if (!String(input).includes("/events?")) return fetch(input, init);
      let seq = 100;
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          window.emit = (type, fields) => {
            const data = JSON.stringify({ session_id: "S", run_id: "R", type, ...fields });
            const id = type === "reset" ? seq : ++seq;
            controller.enqueue(new TextEncoder().encode("id: S:" + id + "\nevent: " + type + "\ndata: " + data + "\n\n"));
          };
        },
      });
      return new Response(stream, { headers: { "Content-Type": "text/event-stream" } });
    };
  });
  await page.goto(entry === "page" ? "/chat/S" : host + "?" + entry + "&sid=S");
  if (entry !== "page") await positionHost(page);
  if (entry === "drawer") await page.getByRole("button", { name: "Open" }).click();
  await expect(page.getByText("最新问题", { exact: true })).toBeVisible();
  return page.locator(".answer").last();
}

const delta = (page: Page, text: string) => page.evaluate(text => window.emit("answer.delta", { text }), text);

async function pause(page: Page) {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await page.clock.pauseAt(new Date("2026-01-01T00:00:01Z"));
}

for (const entry of ["page", "panel", "drawer"]) {
  test(entry + " shows the first text immediately and the entire burst on the next frame", async ({ page }) => {
    const answer = await open(page, entry);
    await pause(page);
    await delta(page, "首段");
    await expect(answer).toHaveText("首段");
    await delta(page, "第二段");
    await delta(page, "第三段");
    expect(await answer.textContent()).toBe("首段");
    await page.clock.runFor(16);
    await expect(answer).toHaveText("首段第二段第三段");
  });
}

function hidden(page: Page, value: boolean) {
  return page.evaluate(hidden => {
    Object.defineProperty(document, "hidden", { value: hidden, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  }, value);
}

test("a hidden tab catches up immediately on visibility change without replaying stale text", async ({ page }) => {
  const answer = await open(page);
  await pause(page);
  await delta(page, "甲");
  await expect(answer).toHaveText("甲");
  await delta(page, "乙");
  await hidden(page, true);
  await delta(page, "丙");
  await page.clock.runFor(64);
  expect(await answer.textContent()).toBe("甲");
  await hidden(page, false);
  await expect(answer).toHaveText("甲乙丙");
});

async function slowHeading(page: Page, cost: number) {
  // Make the first heading cost a known duration without slowing down the test machine.
  await page.evaluate(cost => {
    const clock = performance.now.bind(performance);
    performance.now = () => clock() + (document.querySelector("#R h2") ? cost : 0);
  }, cost);
  await delta(page, "## 标题\n\n");
  await expect(page.locator(".answer").last().getByRole("heading")).toHaveText("标题");
}

for (const [cost, interval] of [[20, 40], [75, 100]]) {
  test(`after a ${cost}ms render, show new text safely and format the latest answer by ${interval}ms`, async ({ page, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const answer = await open(page);
    await pause(page);
    await slowHeading(page, cost);
    await delta(page, "**新增** <b>正文</b>");
    await page.clock.runFor(16);
    await expect(answer).toContainText("**新增** <b>正文</b>");
    await expect(answer.locator("b")).toHaveCount(0);
    await page.getByRole("button", { name: "复制回答" }).last().click();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied.replaceAll("\r\n", "\n")).toBe("## 标题\n\n**新增** <b>正文</b>");
    await delta(page, " **末段**");
    await page.clock.runFor(interval - 17);
    await expect(answer).toContainText("**末段**");
    await page.clock.runFor(1);
    await expect(answer.locator("strong")).toHaveText(["新增", "末段"]);
  });
}

test("keeps the last line in view when pending Markdown changes height", async ({ page }) => {
  const answer = await open(page);
  await pause(page);
  await slowHeading(page, 75);
  await delta(page, "## 新增标题\n".repeat(15));
  await page.clock.runFor(16);
  await expect(answer).toContainText("## 新增标题");
  await page.clock.runFor(84);
  await expect(answer.getByRole("heading")).toHaveCount(16);
  await expect.poll(() => page.locator(".scroll").evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(2);
});

for (const entry of ["page", "panel", "drawer"]) {
  test(entry + " reads split Markdown, holds history in place and returns to the latest answer", async ({ page, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const answer = await open(page, entry);
    const area = page.locator(".scroll");
    const gap = () => area.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight);
    const toggle = page.getByRole("button", { name: "打开提问目录" });
    await delta(page, "## 技");
    await expect(answer.getByRole("heading")).toHaveText("技");
    await delta(page, "术说明\n\n- 第");
    await expect(answer.getByRole("listitem")).toHaveText("第");
    await toggle.press("Enter");
    await page.getByRole("button", { name: "第 12 轮：历史问题 11", exact: true }).click();
    await expect(toggle).toBeFocused();
    const latest = page.getByRole("button", { name: /返回最新回答/ });
    await expect(latest).toBeVisible();
    const target = page.getByText("历史问题 11", { exact: true });
    await expect(target).toBeInViewport();
    const top = () => target.evaluate(el => el.getBoundingClientRect().top);
    const before = await top();
    await delta(page, "一步\n- 第二步\n\n```ts\nconst a =");
    await expect(answer.locator("pre code")).toContainText("const a =");
    await delta(page, " 1;\n``");
    await delta(page, "`\n\n[参考](https://exam");
    await delta(page, "ple.com)");
    await expect(answer.getByRole("heading")).toHaveText("技术说明");
    await expect(answer.getByRole("listitem")).toHaveText(["第一步", "第二步"]);
    await expect(answer.locator("pre code")).toHaveText("const a = 1;");
    await expect(answer.getByRole("link", { name: "参考" })).toHaveAttribute("href", "https://example.com");
    expect(await top()).toBe(before);
    await latest.click();
    await expect.poll(gap).toBeLessThan(2);
    await delta(page, "\n\n补充说明");
    await expect(answer).toContainText("补充说明");
    await expect.poll(gap).toBeLessThan(2);
    await page.getByRole("button", { name: "复制回答" }).last().click();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied.replaceAll("\r\n", "\n")).toBe(
      "## 技术说明\n\n- 第一步\n- 第二步\n\n```ts\nconst a = 1;\n```\n\n[参考](https://example.com)\n\n补充说明",
    );
  });
}

test("tools, stopping and completion flush pending text without waiting for a frame", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const answer = await open(page);
  await pause(page);
  await delta(page, "甲");
  await expect(answer).toHaveText("甲");
  await page.getByRole("button", { name: "运行详情" }).last().click();
  await delta(page, "乙");
  await page.evaluate(() => window.emit("tool.started", {
    invocation_id: "I1", tool_call_id: "T1", source: "local", name: "lookup", status: "running",
  }));
  await expect(page.getByRole("complementary", { name: "运行详情" })).toContainText("lookup");
  await expect(answer).toHaveText("甲乙");
  await delta(page, "丙");
  await page.evaluate(() => window.emit("run.stopping", {}));
  await expect(page.getByRole("button", { name: "正在停止" })).toBeDisabled();
  await expect(answer).toHaveText("甲乙丙");
  const final = { ...active, status: "stopped", answer: "**甲乙丙丁（终稿）**" };
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, cursor: "S:107", active_run_id: null, runs: [...history, final] },
  }));
  const query = page.waitForRequest("**/api/agent/runs/R");
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/agent/runs/R", async r => {
    await gate;
    await r.fulfill({ json: final });
  });
  await delta(page, "丁");
  await hidden(page, true);
  await page.evaluate(() => window.emit("run.ended", { status: "stopped" }));
  await query;
  await expect(answer).toHaveText("甲乙丙");
  await hidden(page, false);
  await expect(answer).toHaveText("甲乙丙丁");
  release();
  await expect(answer.locator("strong")).toHaveText("甲乙丙丁（终稿）");
  await page.clock.runFor(150);
  await expect(answer.locator("strong")).toHaveText("甲乙丙丁（终稿）");
  await page.getByRole("button", { name: "复制回答" }).last().click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(final.answer);
});

test("old frames cannot replace a different session after navigation", async ({ page }) => {
  const answer = await open(page);
  await pause(page);
  await delta(page, "旧");
  await expect(answer).toHaveText("旧");
  await delta(page, "会话");
  const other = { ...active, session_id: "B", run_id: "B1", answer: "另一会话", status: "completed" };
  await page.route("**/api/agent/sessions/B", r => r.fulfill({
    json: { ...snapshot, session_id: "B", cursor: "B:4", active_run_id: null, runs: [other] },
  }));
  await page.evaluate(() => {
    window.history.pushState(null, "", "/chat/B");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  await expect(answer).toHaveText("另一会话");
  await page.clock.runFor(150);
  await expect(answer).toHaveText("另一会话");
});

test("closing and reopening the drawer drops its pending frame and keeps host focus", async ({ page }) => {
  const answer = await open(page, "drawer");
  await pause(page);
  await delta(page, "旧");
  await expect(answer).toHaveText("旧");
  await delta(page, "末段");
  await page.getByRole("button", { name: "收起助手" }).click();
  const trigger = page.getByRole("button", { name: "Open" });
  await expect(trigger).toBeFocused();
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, runs: [{ ...active, answer: "重新打开" }], cursor: "S:102" },
  }));
  await trigger.click();
  await expect(answer).toHaveText("重新打开");
  await page.clock.runFor(150);
  await expect(answer).toHaveText("重新打开");
});

test("reconnecting the same session invalidates the pending frame and late events", async ({ page }) => {
  const answer = await open(page);
  await pause(page);
  await delta(page, "旧");
  await expect(answer).toHaveText("旧");
  await delta(page, "末段");
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, runs: [{ ...active, answer: "已恢复" }], cursor: "S:102" },
  }));
  const oldFeed = await page.evaluateHandle(() => window.emit);
  await page.evaluate(() => window.emit("reset", {}));
  await page.clock.runFor(1);
  await expect(answer).toHaveText("已恢复");
  await oldFeed.evaluate(emit => emit("answer.delta", { text: "迟到片段" }));
  await page.clock.runFor(150);
  await expect(answer).toHaveText("已恢复");
});
