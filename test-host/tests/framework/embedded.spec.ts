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
    if (entry === "drawer" || entry === "panel") {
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

test("embedded header shows AI identity, history overlay supports search/switch/delete with active-run guard, and drawer supports drag resize", async ({ page, request }) => {
  const alphaTitle = "alpha-topic-" + Date.now();
  const first = await request.post("/api/agent/runs", { data: { input: alphaTitle } });
  const { session_id: sid1 } = await first.json();
  const second = await request.post("/api/agent/runs", { data: { input: "HOLD_STREAM" } });
  const { session_id: sid2 } = await second.json();

  try {
    await page.goto(host + "?drawer&sid=" + sid1);
    await positionHost(page);
    await button(page, "Open").click();

    const drawer = page.getByRole("complementary", { name: "对话助手" });
    await expect(drawer).toBeVisible();
    await expect(drawer.locator(".emb-header .agent-name")).toBeVisible();
    await expect(drawer.locator(".emb-header .agent-subtitle")).toContainText(alphaTitle);

    // Verify left-edge drag resize changes drawer width without mutating host URL/title.
    const initialBox = (await drawer.boundingBox())!;
    expect(initialBox.width).toBeGreaterThanOrEqual(455);
    const resizer = drawer.getByRole("separator", { name: "拖拽调整侧栏宽度" });
    const resizerBox = (await resizer.boundingBox())!;
    await page.mouse.move(resizerBox.x + resizerBox.width / 2, resizerBox.y + resizerBox.height / 2);
    await page.mouse.down();
    await page.mouse.move(resizerBox.x - 80, resizerBox.y + resizerBox.height / 2, { steps: 5 });
    await page.mouse.up();
    const resizedBox = (await drawer.boundingBox())!;
    expect(resizedBox.width).toBeGreaterThan(initialBox.width + 50);

    // Open slide-out history overlay, verify time grouping, search, active-run delete guard, switching, and delete confirmation.
    await drawer.getByRole("button", { name: "历史记录", exact: true }).click();
    const history = drawer.getByRole("region", { name: "历史记录" });
    await expect(history).toBeVisible();
    await expect(history.getByText("今天", { exact: true })).toBeVisible();
    await expect(history.getByText(alphaTitle)).toBeVisible();

    const holdRow = history.locator(".hist-row", { hasText: "HOLD_STREAM" }).filter({ hasText: "运行中" }).first();
    await expect(holdRow).toBeVisible();
    await expect(holdRow.getByRole("button", { name: "删除会话" })).toBeDisabled();

    // Instant search filters list
    const searchBox = history.getByRole("searchbox", { name: "搜索历史会话" });
    await searchBox.fill(alphaTitle);
    await expect(history.locator(".hist-row")).toHaveCount(1);
    await expect(history.getByText(alphaTitle)).toBeVisible();
    await searchBox.fill("");

    // Switch to active HOLD_STREAM session from history
    await holdRow.locator(".hist-pick").click();
    await expect(history).toHaveCount(0);
    await expect(drawer.locator(".answer")).toHaveText("first");

    // Release active run so HOLD_STREAM finishes cleanly
    await request.post("/model/release");
    await expect(drawer.locator(".answer")).toHaveText("first second");
    await expect(drawer.locator("article")).toContainText("已完成");

    // Reopen history and delete alpha session with confirmation modal
    await drawer.getByRole("button", { name: "历史记录", exact: true }).click();
    const alphaRow = history.locator(".hist-row", { hasText: alphaTitle });
    await expect(alphaRow.getByRole("button", { name: "删除会话" })).toBeEnabled();
    await alphaRow.getByRole("button", { name: "删除会话" }).click();
    const dialog = page.getByRole("dialog", { name: "删除会话" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "确认删除" }).click();
    await expect(history.getByText(alphaTitle)).toHaveCount(0);

    // New chat button in header resets to empty welcome view without changing host URL/title
    await drawer.getByRole("button", { name: "新建对话", exact: true }).click();
    await expect(history).toHaveCount(0);
    await expect(drawer.locator("article")).toHaveCount(0);
    await expect(page).toHaveURL(host + "?drawer&sid=" + sid1);
    await expect(page).toHaveTitle("Test host");
    expect(sid2).toBeTruthy();
  } finally {
    await request.post("/model/release");
  }
});

test("ChatWidget opens from circular AI FAB, toggles floating/drawer layouts, and keeps SSE stream alive while minimized", async ({ page, request }) => {
  try {
    await page.goto(host + "?widget");
    await positionHost(page);

    const fab = page.locator(".ag-launcher-fab");
    await expect(fab).toBeVisible();
    const fabBox = (await fab.boundingBox())!;
    expect(Math.abs(fabBox.width - fabBox.height)).toBeLessThanOrEqual(2);
    await expect(page.getByRole("complementary", { name: "对话助手" })).toBeHidden();

    // Open floating window (~472px wide)
    await fab.click();
    const widget = page.getByRole("complementary", { name: "对话助手" });
    await expect(widget).toBeVisible();
    await expect(fab).toBeHidden();
    const floatingBox = (await widget.boundingBox())!;
    expect(floatingBox.width).toBeGreaterThanOrEqual(460);
    expect(floatingBox.width).toBeLessThanOrEqual(480);

    // Send HOLD_STREAM and verify floating <-> drawer toggle keeps conversation alive
    await ask(page, "HOLD_STREAM");
    await expect(widget.locator(".answer")).toHaveText("first");

    await widget.getByRole("button", { name: "切换为侧边栏停靠", exact: true }).click();
    await expect(widget.getByRole("separator", { name: "拖拽调整侧栏宽度" })).toBeVisible();
    await expect(widget.locator(".answer")).toHaveText("first");

    await widget.getByRole("button", { name: "切换为悬浮窗", exact: true }).click();
    await expect(widget.getByRole("separator", { name: "拖拽调整侧栏宽度" })).toHaveCount(0);
    await expect(widget.locator(".answer")).toHaveText("first");

    // Minimize back to FAB: restores focus, keeps SSE alive, shows active-run indicator
    await widget.getByRole("button", { name: "收起助手", exact: true }).click();
    await expect(widget).toBeHidden();
    await expect(fab).toBeVisible();
    await expect(fab).toBeFocused();
    await expect(fab).toHaveAttribute("data-active-runs", "1");
    await expect(fab.locator(".fab-badge-running")).toBeVisible();

    // Complete run in background while minimized
    await request.post("/model/release");
    await expect(fab).toHaveAttribute("data-active-runs", "0");
    await expect(fab.locator(".fab-badge-running")).toHaveCount(0);

    // Re-expand and verify completed answer is already rendered seamlessly
    await fab.click();
    await expect(widget).toBeVisible();
    await expect(widget.locator(".answer")).toHaveText("first second");
    await expect(widget.locator("article")).toContainText("已完成");

    // Host URL, title, and scroll position untouched
    await expect(page).toHaveURL(host + "?widget");
    await expect(page).toHaveTitle("Test host");
    expect(await page.evaluate(() => window.scrollY)).toBe(530);
  } finally {
    await request.post("/model/release");
  }
});

test("ChatWidget FAB surfaces pending-confirmation badge and resetChatIdentity clears overlays, badges and drafts", async ({ page }) => {
  await page.route("**/api/agent/app", r => r.fulfill({ json: {
    model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [],
  } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [] }));
  await page.route("**/api/agent/sessions/S_CFM", (route) =>
    route.fulfill({
      json: {
        session_id: "S_CFM",
        title: "待确认会话",
        updated_at: new Date().toISOString(),
        context_head_run_id: null,
        cursor: "S_CFM:1",
        active_run_id: "R_CFM",
        runs: [
          {
            session_id: "S_CFM",
            run_id: "R_CFM",
            input: "执行检修操作",
            answer: "请确认以下操作",
            status: "running",
            error: null,
            base_run_id: null,
            retry_of_run_id: null,
            original_run_id: "R_CFM",
            tools: [],
            pending_confirmation: {
              confirmation_id: "cfm_1",
              action: "提交工单",
              target: "设备 A08",
              parameters: { priority: "P1" },
              impact: "暂停派工",
              requested_at: new Date().toISOString(),
              expires_at: new Date(Date.now() + 60_000).toISOString(),
            },
            confirmations: [],
          },
        ],
      },
    }),
  );
  await page.route("**/api/agent/sessions/S_CFM/events?*", (route) =>
    route.fulfill({
      headers: { "Content-Type": "text/event-stream" },
      body: ": heartbeat\n\n",
    }),
  );

  await page.goto(host + "?widget&sid=S_CFM");
  const fab = page.locator(".ag-launcher-fab");
  await expect(fab).toBeVisible();
  await expect(fab).toHaveAttribute("data-pending-confirmations", "0");
  await fab.click();
  await expect(page.getByRole("region", { name: "操作确认" })).toBeVisible();
  await button(page, "收起助手").click();
  await expect(fab).toHaveAttribute("data-pending-confirmations", "1");
  await expect(fab.locator(".fab-badge-confirm")).toHaveText("1");

  // Open widget, open history overlay, type a draft, then trigger resetChatIdentity via Switch
  await fab.click();
  const widget = page.getByRole("complementary", { name: "对话助手" });
  await widget.getByRole("textbox", { name: "本轮问题" }).fill("unsent draft");
  await widget.getByRole("button", { name: "历史记录", exact: true }).click();
  await expect(widget.getByRole("region", { name: "历史记录" })).toBeVisible();

  await button(page, "Switch").click();
  await expect(widget.getByRole("region", { name: "历史记录" })).toHaveCount(0);
  await expect(widget.locator("article")).toHaveCount(0);
  await widget.getByRole("button", { name: "收起助手", exact: true }).click();
  await expect(fab).toHaveAttribute("data-pending-confirmations", "0");
  await expect(fab).toHaveAttribute("data-active-runs", "0");
  await expect(fab.locator(".fab-badge")).toHaveCount(0);
  await page.context().clearCookies();
});

test("a single session continues seamlessly across HTTP API, ChatWidget, ChatDrawer, ChatPanel, and standalone ChatPage", async ({ page, request }) => {
  const created = await request.post("/api/agent/runs", { data: { input: "from api" } });
  const { session_id: sid } = await created.json();

  // Continue in ChatWidget
  await page.goto(host + "?widget&sid=" + sid);
  await page.locator(".ag-launcher-fab").click();
  await expect(page.locator(".answer").first()).toHaveText("received from api");
  await ask(page, "from widget");
  await expect(page.locator(".answer").last()).toHaveText("received from widget");
  await expect(page.locator("article").last()).toContainText("已完成");

  // Continue in ChatDrawer
  await page.goto(host + "?drawer&sid=" + sid);
  await button(page, "Open").click();
  await expect(page.locator("article")).toHaveCount(2);
  await ask(page, "from drawer");
  await expect(page.locator(".answer").last()).toHaveText("received from drawer");
  await expect(page.locator("article").last()).toContainText("已完成");

  // Continue in ChatPanel
  await page.goto(host + "?panel&sid=" + sid);
  await expect(page.locator("article")).toHaveCount(3);
  await ask(page, "from panel");
  await expect(page.locator(".answer").last()).toHaveText("received from panel");
  await expect(page.locator("article").last()).toContainText("已完成");

  // Continue in standalone ChatPage
  await page.goto("/chat/" + sid);
  await expect(page.locator("article")).toHaveCount(4);
  await expect(page.locator(".answer")).toHaveText([
    "received from api",
    "received from widget",
    "received from drawer",
    "received from panel",
  ]);
});

test("composer context toggle controls whether POST /runs carries host context and resets on key switch", async ({ page }) => {
  const bodies: Array<Record<string, unknown>> = [];
  await page.route("**/api/agent/runs", async (route) => {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    bodies.push(body);
    // Strip context before forwarding because browser_service uses default ContextPolicy(None).
    const forwarded = { ...body };
    delete forwarded.context;
    const response = await route.fetch({ postData: JSON.stringify(forwarded) });
    await route.fulfill({ response });
  });

  await page.goto(host + "?panel&context=1");
  const toggle = page.getByRole("button", { name: /携带页面|不携带页面对象/ });
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(toggle).toContainText("携带页面：设备 A");

  // Send with context enabled -> POST /runs carries context
  await ask(page, "first with context");
  await expect(page.locator(".answer").last()).toHaveText("received first with context");
  await expect(page.locator("article").last()).toContainText("已完成");
  expect(bodies[0]).toMatchObject({ input: "first with context", context: { device_id: "A" } });

  // Toggle off -> POST /runs omits context
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await expect(toggle).toContainText("不携带页面对象");
  await ask(page, "second without context");
  await expect(page.locator(".answer").last()).toHaveText("received second without context");
  await expect(page.locator("article").last()).toContainText("已完成");
  expect(bodies[1].input).toBe("second without context");
  expect("context" in bodies[1]).toBe(false);

  // Switch binding key to B -> isolates session and resets toggle to enabled
  await button(page, "B").click();
  await expect(page.locator("article")).toHaveCount(0);
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(toggle).toContainText("携带页面：设备 B");
  await ask(page, "b turn");
  await expect(page.locator(".answer").last()).toHaveText("received b turn");
  expect(bodies[2]).toMatchObject({ input: "b turn", context: { device_id: "B" } });

  // Switch back to A -> restores A's session and resets toggle to enabled
  await button(page, "A").click();
  await expect(page.locator("article")).toHaveCount(2);
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(toggle).toContainText("携带页面：设备 A");
});

test("embedded entries inherit host light/dark theme and --app-color-* tokens and respect explicit ChatProvider theme override", async ({ page }) => {
  // Default inherit: follows host data-theme="dark" and --app-color-brand
  await page.goto(host + "?panel&hostTheme=dark&hostBrand=%230d946b");
  const panel = page.locator(".agent-chat-root.chat-panel");
  await expect(panel).toHaveAttribute("data-ag-theme", "dark");
  await expect(panel.locator(".primary")).toHaveCSS("background-color", "rgb(13, 148, 107)");

  // Dynamic host theme change -> embedded panel reacts automatically
  await page.evaluate(() => {
    document.documentElement.setAttribute("data-theme", "light");
    document.querySelectorAll("[data-theme]").forEach((el) => el.setAttribute("data-theme", "light"));
  });
  await expect(panel).toHaveAttribute("data-ag-theme", "light");

  // Host .dark class -> embedded panel follows dark
  await page.evaluate(() => {
    document.documentElement.removeAttribute("data-theme");
    document.querySelectorAll("[data-theme]").forEach((el) => el.removeAttribute("data-theme"));
    document.documentElement.classList.add("dark");
  });
  await expect(panel).toHaveAttribute("data-ag-theme", "dark");

  // Explicit ChatProvider theme="light" overrides dark host
  await page.goto(host + "?panel&hostTheme=dark&theme=light");
  await expect(page.locator(".agent-chat-root.chat-panel")).toHaveAttribute("data-ag-theme", "light");

  // Explicit ChatProvider theme="dark" overrides light host on ChatWidget too
  await page.goto(host + "?widget&theme=dark");
  await expect(page.locator(".ag-launcher-fab")).toHaveAttribute("data-ag-theme", "dark");
});

test("UI08 embedded narrow widget & drawer keep host interactive during ConfirmCard and sync ChatWidget FAB badge", async ({ page, request }) => {
  await request.post("/model/work-orders/reset");
  try {
    // 1. ChatWidget floating window: inline ConfirmCard never blocks host buttons and FAB badge tracks pending state.
    await page.goto(host + "?widget&open=1");
    await positionHost(page);
    const widget = page.getByRole("complementary", { name: "对话助手" });
    await widget.getByRole("textbox", { name: "本轮问题" }).fill("CONFIRM_WIDGET_APPROVE");
    await widget.getByRole("button", { name: "发送", exact: true }).click();

    const card = widget.getByRole("region", { name: "操作确认" });
    await expect(card).toBeVisible();
    await expect(card).toContainText("提交设备检修工单");
    await expect(card.locator(".countdown-pill")).toContainText(/剩余 \d+s/);
    expect(await widget.locator(".chat-panel").evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);

    // Host page button beside floating widget remains clickable (no full-screen modal).
    await button(page, "Health").click();
    await expect(button(page, "Health ok")).toBeVisible();

    // Minimize widget to FAB -> badge immediately highlights 1 pending confirmation.
    await widget.getByRole("button", { name: "收起助手", exact: true }).click();
    const fab = page.locator(".ag-launcher-fab");
    await expect(fab).toBeVisible();
    await expect(fab).toHaveAttribute("data-pending-confirmations", "1");
    await expect(fab.locator(".fab-badge-confirm")).toHaveText("1");

    // Reopen widget, approve -> resolves and clears FAB badge upon minimize.
    await fab.click();
    await expect(card).toBeVisible();
    await card.getByRole("button", { name: "同意" }).click();
    await expect(widget.locator("article").first()).toContainText("已完成");
    await expect(widget.locator(".confirm-resolved-bar")).toContainText("已同意");
    await expect(widget.locator(".confirm-resolved-bar")).toContainText("业务已完成");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(1);

    await widget.getByRole("button", { name: "收起助手", exact: true }).click();
    await expect(fab).toHaveAttribute("data-pending-confirmations", "0");
    await expect(fab.locator(".fab-badge-confirm")).toHaveCount(0);

    // 2. Narrow ChatDrawer: host remains clickable during ConfirmCard; reject continues with read-only advice.
    await page.goto(host + "?drawer");
    await positionHost(page);
    await button(page, "Open").click();
    const drawer = page.getByRole("complementary", { name: "对话助手" });
    await drawer.getByRole("textbox", { name: "本轮问题" }).fill("CONFIRM_DRAWER_REJECT");
    await drawer.getByRole("button", { name: "发送", exact: true }).click();

    const drawerCard = drawer.getByRole("region", { name: "操作确认" });
    await expect(drawerCard).toBeVisible();
    await button(page, "Health").click();
    await expect(button(page, "Health ok")).toBeVisible();
    await drawerCard.getByRole("button", { name: "拒绝" }).click();
    await expect(drawer.locator("article").first()).toContainText("已完成");
    await expect(drawer.locator(".confirm-resolved-bar")).toContainText("已拒绝");
    await expect(drawer.locator(".confirm-resolved-bar")).toContainText("未发出");
    await expect(drawer.locator(".answer").first()).toContainText("只读排查建议");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(1);
  } finally {
    await request.post("/model/work-orders/reset");
  }
});

for (const auth of ["cookie", "bearer"] as const) {
  test(`UI09 ${auth} regression: resetChatIdentity, access.closed during pending confirmation, 403 object_denied, visibility re-verify, and zero audit/token leaks`, async ({ page, request }) => {
    await request.post("/model/work-orders/reset");
    const publicPayloads: string[] = [];
    page.on("response", async (res) => {
      if (res.url().includes("/api/agent/") && !res.url().includes("/events")) {
        try {
          publicPayloads.push(await res.text());
        } catch {
          // ignore non-text responses
        }
      }
    });

    try {
      if (auth === "cookie") {
        await page.addInitScript(() => {
          document.cookie = "session=web-alice; Path=/";
        });
      }

      // 1. resetChatIdentity() clears active ConfirmCard, draft, history overlay, and FAB badge.
      await page.goto(host + `?widget&open=1&auth=${auth}`);
      const widget = page.getByRole("complementary", { name: "对话助手" });
      await widget.getByRole("textbox", { name: "本轮问题" }).fill("CONFIRM_RESET_LIVE");
      await widget.getByRole("button", { name: "发送", exact: true }).click();
      await expect(widget.getByRole("region", { name: "操作确认" })).toBeVisible();

      // Open history overlay and verify FAB badge before identity reset.
      await widget.getByRole("button", { name: "收起助手", exact: true }).click();
      const fab = page.locator(".ag-launcher-fab");
      await expect(fab).toHaveAttribute("data-pending-confirmations", "1");
      await fab.click();
      await widget.getByRole("button", { name: "历史记录", exact: true }).click();
      await expect(widget.getByRole("region", { name: "历史记录" })).toBeVisible();

      await button(page, "Switch").click();
      await expect(widget.getByRole("region", { name: "历史记录" })).toHaveCount(0);
      await expect(widget.getByRole("region", { name: "操作确认" })).toHaveCount(0);
      await expect(widget.locator("article")).toHaveCount(0);
      await expect(widget.getByRole("alert")).toContainText("身份已变更");
      await widget.getByRole("button", { name: "收起助手", exact: true }).click();
      await expect(fab).toHaveAttribute("data-pending-confirmations", "0");
      await expect(fab.locator(".fab-badge")).toHaveCount(0);

      // Cleanly restore alice session for access.closed + object_denied + visibility checks.
      if (auth === "cookie") {
        await page.context().clearCookies();
      }
      await page.goto(host + `?widget&open=1&auth=${auth}`);
      await widget.getByRole("textbox", { name: "本轮问题" }).fill("CONFIRM_REVOKE_LIVE");
      await widget.getByRole("button", { name: "发送", exact: true }).click();
      await expect(widget.getByRole("region", { name: "操作确认" })).toBeVisible();

      // 2. access.closed during active pending confirmation immediately stops SSE & shows ChatAccess, restoring cleanly when access returns.
      expect((await request.post("/model/admission/deny")).ok()).toBeTruthy();
      await expect(widget.getByRole("region", { name: "操作确认" })).toHaveCount(0);
      await expect(widget.getByRole("alert")).toContainText("无权");
      await expect(widget.getByRole("button", { name: "重新打开助手" })).toBeVisible();

      expect((await request.post("/model/admission/allow")).ok()).toBeTruthy();
      await widget.getByRole("button", { name: "重新打开助手" }).click();
      await expect(widget.getByRole("textbox", { name: "本轮问题" })).toBeVisible();

      // Create an active conversation turn, then verify 403 object_denied preserves session.
      await widget.getByRole("textbox", { name: "本轮问题" }).fill("keep session alive");
      await widget.getByRole("button", { name: "发送", exact: true }).click();
      await expect(widget.locator(".answer").last()).toHaveText("received keep session alive");
      await expect(widget.locator("article").last()).toContainText("已完成");

      let deniedOnce = false;
      await page.route("**/api/agent/runs", async (route) => {
        if (!deniedOnce && route.request().method() === "POST") {
          deniedOnce = true;
          return route.fulfill({
            status: 403,
            json: { code: "object_denied", detail: "无权访问该业务对象。" },
          });
        }
        await route.continue();
      });
      await widget.getByRole("textbox", { name: "本轮问题" }).fill("forbidden object");
      await widget.getByRole("button", { name: "发送", exact: true }).click();
      await expect(widget.getByRole("alert")).toContainText("无权访问该业务对象");
      await expect(widget.locator(".answer").last()).toHaveText("received keep session alive");

      // 3. Returning to tab visibility re-verifies GET /app before resuming.
      const appCheck = page.waitForRequest((req) => req.url().endsWith("/api/agent/app"));
      await page.evaluate(() => {
        Object.defineProperty(document, "hidden", { value: true, configurable: true });
        document.dispatchEvent(new Event("visibilitychange"));
        Object.defineProperty(document, "hidden", { value: false, configurable: true });
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await appCheck;

      // 4. Confidentiality boundary: zero token/audit/budget leaks in DOM and public HTTP responses.
      const domText = await page.locator("body").innerText();
      const combined = [domText, ...publicPayloads].join("\n");
      for (const forbidden of [
        "input_tokens",
        "output_tokens",
        "token_limit",
        "model_calls",
        "usage_state",
        "budget_exceeded",
        "internal_reason",
        "owner_id",
        "upstream_state",
        "binding_digest",
        "decider_id",
      ]) {
        expect(combined).not.toContain(forbidden);
      }
    } finally {
      await request.post("/model/admission/allow");
      await request.post("/model/work-orders/reset");
      await page.context().clearCookies();
    }
  });
}

test("UI06 embedded: useChatBinding({ outputType }) pre-selects format alongside context pill, allows override, and renders pure structured card without overflow", async ({
  page,
}) => {
  const bodies: Record<string, unknown>[] = [];
  await page.route("**/api/agent/runs", async (route) => {
    if (route.request().method() === "POST") {
      const data = route.request().postDataJSON() as Record<string, unknown>;
      bodies.push(data);
      const { context: _ctx, ...rest } = data;
      await route.continue({ postData: JSON.stringify(rest) });
      return;
    }
    await route.continue();
  });

  await page.goto(host + "?outputType=risk_analysis&context=1");
  await positionHost(page);

  const panel = page.locator(".chat-panel");
  const formatBtn = panel.getByRole("button", { name: /回答格式/ });
  const ctxBtn = panel.getByRole("button", { name: /携带页面：设备 A/ });
  await expect(formatBtn).toBeVisible();
  await expect(formatBtn).toContainText("risk_analysis");
  await expect(ctxBtn).toBeVisible();

  // No horizontal overflow even in 340px panel with both pills present
  const noOverflowBefore = await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1);
  expect(noOverflowBefore).toBe(true);

  // Send PURE_STRUCTURED directly with preset outputType -> renders StructuredCard cleanly in embedded panel
  await ask(page, "PURE_STRUCTURED");
  const turn1 = panel.locator("article").first();
  await expect(turn1).toContainText("已完成");
  await expect(turn1.locator(".answer")).toHaveCount(0);
  await expect(turn1.locator(".struct-card")).toBeVisible();
  await expect(turn1.locator(".struct-card")).toContainText("high");
  expect(bodies[0]).toMatchObject({
    input: "PURE_STRUCTURED",
    output_type: "risk_analysis",
    context: { device_id: "A" },
  });
  const noOverflowAfter = await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1);
  expect(noOverflowAfter).toBe(true);

  // User manually switches to 普通回答 before sending -> plain text run without StructuredCard
  await formatBtn.click();
  await page.getByRole("listbox", { name: "选择回答格式" }).getByRole("option", { name: /普通回答/ }).click();
  await expect(formatBtn).toContainText("普通回答");
  await ask(page, "plain embedded follow-up");
  const turn2 = panel.locator("article").nth(1);
  await expect(turn2).toContainText("已完成");
  await expect(turn2.locator(".answer")).toHaveText("received plain embedded follow-up");
  await expect(turn2.locator(".struct-card")).toHaveCount(0);
  expect("output_type" in bodies[1]).toBe(false);

  // Switching host binding key (A -> B) resets selection back to host preset risk_analysis
  await button(page, "B").click();
  await expect(formatBtn).toContainText("risk_analysis");
  await expect(panel.getByRole("button", { name: /携带页面：设备 B/ })).toBeVisible();
});

test("ChatDrawer pauses SSE while closed, keeps unsent draft, refreshes on reopen, and inherits host dark theme", async ({
  page,
  request,
}) => {
  try {
    await page.goto(host + "?drawer&hostTheme=dark&hostBrand=%230d946b");
    await positionHost(page);

    const drawer = page.getByRole("complementary", { name: "对话助手" });
    await expect(drawer).toBeHidden();

    await button(page, "Open").click();
    await expect(drawer).toBeVisible();
    await expect(drawer).toHaveAttribute("data-ag-theme", "dark");
    await expect(drawer.locator(".agent-chat-root.chat-panel")).toHaveAttribute("data-ag-theme", "dark");
    await expect(drawer.locator(".primary")).toHaveCSS("background-color", "rgb(13, 148, 107)");

    // Unsent draft survives closing and reopening ChatDrawer while trigger focus is restored.
    const textbox = drawer.getByRole("textbox", { name: "本轮问题" });
    await textbox.fill("drawer keep-alive draft");
    await drawer.getByRole("button", { name: "收起助手", exact: true }).click();
    await expect(drawer).toBeHidden();
    await expect(button(page, "Open")).toBeFocused();

    await button(page, "Open").click();
    await expect(drawer).toBeVisible();
    await expect(textbox).toHaveValue("drawer keep-alive draft");

    // Closing ChatDrawer pauses SSE while the backend finishes the run, then reopening refreshes the completed answer.
    await ask(page, "HOLD_STREAM");
    await expect(drawer.locator(".answer")).toHaveText("first");
    await drawer.getByRole("button", { name: "收起助手", exact: true }).click();
    await expect(drawer).toBeHidden();

    await request.post("/model/release");
    await button(page, "Open").click();
    await expect(drawer.locator(".answer")).toHaveText("first second");
    await expect(drawer.locator("article")).toContainText("已完成");

    // Verify ChatWidget FAB gradient renders outside .agent-chat-root with --ag-brand-2 defined.
    await page.goto(host + "?widget");
    const fab = page.locator(".ag-launcher-fab");
    await expect(fab).toBeVisible();
    const bgImage = await fab.evaluate((el) => getComputedStyle(el).backgroundImage);
    expect(bgImage).toContain("linear-gradient");
  } finally {
    await request.post("/model/release");
  }
});
