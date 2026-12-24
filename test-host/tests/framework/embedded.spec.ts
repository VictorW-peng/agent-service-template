import { test, expect, type Page } from "@playwright/test";
import { positionHost } from "./host-navigation";

const host = "/embedded";

function button(page: Page, name: string) {
  return page.getByRole("button", { name, exact: true });
}

async function ask(page: Page, input: string) {
  await page.getByRole("textbox", { name: "本轮问题" }).fill(input);
  await button(page, "发送").click();
}

test("the same viewer continues across page, panel and drawer; changing account clears only chat", async ({ page }) => {
  await page.goto("/chat");
  await ask(page, "personal marker");
  await expect(page.locator("article")).toContainText("已完成");
  const sid = new URL(page.url()).pathname.split("/").at(-1);
  for (const entry of ["panel", "drawer"]) {
    await page.goto(host + "?" + entry + "&sid=" + sid);
    await positionHost(page);
    if (entry === "drawer") await button(page, "Open").click();
    await expect(page.locator(".answer").first()).toHaveText("received personal marker");
    await ask(page, entry);
    await expect(page.locator(".answer").last()).toHaveText("received " + entry);
    await expect(page.locator("article").last()).toContainText("已完成");
    await button(page, "Health").click();
    await expect(button(page, "Health ok")).toBeVisible();
    await button(page, "Switch").click();
    await expect(button(page, "Health ok")).toBeVisible();
    await expect(page.locator("article")).toHaveCount(0);
    await button(page, "重新打开助手").click();
    await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
    await expect(page.locator("body")).not.toContainText("personal marker");
    await page.context().clearCookies();
  }
  await page.goto("/chat/" + sid);
  await expect(page.locator("article")).toHaveCount(3);
});

for (const entry of ["page", "panel", "drawer"]) {
  test(entry + " ignores late events after leaving and reopening the same session", async ({ page, request }) => {
    await page.addInitScript(() => {
      window.sources = [];
      const fetch = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        const result = await fetch(input, init);
        if (!String(input).includes("/events?")) return result;
        // Simulate data already queued when the browser aborts the network read.
        const stream = new ReadableStream<Uint8Array>({
          async start(controller) {
            window.sources.push(controller);
            const reader = result.body!.getReader();
            try {
              for (;;) {
                const { done, value } = await reader.read();
                if (done) return;
                controller.enqueue(value);
              }
            } catch (error) {
              if (!init?.signal?.aborted) controller.error(error);
            }
          },
        });
        return new Response(stream, { headers: result.headers });
      };
    });
    const response = await request.post("/api/agent/runs", { data: { input: "HOLD_STREAM" } });
    const { session_id, run_id } = await response.json();
    const answer = page.locator(".answer");
    await page.goto(entry === "page" ? "/chat/" + session_id : host + "?" + entry + "&sid=" + session_id);
    if (entry === "drawer") await button(page, "Open").click();
    await expect(answer).toHaveText("first");
    if (entry === "drawer") {
      await button(page, "收起助手").click();
      await button(page, "Open").click();
    } else if (entry === "panel") {
      await button(page, "B").click();
      await expect(answer).toHaveCount(0);
      await button(page, "A").click();
    } else {
      await button(page, "开启新对话").click();
      await page.goBack();
    }
    await expect(answer).toHaveText("first");
    await page.waitForFunction(() => window.sources.length >= 2);
    await page.evaluate(({ session_id, run_id }) => {
      const old = window.sources[0];
      const data = JSON.stringify({ session_id, run_id, n: 2, text: "迟到" });
      old.enqueue(new TextEncoder().encode("event: answer.preview\ndata: " + data +
        "\n\nevent: session.deleted\ndata: " + data + "\n\n"));
    }, { session_id, run_id });
    await request.post("/model/release");
    await expect(answer).toHaveText("first second");
    await expect(page.locator("article")).toContainText("已完成");
  });

  test(entry + " streams, stops and retries the intended turn", async ({ page, request }) => {
    const url = entry === "page" ? "/chat" : host + "?" + entry;
    await page.goto(url);
    if (entry !== "page") await positionHost(page);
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
    await expect(page.locator("article")).toHaveCount(3);
    await expect(last.getByRole("group", { name: "重试版本切换" })).toContainText("2 / 2");
    await expect(last.locator(".answer")).toHaveText("first");
    await request.post("/model/release");
    await expect(last.locator(".answer")).toHaveText("first second");
    await expect(last.getByRole("button", { name: "运行详情" })).toHaveCount(0);
    expect(stopped).toBeTruthy();
    if (entry !== "page") {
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
  await page.route("**/api/agent/runs", async (route) => {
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
  const response = await request.post("/api/agent/runs", { data: { input: "LOOKUP_PAIR" } });
  const { session_id } = await response.json();
  await page.goto(host + "?sid=" + session_id);
  const trigger = page.locator("article .step-trace .step-trigger");
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByText("Custom jade")).toBeVisible();
  await request.post("/model/release");
  await expect(page.locator(".answer")).toHaveText("tools finished");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await trigger.click();
  await expect(page.locator("article .step-trace .tool-item pre")).toHaveText("AMBER");
});

test("a manual reset defeats a late first acceptance and deleted sessions can start over", async ({ page, request }) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/agent/runs", async (route) => {
    const response = await route.fetch();
    await gate;
    await route.fulfill({ response });
  }, { times: 1 });
  await page.goto(host);
  const sent = page.waitForRequest("**/api/agent/runs");
  await ask(page, "discarded");
  await sent;
  await button(page, "Clear").click();
  const accepted = page.waitForResponse("**/api/agent/runs");
  await ask(page, "kept");
  const { session_id } = await (await accepted).json();
  await expect(page.locator(".answer")).toHaveText("received kept");
  const late = page.waitForResponse("**/api/agent/runs");
  release();
  await late;
  await ask(page, "recall");
  await expect(page.locator(".answer")).toHaveText(["received kept", "kept"]);
  await expect(page.locator("article").last()).toContainText("已完成");
  expect((await request.delete("/api/agent/sessions/" + session_id)).ok()).toBeTruthy();
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  await button(page, "新建对话").click();
  await ask(page, "recall");
  await expect(page.locator(".answer")).toHaveText("fresh");
});

test("returning to an explicit session keeps its pending retry", async ({ page, request }) => {
  const response = await request.post("/api/agent/runs", { data: { input: "explicit" } });
  const { session_id } = await response.json();
  await page.goto(host + "?sid=" + session_id);
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/agent/runs/*/retry", async (route) => {
    await gate;
    await route.continue();
  });
  const retry = button(page, "重新生成");
  const sent = page.waitForRequest("**/api/agent/runs/*/retry");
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
  await expect(page.locator("article")).toHaveCount(1);
  await expect(page.locator(".answer")).toHaveText(["received explicit"]);
  await expect(page.getByRole("group", { name: "重试版本切换" })).toContainText("2 / 2");
  await expect(retry.last()).toBeEnabled();
});

test("reopening a drawer keeps a retry pending until acceptance", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let attempts = 0;
  await page.route("**/api/agent/runs/*/retry", async (route) => {
    attempts++;
    await gate;
    await route.continue();
  });
  await page.goto(host + "?drawer");
  await button(page, "Open").click();
  await ask(page, "once");
  const retry = button(page, "重新生成");
  const sent = page.waitForRequest("**/api/agent/runs/*/retry");
  await retry.click();
  await sent;
  try {
    await button(page, "收起助手").click();
    await button(page, "Open").click();
    await expect(retry).toBeDisabled();
  } finally {
    release();
  }
  await expect(page.locator("article")).toHaveCount(1);
  await expect(page.locator(".answer")).toHaveText(["received once"]);
  await expect(page.getByRole("group", { name: "重试版本切换" })).toContainText("2 / 2");
  await expect(retry.last()).toBeEnabled();
  expect(attempts).toBe(1);
});

for (const auth of ["cookie", "bearer"]) {
  test(auth + " uses the agent proxy for requests and live events across all three entries", async ({ page, request }) => {
    const bearer = auth === "bearer";
    await page.addInitScript(user => { document.cookie = "session=web-" + user + "; Path=/"; }, bearer ? "bob" : "alice");
    await page.goto("/tools/chat?auth=" + auth);
    let sid = "";
    for (const entry of ["page", "panel", "drawer"]) {
      const feed = page.waitForRequest("**/api/agent/sessions/*/events?*");
      if (sid) {
        await page.goto(host + "?" + entry + "&sid=" + sid + "&auth=" + auth);
        if (entry === "drawer") await button(page, "Open").click();
        await expect(page.locator(".answer").last()).toHaveText("first second");
      }
      const post = page.waitForRequest("**/api/agent/runs");
      await ask(page, "HOLD_STREAM");
      try {
        await expect(page.locator(".answer").last()).toHaveText("first");
        if (!sid) {
          await expect(page).toHaveURL(/\/tools\/chat\/[^/]+$/);
          sid = new URL(page.url()).pathname.split("/").at(-1)!;
        }
        await request.post("/model/release");
        await expect(page.locator(".answer").last()).toHaveText("first second");
        const submitted = await (await post).allHeaders();
        const stream = await (await feed).allHeaders();
        for (const headers of [submitted, stream]) {
          expect(headers["x-chat-viewer"]).toBeTruthy();
          expect(headers.authorization).toBe(bearer ? "Bearer delegated-alice" : undefined);
          expect(headers.cookie).toBe(bearer ? undefined : "session=web-alice");
        }
        expect(stream["x-chat-viewer"]).toBe(submitted["x-chat-viewer"]);
        expect(stream["last-event-id"]).toContain(sid + ":");
        expect(stream.accept).toBe("text/event-stream");
        if (entry === "page") {
          await page.reload();
          await expect(page.locator(".answer")).toHaveText("first second");
        }
      } finally {
        await request.post("/model/release");
      }
    }
    await button(page, "Switch").click();
    await expect(page.locator("article")).toHaveCount(0);
    await button(page, "重新打开助手").click();
    await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  });
}
