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
  await expect(page.getByRole("button", { name: "运行详情" })).toHaveCount(0);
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
  const trigger = page.locator("article .step-trace .step-trigger");
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  await expect(trigger.locator(".shimmer-text")).toContainText("lookup");
  const liveTools = page.locator("article .step-trace .tool-item");
  await expect(liveTools.filter({ hasText: "JADE" })).toContainText("成功");
  await expect(liveTools.filter({ hasText: "执行中" })).toContainText("lookup");
  // Ordinary user view never exposes internal call/run IDs.
  await expect(page.locator("article .step-trace")).not.toContainText("amber");
  await expect(page.locator("article .step-trace")).not.toContainText("jade");
  await page.reload();
  expect((await request.post("/model/release")).ok()).toBeTruthy();
  await completed(page, "tools finished");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await expect(trigger).toContainText("已执行 2 项步骤");
  await trigger.click();
  const tools = page.locator("article .step-trace .tool-item");
  await expect(tools).toHaveCount(2);
  for (const output of ["AMBER", "JADE"]) {
    const tool = tools.filter({ hasText: output });
    await expect(tool.locator(".tool-name")).toHaveText("lookup");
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

test("ordinary chat omits engineering IDs and StepTrace displays all five output_status states and ToolRenderer error boundary", async ({ page, request }) => {
  await page.goto("/");
  await ask(page, "plain hello");
  await completed(page, "received plain hello");
  const plainTurn = page.locator("article").first();
  await expect(plainTurn.locator(".step-trace")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "运行详情" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "调试信息" })).toHaveCount(0);

  await ask(page, "OUTPUT_STATUS_MATRIX");
  await completed(page, "output status matrix verified");
  const sid = new URL(page.url()).pathname.split("/").at(-1)!;
  const snap = await (await request.get("/api/agent/sessions/" + sid)).json();
  const matrixRun = snap.runs[1];
  const ordinaryText = await page.locator("body").innerText();
  expect(ordinaryText).not.toContain(sid);
  expect(ordinaryText).not.toContain(matrixRun.run_id);
  for (const t of matrixRun.tools) {
    expect(ordinaryText).not.toContain(t.tool_call_id);
    if (t.invocation_id) expect(ordinaryText).not.toContain(t.invocation_id);
  }

  const matrixTurn = page.locator("article").nth(1);
  const trigger = matrixTurn.locator(".step-trace .step-trigger");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await expect(trigger).toContainText("已执行 9 项步骤");
  await expect(trigger).toContainText("含失败步骤");

  await trigger.click();
  const items = matrixTurn.locator(".step-trace .tool-item");
  await expect(items).toHaveCount(9);

  // available + custom ToolRenderer
  await expect(items.nth(0).getByTestId("custom-tool-ok")).toHaveText("Custom probe (available)");
  // available + throwing ToolRenderer falls back cleanly to <pre>
  await expect(items.nth(1).locator("pre")).toHaveText("CUSTOM_THROW");
  // available empty [] and {} explicitly displayed as valid empty results
  await expect(items.nth(2)).toContainText("有效空结果");
  await expect(items.nth(2).locator("pre")).toHaveText("[]");
  await expect(items.nth(3)).toContainText("有效空结果");
  await expect(items.nth(3).locator("pre")).toHaveText("{}");
  // truncated displays fixed notice + truncated content (24 chars)
  await expect(items.nth(4)).toContainText("内容已截断，仅展示部分公开结果");
  await expect(items.nth(4).locator("pre")).toHaveText("PUBLIC_HEAD_1234567890_T");
  // too_large never invokes ToolRenderer
  await expect(items.nth(5)).toContainText("结果数据量过大，未在对话中展示");
  // failed call with no public output shows execution status only (never hidden/empty-set)
  await expect(items.nth(6)).toContainText("失败");
  await expect(items.nth(6)).not.toContainText("结果已按业务规则隐藏");
  await expect(items.nth(6)).not.toContainText("有效空结果");
  await expect(items.nth(6)).not.toContainText("private probe failure detail");
  // hidden never leaks raw value or invokes ToolRenderer
  await expect(items.nth(7)).toContainText("结果已按业务规则隐藏");
  await expect(items.nth(7)).not.toContainText("SECRET_INTERNAL_PAYLOAD");
  // conversion_failed never leaks private error detail or invokes ToolRenderer
  await expect(items.nth(8)).toContainText("公开结果转换失败，无法展示");
  await expect(items.nth(8)).not.toContainText("RAW_BROKEN_VALUE");
  await expect(items.nth(8)).not.toContainText("private conversion error detail");
  await expect(matrixTurn.locator(".step-trace")).not.toContainText("SHOULD_NEVER_RENDER");
});

test("debug mode exposes copyable IDs while budget-exceeded runs preserve output with zero token/audit leakage", async ({ browser, request }) => {
  const context = await browser.newContext({ permissions: ["clipboard-read", "clipboard-write"] });
  try {
    const page = await context.newPage();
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

    await page.goto("/?debug=1");
    await ask(page, "BUDGET_EXCEEDED");
    const turn = page.locator("article").first();
    await expect(turn.getByRole("alert")).toContainText("本次任务已达到执行限制，请缩小问题范围后重试。");
    await expect(turn.locator(".answer")).toHaveText("已保存的部分排查结论");

    // Completed public tool step before budget exhaustion is preserved.
    const stepTrigger = turn.locator(".step-trace .step-trigger");
    await expect(stepTrigger).toHaveAttribute("aria-expanded", "false");
    await stepTrigger.click();
    await expect(turn.locator(".step-trace .tool-item").first()).toContainText("JADE");

    // Retry lineage also inspectable in debug popover.
    const firstId = await turn.getAttribute("id");
    const sid = new URL(page.url()).pathname.split("/").at(-1)!;
    const dbgBtn = turn.getByRole("button", { name: "调试信息" });
    await expect(dbgBtn).toBeVisible();
    await dbgBtn.click();

    const dialog = page.getByRole("dialog", { name: "调试信息" });
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText(firstId!);
    await expect(dialog).toContainText(sid);
    await expect(dialog).toContainText("failed");
    await expect(dialog).toContainText("budget_first");

    await dialog.getByRole("button", { name: "复制 run_id" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(firstId!);
    await dialog.getByRole("button", { name: "复制 session_id" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(sid);

    // Scan BOTH debug UI text and all public HTTP responses (including direct run/session JSON) for confidentiality leaks.
    const runJson = await (await request.get("/api/agent/runs/" + firstId)).text();
    const sessionJson = await (await request.get("/api/agent/sessions/" + sid)).text();
    const debugText = await page.locator("body").innerText();
    const combined = [debugText, runJson, sessionJson, ...publicPayloads].join("\n");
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
    ]) {
      expect(combined).not.toContain(forbidden);
    }

    // Re-open the same session WITHOUT ?debug=1 -> debug button gone and ordinary DOM has zero IDs/tokens.
    await page.goto("/chat/" + sid);
    await expect(page.getByRole("button", { name: "调试信息" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "运行详情" })).toHaveCount(0);
    const normalText = await page.locator("body").innerText();
    expect(normalText).not.toContain(firstId!);
    expect(normalText).not.toContain(sid);
    expect(normalText).not.toContain("budget_first");
    expect(normalText).not.toContain("token_limit");
  } finally {
    await context.close();
  }
});

test("UI07 E2E: strict-grounding waiting state, verified citations, live original auth, and single-doc 403/404/503 isolation", async ({
  page,
  context,
  request,
}) => {
  await page.setViewportSize({ width: 1280, height: 760 });
  const originalUrls: string[] = [];
  page.on("request", (req) => {
    if (req.url().includes("/citations/") && req.url().endsWith("/original")) {
      originalUrls.push(req.url());
    }
  });

  try {
    // 1. Strict grounding hold (STRICT_HOLD): shows waiting indicator before release, never leaks unverified prefix.
    await page.goto("/");
    await ask(page, "STRICT_HOLD");
    expect((await request.get("/model/strict/held")).status()).toBe(200);
    const strictTurn = page.locator("article").first();
    await expect(strictTurn.locator(".waiting-box")).toBeVisible();
    await expect(strictTurn.locator(".answer")).toHaveCount(0);

    await request.post("/model/strict/release");
    await expect(strictTurn).toContainText("已完成");
    await expect(strictTurn.locator(".waiting-box")).toHaveCount(0);
    await expect(strictTurn.locator(".answer")).toContainText("强制依据核验结论");
    await expect(strictTurn.locator(".cite-badge")).toHaveCount(1);
    await expect(strictTurn.getByRole("button", { name: "已参考 1 份资料" })).toBeVisible();

    // 2. Full citation showcase (CITE_DEMO): verified badges [1..4], code [0]/[1] untouched, hover & sources panel, zero prefetch.
    await ask(page, "CITE_DEMO");
    const citeTurn = page.locator("article").nth(1);
    await expect(citeTurn).toContainText("已完成");
    await expect(citeTurn.locator(".cite-badge")).toHaveCount(4);
    await expect(citeTurn.locator("code .cite-badge")).toHaveCount(0);
    await expect(citeTurn.locator("code.inline").nth(0)).toHaveText("arr[0]");
    await expect(citeTurn.locator("code.inline").nth(1)).toHaveText("items[1]");

    // Hover badge [1] -> preview card with doc title, library, formatted page location, open button.
    await citeTurn.locator(".cite-badge").nth(0).hover();
    const preview1 = page.getByRole("dialog", { name: /引用 1/ });
    await expect(preview1).toBeVisible();
    await expect(preview1).toContainText("A08 设备维护规程");
    await expect(preview1).toContainText("safety");
    await expect(preview1).toContainText("第 18 页");
    await page.keyboard.press("Escape");
    await expect(preview1).toHaveCount(0);

    // Open side sources panel via summary pill.
    await citeTurn.getByRole("button", { name: "已参考 4 份资料" }).click();
    const panel = page.getByRole("complementary", { name: "参考资料" });
    await expect(panel).toBeVisible();
    await expect(panel).toContainText("A08 设备维护规程");
    await expect(panel).toContainText("内部巡检细则");
    await expect(panel).toContainText("离线归档说明");
    await expect(panel).toContainText("外部工艺标准");
    await expect(panel).toContainText("第 18 页");
    await expect(panel).toContainText("第 3 节");
    await expect(panel).toContainText("第 5 段");
    await expect(panel).toContainText("参数表 第 2-4 行");

    // Zero /original requests during render, hover, and panel open.
    expect(originalUrls).toHaveLength(0);

    // 3. Click [1] "打开原文" twice -> two fresh live requests, both open new tabs to real /mock-docs/doc-manual.
    const open1 = panel.locator(".source-card").nth(0).getByRole("button", { name: "打开原文" });
    const [tab1] = await Promise.all([context.waitForEvent("page"), open1.click()]);
    await tab1.waitForLoadState("domcontentloaded");
    await expect(tab1.locator("h1")).toContainText("原文文档：doc-manual");
    await tab1.close();

    const [tab2] = await Promise.all([context.waitForEvent("page"), open1.click()]);
    await tab2.waitForLoadState("domcontentloaded");
    await expect(tab2.locator("h1")).toContainText("原文文档：doc-manual");
    await tab2.close();
    expect(originalUrls.filter((u) => u.endsWith("/citations/1/original"))).toHaveLength(2);

    // 4. Single-doc 403 (doc-restricted), 404 (doc-unconfigured), and 503 (doc-error):
    // each shows local error Toast while keeping session, SSE, and public citations intact!
    const open2 = panel.locator(".source-card").nth(1).getByRole("button", { name: "打开原文" });
    const open3 = panel.locator(".source-card").nth(2).getByRole("button", { name: "打开原文" });
    const open4 = panel.locator(".source-card").nth(3).getByRole("button", { name: "打开原文" });

    await open2.click();
    await expect(page.locator(".ag-toast-error")).toContainText("权限");
    await expect(citeTurn).toBeVisible();
    await expect(panel).toContainText("内部巡检细则");

    await open3.click();
    await expect(page.locator(".ag-toast-error")).toContainText("原文");
    await expect(citeTurn).toBeVisible();

    await open4.click();
    await expect(page.locator(".ag-toast-error")).toContainText("核验");
    await expect(citeTurn).toBeVisible();

    // Re-check session still works normally (follow-up message succeeds) and reload preserves citations snapshot!
    await ask(page, "继续追问验证会话保活");
    await expect(page.locator("article").nth(2)).toContainText("received 继续追问验证会话保活");
    await page.reload();
    await expect(page.locator("article").nth(1).locator(".cite-badge")).toHaveCount(4);
    await expect(page.locator("article").nth(1).getByRole("button", { name: "已参考 4 份资料" })).toBeVisible();

    // 5. Contrast: global assistant admission revoked -> clicking [2] (403) verifies /app and closes assistant!
    await page.locator("article").nth(1).getByRole("button", { name: "已参考 4 份资料" }).click();
    const reopenedPanel = page.getByRole("complementary", { name: "参考资料" });
    await request.post("/model/admission/deny");
    await reopenedPanel.locator(".source-card").nth(1).getByRole("button", { name: "打开原文" }).click();
    await expect(page.getByRole("button", { name: "重新打开助手" })).toBeVisible();
  } finally {
    await request.post("/model/admission/allow");
    await request.post("/model/citation-rule/doc-restricted/deny");
  }
});

test("UI08 standalone confirmation lifecycle: approve once, reject + read-only advice + retry fresh confirm, unknown, expire, and stop-before-dispatch", async ({ page, request }) => {
  await request.post("/model/work-orders/reset");
  try {
    // 1. Approve executes downstream write exactly once + receipt summary + reload never reactivates.
    await page.goto("/");
    await ask(page, "CONFIRM_APPROVE");
    const card = page.getByRole("region", { name: "操作确认" });
    await expect(card).toBeVisible();
    await expect(card).toContainText("提交设备检修工单");
    await expect(card).toContainText("加工中心 A08");
    await expect(card).toContainText("临时挂起该设备派工");
    await expect(card.locator(".countdown-pill")).toContainText(/剩余 \d+s/);
    // Parameters container is internally scrollable when JSON exceeds max-height.
    const paramsScrollable = await card.locator(".confirm-params").evaluate((el) => el.scrollHeight > el.clientHeight);
    expect(paramsScrollable).toBe(true);

    const approveBtn = card.getByRole("button", { name: "同意" });
    await approveBtn.click();
    await expect(card).toHaveCount(0);
    const firstTurn = page.locator("article").first();
    await expect(firstTurn).toContainText("已完成");
    await expect(firstTurn.locator(".answer")).toContainText("工单已成功创建并派发");
    await expect(firstTurn.locator(".confirm-resolved-bar")).toContainText("已同意");
    await expect(firstTurn.locator(".confirm-resolved-bar")).toContainText("业务已完成");
    await expect(firstTurn.locator(".confirm-resolved-bar")).toContainText("MES 已受理工单 #WO-2026-0001");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(1);

    // Reloading session never reactivates resolved confirmation.
    await page.reload();
    await expect(page.getByRole("region", { name: "操作确认" })).toHaveCount(0);
    await expect(page.locator("article").first().locator(".confirm-resolved-bar")).toContainText("业务已完成");

    // 2. Reject collapses to 已拒绝 + 未发出 with 0 writes and streams read-only advice; retry issues fresh confirmation.
    await ask(page, "CONFIRM_REJECT");
    await expect(card).toBeVisible();
    await card.getByRole("button", { name: "拒绝" }).click();
    const secondTurn = page.locator("article").nth(1);
    await expect(secondTurn).toContainText("已完成");
    await expect(secondTurn.locator(".confirm-resolved-bar")).toContainText("已拒绝");
    await expect(secondTurn.locator(".confirm-resolved-bar")).toContainText("未发出");
    await expect(secondTurn.locator(".answer")).toContainText("只读排查建议");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(1);

    // Retry rejected turn -> must issue a brand new confirmation request requiring a fresh decision.
    await secondTurn.getByRole("button", { name: "重新生成" }).click();
    await expect(card).toBeVisible();
    await card.getByRole("button", { name: "同意" }).click();
    await expect(secondTurn).toContainText("已完成");
    await expect(secondTurn.locator(".confirm-resolved-bar")).toContainText("已同意");
    await expect(secondTurn.locator(".confirm-resolved-bar")).toContainText("业务已完成");
    await expect(secondTurn.locator(".confirm-resolved-bar")).toContainText("MES 已受理工单 #WO-2026-0002");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(2);

    // 3. Unknown execution outcome clearly prompts verification without resubmission.
    await ask(page, "CONFIRM_UNKNOWN");
    await expect(card).toBeVisible();
    await card.getByRole("button", { name: "同意" }).click();
    const thirdTurn = page.locator("article").nth(2);
    await expect(thirdTurn).toContainText("已完成");
    await expect(thirdTurn.locator(".confirm-resolved-bar")).toContainText("已同意");
    await expect(thirdTurn.locator(".confirm-resolved-bar")).toContainText("结果待核实，请勿重复提交");

    // 4. Short timeout expiry disables buttons with 0 writes and resolves to 确认超时 + 未发出.
    await request.post("/model/work-orders/reset");
    await request.post("/model/confirmation-timeout", { data: { seconds: 2 } });
    await page.getByRole("button", { name: "开启新对话" }).click();
    await ask(page, "CONFIRM_EXPIRE");
    await expect(card).toBeVisible();
    const expTurn = page.locator("article").first();
    await expect(expTurn).toContainText("已完成", { timeout: 10_000 });
    await expect(card).toHaveCount(0);
    await expect(expTurn.locator(".confirm-resolved-bar")).toContainText("确认超时");
    await expect(expTurn.locator(".confirm-resolved-bar")).toContainText("未发出");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(0);

    // 5. Stop-before-dispatch invalidates confirmation with 0 writes.
    await request.post("/model/confirmation-timeout", { data: { seconds: 120 } });
    await ask(page, "CONFIRM_STOP");
    await expect(card).toBeVisible();
    await page.getByRole("button", { name: "停止本轮" }).click();
    const stopTurn = page.locator("article").nth(1);
    await expect(stopTurn).toContainText("已停止");
    await expect(card).toHaveCount(0);
    await expect(stopTurn.locator(".confirm-resolved-bar")).toContainText("请求已失效");
    await expect(stopTurn.locator(".confirm-resolved-bar")).toContainText("未发出");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(0);
  } finally {
    await request.post("/model/work-orders/reset");
  }
});

test("UI08 two tabs on the same session handle 409 conflict with auto-sync + Toast and reconnect restores active confirmation", async ({ browser, request }) => {
  await request.post("/model/work-orders/reset");
  const context = await browser.newContext();
  try {
    const tab1 = await context.newPage();
    const tab2 = await context.newPage();

    await tab1.goto("/");
    await ask(tab1, "CONFIRM_TWO_TABS");
    const card1 = tab1.getByRole("region", { name: "操作确认" });
    await expect(card1).toBeVisible();
    const sessionUrl = tab1.url();

    // Open Tab 2 to the same session while pending -> reconnect restores active ConfirmCard.
    // Stall Tab 2's SSE stream after stream.ready so Tab 2 deterministically races and receives HTTP 409 when deciding second.
    await tab2.addInitScript(() => {
      const origFetch = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        const res = await origFetch(input, init);
        if (!String(input).includes("/events?")) return res;
        let stalled = false;
        let buf = "";
        const body = res.body!
          .pipeThrough(new TextDecoderStream())
          .pipeThrough(
            new TransformStream({
              transform(chunk, controller) {
                if (stalled) return;
                const frames = (buf + chunk).split("\n\n");
                buf = frames.pop()!;
                for (const frame of frames) {
                  controller.enqueue(frame + "\n\n");
                  if (frame.includes("event: stream.ready")) stalled = true;
                }
              },
            }),
          )
          .pipeThrough(new TextEncoderStream());
        return new Response(body, { headers: res.headers });
      };
    });
    await tab2.goto(sessionUrl);
    const card2 = tab2.getByRole("region", { name: "操作确认" });
    await expect(card2).toBeVisible();

    // Reload Tab 1 once to verify standalone reload also restores active pending confirmation cleanly.
    await tab1.reload();
    await expect(card1).toBeVisible();

    // Tab 1 approves first -> executes write once and finishes.
    await card1.getByRole("button", { name: "同意" }).click();
    await expect(tab1.locator("article").first()).toContainText("已完成");
    await expect(tab1.locator(".confirm-resolved-bar")).toContainText("业务已完成");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(1);

    // Tab 2 still sees stale card and clicks 拒绝 -> receives HTTP 409 -> auto-syncs snapshot + shows Toast.
    const conflictResp = tab2.waitForResponse((r) => r.url().includes("/confirmations/") && r.status() === 409);
    await card2.getByRole("button", { name: "拒绝" }).click();
    await conflictResp;

    await expect(tab2.locator(".ag-toast")).toContainText("其他入口处理或已过期");
    await expect(card2).toHaveCount(0);
    await expect(tab2.locator(".confirm-resolved-bar")).toContainText("已同意");
    await expect(tab2.locator(".confirm-resolved-bar")).toContainText("业务已完成");
    await expect(tab2.locator(".confirm-resolved-bar")).toContainText("MES 已受理工单 #WO-2026-0001");
    expect((await (await request.get("/model/work-orders")).json()).count).toBe(1);
  } finally {
    await context.close();
    await request.post("/model/work-orders/reset");
  }
});

test("UI06 + UI07 E2E: output type selection, text+structured, PURE_STRUCTURED field citations, FAKE_JSON_FAIL guard, retired 409, and OutputRenderer fallback", async ({
  browser,
  request,
}) => {
  const context = await browser.newContext({ permissions: ["clipboard-read", "clipboard-write"] });
  try {
    const page = await context.newPage();
    await page.setViewportSize({ width: 1280, height: 760 });
    await page.goto("/");

    // 1. Format selector capsule discovers risk_analysis with description and switches from 普通回答.
    const formatBtn = page.getByRole("button", { name: /回答格式/ });
    await expect(formatBtn).toBeVisible();
    await expect(formatBtn).toContainText("普通回答");
    await formatBtn.click();
    const listbox = page.getByRole("listbox", { name: "选择回答格式" });
    await expect(listbox).toContainText("risk_analysis");
    await expect(listbox).toContainText("设备风险评估");
    await listbox.getByRole("option", { name: /risk_analysis/ }).click();
    await expect(formatBtn).toContainText("risk_analysis");

    // 2. Text + structured output run
    await ask(page, "TEXT_AND_STRUCTURED");
    const turn1 = page.locator("article").nth(0);
    await expect(turn1).toContainText("已完成");
    await expect(turn1.locator(".answer")).toContainText("已完成设备 A08 风险初评");
    await expect(turn1.locator(".struct-card")).toBeVisible();
    await expect(turn1.locator(".struct-card")).toContainText("medium");

    // 3. PURE_STRUCTURED (answer === "") + nested objects/arrays/empty {}/[]/booleans + real field-level citations & /original auth
    await ask(page, "PURE_STRUCTURED");
    const turn2 = page.locator("article").nth(1);
    await expect(turn2).toContainText("已完成");
    await expect(turn2.locator(".answer")).toHaveCount(0);
    const pureCard = turn2.locator(".struct-card");
    await expect(pureCard).toBeVisible();
    await expect(pureCard).toContainText("high");
    await expect(pureCard).toContainText("true");
    await expect(pureCard).toContainText("false");
    await expect(pureCard).toContainText("{}");
    await expect(pureCard).toContainText("[]");
    await expect(pureCard).toContainText("立即停机复核主轴");

    // Field-level citation badges matched via RFC 6901 paths (/risk_level -> [1], /layers/0/action -> [2])
    const riskBadge = pureCard.locator('[data-json-pointer="/risk_level"] .cite-badge');
    const actionBadge = pureCard.locator('[data-json-pointer="/layers/0/action"] .cite-badge');
    await expect(riskBadge).toHaveText(["1"]);
    await expect(actionBadge).toHaveText(["2"]);

    // Hover field badge [1] -> Ticket 05 preview card + real /original new tab
    await riskBadge.hover();
    const preview1 = page.getByRole("dialog", { name: /引用 1/ });
    await expect(preview1).toBeVisible();
    await expect(preview1).toContainText("A08 设备维护规程");
    const popupPromise = context.waitForEvent("page");
    await preview1.getByRole("button", { name: "打开原文" }).click();
    const popup = await popupPromise;
    await popup.waitForLoadState("domcontentloaded");
    await expect(popup.locator("body")).toContainText("doc-manual");
    await popup.close();

    // Hover field badge [2] (doc-restricted -> 403) -> single-doc isolation via Toast, card remains intact
    await actionBadge.hover();
    const preview2 = page.getByRole("dialog", { name: /引用 2/ });
    await expect(preview2).toBeVisible();
    await expect(preview2).toContainText("内部巡检细则");
    await preview2.getByRole("button", { name: "打开原文" }).click();
    await expect(page.locator(".ag-toast-error")).toContainText("暂无该篇文档的原文访问权限");
    await expect(pureCard).toBeVisible();

    // Bottom footer Copy JSON for pure structured run
    await turn2.locator(".turn-footer").getByRole("button", { name: "复制 JSON" }).click();
    const copiedPure = JSON.parse(await page.evaluate(() => navigator.clipboard.readText()));
    expect(copiedPure.risk_level).toBe("high");
    expect(copiedPure.empty_map).toEqual({});
    expect(copiedPure.empty_list).toEqual([]);

    // 4. FAKE_JSON_FAIL: JSON string in answer text + failed status -> NEVER rendered as StructuredCard
    await ask(page, "FAKE_JSON_FAIL");
    const turn3 = page.locator("article").nth(2);
    await expect(turn3).toContainText("失败");
    await expect(turn3.locator(".struct-card")).toHaveCount(0);
    await expect(turn3).toContainText("目标格式：risk_analysis");
    await expect(turn3.locator(".answer")).toContainText('"risk_level":"fake_high"');

    // 5. Custom OutputRenderer takeover & throwing OutputRenderer ErrorBoundary fallback
    await ask(page, "STRUCTURED_CUSTOM");
    const turn4 = page.locator("article").nth(3);
    await expect(turn4).toContainText("已完成");
    await expect(turn4.getByTestId("custom-output-card")).toContainText("Custom Risk Card: A08");
    await turn4.locator(".struct-card").getByRole("button", { name: "复制 JSON" }).click();
    expect(JSON.parse(await page.evaluate(() => navigator.clipboard.readText())).device).toBe("A08");

    await ask(page, "STRUCTURED_THROW");
    const turn5 = page.locator("article").nth(4);
    await expect(turn5).toContainText("已完成");
    await expect(turn5.locator(".struct-card")).toBeVisible();
    await expect(turn5.getByTestId("custom-output-card")).toHaveCount(0);
    await expect(turn5.locator(".struct-card")).toContainText("critical");

    // 6. Retired output type retry -> HTTP 409 shows Toast without breaking session
    expect((await request.post("/model/retire-output-type/risk_analysis")).ok()).toBeTruthy();
    await turn1.getByRole("button", { name: "重新生成" }).click();
    await expect(page.locator(".ag-toast-error")).toContainText("原输出类型已下线或不可用");
    await expect(turn1.locator(".struct-card")).toBeVisible();
  } finally {
    await request.post("/model/restore-output-types");
    await context.close();
  }
});
