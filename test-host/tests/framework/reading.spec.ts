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
  await page.route("**/api/agent/app", r => r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S", r => r.fulfill({ json: snapshot }));
  // Replay the public, committed stream one event at a time between controlled browser frames.
  await page.addInitScript(() => {
    const fetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      if (!String(input).includes("/events?")) return fetch(input, init);
      let seq = Number(new URL(String(input), location.origin).searchParams.get("after")?.split(":").at(-1) ?? 100);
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
    await pause(page);
    const answer = await open(page);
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
  await pause(page);
  const answer = await open(page);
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
  await delta(page, "乙");
  await page.evaluate(() => window.emit("tool.started", {
    invocation_id: "I1", tool_call_id: "T1", source: "local", name: "lookup", status: "running",
  }));
  await expect(page.locator("article").last().locator(".step-trace")).toContainText("lookup");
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

test("closing and reopening the drawer pauses its stream and refreshes on reopen, while switching binding drops pending frames", async ({ page }) => {
  const answer = await open(page, "drawer");
  await pause(page);
  await delta(page, "旧");
  await expect(answer).toHaveText("旧");
  await delta(page, "末段");
  const firstEmit = await page.evaluateHandle(() => window.emit);
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, runs: [...history, { ...active, answer: "旧末段" }], cursor: "S:102" },
  }));
  await page.getByRole("button", { name: "收起助手" }).click();
  const trigger = page.getByRole("button", { name: "Open" });
  await expect(trigger).toBeFocused();
  await expect(page.getByRole("complementary", { name: "对话助手" })).toBeHidden();
  await trigger.click();
  await page.waitForFunction(prev => window.emit !== prev, firstEmit);
  await expect(answer).toHaveText("旧末段");
  await delta(page, "待丢弃");
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, runs: [{ ...active, answer: "重新打开" }], cursor: "S:103" },
  }));
  await page.getByRole("button", { name: "B", exact: true }).click();
  await page.getByRole("button", { name: "A", exact: true }).click();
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

test("streams GFM wide table, task list, safe link and highlighted code blocks with separate code/raw copy", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const answer = await open(page, "panel");
  const chunks = [
    "### 设备巡检报告\n\n",
    "- [x] 电源模块校准完成\n- [ ] 冷却阀复检\n\n",
    "| 设备编号 | 传感器通道A | 传感器通道B | 传感器通道C | 传感器通道D | 运行状态 | 维护建议 |\n",
    "| --- | --- | --- | --- | --- | --- | --- |\n",
    "| DEV-001 | 24.50 mA | 38.12 °C | 101.3 kPa | 0.985 | 正常 | 保持现有采样频率并按月复核 |\n\n",
    "查看 [外部手册](https://example.com/manual) 或 [危险链接](javascript:alert(1))。\n\n",
    "```python\ndef check_status(value: int) -> bool:\n    return value > 0\n```\n",
  ];
  for (const chunk of chunks) {
    await delta(page, chunk);
  }
  const fullMarkdown = chunks.join("");
  const finalRun = { ...active, status: "completed", answer: fullMarkdown };
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, cursor: "S:120", active_run_id: null, runs: [...history, finalRun] },
  }));
  await page.route("**/api/agent/runs/R", r => r.fulfill({ json: finalRun }));
  await page.evaluate(() => window.emit("run.ended", { status: "completed" }));

  // Task list checkboxes
  const boxes = answer.locator('input[type="checkbox"]');
  await expect(boxes).toHaveCount(2);
  await expect(boxes.nth(0)).toBeChecked();
  await expect(boxes.nth(1)).not.toBeChecked();

  // Wide GFM table stays inside horizontal scroll wrapper without overflowing panel
  const tableWrap = answer.locator(".table-wrap");
  await expect(tableWrap.locator("table thead th")).toHaveCount(7);
  const panelOverflow = await page.locator(".chat-panel").evaluate(el => el.scrollWidth <= el.clientWidth + 1);
  expect(panelOverflow).toBe(true);
  const wrapScrollable = await tableWrap.evaluate(el => getComputedStyle(el).overflowX === "auto" || getComputedStyle(el).overflowX === "scroll");
  expect(wrapScrollable).toBe(true);

  // Safe external link vs blocked javascript: link
  const manualLink = answer.getByRole("link", { name: "外部手册" });
  await expect(manualLink).toHaveAttribute("href", "https://example.com/manual");
  await expect(manualLink).toHaveAttribute("target", "_blank");
  await expect(manualLink).toHaveAttribute("rel", /noopener/);
  await expect(answer.getByRole("link", { name: "危险链接" })).toHaveCount(0);

  // Code block header bar with language badge, Prism syntax tokens, and code copy
  const codeCard = answer.locator(".code-card");
  await expect(codeCard).toHaveCount(1);
  await expect(codeCard.locator(".code-banner")).toContainText("python");
  await expect(codeCard.locator("pre code .token")).not.toHaveCount(0);

  const copyCodeBtn = codeCard.getByRole("button", { name: /复制代码/ });
  await copyCodeBtn.click();
  await expect(codeCard.locator(".code-banner")).toContainText("已复制");
  const copiedCode = await page.evaluate(() => navigator.clipboard.readText());
  expect(copiedCode.replaceAll("\r\n", "\n").trim()).toBe("def check_status(value: int) -> bool:\n    return value > 0");

  // Copy full answer still copies raw Markdown verbatim
  await page.getByRole("button", { name: "复制回答" }).last().click();
  const copiedAnswer = await page.evaluate(() => navigator.clipboard.readText());
  expect(copiedAnswer.replaceAll("\r\n", "\n")).toBe(fullMarkdown);
});

test("plain chat with tables and regular code downloads zero katex or mermaid chunks", async ({ page }) => {
  const requests: string[] = [];
  page.on("request", req => requests.push(req.url()));

  const answer = await open(page);
  const md = [
    "普通文本说明，含 **加粗** 与 `inline_code`。\n\n",
    "| 指标 | 数值 |\n| --- | --- |\n| 延迟 | 12ms |\n\n",
    "```ts\nexport const sum = (a: number, b: number) => a + b;\n```\n",
  ].join("");
  await delta(page, md);
  const finalRun = { ...active, status: "completed", answer: md };
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, cursor: "S:125", active_run_id: null, runs: [...history, finalRun] },
  }));
  await page.route("**/api/agent/runs/R", r => r.fulfill({ json: finalRun }));
  await page.evaluate(() => window.emit("run.ended", { status: "completed" }));

  await expect(answer.locator(".table-wrap table")).toBeVisible();
  await expect(answer.locator(".code-card pre code .token")).not.toHaveCount(0);
  expect(requests.filter(url => /katex|mermaid/i.test(url))).toEqual([]);
});

test("lazy-loads KaTeX for inline/block math, tolerates unclosed streaming math, and enforces trust: false", async ({ page }) => {
  const requests: string[] = [];
  page.on("request", req => requests.push(req.url()));

  const answer = await open(page);
  expect(requests.filter(url => /katex/i.test(url))).toEqual([]);

  // 1. Inline math + first unclosed block math with valid prefix
  await delta(page, "能量公式 $E = mc^2$ 与分式：\n\n$$\n\\frac{1}{2}");
  await expect(answer.locator(".math-inline .katex")).toHaveCount(1);
  await expect(answer.locator(".math-display .katex")).toHaveCount(1);
  expect(requests.some(url => /katex/i.test(url))).toBe(true);

  // 2. Append broken/unclosed macro while streaming -> retains previous valid KaTeX frame
  await delta(page, " + \\frac{3}{");
  await page.waitForTimeout(80);
  await expect(answer.locator(".math-display .katex")).toHaveCount(1);
  await expect(answer.locator(".math-display").first()).toContainText("2");

  // 3. Close block math -> renders complete formula
  await delta(page, "4}\n$$\n\n");
  await expect(answer.locator(".math-display").first().locator(".katex")).toContainText("4");

  // 4. Fresh incomplete math with no prior valid frame -> falls back to raw source cleanly, then recovers
  await delta(page, "$$\n\\sqrt{");
  await expect(answer.locator(".math-display").nth(1).locator(".math-fallback")).toContainText("\\sqrt{");
  await delta(page, "x}\n$$\n\n危险指令：$\\href{javascript:alert(1)}{click}$");

  const fullText = [
    "能量公式 $E = mc^2$ 与分式：\n\n",
    "$$\n\\frac{1}{2} + \\frac{3}{4}\n$$\n\n",
    "$$\n\\sqrt{x}\n$$\n\n",
    "危险指令：$\\href{javascript:alert(1)}{click}$",
  ].join("");
  const finalRun = { ...active, status: "completed", answer: fullText };
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, cursor: "S:130", active_run_id: null, runs: [...history, finalRun] },
  }));
  await page.route("**/api/agent/runs/R", r => r.fulfill({ json: finalRun }));
  await page.evaluate(() => window.emit("run.ended", { status: "completed" }));

  await expect(answer.locator(".math-display .katex")).toHaveCount(2);
  // trust: false must block javascript: links inside KaTeX
  await expect(answer.locator("a")).toHaveCount(0);
  await expect(answer.locator('[href^="javascript:"]')).toHaveCount(0);
});

test("lazy-loads Mermaid with streaming prefix tolerance, chart/code toggle, theme sync, strict security, and invalid fallback", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const requests: string[] = [];
  page.on("request", req => requests.push(req.url()));

  const answer = await open(page);
  expect(requests.filter(url => /mermaid/i.test(url))).toEqual([]);

  // 1. Stream valid prefix of first Mermaid diagram
  const prefix = "```mermaid\nflowchart TD\n  A[开始检查] --> B[读取传感器]";
  await delta(page, prefix);
  const firstCard = answer.locator('.code-card[data-lang="mermaid"]').first();
  await expect(firstCard.getByRole("button", { name: "图表" })).toHaveAttribute("aria-pressed", "true");
  await expect(firstCard.locator(".mermaid-stage svg")).toBeVisible({ timeout: 15_000 });
  expect(requests.some(url => /mermaid/i.test(url))).toBe(true);

  // 2. Append an incomplete trailing line while streaming -> retains valid SVG without error banner
  await delta(page, "\n  B --> C[异常");
  await page.waitForTimeout(150);
  await expect(firstCard.locator(".mermaid-stage svg")).toBeVisible();
  await expect(firstCard.locator(".mermaid-error")).toHaveCount(0);

  // 3. Complete diagram 1, plus an invalid final diagram 2 and a security-test diagram 3
  const diagram1Code = "flowchart TD\n  A[开始检查] --> B[读取传感器]\n  B --> C[异常告警]";
  const diagram2Code = "flowchart TD\n  A --> --> >>> BROKEN";
  const diagram3Code = 'flowchart LR\n  X["<img src=x onerror=window.__xss=1><script>window.__xss=2</script>安全节点"] --> Y[目标]\n  click X "javascript:window.__xss=3"';
  const rest = [
    "告警]\n```\n\n",
    "```mermaid\n" + diagram2Code + "\n```\n\n",
    "```mermaid\n" + diagram3Code + "\n```",
  ].join("");
  await delta(page, rest);

  const fullText = prefix + "\n  B --> C[异常" + rest;
  const finalRun = { ...active, status: "completed", answer: fullText };
  await page.route("**/api/agent/sessions/S", r => r.fulfill({
    json: { ...snapshot, cursor: "S:140", active_run_id: null, runs: [...history, finalRun] },
  }));
  await page.route("**/api/agent/runs/R", r => r.fulfill({ json: finalRun }));
  await page.evaluate(() => window.emit("run.ended", { status: "completed" }));

  // Diagram 1: completed SVG, chart/code toggle, and source copy
  await expect(firstCard.locator(".mermaid-stage svg")).toContainText("异常告警", { timeout: 15_000 });
  await firstCard.getByRole("button", { name: "代码", exact: true }).click();
  await expect(firstCard.getByRole("button", { name: "代码", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(firstCard.locator("pre code")).toHaveText(diagram1Code);
  await firstCard.getByRole("button", { name: /复制代码/ }).click();
  const copiedMermaid = await page.evaluate(() => navigator.clipboard.readText());
  expect(copiedMermaid.replaceAll("\r\n", "\n")).toBe(diagram1Code);
  await firstCard.getByRole("button", { name: "图表", exact: true }).click();
  await expect(firstCard.locator(".mermaid-stage svg")).toBeVisible();

  // Diagram 1: theme switch re-renders Mermaid synced with dark theme
  const beforeTheme = await firstCard.locator(".mermaid-stage").getAttribute("data-mermaid-theme");
  await page.getByRole("button", { name: "深色" }).click();
  await expect(page.locator(".agent-chat-root").first()).toHaveAttribute("data-ag-theme", "dark");
  await expect(firstCard.locator(".mermaid-stage")).toHaveAttribute("data-mermaid-theme", "dark");
  expect(beforeTheme).toBe("light");
  await expect(firstCard.locator(".mermaid-stage svg")).toBeVisible();

  // Diagram 2: invalid final syntax shows friendly error + switch-to-code button
  const secondCard = answer.locator('.code-card[data-lang="mermaid"]').nth(1);
  await expect(secondCard.locator(".mermaid-error")).toBeVisible({ timeout: 10_000 });
  await secondCard.getByRole("button", { name: "查看代码" }).click();
  await expect(secondCard.getByRole("button", { name: "代码", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(secondCard.locator("pre code")).toContainText("BROKEN");

  // Diagram 3: strict security + dangerous embedded tags neutralized
  const thirdCard = answer.locator('.code-card[data-lang="mermaid"]').nth(2);
  await expect(thirdCard.locator(".mermaid-stage svg")).toBeVisible({ timeout: 15_000 });
  expect(await page.evaluate(() => (window as unknown as { __xss?: number }).__xss)).toBeUndefined();
  await expect(thirdCard.locator(".mermaid-stage svg img, .mermaid-stage svg image, .mermaid-stage svg script")).toHaveCount(0);
  await expect(thirdCard.locator('.mermaid-stage svg [href^="javascript:"], .mermaid-stage svg [onerror]')).toHaveCount(0);
});

test("preserves scroll-up reading position while long rich-media answer streams", async ({ page }) => {
  const answer = await open(page);
  const area = page.locator(".scroll");
  const gap = () => area.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight);
  const toggle = page.getByRole("button", { name: "打开提问目录" });

  await delta(page, "### 长篇富媒体报告\n\n");
  await expect(answer.getByRole("heading")).toHaveText("长篇富媒体报告");

  // Scroll up to an earlier historical turn
  await toggle.press("Enter");
  await page.getByRole("button", { name: "第 10 轮：历史问题 9", exact: true }).click();
  const latest = page.getByRole("button", { name: /返回最新回答/ });
  await expect(latest).toBeVisible();
  const target = page.getByText("历史问题 9", { exact: true });
  await expect(target).toBeInViewport();
  const topBefore = await target.evaluate(el => el.getBoundingClientRect().top);

  // Stream heavy rich-media content (table, code, math, mermaid)
  const richChunks = [
    "| 参数 | 当前值 | 阈值 |\n| --- | --- | --- |\n| 温度 | 42.1 | 50.0 |\n| 压力 | 1.2 | 2.0 |\n\n",
    "```python\nfor i in range(10):\n    print(i * i)\n```\n\n",
    "$$\n\\sum_{i=1}^{n} x_i = \\mu n\n$$\n\n",
    "```mermaid\nflowchart TD\n  S[开始] --> E[结束]\n```\n",
  ];
  for (const chunk of richChunks) {
    await delta(page, chunk);
  }
  await expect(answer.locator(".math-display .katex")).toHaveCount(1, { timeout: 15_000 });
  await expect(answer.locator(".mermaid-stage svg")).toBeVisible({ timeout: 15_000 });

  // Reader's scrolled-up position must stay anchored and not get pulled down
  const topAfter = await target.evaluate(el => el.getBoundingClientRect().top);
  expect(Math.abs(topAfter - topBefore)).toBeLessThan(2);
  await expect(latest).toBeVisible();

  await latest.click();
  await expect.poll(gap).toBeLessThan(2);
});
