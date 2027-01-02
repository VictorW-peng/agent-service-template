import { test, expect, type Page, type Request as BrowserRequest, type Route } from "@playwright/test";
import path from "node:path";

const modelNotice = "模型尚未配置，暂时无法发送";
const refocus = (page: Page) => page.evaluate(() => { window.dispatchEvent(new Event("focus")); });

for (const entry of ["page", "panel", "drawer", "widget"]) {
  test(entry + " checks model availability before sending and preserves drafts", async ({ page }) => {
    let configured: unknown = false;
    let revoked = false;
    let posts = 0;
    await page.setViewportSize({ width: 390, height: 860 });
    await page.route("**/api/agent/**", r => {
      if (r.request().url().endsWith("/app")) {
        if (revoked) return r.fulfill({ status: 403, json: { code: "access_denied", detail: "权限已撤销" } });
        return r.fulfill({ json: { viewer_key: "one", model_configured: configured, name: "助手", suggestions: ["推荐提问"], tools: [] } });
      }
      if (r.request().method() === "POST") {
        posts++;
        return r.fulfill({ status: 503, json: { code: "model_not_configured", detail: modelNotice } });
      }
      return r.fulfill({ json: [] });
    });
    await page.goto(entry === "page" ? "/chat" : "/embedded?" + entry);
    if (entry === "drawer" || entry === "widget") {
      await page.getByRole("button", { name: entry === "drawer" ? "Open" : /展开 AI 助手/ }).click();
    }
    const box = page.getByRole("textbox", { name: "本轮问题" });
    const send = page.getByRole("button", { name: "发送", exact: true });
    await box.fill("暂存草稿");
    await expect(box).toHaveAccessibleDescription(modelNotice);
    await expect(send).toBeDisabled();
    await expect(page.getByRole("button", { name: "推荐提问" })).toBeDisabled();
    await box.press("Enter");
    await page.locator(".composer").evaluate(form => (form as HTMLFormElement).requestSubmit());
    configured = "true";
    await refocus(page);
    await expect(box).toHaveAccessibleDescription(/未核实/);
    await expect(send).toBeDisabled();
    expect(posts).toBe(0);
    configured = true;
    await refocus(page);
    await expect(send).toBeEnabled();
    await expect(box).toHaveAccessibleDescription("");
    await box.press("Enter");
    await expect(box).toHaveAccessibleDescription(modelNotice);
    await expect(send).toBeDisabled();
    await expect(box).toHaveValue("暂存草稿");
    expect(posts).toBe(1);
    revoked = true;
    await refocus(page);
    await expect(box).toHaveCount(0);
  });
}

test("welcome uses application configuration and only creates history on submit", async ({ page }) => {
  let posted: unknown;
  let viewer: string | undefined;
  await page.route("**/api/agent/app", (route) =>
    route.fulfill({
      json: { model_configured: true, viewer_key: "one", name: "业务助手", welcome: "今天想讨论什么？", suggestions: ["上线清单"], tools: [] },
    }),
  );
  await page.route("**/api/agent/sessions", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/agent/sessions/S1", (route) => route.fulfill({ json: snapshot }));
  await page.route("**/events?*", (route) =>
    route.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" }),
  );
  await page.route("**/api/agent/runs", (route) => {
    posted = route.request().postDataJSON();
    viewer = route.request().headers()["x-chat-viewer"];
    return route.fulfill({ status: 202, json: { session_id: "S1", run_id: "R1" } });
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "今天想讨论什么？" })).toBeVisible();
  const textbox = page.getByRole("textbox", { name: "本轮问题" });
  await textbox.click();
  expect(await textbox.evaluate((el) => getComputedStyle(el).outlineStyle)).toBe("none");
  expect(posted).toBeUndefined();
  const historyLength = await page.evaluate(() => history.length);
  await page.getByRole("button", { name: "上线清单" }).click();
  await expect(page).toHaveURL(/\/chat\/S1$/);
  expect(posted).toEqual({ input: "上线清单" });
  expect(viewer).toBe("one");
  expect(await page.evaluate(() => history.length)).toBe(historyLength);
});

const summary = { session_id: "S1", title: "第一段会话", updated_at: "2026-12-11", active_run_id: null };
const run = {
  session_id: "S1",
  run_id: "R1",
  input: "如何上线",
  answer: "**分步操作**",
  status: "completed",
  error: null,
  base_run_id: null,
  retry_of_run_id: null,
  tools: [],
};
const snapshot = { ...summary, runs: [run], cursor: "S1:3", context_head_run_id: "R1" };

test.describe("foundation", () => {
  const app = { model_configured: true, viewer_key: "alice-1", name: "台账助手", welcome: "请提问", suggestions: [], tools: [] };
  const expired = { status: 401, json: { code: "unauthenticated", detail: "请重新登录。" } };
  const changed = { status: 409, json: { code: "viewer_changed" } };
  const input = (page: Page) => page.getByRole("textbox", { name: "本轮问题" });
  const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });
  const invalidations = (page: Page) => page.locator("#root").getAttribute("data-invalidations");

  test.beforeEach(async ({ context, baseURL }) => {
    await context.addCookies([{ name: "login", value: "test-login-1", url: baseURL!, httpOnly: true }]);
    // Keep even unexpected API requests away from the development proxy.
    await context.route("**/api/**", route => route.abort());
  });

  for (const entry of ["widget", "drawer"]) {
    test(`R06 direct ${entry} waits for first open, restores focus and keeps the draft${entry === "widget" ? " and stream" : " while pausing stream on close"}`, async ({ page }) => {
      const emit = await controlledStream(page);
      const requests: string[] = [];
      page.on("request", r => {
        if (r.url().includes("/api/")) requests.push(new URL(r.url()).pathname);
      });
      let opening!: Route;
      let reads = 0;
      await page.route("**/api/agent/app", r => { opening = r; });
      await page.route("**/sessions/S1", r => {
        reads++;
        return r.fulfill({ json: {
          ...snapshot, active_run_id: "R1",
          runs: [{ ...run, status: "running", answer: reads === 1 ? "在用" : "在用工装" }],
        } });
      });
      // Use the unwrapped host, including a preselected session.
      await page.goto("/embedded?" + entry + "&sid=S1");
      const trigger = entry === "widget" ? page.locator(".ag-launcher-fab") : button(page, "Open");
      const close = button(page, "收起助手");
      await expect(trigger).toBeEnabled();
      await button(page, "A").click();
      await page.keyboard.press("Escape");
      await expect(button(page, "A")).toBeFocused();
      expect(requests).toEqual([]);
      await expect(page.locator('aside[aria-label="对话助手"]')).toHaveCount(0);
      await trigger.click();
      await expect.poll(() => !!opening).toBe(true);
      await expect(close).toBeFocused();
      await opening.fulfill({ json: app });
      await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
      await expect(close).toBeFocused();
      await input(page).fill("未发送草稿");
      await input(page).evaluate(el => {
        el.addEventListener("keydown", e => e.preventDefault(), { once: true });
      });
      await page.keyboard.press("Escape");
      await expect(input(page)).toBeFocused();
      await input(page).dispatchEvent("keydown", { key: "Escape", isComposing: true });
      await expect(input(page)).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(trigger).toBeFocused();
      await expect(close).toBeHidden();
      if (entry === "drawer") {
        await expect(trigger).toHaveAttribute("data-close-count", "1");
        expect(await page.evaluate(() => window.streamSignals.map(s => s.aborted))).toEqual([true]);
      }
      await emit("answer.preview", { run_id: "R1", n: 1, text: "工装" });
      await trigger.click();
      await expect(close).toBeFocused();
      await expect(input(page)).toHaveValue("未发送草稿");
      await expect(page.locator(".answer")).toHaveText("在用工装");
      if (entry === "widget") {
        expect(await page.evaluate(() => window.streamSignals.map(s => s.aborted))).toEqual([false]);
        expect(requests).toEqual(["/api/agent/app", "/api/agent/sessions/S1"]);
      } else {
        await expect.poll(() => page.evaluate(() => window.streamSignals.map(s => s.aborted))).toEqual([true, false]);
        expect(requests).toEqual(["/api/agent/app", "/api/agent/sessions/S1", "/api/agent/sessions/S1"]);
      }
      await close.click();
      await expect(trigger).toBeFocused();
      if (entry === "drawer") {
        await expect(trigger).toHaveAttribute("data-close-count", "2");
        expect(await page.evaluate(() => window.streamSignals.map(s => s.aborted))).toEqual([true, true]);
      }
    });

    test(`R06 ${entry} gives nested dialogs and history the first Escape`, async ({ page }) => {
      await controlledStream(page);
      await page.goto("/embedded?" + entry + "&open=1&layout=drawer");
      if (entry === "drawer") await button(page, "Open").click();
      await expect(input(page)).toBeVisible();
      await expect(button(page, "收起助手")).toBeFocused();
      await button(page, "历史记录").click();
      await button(page, "删除会话").click();
      const history = page.getByRole("region", { name: "历史记录" });
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog")).toBeHidden();
      await expect(history).toBeVisible();
      await button(page, "A").focus();
      await page.keyboard.press("Escape");
      await expect(history).toBeVisible();
      await history.getByRole("searchbox").focus();
      await page.keyboard.press("Escape");
      await expect(history).toBeHidden();
      await expect(input(page)).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(input(page)).toBeHidden();
      if (entry === "widget") await expect(page.locator(".ag-launcher-fab")).toBeFocused();
      else await expect(button(page, "Open")).toHaveAttribute("data-close-count", "1");
    });
  }

  test("R06 drawer requests close once and does not steal focus when loading finishes", async ({ page }) => {
    let opening!: Route;
    await page.route("**/api/agent/app", r => { opening = r; });
    await page.goto("/embedded?drawer");
    const trigger = button(page, "Open");
    await trigger.click();
    await expect.poll(() => !!opening).toBe(true);
    await button(page, "收起助手").evaluate(el => {
      // A second close event arrives before React commits the controlled state.
      el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
      (el as HTMLButtonElement).click();
    });
    await expect(trigger).toHaveAttribute("data-close-count", "1");
    await expect(trigger).toBeFocused();
    await trigger.click();
    await expect(button(page, "收起助手")).toBeFocused();
    await button(page, "B").focus();
    await opening.fulfill({ json: app });
    await expect(input(page)).toBeVisible();
    await expect(button(page, "B")).toBeFocused();
  });

  for (const base of ["", "/tools"]) {
    for (const entry of ["drawer", "widget", "panel", "page"]) {
      test(`${entry} uses ${base}/api/agent and resumes committed events after rechecking`, async ({ page, baseURL }) => {
        const prefix = base + "/api/agent/";
        const home = base ? "/tools/chat" : "/";
        const url = (entry === "page" ? home : base + "/embedded") + "?auth=foundation&context=1&" + entry;
        const requests: BrowserRequest[] = [];
        let first!: Route;
        let resumed!: Route;
        let reads = 0;
        await page.addInitScript(() => {
          Object.defineProperty(document, "cookie", {
            get() { document.documentElement.dataset.cookieRead = "yes"; return ""; },
          });
        });
        await page.route("**/api/agent/**", r => {
          const req = r.request();
          requests.push(req);
          switch (new URL(req.url()).pathname.slice(prefix.length)) {
            case "app": return r.fulfill({ json: app });
            case "sessions": return r.fulfill({ json: [] });
            case "runs": return r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R1" } });
            case "sessions/S1": {
              const initial = ++reads === 1;
              return r.fulfill({ json: {
                ...snapshot, cursor: initial ? "S1:3" : "S1:4", active_run_id: "R1",
                runs: [{ ...run, status: "running", answer: initial ? "在用" : "在用工装" }],
              } });
            }
            case "sessions/S1/events":
              if (!first) first = r;
              else resumed = r;
              return;
            default: return r.abort();
          }
        });
        await page.goto(url);
        const trigger = button(page, entry === "drawer" ? "Open" : "展开 AI 助手");
        const collapsible = entry === "drawer" || entry === "widget";
        if (entry !== "page") await button(page, "B").click();
        if (collapsible) {
          await expect(trigger).toBeVisible();
          expect(requests).toHaveLength(0);
          await trigger.click();
        }
        if (entry === "drawer") {
          const drawer = page.getByRole("complementary", { name: "对话助手" });
          await expect(drawer).toHaveCSS("top", "64px");
          await expect(drawer).toHaveAttribute("data-ag-theme", "light");
          await button(page, "历史记录").click();
          await page.keyboard.press("Escape");
          await expect(page.getByRole("region", { name: "历史记录" })).toHaveCount(0);
          await expect(drawer).toBeVisible();
          await page.keyboard.press("Escape");
          await expect(drawer).toBeHidden();
          await expect(trigger).toBeFocused();
          await trigger.click();
        }
        await input(page).fill(run.input);
        await button(page, "发送").click();
        await expect(page.locator(".answer")).toHaveText("在用");
        await expect.poll(() => !!first).toBeTruthy();
        if (entry === "widget") {
          await button(page, "收起助手").click();
          await expect(page.getByRole("complementary")).toBeHidden();
          await expect(page.getByRole("button", { name: /展开 AI 助手/ })).toBeFocused();
        }
        // EOF after a preview. The second snapshot includes one more committed event.
        await first.fulfill({ contentType: "text/event-stream", body:
          'event: stream.ready\ndata: {"session_id":"S1","cursor":"S1:3","active_run_id":"R1","through":0}\n\n' +
          'event: answer.preview\ndata: {"session_id":"S1","run_id":"R1","text":"未保存","n":1}\n\n',
        });
        await expect.poll(() => !!resumed).toBeTruthy();
        const delta = 'id: S1:5\nevent: answer.delta\ndata: {"session_id":"S1","run_id":"R1","text":"清单"}\n\n';
        await resumed.fulfill({ contentType: "text/event-stream", body: delta + delta });
        if (entry === "widget") await page.getByRole("button", { name: /展开 AI 助手/ }).click();
        await expect(page.locator(".answer")).toHaveText("在用工装清单");
        const paths = requests.map(req => new URL(req.url()).pathname.slice(prefix.length));
        expect(paths.filter(p => p !== "sessions")).toEqual([
          "app", "runs", "sessions/S1", "sessions/S1/events", "app", "sessions/S1", "sessions/S1/events",
        ]);
        for (const [index, req] of requests.entries()) {
          const headers = await req.allHeaders();
          expect(req.url().startsWith(baseURL + prefix)).toBe(true);
          expect(req.url()).not.toContain("test-login");
          expect(headers.cookie).toBe("login=test-login-1");
          expect(headers.authorization).toBeUndefined();
          expect(headers["x-app-client"]).toBe("browser");
          expect(headers["x-chat-viewer"]).toBe(index ? app.viewer_key : undefined);
          if (paths[index] === "runs") {
            expect(req.method()).toBe("POST");
            expect(headers.origin).toBe(baseURL);
            expect(req.postDataJSON()).toEqual({ input: run.input, ...(entry !== "page" && { context: { device_id: "B" } }) });
          }
          if (paths[index].endsWith("/events")) {
            const cursor = req === first.request() ? "S1:3" : "S1:4";
            expect(req.resourceType()).toBe("fetch");
            expect(headers).toMatchObject({ accept: "text/event-stream", "last-event-id": cursor });
            expect(Object.fromEntries(new URL(req.url()).searchParams)).toEqual({ live: "1", after: cursor });
          }
        }
        expect(await page.evaluate(() => document.documentElement.dataset.cookieRead)).toBeUndefined();
        expect(await page.evaluate(() => JSON.stringify([sessionStorage, localStorage]))).not.toMatch(/test-login|Bearer|alice-1/);
        if (entry === "page") {
          await expect(page).toHaveURL(base + "/chat/S1");
          await page.reload();
          await expect(page.locator(".answer")).toHaveText("在用工装");
          await button(page, "开启新对话").click();
          await expect(page).toHaveURL(home);
          expect(requests.filter(req => req.method() === "POST")).toHaveLength(1);
        } else {
          await expect(page).toHaveURL(url);
          await expect(page.getByText("携带页面：设备 B")).toBeVisible();
        }
      });
    }
  }

  for (const failure of [expired, changed]) {
    for (const stage of ["initial", "submit", "reconnect", "stream"]) {
      test(`notifies only the current host on ${failure.status} during ${stage}`, async ({ page }) => {
        let subscriptions = 0;
        await page.route("**/api/agent/app", r => r.fulfill(
          stage === "initial" || (stage === "reconnect" && subscriptions) ? failure : { json: app },
        ));
        await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
        await page.route("**/api/agent/sessions/S1/events?*", r => {
          subscriptions++;
          return stage === "stream" ? r.fulfill(failure) : r.abort();
        });
        await page.route("**/api/agent/runs", r => r.fulfill(stage === "submit" ? failure : {
          status: 202, json: { session_id: "S1", run_id: "R1" },
        }));
        await page.goto((stage === "initial" ? "/" : "/embedded") + "?auth=foundation");
        if (stage !== "initial") {
          await input(page).fill(run.input);
          await button(page, "发送").click();
        }
        await expect(page.getByRole("alert")).toContainText(failure === expired ? "请重新登录" : "身份已变更");
        expect(await invalidations(page)).toBe(failure.json.code);
        expect(subscriptions).toBe(["stream", "reconnect"].includes(stage) ? 1 : 0);
        await expect(input(page)).toHaveCount(0);
      });
    }
  }

  // Retain the AbortSignal, but deliberately deliver a response even after cancellation.
  async function holdNext(page: Page, suffix: string) {
    return page.evaluateHandle(suffix => {
      let signal: AbortSignal | null | undefined;
      let release!: (response: Response) => void;
      const original = window.fetch;
      window.fetch = (url, init) => {
        if (!String(url).endsWith(suffix)) return original(url, init);
        window.fetch = original;
        signal = init?.signal;
        return new Promise<Response>(resolve => { release = resolve; });
      };
      return {
        aborted: () => signal?.aborted,
        finish: (result: { status: number; json: object }) => release(Response.json(result.json, { status: result.status })),
      };
    }, suffix);
  }

  test("switching users resets both tabs, including drafts, confirmations and late callbacks", async ({ page, context }) => {
    const other = await context.newPage();
    const emit = await controlledStream(page);
    const pending = {
      confirmation_id: "C1", action: "旧操作", target: "设备 A08", parameters: {}, impact: "待确认",
      requested_at: new Date().toISOString(), expires_at: new Date(Date.now() + 90_000).toISOString(),
    };
    await page.route("**/sessions/S1", r => r.fulfill({ json: {
      ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "旧回答", pending_confirmation: pending }],
    } }));
    await other.route("**/api/agent/app", r => r.fulfill({ json: { ...app, viewer_key: "one" } }));
    await page.goto("/embedded?auth=foundation&widget");
    await button(page, "展开 AI 助手").click();
    await button(page, "历史记录").click();
    await button(page, summary.title).click();
    await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: "R1", through: 0 });
    await emit("answer.preview", { run_id: "R1", n: 1, text: "旧预览" });
    await expect(page.locator(".answer")).toHaveText("旧回答旧预览");
    await expect(page.getByRole("region", { name: "操作确认" })).toContainText("旧操作");
    await input(page).fill("旧草稿");
    await button(page, "收起助手").click();
    await expect(button(page, "展开 AI 助手（1 项待确认）")).toBeVisible();
    await other.goto("/embedded?auth=foundation");
    const post = await holdNext(other, "/runs");
    await input(other).fill("未受理提问");
    await button(other, "发送").click();
    await expect.poll(() => post.evaluate(p => p.aborted())).toBe(false);
    await button(other, "Switch").click();
    await expect(button(page, "展开 AI 助手")).toBeVisible();
    await button(page, "展开 AI 助手").click();
    expect(await page.evaluate(() => window.streamSignals[0].aborted)).toBe(true);
    expect(await post.evaluate(p => p.aborted())).toBe(true);
    await context.addCookies([{ name: "login", value: "test-login-bob", url: page.url(), httpOnly: true }]);
    for (const tab of [page, other]) {
      await expect(tab.getByRole("alert")).toContainText("身份已变更");
      await tab.route("**/api/agent/app", r => r.fulfill({ json: { ...app, viewer_key: "bob-1" } }));
      await button(tab, "重新打开助手").click();
      await expect(input(tab)).toHaveValue("");
    }
    await emit("answer.preview", { run_id: "R1", n: 2, text: "迟到" });
    await post.evaluate(p => p.finish({ status: 202, json: { session_id: "S1", run_id: "R1" } }));
    for (const tab of [page, other]) {
      await expect(tab.getByRole("heading", { name: app.welcome })).toBeVisible();
      await expect(tab.getByRole("region", { name: "操作确认" })).toHaveCount(0);
      await expect(tab.locator("body")).not.toContainText(/旧操作|旧回答|旧预览|迟到|未受理提问/);
      expect(await invalidations(tab)).toBeNull();
    }
    await other.close();
  });

  test("focus preserves the same login but rejects queued output on same-member relogin", async ({ page, context, baseURL }) => {
    const emit = await controlledStream(page);
    let viewer = "alice-1";
    const checks: Route[] = [];
    await page.route("**/api/agent/app", r => {
      if (r.request().headers()["x-chat-viewer"]) checks.push(r);
      else return r.fulfill({ json: { ...app, viewer_key: viewer } });
    });
    await page.route("**/sessions/S1", r => r.fulfill({ json: {
      ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "原文" }],
    } }));
    await page.goto("/embedded?auth=foundation&drawer");
    await button(page, "Open").click();
    await button(page, "历史记录").click();
    await button(page, summary.title).click();
    await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
    await input(page).fill("保留的草稿");
    const focus = () => page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await focus();
    await expect.poll(() => checks.length).toBe(1);
    await emit("answer.preview", { run_id: "R1", n: 1, text: "同一登录" });
    await expect(page.locator(".answer")).toHaveText("原文");
    await checks[0].fulfill({ json: app });
    await expect(page.locator(".answer")).toHaveText("原文同一登录");
    await expect(input(page)).toHaveValue("保留的草稿");

    viewer = "alice-2";
    await context.addCookies([{ name: "login", value: "test-login-2", url: baseURL!, httpOnly: true }]);
    await focus();
    await expect.poll(() => checks.length).toBe(2);
    expect(await checks[1].request().allHeaders()).toMatchObject({
      cookie: "login=test-login-2", "x-chat-viewer": "alice-1",
    });
    await emit("answer.preview", { run_id: "R1", n: 2, text: "积压" });
    await expect(page.locator(".answer")).toHaveText("原文同一登录");
    await checks[1].fulfill(changed);
    await expect(page.getByRole("alert")).toContainText("身份已变更");
    expect(await invalidations(page)).toBe("viewer_changed");
    await button(page, "重新打开助手").click();
    await emit("answer.preview", { run_id: "R1", n: 3, text: "迟到" });
    await expect(input(page)).toHaveValue("");
    await expect(page.locator("article")).toHaveCount(0);
    await expect(page.locator("body")).not.toContainText(/原文|积压|迟到/);
    expect(await page.evaluate(() => window.streamSignals.map(s => s.aborted))).toEqual([true]);
  });

  test("cancelled checks and snapshots cannot invalidate a newer selection or login", async ({ page }) => {
    await controlledStream(page);
    await page.goto("/embedded?auth=foundation");
    await expect(input(page)).toBeVisible();
    const snapshotRead = await holdNext(page, "/sessions/S1");
    await button(page, "历史记录").click();
    await button(page, summary.title).click();
    await expect.poll(() => snapshotRead.evaluate(p => p.aborted())).toBe(false);
    await button(page, "B").click();
    await expect.poll(() => snapshotRead.evaluate(p => p.aborted())).toBe(true);
    await snapshotRead.evaluate((p, result) => p.finish(result), expired);
    const check = await holdNext(page, "/app");
    const focus = () => page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await focus();
    expect(await check.evaluate(p => p.aborted())).toBe(false);
    await focus();
    await check.evaluate((p, result) => p.finish(result), changed);
    await input(page).fill("当前草稿");
    const oldPost = await holdNext(page, "/runs");
    await button(page, "发送").click();
    await expect.poll(() => oldPost.evaluate(p => p.aborted())).toBe(false);
    await button(page, "Switch").click();
    await page.route("**/api/agent/app", r => r.fulfill({ json: app }));
    await button(page, "重新打开助手").click();
    await input(page).fill("新登录");
    await oldPost.evaluate((p, result) => p.finish(result), expired);
    await expect(input(page)).toHaveValue("新登录");
    expect(await invalidations(page)).toBeNull();
  });

  test("late SSE handshake from an abandoned session does not invalidate the new one", async ({ page }) => {
    await page.route("**/api/agent/app", r => r.fulfill({ json: app }));
    await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
    await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
    await page.goto("/embedded?auth=foundation");
    await expect(input(page)).toBeVisible();
    const handshake = await holdNext(page, "/events?after=S1%3A3&live=1");
    await button(page, "历史记录").click();
    await button(page, summary.title).click();
    await expect.poll(() => handshake.evaluate(p => p.aborted())).toBe(false);
    await button(page, "新建对话").click();
    await input(page).fill("新会话");
    expect(await handshake.evaluate(p => p.aborted())).toBe(true);
    await handshake.evaluate((p, result) => p.finish(result), expired);
    await expect(input(page)).toHaveValue("新会话");
    expect(await invalidations(page)).toBeNull();
  });

  test("local denials keep authorized history, admission failures stop reconnecting", async ({ page }) => {
    await page.clock.install();
    const emit = await controlledStream(page);
    await page.route("**/sessions/S1", r => r.fulfill({ json: snapshot }));
    const failures = [
      { status: 403, json: { code: "object_denied", detail: "无权访问该业务对象" } },
      { status: 409, json: { detail: "会话已有活动运行" } },
    ];
    await page.route("**/api/agent/runs", r => r.fulfill(failures.shift()!));
    await page.goto("/chat/S1?auth=foundation");
    await expect(page.locator(".answer")).toHaveText("分步操作");
    await input(page).fill("设备");
    for (const detail of ["无权访问该业务对象", "会话已有活动运行"]) {
      await button(page, "发送").click();
      await expect(page.getByRole("alert")).toContainText(detail);
      await expect(page.locator(".answer")).toHaveText("分步操作");
      await expect(page.locator(".history-row")).toHaveText(summary.title);
    }
    const index = await page.evaluate(() => window.sources.length - 1);
    await emit("access.closed", { code: "access_revoked" }, undefined, index);
    await expect(page.getByRole("alert").filter({ hasText: "无权继续访问" })).toBeVisible();
    await expect(page.locator(".answer")).toHaveText("分步操作");
    await expect(input(page)).toHaveCount(0);
    await button(page, "重新读取会话").click();
    await emit("access.closed", { code: "access_denied" }, undefined, index + 1);
    await expect(page.getByRole("alert")).toContainText("无权使用助手");
    let checks = 0;
    await page.route("**/api/agent/app", r => {
      checks++;
      return r.fulfill(checks === 1
        ? { status: 403, json: { code: "access_denied", detail: "没有助手准入权限。" } }
        : { status: 503, json: { code: "access_unavailable", detail: "暂时无法核验权限。" } });
    });
    await page.clock.fastForward(60_000);
    expect(checks).toBe(0);
    await button(page, "重新打开助手").click();
    await expect(page.getByRole("alert")).toContainText("没有助手准入权限");
    await page.clock.fastForward(60_000);
    expect(checks).toBe(1);
    await button(page, "重新打开助手").click();
    await expect(page.getByRole("alert")).toContainText("暂时无法核验权限");
    await page.clock.fastForward(60_000);
    await expect(page.locator(".answer")).toHaveCount(0);
    expect(checks).toBe(2);
    expect(await page.evaluate(() => window.sources.length)).toBe(index + 2);
    expect(await invalidations(page)).toBeNull();
  });
});

declare global {
  interface Window {
    sources: ReadableStreamDefaultController<Uint8Array>[];
    streamSignals: AbortSignal[];
    previewHeaders: Array<string | null>;
  }
}

// Simulate queued browser callbacks, including deliveries after close().
async function controlledStream(page: Page) {
  await page.addInitScript(() => {
    window.sources = [];
    window.streamSignals = [];
    window.previewHeaders = [];
    const fetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      if (!String(input).includes("/events?")) return fetch(input, init);
      window.streamSignals.push(init!.signal!);
      window.previewHeaders.push(new Headers(init!.headers).get('X-Local-Preview'));
      const stream = new ReadableStream<Uint8Array>({ start(controller) { window.sources.push(controller); } });
      return new Response(stream, { headers: { "Content-Type": "text/event-stream" } });
    };
  });
  await page.route("**/api/agent/app", r => r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
  return async (type: string, fields: object, seq?: number, index = 0) => {
    await page.waitForFunction(i => !!window.sources[i], index);
    await page.evaluate(({ type, fields, seq, index }) => {
      const data = JSON.stringify({ type, session_id: "S1", ...fields });
      const bytes = new TextEncoder().encode((seq ? "id: S1:" + seq + "\r\n" : "") +
        "event: " + type + "\r\ndata: " + data + "\r\n\r\n");
      // Split every CRLF and multibyte codepoint across reads.
      for (const byte of bytes) window.sources[index].enqueue(Uint8Array.of(byte));
    }, { type, fields, seq, index });
  };
}

test("slow session reads keep the accepted question visible and replace it with the saved turn", async ({ page }) => {
  await controlledStream(page);
  let detail!: Route;
  await page.route("**/api/agent/sessions/S1", r => { detail = r; });
  await page.route("**/api/agent/runs", r => r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R1" } }));
  await page.goto("/");
  await page.getByRole("textbox", { name: "本轮问题" }).fill(run.input);
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => !!detail).toBeTruthy();
  await expect(page.locator("main .question")).toHaveText(run.input);
  await expect(page.getByRole("status")).toContainText("消息已发送");
  await detail.fulfill({ json: snapshot });
  await expect(page.locator(".answer")).toHaveText("分步操作");
  await expect(page.locator("main .question")).toHaveCount(1);
  await expect(page.getByRole("status")).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "本轮问题" })).toBeVisible();
  const first = detail;
  await page.reload();
  await expect.poll(() => detail !== first).toBeTruthy();
  await expect(page.getByRole("status")).toContainText("正在加载对话");
  await expect(page.locator("main .question")).toHaveCount(0);
  await detail.fulfill({ json: snapshot });
  await expect(page.locator(".answer")).toHaveText("分步操作");
});

test("an accepted follow-up remains visible until its stream catches up", async ({ page }) => {
  const emit = await controlledStream(page);
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
  await page.route("**/api/agent/runs", r => r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R2" } }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: null, through: 0 });
  await page.getByRole("textbox", { name: "本轮问题" }).fill("还有哪些步骤");
  await page.getByRole("button", { name: "发送" }).click();
  await expect(page.getByRole("status")).toContainText("消息已发送");
  await expect(page.locator("main .question")).toHaveText([run.input, "还有哪些步骤"]);
  await emit("run.accepted", {
    run_id: "R2", original_run_id: "R2", base_run_id: "R1", retry_of_run_id: null, input: "还有哪些步骤",
  }, 4);
  await emit("answer.preview", { run_id: "R2", n: 1, text: "下一步" });
  await expect(page.locator(".answer").last()).toHaveText("下一步");
  await expect(page.locator("main .question")).toHaveText([run.input, "还有哪些步骤"]);
  await expect(page.getByText(/消息已发送/)).toHaveCount(0);
});

for (const changed of [true, false]) {
  test("viewer verification holds previews and list responses until " + (changed ? "409" : "success"), async ({ page }) => {
    const emit = await controlledStream(page);
    let list!: Route;
    let check!: Route;
    await page.route("**/api/agent/sessions", r => { list = r; });
    await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
      ...snapshot, title: "测试", active_run_id: "R1", runs: [{ ...run, status: "running", answer: "甲" }],
    } }));
    await page.goto("/chat/S1");
    await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
    await expect(page.locator(".answer")).toHaveText("甲");
    await expect.poll(() => !!list).toBeTruthy();
    await page.route("**/api/agent/app", r => { check = r; });
    const visibility = (hidden: boolean) => page.evaluate(hidden => {
      Object.defineProperty(document, "hidden", { value: hidden, configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
    }, hidden);
    await visibility(true);
    await emit("answer.preview", { run_id: "R1", n: 1, text: "后台" });
    await visibility(false);
    await expect.poll(() => !!check).toBeTruthy();
    await list.fulfill({ json: [summary] });
    await emit("answer.preview", { run_id: "R1", n: 2, text: "等待" });
    await emit("run.started", { run_id: "R1" }, 4);
    await page.evaluate(() => new Promise<void>(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
    await expect(page.locator("body")).not.toContainText(/后台|等待|第一段会话/);
    if (changed) {
      await check.fulfill({ status: 409, json: { code: "viewer_changed" } });
      await expect(page.getByRole("alert")).toContainText("身份已变更");
      await emit("answer.preview", { run_id: "R1", n: 3, text: "迟到" });
      await expect(page.locator("body")).not.toContainText(/甲|后台|等待|迟到|第一段会话/);
    } else {
      await check.fulfill({ json: { model_configured: true, viewer_key: "one" } });
      await expect(page.locator(".answer")).toHaveText("甲后台等待");
      await expect(page.locator(".history-row")).toHaveText(summary.title);
      await emit("answer.delta", { run_id: "R1", first: 1, through: 2, text: "后台等待" }, 5);
      await emit("answer.preview", { run_id: "R1", n: 3, text: "新" });
      await expect(page.locator(".answer")).toHaveText("甲后台等待新");
    }
  });
}

test("only the latest focus check can release a submission after a network interruption", async ({ page }) => {
  await controlledStream(page);
  const checks: Route[] = [];
  let submission!: Route;
  await page.route("**/api/agent/runs", r => { submission = r; });
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
  await page.goto("/");
  await page.getByRole("textbox", { name: "本轮问题" }).fill(run.input);
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => !!submission).toBeTruthy();
  await page.route("**/api/agent/app", r => { checks.push(r); });
  for (const count of [1, 2]) {
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect.poll(() => checks.length).toBe(count);
  }
  await submission.fulfill({ status: 202, json: { session_id: "S1", run_id: "R1" } });
  await checks[0].fulfill({ json: { model_configured: true, viewer_key: "one" } });
  await checks[1].abort();
  await expect.poll(() => checks.length).toBe(3);
  await expect(page).toHaveURL(/\/$/);
  await checks[2].fulfill({ json: { model_configured: true, viewer_key: "one" } });
  await expect(page).toHaveURL(/\/chat\/S1$/);
});

test("viewer changes discard queued previews and reopen deep links as the new viewer", async ({ page }) => {
  const emit = await controlledStream(page);
  let viewer = "one";
  await page.route("**/api/agent/app", route =>
    route.fulfill({ json: { model_configured: true, viewer_key: viewer, name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", route =>
    route.fulfill({ json: viewer === "one" ? [summary] : [] }));
  await page.route("**/api/agent/sessions/S1", route => route.request().headers()["x-chat-viewer"] === "two"
    ? route.fulfill({ status: 404, json: {} })
    : route.fulfill({ json: { ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running" }] } }));
  await page.goto("/chat/S1");
  await expect(page.locator(".answer")).toContainText("分步操作");
  await page.getByRole("button", { name: "搜索会话" }).click();
  await page.getByRole("searchbox").fill("第一段");
  await expect(page.getByRole("dialog")).toContainText(summary.title);
  viewer = "two";
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.getByRole("alert")).toContainText("身份已变更");
  await emit("answer.preview", { run_id: "R1", n: 1, text: "旧预览" });
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.getByRole("button", { name: "重新打开助手" }).click();
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  await page.getByRole("button", { name: "搜索会话" }).click();
  await expect(page.getByRole("searchbox")).toHaveValue("");
  await expect(page.locator("body")).not.toContainText(/第一段会话|分步操作|旧预览/);
});

test("only stream progress resets backoff after repeated ready frames and disconnects", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await page.clock.pauseAt(new Date("2026-01-01T00:00:01Z"));
  const emit = await controlledStream(page);
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
  await page.goto("/chat/S1");
  const subscriptions = () => page.evaluate(() => window.sources.length);
  // Reconnection starts with identity verification, before the snapshot and next stream.
  await expect.poll(subscriptions).toBe(1);
  const requests = await page.evaluateHandle(() => {
    const fetch = window.fetch.bind(window);
    const counts = { rechecks: 0 };
    window.fetch = (input, init) => {
      if (String(input).endsWith("/app")) counts.rechecks++;
      return fetch(input, init);
    };
    return counts;
  });

  for (const [index, delay] of [1000, 2000, 1000].entries()) {
    await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: null, through: 0 }, undefined, index);
    if (index === 2) {
      await emit("run.accepted", {
        run_id: "R2", original_run_id: "R2", base_run_id: "R1", retry_of_run_id: null, input: "继续",
      }, 4, index);
      await expect(page.locator("main .question").last()).toHaveText("继续");
    }
    await page.evaluate(i => window.sources[i].close(), index);
    await page.clock.runFor(delay - 1);
    expect(await requests.evaluate(log => log.rechecks)).toBe(index);
    await page.clock.runFor(1);
    await expect.poll(subscriptions).toBe(index + 2);
  }
});

test("a pending reconnect and late snapshot cannot restore another viewer's conversation", async ({ page }) => {
  await page.clock.install();
  let viewer = "one";
  let late!: Route;
  let reads = 0;
  await page.route("**/api/agent/app", r =>
    r.fulfill({ json: { model_configured: true, viewer_key: viewer, name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [] }));
  await page.route("**/api/agent/sessions/S1", r => {
    reads++;
    if (reads === 1) return r.fulfill({ json: snapshot });
    if (reads === 2) late = r;
    else return r.fulfill({ status: 404, json: {} });
  });
  await page.route("**/events?*", r => r.abort());
  await page.goto("/chat/S1");
  await expect(page.locator(".answer")).toContainText("分步操作");
  await expect.poll(() => !!late).toBeTruthy();
  viewer = "two";
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await page.getByRole("button", { name: "重新打开助手" }).click();
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  await late.fulfill({ json: snapshot });
  await page.clock.fastForward(4000);
  await expect(page.locator("body")).not.toContainText("分步操作");
  expect(reads).toBe(3);
});

test("a previous viewer's outstanding submission and list cannot navigate or populate the new page", async ({ page }) => {
  let viewer = "one";
  let post!: Route;
  let list!: Route;
  await page.route("**/api/agent/app", r =>
    r.fulfill({ json: { model_configured: true, viewer_key: viewer, name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => {
    if (viewer === "one") list = r;
    else return r.fulfill({ json: [] });
  });
  await page.route("**/api/agent/runs", r => { post = r; });
  await page.goto("/");
  const input = page.getByRole("textbox", { name: "本轮问题" });
  await input.fill("前一个用户");
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => !!post && !!list).toBeTruthy();
  viewer = "two";
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("button", { name: "重新打开助手" }).click();
  await expect(input).toHaveValue("");
  await post.fulfill({ status: 202, json: { session_id: "S1", run_id: "R1" } });
  await list.fulfill({ json: [summary] });
  await page.getByRole("button", { name: "搜索会话" }).click();
  await expect(page.getByRole("dialog")).not.toContainText(summary.title);
  await expect(page).toHaveURL(/\/$/);
});

test("object denial preserves history, viewer_changed clears it without resubmitting", async ({ page }) => {
  await controlledStream(page);
  let submissions = 0;
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
  await page.route("**/api/agent/runs", r => ++submissions === 1
    ? r.fulfill({ status: 403, json: { code: "object_denied", detail: "没有此设备的权限" } })
    : r.fulfill({ status: 409, json: { code: "viewer_changed", detail: "身份已变更" } }));
  await page.goto("/chat/S1");
  await page.getByRole("textbox", { name: "本轮问题" }).fill("设备");
  const send = page.getByRole("button", { name: "发送" });
  await send.click();
  await expect(page.getByRole("alert")).toContainText("没有此设备的权限");
  await expect(page.locator(".answer")).toContainText("分步操作");
  await send.click();
  await expect(page.getByRole("alert")).toContainText("身份已变更");
  await expect(page.locator(".answer")).toHaveCount(0);
  expect(submissions).toBe(2);
});

test("access.closed discards queued frames, keeps authorized history and requires a manual reload", async ({ page }) => {
  const emit = await controlledStream(page);
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
  await page.goto("/chat/S1");
  await emit("access.closed", { code: "access_revoked" });
  await emit("run.accepted", { run_id: "R2", input: "迟到的提问" }, 4);
  await expect(page.getByRole("alert")).toContainText("无权继续访问");
  await expect(page.locator(".answer")).toContainText("分步操作");
  await expect(page.locator("body")).not.toContainText("迟到的提问");
  await page.getByRole("button", { name: "重新读取会话" }).click();
  await emit("access.closed", { code: "access_unavailable" }, undefined, 1);
  await expect(page.getByRole("alert")).toContainText("暂时无法核验权限");
  await expect(page.locator(".answer")).toHaveCount(0);
  await page.getByRole("button", { name: "重新打开助手" }).click();
  await emit("access.closed", { code: "access_denied" }, undefined, 2);
  await expect(page.getByRole("alert")).toContainText("无权使用助手");
  await expect(page.locator("body")).not.toContainText("分步操作");
});

test("missing close frame rechecks the viewer then reads a terminal snapshot without reconnecting", async ({ page }) => {
  const calls: string[] = [];
  await page.route("**/api/agent/app", r => {
    calls.push("app");
    return r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } });
  });
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", r => {
    const failed = calls.includes("events");
    calls.push("snapshot");
    return r.fulfill({ json: failed ? {
      ...snapshot, runs: [{ ...run, status: "failed", error: "无权继续访问", error_code: "access_revoked" }],
    } : { ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running" }] } });
  });
  await page.route("**/events?*", r => {
    calls.push("events");
    return r.abort();
  });
  await page.goto("/chat/S1");
  await expect(page.getByRole("alert")).toContainText("无权继续访问");
  expect(calls).toEqual(["app", "snapshot", "events", "app", "snapshot"]);
  await expect(page.getByRole("textbox", { name: "本轮问题" })).toBeEnabled();
});

for (const first of ["event", "response"]) {
  test("a live follow-up stays connected when the " + first + " arrives first", async ({ page }) => {
    const emit = await controlledStream(page);
    let reads = 0;
    await page.route("**/api/agent/sessions/S1", r => {
      reads++;
      return r.fulfill({ json: snapshot });
    });
    let post: Route;
    await page.route("**/api/agent/runs", r => { post = r; });
    await page.goto("/chat/S1");
    await emit("stream.ready", { cursor: "S1:3", active_run_id: null, through: 0 });
    const input = page.getByRole("textbox", { name: "本轮问题" });
    await input.fill("下一步");
    await page.getByRole("button", { name: "发送" }).click();
    await expect.poll(() => !!post).toBeTruthy();
    async function respond() {
      await post.fulfill({ status: 202, json: { session_id: "S1", run_id: "R2" } });
      await expect(input).toHaveValue("");
    }
    if (first === "response") await respond();
    await emit("run.accepted", {
      input: "下一步", run_id: "R2", base_run_id: "R1", retry_of_run_id: null, original_run_id: "R2",
    }, 4);
    await emit("run.started", { run_id: "R2" }, 5);
    await emit("answer.preview", { run_id: "R2", n: 1, text: "继续" });
    await expect(page.locator(".answer")).toHaveText(["分步操作", "继续"]);
    if (first === "event") await respond();
    await expect(page.getByRole("button", { name: "停止本轮" })).toBeEnabled();
    expect(reads).toBe(1);
  });
}

test("a preview gap reconnects from a snapshot and ignores late events from the same session", async ({ page }) => {
  const emit = await controlledStream(page);
  let reads = 0;
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: {
      ...snapshot, active_run_id: "R1", cursor: ++reads === 1 ? "S1:3" : "S1:4",
      runs: [{ ...run, status: "running", answer: reads === 1 ? "A" : "AB" }],
    },
  }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 1 });
  await emit("answer.preview", { run_id: "R1", n: 2, text: "B" });
  await expect(page.locator(".answer")).toHaveText("AB");
  await emit("answer.preview", { run_id: "R1", n: 4, text: "D" });
  await emit("stream.ready", { cursor: "S1:4", active_run_id: "R1", through: 2 }, undefined, 1);
  await emit("answer.preview", { run_id: "R1", n: 3, text: "C" }, undefined, 1);
  await expect(page.locator(".answer")).toHaveText("ABC");
  await emit("answer.preview", { run_id: "R1", n: 3, text: "迟到" });
  await emit("session.deleted", {}, 5);
  await emit("answer.preview", { run_id: "R1", n: 4, text: "D" }, undefined, 1);
  await expect(page.locator(".answer")).toHaveText("ABCD");
  expect(reads).toBe(2);
  await emit("session.deleted", {}, 5, 1);
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  await expect(page.locator(".answer")).toHaveCount(0);
});

async function previewBeforeFailedSnapshot(page: Page) {
  const emit = await controlledStream(page);
  let reads = 0;
  await page.route("**/api/agent/sessions/S1", r => ++reads === 1
    ? r.fulfill({ json: { ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "A" }] } })
    : r.fulfill({ status: 503, json: {} }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 1 });
  await emit("answer.delta", { run_id: "R1", first: 2, through: 2, text: "B" }, 4);
  await emit("answer.preview", { run_id: "R1", n: 3, text: "C" });
  await expect(page.locator(".answer")).toHaveText("ABC");
  return emit;
}

for (const reason of ["reset", "disconnect", "ended"]) {
  test(reason + " keeps only authoritative text while the next snapshot fails", async ({ page }) => {
    const emit = await previewBeforeFailedSnapshot(page);
    await page.route("**/api/agent/runs/R1", r => r.fulfill({ json: { ...run, answer: "终稿" } }));
    if (reason === "disconnect") {
      await page.evaluate(() => window.sources[0].error(new Error("disconnect")));
    } else {
      await emit(reason === "reset" ? "reset" : "run.ended", { run_id: "R1" }, 5);
    }
    await expect(page.getByText("读取会话失败，正在重新连接。")).toBeVisible();
    await expect(page.locator(".answer")).toHaveText(reason === "ended" ? "终稿" : "AB");
  });
}

for (const reason of ["disconnect", "reset", "access_revoked", "session.deleted"]) {
  test(reason + " during viewer verification cannot publish withheld content", async ({ page }) => {
    const emit = await previewBeforeFailedSnapshot(page);
    let check!: Route;
    const answer = page.locator(".answer");
    await page.route("**/api/agent/app", r => { check = r; }, { times: 1 });
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect.poll(() => !!check).toBeTruthy();
    await emit("answer.delta", { run_id: "R1", first: 3, through: 4, text: "CD" }, 5);
    if (reason === "disconnect") {
      await page.evaluate(() => window.sources[0].error(new Error("disconnect")));
    } else if (reason === "access_revoked") {
      await emit("access.closed", { code: reason });
    } else {
      await emit(reason, {}, 6);
    }
    const expected = reason === "session.deleted" ? [] : [reason === "access_revoked" ? "A" : "AB"];
    await expect(answer).toHaveText(expected);
    await check.fulfill({ json: { model_configured: true, viewer_key: "one" } });
    if (reason !== "disconnect") await emit("answer.preview", { run_id: "R1", n: 5, text: "迟到" });
    if (reason === "disconnect" || reason === "reset") {
      await expect(page.getByText("读取会话失败，正在重新连接。")).toBeVisible();
    }
    await expect(answer).toHaveText(expected);
  });
}

test("a conflicting confirmation discards previews and recovers the saved answer", async ({ page }) => {
  const emit = await controlledStream(page);
  let reads = 0;
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: ++reads === 1
      ? { ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "" }] }
      : { ...snapshot, cursor: "S1:7", runs: [{ ...run, answer: "已恢复" }] },
  }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
  await emit("answer.preview", { run_id: "R1", n: 1, text: "预览" });
  await emit("answer.preview", { run_id: "R1", n: 2, text: "旧末段" });
  await expect(page.locator(".answer")).toHaveText("预览旧末段");
  await emit("answer.delta", { run_id: "R1", first: 1, through: 1, text: "冲突" }, 4);
  await expect(page.locator(".answer")).toHaveText("已恢复");
  expect(reads).toBe(2);
});

test("live preview survives inherited SSE IDs, committed batches and repeated text", async ({ page }) => {
  // Keep this fixture open so synthetic EOF cannot retract the final unconfirmed preview.
  await page.addInitScript(() => {
    const fetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const result = await fetch(input, init);
      if (!String(input).includes("/events?")) return result;
      const bytes = new Uint8Array(await result.arrayBuffer());
      return new Response(new ReadableStream({ start(controller) { controller.enqueue(bytes); } }),
        { headers: result.headers });
    };
  });
  await page.route("**/api/agent/app", r => r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: { ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "已保存" }] },
  }));
  const frame = (type: string, fields: object, seq?: number) =>
    (seq ? "id: S1:" + seq + "\n" : "") + "event: " + type + "\ndata: " +
    JSON.stringify({ type, session_id: "S1", ...fields }) + "\n\n";
  const body = [
    frame("answer.delta", { run_id: "R1", text: "旧" }, 4),
    frame("stream.ready", { cursor: "S1:4", active_run_id: "R1", through: 3 }),
    frame("answer.delta", { run_id: "R1", first: 4, through: 4, text: "甲" }, 5),
    frame("answer.preview", { run_id: "R1", n: 4, text: "甲" }),
    frame("answer.preview", { run_id: "R1", n: 5, text: "甲" }),
    frame("answer.preview", { run_id: "R1", n: 6, text: "🌞" }),
    frame("answer.delta", { run_id: "R1", first: 5, through: 5, text: "甲" }, 6),
    frame("answer.delta", { run_id: "R1", first: 5, through: 5, text: "甲" }, 6),
    frame("answer.preview", { run_id: "R1", n: 6, text: "🌞" }),
    // Flush while the last preview is still unconfirmed.
    frame("run.stopping", { run_id: "R1" }, 7),
  ].join("");
  let live;
  await page.route("**/events?*", r => {
    live = new URL(r.request().url()).searchParams.get("live");
    return r.fulfill({ contentType: "text/event-stream", body });
  });
  await page.goto("/chat/S1");
  await expect(page.locator(".answer")).toHaveText("已保存旧甲甲🌞");
  await expect(page.getByRole("button", { name: "正在停止" })).toBeDisabled();
  expect(live).toBe("1");
});

test("consecutive 61-second session list reads publish each result and coalesce refreshes", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await page.clock.pauseAt(new Date("2026-01-01T00:00:01Z"));
  const reads: Route[] = [];
  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => { reads.push(r); });
  await page.goto("/");
  for (let i = 0; i < 3; i++) {
    await expect.poll(() => reads.length).toBe(i + 1);
    await page.evaluate(() => {
      window.dispatchEvent(new Event("focus"));
      window.dispatchEvent(new Event("focus"));
    });
    await page.clock.fastForward(61000);
    expect(reads).toHaveLength(i + 1);
    const title = "我的会话 " + (i + 1);
    await reads[i].fulfill({ json: [{ ...summary, title }] });
    await expect(page.getByRole("button", { name: title, exact: true })).toBeVisible();
  }
  // The third read also crossed a poll. Complete the one pending refresh before the next tick.
  await expect.poll(() => reads.length).toBe(4);
  await reads[3].fulfill({ json: [summary] });
  await expect(page.getByRole("button", { name: summary.title, exact: true })).toBeVisible();
  expect(reads).toHaveLength(4);
});

test("a deep link restores Markdown and accepts a follow-up using its session ID", async ({ page }) => {
  let submitted: unknown;
  await page.route("**/api/agent/app", (route) =>
    route.fulfill({ json: { model_configured: true, viewer_key: "one", name: "业务助手", welcome: "你好", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (route) => route.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (route) => route.fulfill({ json: snapshot }));
  await page.route("**/events?*", (route) =>
    route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }),
  );
  await page.route("**/api/agent/runs", (route) => {
    submitted = route.request().postDataJSON();
    return route.fulfill({ status: 202, json: { session_id: "S1", run_id: "R2" } });
  });
  await page.goto("/chat/S1");
  await expect(page.locator(".answer strong")).toHaveText("分步操作");
  await page.reload();
  await expect(page.getByText("如何上线", { exact: true })).toBeVisible();
  expect(submitted).toBeUndefined();
  await page.getByRole("textbox", { name: "本轮问题" }).fill("下一步");
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => submitted).toEqual({ input: "下一步", session_id: "S1" });
});

test("resumes at the saved cursor, ignores duplicate deltas and rebuilds after disconnect and cursor gaps", async ({
  page,
}) => {
  let reads = 0;
  const cursors: string[] = [];
  await page.route("**/api/agent/app", (route) =>
    route.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (route) => route.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (route) =>
    route.fulfill({
      json:
        ++reads === 1
          ? { ...snapshot, active_run_id: "R1", runs: [{ ...run, answer: "已保存", status: "running" }] }
          : reads === 2
            ? { ...snapshot, cursor: "S1:6", runs: [{ ...run, answer: "已保存增量" }] }
            : { ...snapshot, cursor: "S1:9", runs: [{ ...run, answer: "最终回答" }] },
    }),
  );
  await page.route("**/events?*", (route) => {
    cursors.push(new URL(route.request().url()).searchParams.get("after")!);
    const frame = 'id: S1:4\nevent: answer.delta\ndata: {"session_id":"S1","run_id":"R1","text":"增量"}\n\n';
    const body = cursors.at(-1) === "S1:6" ? frame.replace("S1:4", "S1:8") : frame + frame;
    return route.fulfill({ contentType: "text/event-stream", body });
  });
  await page.goto("/chat/S1");
  await expect(page.locator(".answer")).toHaveText("已保存增量");
  await expect(page.locator(".answer")).toHaveText("最终回答");
  await expect.poll(() => cursors.slice(0, 3)).toEqual(["S1:3", "S1:6", "S1:9"]);
  await page.reload();
  await expect(page.locator(".answer")).toHaveText("最终回答");
});

for (const width of [1280, 390]) {
  test("shared navigation and per-run details at width " + width, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 760 });
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const tool = {
      tool_call_id: "T1",
      name: "lookup",
      source: "local",
      status: "success",
      output: { count: 3 },
    };
    const rounds = [
      { ...run, tools: [tool] },
      { ...run, run_id: "R2", input: "继续", retry_of_run_id: "R1" },
    ];
    await page.route("**/api/agent/app", (route) =>
      route.fulfill({ json: { model_configured: true, viewer_key: "one", name: "业务助手", welcome: "欢迎", suggestions: [], tools: [] } }),
    );
    const more = Array.from({ length: 50 }, (_, i) => ({ ...summary, session_id: "extra-" + i, title: "历史 " + i }));
    await page.route("**/api/agent/sessions", (route) => route.fulfill({ json: [summary, ...more] }));
    await page.route("**/api/agent/sessions/S1", (route) => route.fulfill({ json: { ...snapshot, runs: rounds } }));
    await page.route("**/events?*", (route) =>
      route.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" }),
    );
    await page.goto("/");
    if (width < 600) await page.getByRole("button", { name: "展开会话栏" }).click();
    const about = page.getByRole("button", { name: "当前应用" });
    const position = await about.boundingBox();
    await page.getByRole("button", { name: "历史 49" }).scrollIntoViewIfNeeded();
    expect(await about.boundingBox()).toEqual(position);
    await about.click();
    await expect(page.getByRole("dialog")).toContainText("业务助手");
    await page.getByRole("button", { name: "关闭", exact: true }).click();
    await page.getByRole("button", { name: "搜索会话" }).click();
    await page.getByRole("searchbox", { name: "按标题搜索" }).fill("第一");
    await page.getByRole("dialog").getByRole("button", { name: "第一段会话" }).click();
    await expect(page).toHaveURL(/\/chat\/S1$/);
    await page.getByRole("button", { name: "复制会话链接" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(page.url());
    const firstStep = page.locator("article").first().locator(".step-trace .step-trigger");
    await expect(firstStep).toHaveAttribute("aria-expanded", "false");
    await firstStep.click();
    const firstTrace = page.locator("article").first().locator(".step-trace");
    await expect(firstTrace).toContainText("lookup");
    await expect(firstTrace).toContainText('"count": 3');
    await expect(firstTrace).not.toContainText("T1");
    await firstStep.click();
    await expect(firstStep).toHaveAttribute("aria-expanded", "false");
    if (width < 600) {
      const expand = page.getByRole("button", { name: "展开会话栏" });
      await expand.click();
      await expect(page.getByRole("button", { name: "收起会话栏" })).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(expand).toBeFocused();
    }
    await page.getByRole("button", { name: "复制回答" }).first().click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(run.answer);
    const outline = page.getByRole("button", { name: "打开提问目录" });
    if (width > 600) {
      await outline.hover();
      await expect(outline).toHaveAttribute("aria-expanded", "true");
      await page.locator("header").hover();
      await expect(outline).toHaveAttribute("aria-expanded", "false");
    }
    await outline.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "第 2 轮：继续" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(outline).toHaveAttribute("aria-expanded", "false");
    await outline.click();
    await page.getByRole("button", { name: "第 1 轮：如何上线" }).click();
    await expect(page).toHaveURL(/\/chat\/S1$/);
    if (width > 600) await page.getByRole("button", { name: "收起会话栏" }).click();
    await page.getByRole("button", { name: "开启新对话" }).click();
    await expect(page).toHaveURL(/\/$/);
    await page.goBack();
    await expect(page.locator(".answer")).toHaveCount(2);
  });
}

test("failed run retries explicitly and stopping targets only the new attempt", async ({ page }) => {
  let configured = false;
  let state = "failed";
  const commands: string[] = [];
  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: configured, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: {
        ...snapshot,
        active_run_id: state === "failed" ? null : "R2",
        runs: [
          { ...run, status: "failed", error: "模型流截断" },
          ...(state === "failed" ? [] : [{ ...run, run_id: "R2", status: state, retry_of_run_id: "R1" }]),
        ],
      },
    }),
  );
  await page.route("**/events?*", (r) => r.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" }));
  await page.route("**/api/agent/runs/R1/retry", (r) => {
    commands.push(r.request().method() + " retry R1");
    state = "running";
    return r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R2" } });
  });
  await page.route("**/api/agent/runs/R2/stop", (r) => {
    commands.push(r.request().method() + " stop R2");
    state = "stopping";
    return r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R2", status: "stopping" } });
  });
  await page.goto("/chat/S1");
  await expect(page.getByRole("alert")).toHaveText("模型流截断");
  const retry = page.getByRole("button", { name: "重试", exact: true });
  await expect(retry).toBeDisabled();
  configured = true;
  await refocus(page);
  await retry.click();
  await expect(page.locator("article")).toHaveCount(2);
  configured = false;
  await refocus(page);
  await expect(page.getByText(modelNotice)).toBeVisible();
  await page.getByRole("button", { name: "停止本轮" }).click();
  await expect(page.locator("article").last()).toContainText("正在停止");
  expect(commands).toEqual(["POST retry R1", "POST stop R2"]);
  await expect(page).toHaveURL(/\/chat\/S1$/);
});

test("deleting personal history requires confirmation and keeps deleted links readable as missing", async ({
  page,
}) => {
  let deletions = 0;
  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: deletions ? [] : [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) => {
    if (r.request().method() === "DELETE") {
      deletions++;
      return r.fulfill({ status: 204 });
    }
    return deletions ? r.fulfill({ status: 404, json: { error: "missing" } }) : r.fulfill({ json: snapshot });
  });
  await page.route("**/events?*", (r) => r.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" }));
  await page.goto("/chat/S1");
  await page.getByRole("button", { name: "删除会话" }).click();
  await expect(page.getByRole("dialog")).toContainText("历史记录");
  await page.getByRole("button", { name: "取消" }).click();
  expect(deletions).toBe(0);
  await page.getByRole("button", { name: "删除会话" }).click();
  await page.getByRole("button", { name: "确认删除" }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(deletions).toBe(1);
  await page.goto("/chat/S1");
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  await expect(page).toHaveURL(/\/chat\/S1$/);
});

for (const width of [1280, 390]) {
  test("switching away from an active session preserves isolation at width " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 760 });
    const requests: unknown[] = [];
    let bCreated = false;
    const bSummary = { ...summary, session_id: "S2", title: "第二段会话" };
    const bRun = { ...run, session_id: "S2", run_id: "RB", input: "另一个问题", answer: "独立回答" };
    await page.route("**/api/agent/app", (r) =>
      r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
    );
    await page.route("**/api/agent/sessions", (r) =>
      r.fulfill({ json: bCreated ? [bSummary, summary] : [summary] }),
    );
    await page.route("**/api/agent/sessions/S1", (r) =>
      r.fulfill({
        json: { ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "持续输出" }] },
      }),
    );
    await page.route("**/api/agent/sessions/S2", (r) =>
      r.fulfill({ json: { ...bSummary, cursor: "S2:3", context_head_run_id: "RB", runs: [bRun] } }),
    );
    await page.route("**/events?*", (r) =>
      r.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" }),
    );
    await page.route("**/api/agent/runs", (r) => {
      requests.push(r.request().postDataJSON());
      bCreated = true;
      return r.fulfill({ status: 202, json: { session_id: "S2", run_id: "RB" } });
    });
    await page.goto("/chat/S1");
    await expect(page.locator(".answer")).toHaveText("持续输出");
    await page.getByRole("button", { name: "开启新对话" }).click();
    await page.getByRole("textbox", { name: "本轮问题" }).fill("另一个问题");
    await page.getByRole("button", { name: "发送" }).click();
    await expect(page.locator(".answer")).toHaveText("独立回答");
    if (width < 600) await page.getByRole("button", { name: "展开会话栏" }).click();
    await page.getByRole("button", { name: "第一段会话" }).click();
    await page.reload();
    await expect(page.locator(".answer")).toHaveText("持续输出");
    expect(requests).toEqual([{ input: "另一个问题" }]);
  });
}

test("interleaved same-name calls keep separate outputs and failures on their original run", async ({
  page,
}) => {
  const events = [
    ["tool.started", { tool_call_id: "C1", name: "lookup", source: "local", status: "running" }],
    ["tool.started", { tool_call_id: "C2", name: "lookup", source: "local", status: "running" }],
    ["tool.output", { tool_call_id: "C2", output: "C2 output" }],
    ["tool.output", { tool_call_id: "C1", output: "C1 output" }],
    ["tool.finished", { tool_call_id: "C2", status: "error", output: "C2 error" }],
    ["tool.finished", { tool_call_id: "C1", status: "succeeded", output: { value: "C1 result" } }],
  ] as const;
  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: { ...snapshot, runs: [run, { ...run, run_id: "R2", status: "running" }], active_run_id: "R2" },
    }),
  );
  await page.route("**/events?*", (r) =>
    r.fulfill({
      contentType: "text/event-stream",
      body: events
        .map(
          ([type, payload], i) =>
            "id: S1:" +
            (i + 4) +
            "\nevent: " +
            type +
            "\ndata: " +
            JSON.stringify({ session_id: "S1", run_id: "R2", ...payload }) +
            "\n\n",
        )
        .join(""),
    }),
  );
  await page.goto("/chat/S1");
  await expect(page.locator("article").first().locator(".step-trace")).toHaveCount(0);
  const secondTrace = page.locator("article").last().locator(".step-trace");
  const trigger = secondTrace.locator(".step-trigger");
  await expect(trigger).toBeVisible();
  if ((await trigger.getAttribute("aria-expanded")) !== "true") {
    await trigger.click();
  }
  const calls = secondTrace.locator(".tool-item");
  await expect(calls).toHaveCount(2);
  await expect(calls.first()).toContainText("C1 result");
  await expect(calls.first()).toContainText("成功");
  await expect(calls.last()).toContainText("C2 error");
  await expect(calls.last()).toContainText("失败");
});

test("reused tool IDs retain both replies live, after reconnect and after refresh", async ({ page }) => {
  const initial = { tool_call_id: "call_1", reply_id: "A", name: "lookup", source: "local", status: "running", output: "a" };
  const precheck = { ...initial, reply_id: null, invocation_id: "check", initiator: "business", source: "mcp", status: "success", output: { state: "idle" } };
  const denied = { ...precheck, invocation_id: "blocked", initiator: "model", source: "unknown", status: "denied", output: "forbidden" };
  const first = { ...initial, status: "success", output: "ab" };
  const legacy = { ...initial, reply_id: null, name: "", source: "", status: "unknown", output: "c" };
  const second = { ...initial, reply_id: "B", name: "search", source: "mcp", status: "error", output: "b" };
  const cursors: string[] = [];
  let reads = 0;
  let allowReconnect!: () => void;
  const ready = new Promise<void>((resolve) => { allowReconnect = resolve; });
  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", async (r) => {
    const read = ++reads;
    if (read > 1) await ready;
    const tools = read === 1 ? [initial, { ...precheck, status: "running", output: null }, denied]
      : [first, precheck, denied, legacy, { ...second, output: read === 2 ? "b" : "saved" }];
    await r.fulfill({
      json: {
        ...snapshot,
        cursor: read === 1 ? "S1:3" : read === 2 ? "S1:9" : "S1:10",
        active_run_id: read < 3 ? "R1" : null,
        runs: [{ ...run, status: read < 3 ? "running" : "completed", tools }],
      },
    });
  });
  await page.route("**/events?*", (r) => {
    const cursor = new URL(r.request().url()).searchParams.get("after")!;
    cursors.push(cursor);
    const frame = (seq: number, type: string, fields: object) =>
      "id: S1:" + seq + "\nevent: " + type + "\ndata: " +
      JSON.stringify({ session_id: "S1", run_id: "R1", tool_call_id: "call_1", ...fields }) + "\n\n";
    let body = ": heartbeat\n\n";
    if (cursor === "S1:3") {
      body = frame(4, "tool.output", { reply_id: "A", output: "b" }) +
        frame(5, "tool.output", { output: "c" }) +
        frame(6, "tool.started", { reply_id: "B", name: "search", source: "mcp" }) +
        frame(7, "tool.finished", { invocation_id: "check", status: "success", output: { state: "idle" } }) +
        frame(8, "tool.finished", { reply_id: "A", name: "search", source: "mcp", status: "success" }) +
        frame(9, "tool.finished", { reply_id: "B", status: "error", output: "b" });
    } else if (cursor === "S1:9") {
      body = frame(10, "tool.finished", { reply_id: "B", name: "lookup", source: "local", status: "error", output: "saved" });
    }
    return r.fulfill({ contentType: "text/event-stream", body });
  });
  await page.goto("/chat/S1");
  const stepTrigger = page.locator("article .step-trace .step-trigger");
  if ((await stepTrigger.getAttribute("aria-expanded")) !== "true") {
    await stepTrigger.click();
  }
  const cards = page.locator(".step-trace .tool-item");
  async function check(expected: string) {
    await expect(cards).toHaveCount(5);
    await expect(cards.nth(3).locator("pre")).toHaveText("c");
    const check = cards.filter({ hasText: "业务预查" });
    await expect(check).toContainText("mcp");
    await expect(check.locator("pre")).toContainText('"state": "idle"');
    const blocked = cards.filter({ hasText: "调用被拒绝" });
    await expect(blocked).toContainText("unknown");
    await expect(blocked).toContainText("模型");
    await expect(blocked.locator("pre")).toHaveText("forbidden");
    const a = cards.filter({ hasText: "local" });
    await expect(a).toContainText("成功");
    await expect(a.locator("pre")).toHaveText("ab");
    const b = cards.filter({ hasText: "search" });
    await expect(b).toContainText("mcp");
    await expect(b).toContainText("失败");
    await expect(b.locator("pre")).toHaveText(expected);
  }
  try {
    await check("b");
  } finally {
    allowReconnect();
  }
  await check("saved");
  expect(cursors).toContain("S1:9");
  await page.reload();
  await stepTrigger.click();
  await check("saved");
  await expect.poll(() => cursors).toContain("S1:10");
});

test("touch outline jumps to the selected question and a live delta preserves its reading position", async ({
  browser,
  baseURL,
}) => {
  const context = await browser.newContext({
    baseURL,
    hasTouch: true,
    isMobile: true,
    viewport: { width: 390, height: 780 },
  });
  try {
    const page = await context.newPage();
    const rounds = Array.from({ length: 6 }, (_, i) => ({
      ...run,
      run_id: "R" + (i + 1),
      input: "问题 " + (i + 1),
      answer: "长回答的内容。".repeat(400),
      status: i === 5 ? "running" : "completed",
    }));
    await page.route("**/api/agent/app", (r) =>
      r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
    );
    await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
    await page.route("**/api/agent/sessions/S1", (r) =>
      r.fulfill({ json: { ...snapshot, active_run_id: "R6", runs: rounds } }),
    );
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/events?*", async (route) => {
      await held;
      await route.fulfill({
        contentType: "text/event-stream",
        body: 'id: S1:4\nevent: answer.delta\ndata: {"session_id":"S1","run_id":"R6","text":"尾部增量"}\n\n',
      });
    });
    await page.goto("/chat/S1");
    await page.getByRole("button", { name: "打开提问目录" }).tap();
    await page.locator("header strong").evaluate((el) =>
      el.addEventListener("pointerdown", (event) => event.preventDefault(), { once: true }),
    );
    await page.locator("header strong").tap();
    await expect(page.getByRole("button", { name: "打开提问目录" })).toHaveAttribute("aria-expanded", "false");
    await page.getByRole("button", { name: "打开提问目录" }).tap();
    await page.getByRole("button", { name: "第 2 轮：问题 2" }).tap();
    const area = page.locator(".scroll");
    const before = await area.evaluate((el) => el.scrollTop);
    expect(before).toBeGreaterThan(100);
    await expect(page.getByRole("button", { name: "返回最新回答" })).toBeVisible();
    release();
    await expect(page.locator(".answer").last()).toContainText("尾部增量");
    expect(await area.evaluate((el) => el.scrollTop)).toBe(before);
    await page.getByRole("button", { name: "返回最新回答" }).tap();
    await expect(page.getByRole("button", { name: "返回最新回答" })).toHaveCount(0);
    await expect(page).toHaveURL(/\/chat\/S1$/);
  } finally {
    await context.close();
  }
});

test("Bearer SSE resumes from the viewer snapshot under a nested page route", async ({ page }) => {
  const headers: Record<string, string>[] = [];
  await page.route("**/api/agent/app", r => r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", r => {
    headers.push(r.request().headers());
    return r.fulfill({ json: snapshot });
  });
  await page.route("**/api/agent/sessions/S1/events?*", r => {
    headers.push(r.request().headers());
    return r.fulfill({ contentType: "text/event-stream",
      body: ': heartbeat\r\nid: S1:4\r\nevent: session.deleted\r\ndata: {\r\ndata: "session_id":"S1"}\r\n\r\n' });
  });
  await page.goto("/tools/chat/S1?auth=bearer");
  await expect(page.getByRole("alert")).toContainText("会话不存在或已删除");
  expect(headers).toHaveLength(2);
  for (const request of headers)
    expect(request).toMatchObject({ authorization: "Bearer delegated-alice", "x-chat-viewer": "one" });
  expect(headers[1]).toMatchObject({ accept: "text/event-stream", "last-event-id": "S1:3" });
});

test("chat follows host tokens without styling the document or unrelated shell", async ({ page }) => {
  await controlledStream(page);
  await page.goto("/");
  const root = page.locator("#root .shell");
  await expect(root).toHaveCSS("color", "rgb(15, 17, 21)");
  await page.evaluate(() => {
    const host = document.querySelector<HTMLElement>("#root")!;
    host.style.cssText = "--app-color-brand: blue; --app-color-text: red; --app-font-family-sans: monospace; --app-color-bg-container: beige;";
    document.body.insertAdjacentHTML("beforeend", '<div id="other" class="shell"><button>Outside</button></div>');
  });
  await expect(root).toHaveCSS("color", "rgb(255, 0, 0)");
  await expect(root).toHaveCSS("background-color", "rgb(245, 245, 220)");
  await expect(root).toHaveCSS("font-family", "monospace");
  await expect(root.locator(".primary")).toHaveCSS("background-color", "rgb(0, 0, 255)");
  await expect(page.locator("#other")).toHaveCSS("display", "block");
  await expect(page.locator("html")).toHaveCSS("--ag-brand", "");
});

test("static HTML prototypes open offline without console or script errors", async ({ page }) => {
  for (const name of ["web-app.html", "chat-entries.html"]) {
    const errors: string[] = [];
    const onPageError = (err: Error) => errors.push(err.message);
    const onConsole = (msg: { type: () => string; text: () => string }) => {
      if (msg.type() === "error") errors.push(msg.text());
    };
    page.on("pageerror", onPageError);
    page.on("console", onConsole);
    try {
      const filePath = path.resolve("../docs/prototype", name).replaceAll("\\", "/");
      await page.goto("file:///" + filePath);
      await expect(page.locator("body")).not.toBeEmpty();
      expect(errors).toEqual([]);
    } finally {
      page.off("pageerror", onPageError);
      page.off("console", onConsole);
    }
  }
});

test("prototype links switch between a conversation deep link and embedded entries", async ({ page }) => {
  const origin = "http://127.0.0.1:4178";
  const prototypes = path.resolve("../docs/prototype");
  await page.route(origin + "/**", route => {
    const pathname = new URL(route.request().url()).pathname;
    const file = pathname.startsWith("/chat/") ? "web-app.html" : pathname.slice(1);
    if (file !== "web-app.html" && file !== "chat-entries.html") return route.abort();
    return route.fulfill({ path: path.join(prototypes, file) });
  });

  await page.goto(origin + "/chat/s_a08_flagship");
  await page.getByRole("link", { name: "嵌入态原型 →" }).click();
  await expect(page).toHaveURL(origin + "/chat-entries.html");
  await page.getByRole("link", { name: "← 独立完整页原型" }).click();
  await expect(page).toHaveURL(origin + "/web-app.html");
  await expect(page.locator("#chatStage")).toBeVisible();
});

test("sidebar groups sessions by local day, refreshes across midnight, and blocks deleting active runs", async ({ page }) => {
  await page.clock.install({ time: new Date(2026, 11, 24, 23, 59, 0) });
  const sessions = [
    { session_id: "S-today", title: "今日会话", updated_at: new Date(2026, 11, 24, 10, 0, 0).toISOString(), active_run_id: "R-live" },
    { session_id: "S-yest", title: "昨日会话", updated_at: new Date(2026, 11, 23, 15, 0, 0).toISOString(), active_run_id: null },
    { session_id: "S-week", title: "本周会话", updated_at: new Date(2026, 11, 20, 9, 0, 0).toISOString(), active_run_id: null },
    { session_id: "S-old", title: "更早会话", updated_at: new Date(2026, 10, 1, 9, 0, 0).toISOString(), active_run_id: null },
  ];
  await page.route("**/api/agent/app", r => r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }));
  await page.route("**/api/agent/sessions", r => r.fulfill({ json: sessions }));
  await page.goto("/");

  const labels = page.locator(".session-group-label");
  await expect(labels).toHaveText(["今天", "昨天", "7 天内", "更早"]);
  await expect(page.getByRole("region", { name: "今天" })).toContainText("今日会话");
  await expect(page.getByRole("region", { name: "昨天" })).toContainText("昨日会话");
  await expect(page.getByRole("region", { name: "7 天内" })).toContainText("本周会话");
  await expect(page.getByRole("region", { name: "更早" })).toContainText("更早会话");

  // Active session cannot be deleted even on hover; idle session delete is enabled on hover.
  const activeItem = page.locator(".session-item", { hasText: "今日会话" });
  await activeItem.hover();
  await expect(activeItem.getByRole("button", { name: "删除会话" })).toBeDisabled();
  const idleItem = page.locator(".session-item", { hasText: "昨日会话" });
  await idleItem.hover();
  await expect(idleItem.getByRole("button", { name: "删除会话" })).toBeEnabled();

  // Advance clock across midnight and trigger focus -> "今日会话" moves into "昨天".
  await page.clock.setFixedTime(new Date(2026, 11, 25, 0, 1, 0));
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(labels).toHaveText(["昨天", "7 天内", "更早"]);
  await expect(page.getByRole("region", { name: "昨天" })).toContainText("今日会话");
  await expect(page.getByRole("region", { name: "7 天内" })).toContainText("昨日会话");
});

test("standalone theme switches between light, dark, and system with localStorage persistence", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await controlledStream(page);
  await page.goto("/");
  const root = page.locator(".agent-chat-root.shell");
  const themeGroup = page.getByRole("group", { name: "外观主题" });

  // Default is system (auto) -> light
  await expect(themeGroup.getByRole("button", { name: "系统" })).toHaveAttribute("aria-pressed", "true");
  await expect(root).toHaveAttribute("data-ag-theme", "light");
  await expect(root).toHaveCSS("background-color", "rgb(255, 255, 255)");

  // Switch to dark and reload to confirm persistence
  await themeGroup.getByRole("button", { name: "深色" }).click();
  await expect(root).toHaveAttribute("data-ag-theme", "dark");
  await expect(root).toHaveCSS("background-color", "rgb(21, 21, 23)");
  expect(await page.evaluate(() => localStorage.getItem("agent-chat-theme"))).toBe("dark");
  await page.reload();
  await expect(root).toHaveAttribute("data-ag-theme", "dark");
  await expect(themeGroup.getByRole("button", { name: "深色" })).toHaveAttribute("aria-pressed", "true");

  // Switch back to system and emulate dark prefers-color-scheme
  await themeGroup.getByRole("button", { name: "系统" }).click();
  await expect(root).toHaveAttribute("data-ag-theme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(root).toHaveAttribute("data-ag-theme", "dark");

  // Explicit light overrides dark system preference
  await themeGroup.getByRole("button", { name: "浅色" }).click();
  await expect(root).toHaveAttribute("data-ag-theme", "light");
  expect(await page.evaluate(() => localStorage.getItem("agent-chat-theme"))).toBe("light");
});

test("collapsed narrow rail provides expand, search, and new chat actions", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 760 });
  await controlledStream(page);
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
  await page.goto("/chat/S1");

  await page.getByRole("button", { name: "收起会话栏" }).click();
  const rail = page.getByRole("toolbar", { name: "快捷导航" });
  await expect(rail).toBeVisible();
  await expect(rail.getByRole("button", { name: "展开会话栏" })).toBeVisible();
  await expect(rail.getByRole("button", { name: "搜索会话" })).toBeVisible();
  await expect(rail.getByRole("button", { name: "开启新对话" })).toBeVisible();

  await rail.getByRole("button", { name: "搜索会话" }).click();
  await expect(page.getByRole("dialog", { name: "搜索会话" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await rail.getByRole("button", { name: "开启新对话" }).click();
  await expect(page).toHaveURL(/\/$/);
  await rail.getByRole("button", { name: "展开会话栏" }).click();
  await expect(page.getByRole("complementary", { name: "我的会话" })).toBeVisible();
});

test("waiting indicator renders while accepted or running with no output yet and clears on first chunk", async ({ page }) => {
  const emit = await controlledStream(page);
  const emptyActive = { ...run, run_id: "R-wait", original_run_id: "R-wait", status: "running", answer: "", tools: [] };
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: { ...snapshot, active_run_id: "R-wait", runs: [emptyActive] },
  }));
  await page.goto("/chat/S1");
  await expect(page.locator(".waiting-box")).toBeVisible();
  await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: "R-wait", through: 0 });
  await emit("answer.preview", { run_id: "R-wait", n: 1, text: "已收到响应" });
  await expect(page.locator(".answer")).toHaveText("已收到响应");
  await expect(page.locator(".waiting-box")).toHaveCount(0);
});

for (const status of [401, 403, 409]) {
  test("SSE HTTP " + status + " closes the viewer without retry", async ({ page }) => {
    await page.clock.install();
    await page.route("**/api/agent/app", r => r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }));
    await page.route("**/api/agent/sessions", r => r.fulfill({ json: [summary] }));
    await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
    let attempts = 0;
    await page.route("**/events?*", r => {
      attempts++;
      return r.fulfill({ status, json: { code: status === 409 ? "viewer_changed" : undefined, detail: "登录失效" } });
    });
    await page.goto("/chat/S1?auth=bearer");
    await expect(page.getByRole("alert")).toContainText(status === 409 ? "身份已变更" : "登录失效");
    await page.clock.runFor(10_000);
    await expect(page.locator("article")).toHaveCount(0);
    expect(attempts).toBe(1);
  });
}

test("ordinary view omits RunDetails and internal IDs; StepTrace shimmers while running and auto-collapses", async ({ page }) => {
  const emit = await controlledStream(page);
  const plainRun = {
    ...run,
    run_id: "RUN_SECRET_PLAIN",
    original_run_id: "RUN_SECRET_PLAIN",
    base_run_id: "BASE_SECRET_0",
    retry_of_run_id: "RETRY_SECRET_0",
    input: "普通提问",
    answer: "直接回答",
    status: "failed",
    error: "一般性失败提示",
    tools: [],
  };
  const activeRun = {
    ...run,
    run_id: "RUN_SECRET_TOOL",
    original_run_id: "RUN_SECRET_TOOL",
    base_run_id: "BASE_SECRET_1",
    input: "需要工具",
    answer: "",
    status: "running",
    tools: [
      {
        invocation_id: "INV_SECRET_1",
        tool_call_id: "TC_SECRET_1",
        initiator: "model",
        name: "device_probe",
        source: "local",
        status: "running",
        output: null,
        output_status: null,
      },
    ],
  };
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: {
        ...snapshot,
        session_id: "S1",
        context_head_run_id: "HEAD_SECRET_9",
        active_run_id: "RUN_SECRET_TOOL",
        runs: [plainRun, activeRun],
      },
    }),
  );
  await page.goto("/chat/S1");

  // No RunDetails button/drawer and no Debug button in ordinary mode.
  await expect(page.getByRole("button", { name: "运行详情" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "调试信息" })).toHaveCount(0);

  // Plain turn with 0 tools renders no StepTrace.
  const firstTurn = page.locator("article").first();
  await expect(firstTurn.locator(".step-trace")).toHaveCount(0);
  await expect(firstTurn.getByRole("alert")).toHaveText("一般性失败提示");

  // Active tool turn shows expanded shimmering StepTrace while running with no answer yet.
  const secondTurn = page.locator("article").nth(1);
  const trigger = secondTurn.locator(".step-trace .step-trigger");
  await expect(trigger).toBeVisible();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  await expect(trigger.locator(".shimmer-text")).toContainText("device_probe");

  // Ordinary visible text must NEVER leak internal IDs.
  const bodyText = await page.locator("body").innerText();
  for (const secret of [
    "RUN_SECRET_PLAIN",
    "RUN_SECRET_TOOL",
    "BASE_SECRET_0",
    "BASE_SECRET_1",
    "RETRY_SECRET_0",
    "HEAD_SECRET_9",
    "INV_SECRET_1",
    "TC_SECRET_1",
  ]) {
    expect(bodyText).not.toContain(secret);
  }

  // Finish tool with failure + start stable answer -> StepTrace auto-collapses with failure badge.
  await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: "RUN_SECRET_TOOL", through: 0 });
  await emit(
    "tool.finished",
    {
      run_id: "RUN_SECRET_TOOL",
      invocation_id: "INV_SECRET_1",
      tool_call_id: "TC_SECRET_1",
      name: "device_probe",
      source: "local",
      status: "error",
      output: null,
      output_status: null,
    },
    4,
  );
  await emit("answer.preview", { run_id: "RUN_SECRET_TOOL", n: 1, text: "已根据工具结果整理回答" });
  await expect(secondTurn.locator(".answer")).toHaveText("已根据工具结果整理回答");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await expect(trigger).toContainText("已执行 1 项步骤");
  await expect(trigger).toContainText(/失败|异常/);

  // Expanding shows execution status without mislabeling failed empty output as hidden or empty set.
  await trigger.click();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  const item = secondTurn.locator(".step-trace .tool-item");
  await expect(item).toContainText("device_probe");
  await expect(item).toContainText("失败");
  await expect(item).not.toContainText("结果已按业务规则隐藏");
  await expect(item).not.toContainText("有效空结果");
  await expect(item).not.toContainText("TC_SECRET_1");
  await expect(item).not.toContainText("INV_SECRET_1");
});

test("StepTrace renders all five output_status states, empty collections, and ToolRenderer isolation across SSE", async ({ page }) => {
  const emit = await controlledStream(page);
  const runningToolRun = {
    ...run,
    run_id: "R-matrix",
    original_run_id: "R-matrix",
    input: "检查五类输出状态",
    answer: "",
    status: "running",
    tools: [
      {
        invocation_id: "inv-ok",
        tool_call_id: "tc-ok",
        initiator: "model",
        name: "probe_public",
        source: "local",
        status: "running",
        output: null,
        output_status: null,
      },
      {
        invocation_id: "inv-throw",
        tool_call_id: "tc-throw",
        initiator: "model",
        name: "probe_public",
        source: "local",
        status: "running",
        output: null,
        output_status: null,
      },
      {
        invocation_id: "inv-empty-arr",
        tool_call_id: "tc-empty-arr",
        initiator: "model",
        name: "probe_empty_arr",
        source: "local",
        status: "success",
        output: [],
        output_status: "available",
      },
      {
        invocation_id: "inv-empty-obj",
        tool_call_id: "tc-empty-obj",
        initiator: "model",
        name: "probe_empty_obj",
        source: "local",
        status: "success",
        output: {},
        output_status: "available",
      },
      {
        invocation_id: "inv-trunc",
        tool_call_id: "tc-trunc",
        initiator: "model",
        name: "probe_trunc",
        source: "local",
        status: "running",
        output: null,
        output_status: null,
      },
      {
        invocation_id: "inv-hidden",
        tool_call_id: "tc-hidden",
        initiator: "model",
        name: "probe_public",
        source: "local",
        status: "running",
        output: "transient-preview",
        output_status: null,
      },
      {
        invocation_id: "inv-large",
        tool_call_id: "tc-large",
        initiator: "model",
        name: "probe_public",
        source: "local",
        status: "running",
        output: null,
        output_status: null,
      },
      {
        invocation_id: "inv-conv",
        tool_call_id: "tc-conv",
        initiator: "model",
        name: "probe_public",
        source: "local",
        status: "running",
        output: null,
        output_status: null,
      },
    ],
  };

  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: { ...snapshot, active_run_id: "R-matrix", runs: [runningToolRun] },
    }),
  );
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: "R-matrix", through: 0 });
  await emit("tool.finished", {
    run_id: "R-matrix", invocation_id: "inv-ok", tool_call_id: "tc-ok",
    name: "probe_public", source: "local", status: "success",
    output: "CUSTOM_OK", output_status: "available",
  }, 4);
  await emit("tool.finished", {
    run_id: "R-matrix", invocation_id: "inv-throw", tool_call_id: "tc-throw",
    name: "probe_public", source: "local", status: "success",
    output: "CUSTOM_THROW", output_status: "available",
  }, 5);
  await emit("tool.finished", {
    run_id: "R-matrix", invocation_id: "inv-trunc", tool_call_id: "tc-trunc",
    name: "probe_trunc", source: "local", status: "success",
    output: "PARTIAL_TRUNCATED_TEXT", output_status: "truncated",
  }, 6);
  await emit("tool.finished", {
    run_id: "R-matrix", invocation_id: "inv-hidden", tool_call_id: "tc-hidden",
    name: "probe_public", source: "local", status: "success",
    output: null, output_status: "hidden",
  }, 7);
  await emit("tool.finished", {
    run_id: "R-matrix", invocation_id: "inv-large", tool_call_id: "tc-large",
    name: "probe_public", source: "local", status: "success",
    output: null, output_status: "too_large",
  }, 8);
  await emit("tool.finished", {
    run_id: "R-matrix", invocation_id: "inv-conv", tool_call_id: "tc-conv",
    name: "probe_public", source: "local", status: "success",
    output: null, output_status: "conversion_failed",
  }, 9);
  await emit("answer.preview", { run_id: "R-matrix", n: 1, text: "全部工具核对完毕" });

  const trigger = page.locator("article .step-trace .step-trigger");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await expect(trigger).toContainText("已执行 8 项步骤");
  await trigger.click();

  const items = page.locator("article .step-trace .tool-item");
  await expect(items).toHaveCount(8);
  // 1. available + custom ToolRenderer
  await expect(items.nth(0).getByTestId("custom-tool-ok")).toHaveText("Custom probe (available)");
  // 2. available + throwing ToolRenderer falls back to default <pre>
  await expect(items.nth(1).locator("pre")).toHaveText("CUSTOM_THROW");
  // 3 & 4. available empty [] and {} explicitly displayed as valid empty results
  await expect(items.nth(2)).toContainText("有效空结果");
  await expect(items.nth(2).locator("pre")).toHaveText("[]");
  await expect(items.nth(3)).toContainText("有效空结果");
  await expect(items.nth(3).locator("pre")).toHaveText("{}");
  // 5. truncated shows fixed notice + truncated content
  await expect(items.nth(4)).toContainText("内容已截断，仅展示部分公开结果");
  await expect(items.nth(4).locator("pre")).toHaveText("PARTIAL_TRUNCATED_TEXT");
  // 6, 7, 8. hidden / too_large / conversion_failed show exact notices and NEVER invoke ToolRenderer
  await expect(items.nth(5)).toContainText("结果已按业务规则隐藏");
  await expect(items.nth(5)).not.toContainText("transient-preview");
  await expect(items.nth(6)).toContainText("结果数据量过大，未在对话中展示");
  await expect(items.nth(7)).toContainText("公开结果转换失败，无法展示");
  await expect(page.locator("article .step-trace")).not.toContainText("SHOULD_NEVER_RENDER");
});

for (const mode of ["1", "prop"]) {
  test("DebugPopover mounts only when debug is enabled (?debug=" + mode + ") and copies IDs without leaking usage/audit", async ({ page, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const debugRun = {
      ...run,
      run_id: "R_DBG_2",
      original_run_id: "R_DBG_1",
      base_run_id: "R_BASE_0",
      retry_of_run_id: "R_DBG_1",
      status: "completed",
      tools: [
        {
          invocation_id: "INV_DBG_77",
          tool_call_id: "TC_DBG_88",
          initiator: "model",
          name: "lookup",
          source: "local",
          status: "success",
          output: "OK",
          output_status: "available",
        },
      ],
    };
    await page.route("**/api/agent/app", (r) =>
      r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "业务助手", welcome: "欢迎", suggestions: [], tools: [] } }),
    );
    await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
    await page.route("**/api/agent/sessions/S1", (r) =>
      r.fulfill({
        json: { ...snapshot, context_head_run_id: "R_HEAD_9", runs: [debugRun] },
      }),
    );
    await page.route("**/events?*", (r) =>
      r.fulfill({ contentType: "text/event-stream", body: ": ping\n\n" }),
    );

    await page.goto("/chat/S1?debug=" + mode);
    const dbgBtn = page.getByRole("button", { name: "调试信息" });
    await expect(dbgBtn).toBeVisible();
    await dbgBtn.click();

    const dialog = page.getByRole("dialog", { name: "调试信息" });
    await expect(dialog).toBeVisible();
    for (const val of ["R_DBG_2", "S1", "completed", "R_BASE_0", "R_HEAD_9", "R_DBG_1", "TC_DBG_88", "local", "INV_DBG_77"]) {
      await expect(dialog).toContainText(val);
    }

    // Strict confidentiality boundary (ADR 0024): zero token/budget/audit fields.
    const text = await dialog.innerText();
    for (const forbidden of ["input_tokens", "output_tokens", "token_limit", "model_calls", "usage_state", "budget_exceeded", "internal_reason", "owner_id", "upstream_state"]) {
      expect(text).not.toContain(forbidden);
    }

    // One-click copy works for run_id and tool_call_id.
    await dialog.getByRole("button", { name: "复制 run_id" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("R_DBG_2");
    await dialog.getByRole("button", { name: "复制 session_id" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("S1");
    await dialog.getByRole("button", { name: "复制 tool_call_id TC_DBG_88" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("TC_DBG_88");

    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(dbgBtn).toBeFocused();
  });
}

test("transport refreshes synchronous headers and preserves explicit viewer and cursor values", async ({ page }) => {
  await page.goto("/embedded?drawer");
  const result = await page.evaluate(async url => {
    const { createTransport }: typeof import("../../../frontend-module") = await import(url);
    const requests: Request[] = [];
    window.fetch = async (input, init) => {
      const request = new Request(input, init);
      requests.push(request);
      if (!request.headers.has("accept")) return Response.json({ ok: true });
      return new Response("id: S:8\nevent: one\ndata: A\n\nid: bad\0id\ndata: B\ndata: C\n\ndata: incomplete",
        { headers: { "Content-Type": "text/event-stream; charset=utf-8" } });
    };
    let token = "first";
    const transport = createTransport({
      baseUrl: "https://example.test/api/agent/",
      getAuthHeaders: () => ({ authorization: token, "x-chat-viewer": "stale" }),
      credentials: "include",
    });
    const headers = { "X-Chat-Viewer": "current" };
    const app = await transport.request("/app", { headers });
    token = "second";
    const frames: unknown[] = [];
    await new Promise<void>((resolve, reject) => {
      transport.subscribe("events", {
        headers, lastEventId: "S:7", signal: new AbortController().signal,
        onEvent: frame => frames.push(frame),
        onAuthError: reject,
        onError: () => resolve(),
      });
    });
    return {
      app, frames,
      requests: requests.map(r => ({ url: r.url, credentials: r.credentials, headers: Object.fromEntries(r.headers) })),
    };
  }, "/@fs/" + path.resolve("../frontend-module/index.ts").replaceAll("\\", "/"));
  expect(result.app).toEqual({ ok: true });
  expect(result.frames).toEqual([
    { type: "one", data: "A", lastEventId: "S:8" },
    { type: "message", data: "B\nC", lastEventId: "S:8" },
  ]);
  expect(result.requests).toMatchObject([
    { url: "https://example.test/api/agent/app", credentials: "include",
      headers: { authorization: "first", "x-chat-viewer": "current" } },
    { url: "https://example.test/api/agent/events", credentials: "include",
      headers: { authorization: "second", "x-chat-viewer": "current", "last-event-id": "S:7" } },
  ]);
});

test("UI07: citations render only verified AST badges, show hover/focus preview cards, and open sources panel adaptively", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 760 });
  const originalRequests: string[] = [];
  const citations = [
    {
      number: 1,
      library: "safety",
      document_id: "doc-1",
      chunk_id: "chunk-1",
      title: "A08 安全维护规程",
      version: "v2.3",
      location: { page: 18 },
      paths: [],
    },
    {
      number: 2,
      library: "ops",
      document_id: "doc-2",
      chunk_id: "chunk-2",
      title: "巡检交接细则",
      location: { section: 3 },
      paths: [],
    },
  ];
  const citedRun = {
    ...run,
    run_id: "R-cite",
    original_run_id: "R-cite",
    input: "请按规程说明处置步骤",
    answer:
      "规程要求立即停机[1]并登记巡检单[2]，未核验编号[99]应保持纯文本。" +
      "行内代码 `arr[0]` 与 `items[1]`，行内公式 $x[1] = 0$。\n\n" +
      "```js\nconst first = arr[0];\nconst second = arr[1];\n```",
    status: "completed",
    citations,
  };
  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({ json: { ...snapshot, runs: [citedRun] } }),
  );
  await page.route("**/events?*", (r) =>
    r.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }),
  );
  await page.route("**/citations/*/original", (r) => {
    originalRequests.push(r.request().url());
    return r.fulfill({ json: { url: "https://docs.example.test/doc" } });
  });

  await page.goto("/chat/S1");
  const article = page.locator("article#R-cite");
  const badges = article.locator(".cite-badge");
  await expect(badges).toHaveCount(2);
  await expect(badges.nth(0)).toHaveText("1");
  await expect(badges.nth(1)).toHaveText("2");

  // Unverified [99], inline code, fenced code, and math must stay plain text with zero citation badges inside.
  await expect(article.locator(".answer")).toContainText("[99]");
  await expect(article.locator("code .cite-badge")).toHaveCount(0);
  await expect(article.locator(".math-inline .cite-badge")).toHaveCount(0);
  await expect(article.locator("code.inline").nth(0)).toHaveText("arr[0]");
  await expect(article.locator("code.inline").nth(1)).toHaveText("items[1]");

  // Hovering badge [1] shows viewport-clamped preview card with metadata and open button.
  await badges.nth(0).hover();
  const hoverCard1 = page.getByRole("dialog", { name: /引用 1/ });
  await expect(hoverCard1).toBeVisible();
  await expect(hoverCard1).toContainText("A08 安全维护规程");
  await expect(hoverCard1).toContainText("safety");
  await expect(hoverCard1).toContainText("v2.3");
  await expect(hoverCard1).toContainText("第 18 页");
  await expect(hoverCard1.getByRole("button", { name: "打开原文" })).toBeVisible();
  const box = await hoverCard1.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.y).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(1280);
  expect(box!.y + box!.height).toBeLessThanOrEqual(760);

  // Focusing badge [2] opens its preview card; Escape closes it.
  await badges.nth(1).focus();
  const hoverCard2 = page.getByRole("dialog", { name: /引用 2/ });
  await expect(hoverCard2).toBeVisible();
  await expect(hoverCard2).toContainText("巡检交接细则");
  await expect(hoverCard2).toContainText("ops");
  await expect(hoverCard2).toContainText("第 3 节");
  await page.keyboard.press("Escape");
  await expect(hoverCard2).toHaveCount(0);

  // Zero /original prefetch during render, hover, and focus.
  expect(originalRequests).toHaveLength(0);

  // Clicking summary pill opens wide-screen right side sources panel.
  const summaryPill = article.getByRole("button", { name: "已参考 2 份资料" });
  await expect(summaryPill).toBeVisible();
  await summaryPill.click();
  const sidePanel = page.getByRole("complementary", { name: "参考资料" });
  await expect(sidePanel).toBeVisible();
  await expect(sidePanel).toContainText("A08 安全维护规程");
  await expect(sidePanel).toContainText("巡检交接细则");
  await expect(sidePanel.getByRole("button", { name: "打开原文" })).toHaveCount(2);
  await sidePanel.getByRole("button", { name: "关闭参考资料" }).click();
  await expect(sidePanel).toHaveCount(0);

  // Embedded surface expands inline sources list adaptively with no horizontal overflow.
  await page.goto("/embedded?sid=S1");
  const embPill = page.locator(".chat-panel").getByRole("button", { name: "已参考 2 份资料" });
  await expect(embPill).toBeVisible();
  await embPill.click();
  const inlineSources = page.locator(".chat-panel").getByRole("region", { name: "参考资料" });
  await expect(inlineSources).toBeVisible();
  await expect(inlineSources).toContainText("A08 安全维护规程");
  await expect(inlineSources).toContainText("巡检交接细则");
  const overflow = await page.locator(".chat-panel").evaluate((el) => el.scrollWidth > el.clientWidth);
  expect(overflow).toBe(false);
  expect(originalRequests).toHaveLength(0);
});

test("UI07: strict-grounding waiting state stays visible after tools finish and run.ended syncs citations", async ({ page }) => {
  const emit = await controlledStream(page);
  const strictRun = {
    ...run,
    run_id: "R-strict",
    original_run_id: "R-strict",
    status: "running",
    answer: "",
    citations: [],
    tools: [
      {
        tool_call_id: "k1",
        name: "search_knowledge",
        source: "knowledge",
        status: "succeeded",
        output: { hits: 1 },
        output_status: "available",
      },
    ],
  };
  const finalCitation = {
    number: 1,
    library: "safety",
    document_id: "doc-strict",
    chunk_id: "c-strict",
    title: "强制依据规程",
    location: { page: 9 },
    paths: [],
  };
  let completed = false;
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: {
        ...snapshot,
        active_run_id: completed ? null : "R-strict",
        runs: [
          completed
            ? { ...strictRun, status: "completed", answer: "核验放行结论[1]。", citations: [finalCitation] }
            : strictRun,
        ],
      },
    }),
  );
  await page.route("**/api/agent/runs/R-strict", (r) => {
    completed = true;
    return r.fulfill({
      json: { ...strictRun, status: "completed", answer: "核验放行结论[1]。", citations: [finalCitation] },
    });
  });

  await page.goto("/chat/S1");
  // Even after search_knowledge finished, strict grounding hold shows clear waiting box (not blank).
  await expect(page.locator(".waiting-box")).toBeVisible();
  await expect(page.locator(".waiting-box")).toContainText("核验");

  await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: "R-strict", through: 0 });
  await emit("answer.delta", { run_id: "R-strict", text: "核验放行结论[1]。", first: 1, through: 1 }, 4);
  await emit("run.ended", { run_id: "R-strict", status: "completed", error: null }, 5);

  await expect(page.locator(".waiting-box")).toHaveCount(0);
  await expect(page.locator("article#R-strict .cite-badge")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "已参考 1 份资料" })).toBeVisible();

  // Reconnect / reload keeps identical citation snapshot.
  await page.reload();
  await expect(page.locator("article#R-strict .cite-badge")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "已参考 1 份资料" })).toBeVisible();
});

test("UI07: openCitationOriginal fetches live without caching, isolates 404/403/503 via /app verify, and closes only on global revocation", async ({ page }) => {
  await page.addInitScript(() => {
    const opened: Array<{ url: string; target?: string; features?: string }> = [];
    (window as unknown as { __openedTabs: typeof opened }).__openedTabs = opened;
    window.open = ((url?: string | URL, target?: string, features?: string) => {
      opened.push({ url: String(url ?? ""), target, features });
      return null;
    }) as typeof window.open;
  });

  const citations = [
    {
      number: 1,
      library: "safety",
      document_id: "doc-ok",
      chunk_id: "c1",
      title: "公开操作规程",
      location: { page: 5 },
      paths: [],
    },
    {
      number: 2,
      library: "safety",
      document_id: "doc-gated",
      chunk_id: "c2",
      title: "受限文档",
      location: { page: 12 },
      paths: [],
    },
  ];
  const citedRun = {
    ...run,
    run_id: "R-auth",
    original_run_id: "R-auth",
    answer: "参见公开规程[1]与受限文档[2]。",
    status: "completed",
    citations,
  };

  let appStatus = 200;
  let appVerifyCount = 0;
  const originalHits: number[] = [];
  let okClicks = 0;
  let gatedMode: "404" | "403" | "503" | "invalid_url" = "404";

  const emit = await controlledStream(page);
  await page.route("**/api/agent/app", (r) => {
    appVerifyCount++;
    if (appStatus !== 200) {
      return r.fulfill({
        status: appStatus,
        json: { code: "access_denied", detail: "助手准入已撤销。" },
      });
    }
    return r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", welcome: "欢迎", suggestions: [], tools: [] } });
  });
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({ json: { ...snapshot, runs: [citedRun] } }),
  );
  await page.route("**/api/agent/runs/R-auth/citations/*/original", (r) => {
    expect(r.request().headers()["x-chat-viewer"]).toBe("one");
    const match = r.request().url().match(/\/citations\/(\d+)\/original$/);
    const num = Number(match?.[1]);
    originalHits.push(num);
    if (num === 1) {
      okClicks++;
      return r.fulfill({ json: { url: `https://docs.example.test/doc-ok?attempt=${okClicks}` } });
    }
    if (gatedMode === "404") {
      return r.fulfill({ status: 404, json: { detail: "原文入口未配置。" } });
    }
    if (gatedMode === "403") {
      return r.fulfill({ status: 403, json: { code: "access_denied", detail: "无权访问。" } });
    }
    if (gatedMode === "503") {
      return r.fulfill({ status: 503, json: { code: "access_unavailable", detail: "暂时无法核验权限。" } });
    }
    return r.fulfill({ json: { url: "javascript:alert(1)" } });
  });

  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: snapshot.cursor, active_run_id: null, through: 0 });
  const initialAppCalls = appVerifyCount;

  // Open sources panel — still zero /original requests.
  await page.getByRole("button", { name: "已参考 2 份资料" }).click();
  const panel = page.getByRole("complementary", { name: "参考资料" });
  const openBtn1 = panel.locator(".source-card").nth(0).getByRole("button", { name: "打开原文" });
  const openBtn2 = panel.locator(".source-card").nth(1).getByRole("button", { name: "打开原文" });
  expect(originalHits).toEqual([]);

  // Click [1] twice -> two fresh live requests, no caching, safe window.open flags.
  await openBtn1.click();
  await expect.poll(() => page.evaluate(() => (window as unknown as { __openedTabs: unknown[] }).__openedTabs.length)).toBe(1);
  await openBtn1.click();
  await expect.poll(() => page.evaluate(() => (window as unknown as { __openedTabs: unknown[] }).__openedTabs.length)).toBe(2);
  expect(originalHits).toEqual([1, 1]);
  const openedTabs = await page.evaluate(() => (window as unknown as { __openedTabs: unknown[] }).__openedTabs);
  expect(openedTabs).toEqual([
    { url: "https://docs.example.test/doc-ok?attempt=1", target: "_blank", features: "noopener,noreferrer" },
    { url: "https://docs.example.test/doc-ok?attempt=2", target: "_blank", features: "noopener,noreferrer" },
  ]);

  // 404: local Toast, session & citations preserved.
  gatedMode = "404";
  await openBtn2.click();
  await expect(page.locator(".ag-toast-error")).toContainText("原文");
  await expect(page.locator("article#R-auth")).toBeVisible();
  await expect(panel).toContainText("受限文档");

  // 403 single-doc denial: triggers /app verify (200), shows local Toast, keeps session & citations & SSE intact!
  gatedMode = "403";
  const before403Verify = appVerifyCount;
  await openBtn2.click();
  await expect.poll(() => appVerifyCount).toBe(before403Verify + 1);
  await expect(page.locator(".ag-toast-error")).toContainText("权限");
  await expect(page.locator("article#R-auth")).toBeVisible();
  await expect(panel).toContainText("受限文档");

  // 503 downstream check error: triggers /app verify (200), shows local Toast, keeps session & citations intact!
  gatedMode = "503";
  const before503Verify = appVerifyCount;
  await openBtn2.click();
  await expect.poll(() => appVerifyCount).toBe(before503Verify + 1);
  await expect(page.locator(".ag-toast-error")).toContainText("核验");
  await expect(page.locator("article#R-auth")).toBeVisible();

  // Invalid non-http(s) URL: blocked safely, local Toast shown, window.open count unchanged.
  gatedMode = "invalid_url";
  await openBtn2.click();
  await expect(page.locator(".ag-toast-error")).toContainText("无效");
  const openedAfterInvalid = await page.evaluate(() => (window as unknown as { __openedTabs: unknown[] }).__openedTabs.length);
  expect(openedAfterInvalid).toBe(2);

  // Confirm live SSE subscription is STILL alive after 404/403/503!
  await emit("run.accepted", {
    run_id: "R-after",
    input: "后续事件验证订阅保活",
    base_run_id: "R-auth",
    retry_of_run_id: null,
    original_run_id: "R-after",
  }, 4);
  await expect(page.locator("article#R-after")).toBeVisible();

  // Global revocation contrast: /app now returns 403 -> clicking [2] (403) verifies /app and closes assistant!
  expect(appVerifyCount).toBeGreaterThan(initialAppCalls);
  gatedMode = "403";
  appStatus = 403;
  await openBtn2.click();
  await expect(page.getByRole("button", { name: "重新打开助手" })).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("助手准入已撤销");
});

test("UI07: touch tap opens citation preview card and viewer_key change during 403 verify closes assistant", async ({
  browser,
  baseURL,
}) => {
  const context = await browser.newContext({
    baseURL,
    hasTouch: true,
    isMobile: true,
    viewport: { width: 390, height: 780 },
  });
  try {
    const page = await context.newPage();
    let viewerKey = "one";
    const citedRun = {
      ...run,
      run_id: "R-touch",
      original_run_id: "R-touch",
      answer: "触屏轻点角标[1]可查看出处。",
      status: "completed",
      citations: [
        {
          number: 1,
          library: "safety",
          document_id: "doc-touch",
          chunk_id: "c-touch",
          title: "移动端巡检指南",
          version: "v1.0",
          location: { page: 4 },
          paths: [],
        },
      ],
    };
    await page.route("**/api/agent/app", (r) =>
      r.fulfill({ json: { model_configured: true, viewer_key: viewerKey, name: "助手", welcome: "欢迎", suggestions: [], tools: [] } }),
    );
    await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
    await page.route("**/api/agent/sessions/S1", (r) =>
      r.fulfill({ json: { ...snapshot, runs: [citedRun] } }),
    );
    await page.route("**/events?*", (r) =>
      r.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }),
    );
    await page.route("**/api/agent/runs/R-touch/citations/1/original", (r) =>
      r.fulfill({ status: 403, json: { code: "access_denied", detail: "无权访问。" } }),
    );

    await page.goto("/chat/S1");
    const badge = page.locator("article#R-touch .cite-badge");
    await badge.tap();
    const card = page.getByRole("dialog", { name: /引用 1/ });
    await expect(card).toBeVisible();
    await expect(card).toContainText("移动端巡检指南");
    await expect(card).toContainText("v1.0");
    await expect(card).toContainText("第 4 页");

    // Simulate user identity switch before clicking 打开原文 -> 403 triggers /app verify which detects viewer_key change!
    viewerKey = "two";
    await card.getByRole("button", { name: "打开原文" }).tap();
    await expect(page.getByRole("button", { name: "重新打开助手" })).toBeVisible();
    await expect(page.getByRole("alert")).toContainText("身份已变更");
  } finally {
    await context.close();
  }
});

test("inline ConfirmCard streams on confirmation.requested, ignores stale replay, locks double-click, and settles decision + execution facts", async ({ page }) => {
  const emit = await controlledStream(page);
  const expiresAt = new Date(Date.now() + 90_000).toISOString();
  const requestedAt = new Date().toISOString();
  const activeRun = {
    ...run,
    run_id: "R_CFM_1",
    original_run_id: "R_CFM_1",
    input: "提交设备检修工单",
    answer: "已完成预查，等待确认：",
    status: "running",
    pending_confirmation: null,
    confirmations: [],
    tools: [],
  };
  const pendingPayload = {
    confirmation_id: "cfm_live_1",
    action: "提交设备检修工单",
    target: "加工中心 A08",
    parameters: {
      device_id: "A08",
      priority: "P1",
      lines: Array.from({ length: 12 }, (_, i) => `item-${i + 1}`),
    },
    impact: "将在维修系统中创建正式工单并挂起设备派工。",
    requested_at: requestedAt,
    expires_at: expiresAt,
  };
  const resolvedPendingExec = {
    ...pendingPayload,
    resolution: "approved",
    resolved_at: new Date().toISOString(),
    reason: null,
    execution: "pending",
    executed_at: null,
    result_summary: null,
  };
  const finalCompletedExec = {
    ...resolvedPendingExec,
    execution: "completed",
    executed_at: new Date().toISOString(),
    result_summary: "MES 已受理工单 #WO-2026-9042",
  };
  let runFinished = false;
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: {
        ...snapshot,
        cursor: runFinished ? "S1:8" : "S1:4",
        active_run_id: runFinished ? null : "R_CFM_1",
        runs: [
          runFinished
            ? { ...activeRun, status: "completed", answer: "工单已提交完成。", pending_confirmation: null, confirmations: [finalCompletedExec] }
            : activeRun,
        ],
      },
    }),
  );
  await page.route("**/api/agent/runs/R_CFM_1", (r) =>
    r.fulfill({
      json: {
        ...activeRun,
        status: "completed",
        answer: "工单已提交完成。",
        pending_confirmation: null,
        confirmations: [finalCompletedExec],
      },
    }),
  );

  const decideCalls: Array<{ url: string; body: unknown; viewer?: string }> = [];
  let releaseDecide!: () => void;
  const decideGate = new Promise<void>((resolve) => { releaseDecide = resolve; });
  await page.route("**/api/agent/runs/R_CFM_1/confirmations/cfm_live_1", async (route) => {
    decideCalls.push({
      url: route.request().url(),
      body: route.request().postDataJSON(),
      viewer: route.request().headers()["x-chat-viewer"],
    });
    await decideGate;
    await route.fulfill({
      status: 200,
      json: {
        run_id: "R_CFM_1",
        confirmation_id: "cfm_live_1",
        decision: "approve",
        resolved_at: resolvedPendingExec.resolved_at,
      },
    });
  });

  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:4", active_run_id: "R_CFM_1", through: 0 });

  // Stale replayed confirmation.requested (seq <= snapshotCursor=4) MUST be ignored (no stale button flash).
  await emit("confirmation.requested", {
    run_id: "R_CFM_1",
    confirmation: { ...pendingPayload, confirmation_id: "cfm_stale_0", action: "旧的已过期请求" },
  }, 3);
  await expect(page.getByRole("region", { name: "操作确认" })).toHaveCount(0);

  // Live confirmation.requested (seq = 5) opens inline ConfirmCard.
  await emit("confirmation.requested", { run_id: "R_CFM_1", confirmation: pendingPayload }, 5);
  const card = page.getByRole("region", { name: "操作确认" });
  await expect(card).toBeVisible();
  await expect(card).toContainText("提交设备检修工单");
  await expect(card).toContainText("加工中心 A08");
  await expect(card).toContainText("将在维修系统中创建正式工单并挂起设备派工。");
  await expect(card.locator(".confirm-params")).toContainText('"device_id": "A08"');
  await expect(card.locator(".countdown-pill")).toContainText(/剩余 \d+s/);

  // Clicking Approve locks BOTH buttons immediately and prevents double-click POSTs.
  const approveBtn = card.getByRole("button", { name: /同意/ });
  const rejectBtn = card.getByRole("button", { name: /拒绝/ });
  await approveBtn.click();
  await expect(approveBtn).toBeDisabled();
  await expect(rejectBtn).toBeDisabled();
  await approveBtn.click({ force: true });
  await expect.poll(() => decideCalls.length).toBe(1);
  expect(decideCalls[0].body).toEqual({ decision: "approve" });
  expect(decideCalls[0].viewer).toBe("one");

  releaseDecide();
  // Even after HTTP 200 returns before SSE confirmation.resolved arrives, buttons stay locked.
  await expect(approveBtn).toBeDisabled();
  await expect(rejectBtn).toBeDisabled();

  // confirmation.resolved collapses card into StepTrace compact read-only row (approved + pending execution).
  await emit("confirmation.resolved", { run_id: "R_CFM_1", confirmation: resolvedPendingExec }, 6);
  await expect(page.getByRole("region", { name: "操作确认" })).toHaveCount(0);
  const trace = page.locator("article .step-trace");
  await expect(trace).toBeVisible();
  await expect(trace).toContainText("已同意");
  await expect(trace).toContainText("执行中");

  // run.ended triggers authoritative GET /runs/R_CFM_1 -> updates execution fact + result_summary.
  runFinished = true;
  await emit("run.ended", { run_id: "R_CFM_1", status: "completed", error: null }, 7);
  await expect(trace).toContainText("已同意");
  await expect(trace).toContainText("业务已完成");
  await expect(trace).toContainText("MES 已受理工单 #WO-2026-9042");
  expect(decideCalls).toHaveLength(1);
});

test("ConfirmCard disables buttons immediately when countdown reaches 0 or run enters stopping", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-12-24T12:00:00.000Z") });
  const emit = await controlledStream(page);
  let decided = 0;
  const expiringRun = {
    ...run,
    run_id: "R_EXP",
    original_run_id: "R_EXP",
    input: "定时过期测试",
    answer: "",
    status: "running",
    pending_confirmation: {
      confirmation_id: "cfm_exp",
      action: "调整工艺参数",
      target: "机台 B02",
      parameters: { temp_c: 185 },
      impact: "将下发新工艺配方。",
      requested_at: "2026-12-24T12:00:00.000Z",
      expires_at: "2026-12-24T12:00:03.000Z",
    },
    confirmations: [],
    tools: [],
  };
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({ json: { ...snapshot, cursor: "S1:4", active_run_id: "R_EXP", runs: [expiringRun] } }),
  );
  await page.route("**/api/agent/runs/R_EXP/confirmations/*", (r) => {
    decided++;
    return r.fulfill({ status: 200, json: {} });
  });

  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:4", active_run_id: "R_EXP", through: 0 });
  const card = page.getByRole("region", { name: "操作确认" });
  await expect(card.locator(".countdown-pill")).toContainText("剩余 3s");
  await expect(card.getByRole("button", { name: "同意" })).toBeEnabled();

  await page.clock.runFor(1000);
  await expect(card.locator(".countdown-pill")).toContainText("剩余 2s");
  await page.clock.runFor(2000);
  await expect(card.locator(".countdown-pill")).toContainText("已超时");
  await expect(card.getByRole("button", { name: "同意" })).toBeDisabled();
  await expect(card.getByRole("button", { name: "拒绝" })).toBeDisabled();
  await expect(card).toContainText("已超过有效时间");
  expect(decided).toBe(0);

  // Now emit a fresh confirmation with 60s TTL, then transition run to stopping -> buttons disable immediately.
  await emit("confirmation.requested", {
    run_id: "R_EXP",
    confirmation: {
      ...expiringRun.pending_confirmation,
      confirmation_id: "cfm_stop",
      expires_at: "2026-12-24T12:01:03.000Z",
    },
  }, 5);
  await expect(card.getByRole("button", { name: "同意" })).toBeEnabled();
  await emit("run.stopping", { run_id: "R_EXP", status: "stopping" }, 6);
  await expect(card.locator(".countdown-pill")).toContainText("正在停止");
  await expect(card.getByRole("button", { name: "同意" })).toBeDisabled();
  await expect(card.getByRole("button", { name: "拒绝" })).toBeDisabled();
  await expect(card).toContainText("正在停止本轮运行");
  expect(decided).toBe(0);
});

test("409 conflict and 503 unverified trigger snapshot sync + Toast, and multi-confirmation StepTrace separates all decision & execution facts", async ({ page }) => {
  await controlledStream(page);
  const now = new Date().toISOString();
  const future = new Date(Date.now() + 90_000).toISOString();
  const baseCfm = {
    action: "提交工单",
    target: "设备 A08",
    parameters: { device: "A08" },
    impact: "将创建检修工单。",
    requested_at: now,
    expires_at: future,
  };
  let phase = 0;
  let reads = 0;
  await page.route("**/api/agent/sessions/S1", (r) => {
    reads++;
    if (phase === 0) {
      return r.fulfill({
        json: {
          ...snapshot,
          cursor: "S1:4",
          active_run_id: "R_MULTI",
          runs: [{
            ...run,
            run_id: "R_MULTI",
            original_run_id: "R_MULTI",
            status: "running",
            answer: "",
            pending_confirmation: { ...baseCfm, confirmation_id: "cfm_409", action: "首次写入" },
            confirmations: [],
            tools: [],
          }],
        },
      });
    }
    if (phase === 1) {
      return r.fulfill({
        json: {
          ...snapshot,
          cursor: "S1:6",
          active_run_id: "R_MULTI",
          runs: [{
            ...run,
            run_id: "R_MULTI",
            original_run_id: "R_MULTI",
            status: "running",
            answer: "",
            pending_confirmation: { ...baseCfm, confirmation_id: "cfm_503", action: "二次写入" },
            confirmations: [{
              ...baseCfm,
              confirmation_id: "cfm_409",
              action: "首次写入",
              resolution: "rejected",
              resolved_at: now,
              reason: null,
              execution: "not_sent",
              executed_at: null,
              result_summary: null,
            }],
            tools: [],
          }],
        },
      });
    }
    return r.fulfill({
      json: {
        ...snapshot,
        cursor: "S1:10",
        active_run_id: null,
        runs: [{
          ...run,
          run_id: "R_MULTI",
          original_run_id: "R_MULTI",
          status: "completed",
          answer: "已汇总全部确认记录。",
          pending_confirmation: null,
          confirmations: [
            { ...baseCfm, confirmation_id: "c1", action: "操作1-拒绝", resolution: "rejected", resolved_at: now, reason: null, execution: "not_sent", executed_at: null, result_summary: null },
            { ...baseCfm, confirmation_id: "c2", action: "操作2-待核实", resolution: "approved", resolved_at: now, reason: null, execution: "unknown", executed_at: null, result_summary: "上游超时，请核查 MES 单号" },
            { ...baseCfm, confirmation_id: "c3", action: "操作3-超时", resolution: "expired", resolved_at: now, reason: null, execution: "not_sent", executed_at: null, result_summary: null },
            { ...baseCfm, confirmation_id: "c4", action: "操作4-失效", resolution: "invalidated", resolved_at: now, reason: "changed", execution: "not_sent", executed_at: null, result_summary: null },
            { ...baseCfm, confirmation_id: "c5", action: "操作5-源端拒绝", resolution: "approved", resolved_at: now, reason: null, execution: "rejected", executed_at: null, result_summary: "工单配额不足" },
            { ...baseCfm, confirmation_id: "c6", action: "操作6-执行失败", resolution: "approved", resolved_at: now, reason: null, execution: "failed", executed_at: null, result_summary: null },
            { ...baseCfm, confirmation_id: "c7", action: "操作7-已完成", resolution: "approved", resolved_at: now, reason: null, execution: "completed", executed_at: now, result_summary: "回执 #WO-77" },
          ],
          tools: [],
        }],
      },
    });
  });

  await page.route("**/api/agent/runs/R_MULTI/confirmations/cfm_409", (r) => {
    phase = 1;
    return r.fulfill({ status: 409, json: { detail: "确认请求已处理或已失效，请重新读取运行详情。" } });
  });
  await page.route("**/api/agent/runs/R_MULTI/confirmations/cfm_503", (r) => {
    phase = 2;
    return r.fulfill({ status: 503, json: { detail: "数据库暂时不可用。" } });
  });

  await page.goto("/chat/S1");
  const card = page.getByRole("region", { name: "操作确认" });
  await expect(card).toContainText("首次写入");

  // 409 triggers auto-refresh + non-destructive toast + syncs first confirmation to resolved and opens only the second active card.
  await card.getByRole("button", { name: "同意" }).click();
  await expect(page.locator(".ag-toast")).toContainText("其他入口处理或已过期");
  await expect(page.getByRole("region", { name: "操作确认" })).toHaveCount(1);
  await expect(card).toContainText("二次写入");
  await expect(page.locator(".confirm-resolved-bar")).toHaveCount(1);
  await expect(page.locator(".confirm-resolved-bar").first()).toContainText("已拒绝");
  await expect(page.locator(".confirm-resolved-bar").first()).toContainText("未发出");
  expect(reads).toBe(2);

  // 503 triggers auto-refresh + verification toast + chronological read-only matrix of all decision & execution facts.
  await card.getByRole("button", { name: "同意" }).click();
  await expect(page.locator(".ag-toast")).toContainText("待核实");
  await expect(page.getByRole("region", { name: "操作确认" })).toHaveCount(0);
  const rows = page.locator(".confirm-resolved-bar");
  await expect(rows).toHaveCount(7);
  await expect(rows.nth(0)).toContainText(/操作1-拒绝[\s\S]*已拒绝[\s\S]*未发出/);
  await expect(rows.nth(1)).toContainText(/操作2-待核实[\s\S]*已同意[\s\S]*结果待核实，请勿重复提交[\s\S]*上游超时/);
  await expect(rows.nth(2)).toContainText(/操作3-超时[\s\S]*确认超时[\s\S]*未发出/);
  await expect(rows.nth(3)).toContainText(/操作4-失效[\s\S]*请求已失效[\s\S]*操作条件已变化[\s\S]*未发出/);
  await expect(rows.nth(4)).toContainText(/操作5-源端拒绝[\s\S]*已同意[\s\S]*业务系统拒绝[\s\S]*工单配额不足/);
  await expect(rows.nth(5)).toContainText(/操作6-执行失败[\s\S]*已同意[\s\S]*执行失败/);
  await expect(rows.nth(6)).toContainText(/操作7-已完成[\s\S]*已同意[\s\S]*业务已完成[\s\S]*回执 #WO-77/);
});

test("reconnect restores active pending confirmation without reactivating historical resolved ones; access.closed stops SSE and switches to ChatAccess", async ({ page }) => {
  const emit = await controlledStream(page);
  const now = new Date().toISOString();
  const future = new Date(Date.now() + 90_000).toISOString();
  const historical = {
    confirmation_id: "cfm_old",
    action: "历史已处理操作",
    target: "设备 A01",
    parameters: { step: 1 },
    impact: "历史影响",
    requested_at: now,
    expires_at: future,
    resolution: "rejected",
    resolved_at: now,
    reason: null,
    execution: "not_sent",
    executed_at: null,
    result_summary: null,
  };
  const currentPending = {
    confirmation_id: "cfm_active",
    action: "当前待确认操作",
    target: "设备 A08",
    parameters: { step: 2 },
    impact: "将创建工单",
    requested_at: now,
    expires_at: future,
  };
  let stage = 0;
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: {
        ...snapshot,
        cursor: stage === 0 ? "S1:5" : "S1:8",
        active_run_id: "R_REC",
        runs: [{
          ...run,
          run_id: "R_REC",
          original_run_id: "R_REC",
          status: "running",
          answer: "",
          pending_confirmation: currentPending,
          confirmations: [historical],
          tools: [],
        }],
      },
    }),
  );

  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:5", active_run_id: "R_REC", through: 0 });
  await expect(page.getByRole("region", { name: "操作确认" })).toContainText("当前待确认操作");
  await expect(page.locator(".confirm-resolved-bar")).toContainText("历史已处理操作");

  // Force reset reconnect -> restores active pending confirmation and ignores replayed historical request (seq <= 8).
  stage = 1;
  await emit("reset", {}, 6);
  await emit("stream.ready", { cursor: "S1:8", active_run_id: "R_REC", through: 0 }, undefined, 1);
  await emit("confirmation.requested", { run_id: "R_REC", confirmation: historical }, 4, 1);
  await expect(page.getByRole("region", { name: "操作确认" })).toHaveCount(1);
  await expect(page.getByRole("region", { name: "操作确认" })).toContainText("当前待确认操作");

  // access.closed (access_denied) during pending confirmation immediately stops SSE and renders ChatAccess.
  await emit("access.closed", { code: "access_denied" }, undefined, 1);
  await expect(page.getByRole("region", { name: "操作确认" })).toHaveCount(0);
  await expect(page.getByRole("alert")).toContainText("无权使用助手");
  await expect(page.getByRole("button", { name: "重新打开助手" })).toBeVisible();

  // Reopen once access returns -> active pending confirmation restores cleanly.
  await page.getByRole("button", { name: "重新打开助手" }).click();
  await expect(page.getByRole("region", { name: "操作确认" })).toContainText("当前待确认操作");
});

test("UI06: format capsule hides when empty, selects output_type, honors binding preset, and shows Toast on retry 409", async ({ page }) => {
  const runBodies: Record<string, unknown>[] = [];
  const retryRequests: { method: string; body: string | null }[] = [];
  let outputTypes: { name: string; description: string }[] = [];
  let viewerKey = "v1";

  await page.route("**/api/agent/app", (r) =>
    r.fulfill({
      json: {
        model_configured: true, viewer_key: viewerKey,
        name: "助手",
        welcome: "欢迎",
        suggestions: [],
        tools: [],
        output_types: outputTypes,
      },
    }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: {
        ...snapshot,
        runs: [{ ...run, output_type: "retired_type", structured_output: null }],
      },
    }),
  );
  await page.route("**/events?*", (r) =>
    r.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }),
  );
  await page.route("**/api/agent/runs", (r) => {
    runBodies.push(r.request().postDataJSON() as Record<string, unknown>);
    return r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R_NEW_" + runBodies.length } });
  });
  await page.route("**/api/agent/runs/*/retry", (r) => {
    retryRequests.push({ method: r.request().method(), body: r.request().postData() });
    return r.fulfill({
      status: 409,
      json: { detail: "原输出类型已下线或不可用，请重新选择输出类型。" },
    });
  });

  // 1. Empty output_types -> format selector capsule completely hidden, POST /runs omits output_type.
  await page.goto("/");
  await expect(page.getByRole("button", { name: "回答格式" })).toHaveCount(0);
  await page.getByRole("textbox", { name: "本轮问题" }).fill("plain without types");
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => runBodies.length).toBe(1);
  expect(runBodies[0]).toEqual({ input: "plain without types" });
  expect("output_type" in runBodies[0]).toBe(false);

  // 2. Registered output_types -> capsule visible, defaults to 普通回答, lists name & description, switches cleanly.
  outputTypes = [
    { name: "risk_analysis", description: "设备风险评估" },
    { name: "daily_brief", description: "日报摘要" },
  ];
  await page.goto("/");
  const formatBtn = page.getByRole("button", { name: /回答格式/ });
  await expect(formatBtn).toBeVisible();
  await expect(formatBtn).toContainText("普通回答");

  await formatBtn.click();
  const listbox = page.getByRole("listbox", { name: "选择回答格式" });
  await expect(listbox).toBeVisible();
  await expect(listbox).toContainText("普通回答");
  await expect(listbox).toContainText("risk_analysis");
  await expect(listbox).toContainText("设备风险评估");
  await expect(listbox).toContainText("daily_brief");
  await expect(listbox).toContainText("日报摘要");

  await listbox.getByRole("option", { name: /risk_analysis/ }).click();
  await expect(listbox).toHaveCount(0);
  await expect(formatBtn).toContainText("risk_analysis");

  await page.getByRole("textbox", { name: "本轮问题" }).fill("structured ask");
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => runBodies.length).toBe(2);
  expect(runBodies[1]).toEqual({ input: "structured ask", output_type: "risk_analysis" });

  // Switch back to 普通回答 -> omits output_type.
  await page.goto("/");
  await page.getByRole("button", { name: /回答格式/ }).click();
  await page.getByRole("listbox", { name: "选择回答格式" }).getByRole("option", { name: /risk_analysis/ }).click();
  await page.getByRole("button", { name: /回答格式/ }).click();
  await page.getByRole("listbox", { name: "选择回答格式" }).getByRole("option", { name: /普通回答/ }).click();
  await page.getByRole("textbox", { name: "本轮问题" }).fill("back to plain");
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => runBodies.length).toBe(3);
  expect(runBodies[2]).toEqual({ input: "back to plain" });
  expect("output_type" in runBodies[2]).toBe(false);

  // 3. Retry 409 (retired output type): sends empty body, shows non-destructive Toast, preserves session.
  await page.goto("/chat/S1");
  await expect(page.locator("article#R1")).toBeVisible();
  await page.getByRole("button", { name: "重新生成" }).click();
  await expect.poll(() => retryRequests.length).toBe(1);
  expect(retryRequests[0]).toEqual({ method: "POST", body: null });
  await expect(page.locator(".ag-toast-error")).toContainText("原输出类型已下线或不可用，请重新选择输出类型。");
  await expect(page.locator("article#R1")).toBeVisible();

  // 4. Embedded host binding preset (?outputType=risk_analysis): pre-selected, manual override, key/preset change resets, resetChatIdentity clears override.
  await page.goto("/embedded?outputType=risk_analysis&context=1");
  const embFormat = page.getByRole("button", { name: /回答格式/ });
  await expect(embFormat).toBeVisible();
  await expect(embFormat).toContainText("risk_analysis");
  await expect(page.getByRole("button", { name: /携带页面/ })).toBeVisible();

  // User manually switches to 普通回答 before sending -> omits output_type.
  await embFormat.click();
  await page.getByRole("listbox", { name: "选择回答格式" }).getByRole("option", { name: /普通回答/ }).click();
  await expect(embFormat).toContainText("普通回答");
  await page.getByRole("textbox", { name: "本轮问题" }).fill("override plain");
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => runBodies.length).toBe(4);
  expect(runBodies[3]).toEqual({ input: "override plain", context: { device_id: "A" } });
  expect("output_type" in runBodies[3]).toBe(false);

  // Host changes key (A -> B) -> default preset restored to risk_analysis.
  await page.getByRole("button", { name: "B", exact: true }).click();
  await expect(embFormat).toContainText("risk_analysis");

  // Host changes outputType preset dynamically -> updates selection.
  await page.getByRole("button", { name: "Preset daily_brief" }).click();
  await expect(embFormat).toContainText("daily_brief");

  // User manually overrides to 普通回答, then Switch (resetChatIdentity) -> clears user override back to preset.
  await embFormat.click();
  await page.getByRole("listbox", { name: "选择回答格式" }).getByRole("option", { name: /普通回答/ }).click();
  await expect(embFormat).toContainText("普通回答");
  viewerKey = "v2";
  await page.getByRole("button", { name: "Switch", exact: true }).click();
  await page.getByRole("button", { name: "重新打开助手" }).click();
  await expect(page.getByRole("button", { name: /回答格式/ })).toContainText("daily_brief");
});

test("UI06 + UI07: StructuredCard renders authoritative outputs, RFC 6901 field citations, fake-JSON guard, and OutputRenderer fallback", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.setViewportSize({ width: 1280, height: 760 });
  const originalRequests: string[] = [];

  const structuredCitations = [
    {
      number: 1,
      library: "safety",
      document_id: "doc-root",
      chunk_id: "c-root",
      title: "设备总则规范",
      version: "v1.0",
      location: { page: 2 },
      paths: [""],
    },
    {
      number: 2,
      library: "safety",
      document_id: "doc-risk",
      chunk_id: "c-risk",
      title: "风险分级指南",
      location: { section: 4 },
      paths: ["/risk_level", "/layers/0/a~1b~0"],
    },
  ];

  const pureStructuredOutput = {
    risk_level: "high",
    verified: true,
    archived: false,
    score: 92.5,
    note: null,
    summary: "这是一段较长的结构化说明文本，用于核验自动换行与可读性展示。",
    empty_map: {},
    empty_list: [],
    layers: [
      {
        "a/b~": "立即停机复核主轴轴承",
        metrics: { temp_c: 88 },
      },
    ],
  };

  const runs = [
    // 1. Text + structured output
    {
      ...run,
      run_id: "R_MIXED",
      original_run_id: "R_MIXED",
      input: "混合输出",
      answer: "请查收本次风险结论说明。",
      status: "completed",
      output_type: "risk_analysis",
      structured_output: { risk_level: "medium", count: 2 },
      citations: [],
    },
    // 2. Pure structured output (answer === "") + RFC 6901 root "" and escaped nested pointer citations
    {
      ...run,
      run_id: "R_PURE",
      original_run_id: "R_PURE",
      input: "纯结构化输出",
      answer: "",
      status: "completed",
      output_type: "risk_analysis",
      structured_output: pureStructuredOutput,
      citations: structuredCitations,
    },
    // 3. Failed run with JSON string in answer -> MUST NOT render StructuredCard, shows target-format badge
    {
      ...run,
      run_id: "R_FAKE_FAIL",
      original_run_id: "R_FAKE_FAIL",
      input: "伪造失败 JSON",
      answer: '{"risk_level":"fake","score":100}',
      status: "failed",
      error: "结构化校验未通过。",
      output_type: "risk_analysis",
      structured_output: null,
      citations: [],
    },
    // 4. Running run with JSON string in answer -> MUST NOT render StructuredCard, shows target-format badge
    {
      ...run,
      run_id: "R_FAKE_RUN",
      original_run_id: "R_FAKE_RUN",
      input: "运行中伪造 JSON",
      answer: '{"risk_level":"streaming"}',
      status: "running",
      output_type: "risk_analysis",
      structured_output: null,
      citations: [],
    },
    // 5. Custom OutputRenderer takeover (mutates clone safely, keeps header copy & citation summary)
    {
      ...run,
      run_id: "R_CUSTOM",
      original_run_id: "R_CUSTOM",
      input: "自定义终稿卡片",
      answer: "",
      status: "completed",
      output_type: "risk_analysis",
      structured_output: { mode: "custom_card", risk_level: "low", device: "A08" },
      citations: [structuredCitations[0]],
    },
    // 6. Throwing OutputRenderer -> ErrorBoundary automatically falls back to default StructuredCard
    {
      ...run,
      run_id: "R_THROW",
      original_run_id: "R_THROW",
      input: "异常终稿卡片",
      answer: "",
      status: "completed",
      output_type: "risk_analysis",
      structured_output: { mode: "throw_card", risk_level: "critical", fallback_ok: true },
      citations: [],
    },
  ];

  await page.route("**/api/agent/app", (r) =>
    r.fulfill({
      json: {
        model_configured: true, viewer_key: "v1",
        name: "助手",
        welcome: "欢迎",
        suggestions: [],
        tools: [],
        output_types: [{ name: "risk_analysis", description: "设备风险评估" }],
      },
    }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({ json: { ...snapshot, active_run_id: "R_FAKE_RUN", runs } }),
  );
  await page.route("**/events?*", (r) =>
    r.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }),
  );
  await page.route("**/citations/*/original", (r) => {
    originalRequests.push(r.request().url());
    if (r.request().url().includes("/citations/2/")) {
      return r.fulfill({ status: 403, json: { code: "access_denied", detail: "无权访问该文档" } });
    }
    return r.fulfill({ json: { url: "https://docs.example.test/root-doc" } });
  });

  await page.goto("/chat/S1");

  // 1. Mixed text + structured output
  const mixed = page.locator("article#R_MIXED");
  await expect(mixed.locator(".answer")).toContainText("请查收本次风险结论说明。");
  const mixedCard = mixed.locator(".struct-card");
  await expect(mixedCard).toBeVisible();
  await expect(mixedCard).toContainText("设备风险评估");
  await expect(mixedCard).toContainText("medium");
  await mixed.getByRole("button", { name: "复制回答" }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("请查收本次风险结论说明。");
  await mixedCard.getByRole("button", { name: "复制 JSON" }).click();
  expect(JSON.parse(await page.evaluate(() => navigator.clipboard.readText()))).toEqual({
    risk_level: "medium",
    count: 2,
  });

  // 2. Pure structured output: no prose block, recursive values + empty {} / [] / booleans / null + both copy buttons
  const pure = page.locator("article#R_PURE");
  await expect(pure.locator(".answer")).toHaveCount(0);
  const pureCard = pure.locator(".struct-card");
  await expect(pureCard).toBeVisible();
  await expect(pureCard).toContainText("high");
  await expect(pureCard).toContainText("true");
  await expect(pureCard).toContainText("false");
  await expect(pureCard).toContainText("92.5");
  await expect(pureCard).toContainText("null");
  await expect(pureCard).toContainText("{}");
  await expect(pureCard).toContainText("[]");
  await expect(pureCard).toContainText("立即停机复核主轴轴承");
  await expect(pureCard).toContainText("88");
  // Footer Copy JSON button exists for pure structured run
  await pure.locator(".turn-footer").getByRole("button", { name: "复制 JSON" }).click();
  expect(JSON.parse(await page.evaluate(() => navigator.clipboard.readText()))).toEqual(pureStructuredOutput);

  // RFC 6901 field-level citations: root "" in card header, /risk_level and /layers/0/a~1b~0 beside field labels
  await expect(pureCard.locator(".struct-header .cite-badge")).toHaveText(["1"]);
  await expect(pureCard.locator('[data-json-pointer="/risk_level"] .cite-badge')).toHaveText(["2"]);
  await expect(pureCard.locator('[data-json-pointer="/layers/0/a~1b~0"] .cite-badge')).toHaveText(["2"]);
  expect(originalRequests).toHaveLength(0);

  // Hovering field citation [2] opens Ticket 05 preview card, and 403 single-doc denial isolates cleanly via Toast!
  await pureCard.locator('[data-json-pointer="/layers/0/a~1b~0"] .cite-badge').hover();
  const preview2 = page.getByRole("dialog", { name: /引用 2/ });
  await expect(preview2).toBeVisible();
  await expect(preview2).toContainText("风险分级指南");
  await expect(preview2).toContainText("第 4 节");
  await preview2.getByRole("button", { name: "打开原文" }).click();
  await expect.poll(() => originalRequests.length).toBe(1);
  await expect(page.locator(".ag-toast-error")).toContainText("暂无该篇文档的原文访问权限");
  await expect(pureCard).toBeVisible();

  // 3 & 4. Failed and running runs with JSON text NEVER render StructuredCard; show target-format badge
  const fakeFail = page.locator("article#R_FAKE_FAIL");
  await expect(fakeFail.locator(".struct-card")).toHaveCount(0);
  await expect(fakeFail).toContainText("目标格式：risk_analysis");
  await expect(fakeFail.locator(".answer")).toContainText('{"risk_level":"fake","score":100}');

  const fakeRun = page.locator("article#R_FAKE_RUN");
  await expect(fakeRun.locator(".struct-card")).toHaveCount(0);
  await expect(fakeRun).toContainText("目标格式：risk_analysis");

  // 5. Custom OutputRenderer takeover keeps card header JSON copy + TurnItem citation summary intact & clone-isolated
  const custom = page.locator("article#R_CUSTOM");
  await expect(custom.getByTestId("custom-output-card")).toContainText("Custom Risk Card: A08");
  await custom.locator(".struct-card").getByRole("button", { name: "复制 JSON" }).click();
  expect(JSON.parse(await page.evaluate(() => navigator.clipboard.readText()))).toEqual({
    mode: "custom_card",
    risk_level: "low",
    device: "A08",
  });
  await expect(custom.getByRole("button", { name: "已参考 1 份资料" })).toBeVisible();

  // 6. Throwing OutputRenderer caught by ErrorBoundary -> falls back to default StructuredCard without crashing conversation
  const thrown = page.locator("article#R_THROW");
  await expect(thrown.locator(".struct-card")).toBeVisible();
  await expect(thrown.locator(".struct-card")).toContainText("critical");
  await expect(thrown.locator(".struct-card")).toContainText("true");
  await expect(thrown.getByTestId("custom-output-card")).toHaveCount(0);
});

test("ConfirmCard recovers from transient 500 error without click deadlock", async ({ page }) => {
  const emit = await controlledStream(page);
  const now = new Date().toISOString();
  const future = new Date(Date.now() + 90_000).toISOString();
  const pendingPayload = {
    confirmation_id: "cfm_transient",
    action: "重启泵组",
    target: "泵组 P03",
    parameters: { pump: "P03" },
    impact: "将短暂中断供水。",
    requested_at: now,
    expires_at: future,
  };
  const pendingRun = {
    ...run,
    run_id: "R_RETRY_CFM",
    original_run_id: "R_RETRY_CFM",
    status: "running",
    answer: "",
    pending_confirmation: pendingPayload,
    confirmations: [],
    tools: [],
  };

  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({
      json: {
        ...snapshot,
        cursor: "S1:4",
        active_run_id: "R_RETRY_CFM",
        runs: [pendingRun],
      },
    }),
  );

  let decideAttempts = 0;
  await page.route("**/api/agent/runs/R_RETRY_CFM/confirmations/cfm_transient", (r) => {
    decideAttempts++;
    if (decideAttempts === 1) {
      return r.fulfill({ status: 500, json: { detail: "临时内部错误，请稍后重试。" } });
    }
    return r.fulfill({
      status: 200,
      json: {
        run_id: "R_RETRY_CFM",
        confirmation_id: "cfm_transient",
        decision: "approve",
        resolved_at: now,
      },
    });
  });

  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:4", active_run_id: "R_RETRY_CFM", through: 0 });
  const card = page.getByRole("region", { name: "操作确认" });
  const approveBtn = card.getByRole("button", { name: /同意/ });
  await expect(approveBtn).toBeEnabled();

  // First click fails with HTTP 500 -> shows toast and re-enables button cleanly.
  await approveBtn.click();
  await expect.poll(() => decideAttempts).toBe(1);
  await expect(page.locator(".ag-toast")).toContainText("临时内部错误");
  await expect(approveBtn).toBeEnabled();

  // Second click MUST NOT be deadlocked by clickedRef and MUST dispatch a second POST.
  await approveBtn.click();
  await expect.poll(() => decideAttempts).toBe(2);
  await expect(approveBtn).toBeDisabled();
});

test("target output_type badge appears immediately during active follow-up turns and retries even when run.accepted omits output_type", async ({
  page,
}) => {
  const emit = await controlledStream(page);
  let sessionReads = 0;
  let postFollowup!: Route;

  await page.route("**/api/agent/app", (r) =>
    r.fulfill({
      json: {
        model_configured: true, viewer_key: "one",
        name: "助手",
        suggestions: [],
        tools: [],
        output_types: [
          { name: "risk_analysis", description: "设备风险评估" },
          { name: "daily_brief", description: "日报摘要" },
        ],
      },
    }),
  );
  await page.route("**/api/agent/sessions/S1", (r) => {
    sessionReads++;
    return r.fulfill({
      json: {
        ...snapshot,
        cursor: "S1:3",
        active_run_id: null,
        runs: [
          {
            ...run,
            run_id: "R1",
            original_run_id: "R1",
            status: "completed",
            output_type: "risk_analysis",
            structured_output: { risk_level: "low" },
          },
        ],
      },
    });
  });
  await page.route("**/api/agent/runs/R1/retry", (r) =>
    r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R1_RETRY" } }),
  );
  await page.route("**/api/agent/runs/R1_RETRY", (r) =>
    r.fulfill({
      json: {
        ...run,
        run_id: "R1_RETRY",
        original_run_id: "R1",
        retry_of_run_id: "R1",
        status: "completed",
        output_type: "risk_analysis",
        structured_output: { risk_level: "medium" },
      },
    }),
  );
  await page.route("**/api/agent/runs", (r) => {
    postFollowup = r;
  });

  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: null, through: 0 });

  // 1. Retry a risk_analysis run where run.accepted omits output_type -> target-format badge shows immediately while active.
  await page.locator("article#R1").getByRole("button", { name: "重新生成" }).click();
  await emit("run.accepted", {
    run_id: "R1_RETRY",
    original_run_id: "R1",
    base_run_id: null,
    retry_of_run_id: "R1",
    input: run.input,
  }, 4);
  await emit("run.started", { run_id: "R1_RETRY" }, 5);
  await expect(page.locator("article#R1_RETRY .target-format-badge")).toContainText("目标格式：risk_analysis");
  expect(sessionReads).toBe(1);

  // Finish retry and reconnect snapshot cleanly for Turn 2 follow-up test.
  await page.route("**/api/agent/sessions/S1", (r) => {
    sessionReads++;
    return r.fulfill({
      json: {
        ...snapshot,
        cursor: "S1:6",
        active_run_id: null,
        runs: [
          {
            ...run,
            run_id: "R1",
            original_run_id: "R1",
            status: "completed",
            output_type: "risk_analysis",
            structured_output: { risk_level: "low" },
          },
          {
            ...run,
            run_id: "R1_RETRY",
            original_run_id: "R1",
            retry_of_run_id: "R1",
            status: "completed",
            output_type: "risk_analysis",
            structured_output: { risk_level: "medium" },
          },
        ],
      },
    });
  });
  await emit("run.ended", { run_id: "R1_RETRY", status: "completed" }, 6);
  await emit("stream.ready", { cursor: "S1:6", active_run_id: null, through: 0 }, undefined, 1);

  // 2. Follow-up Turn 2 (event arrives BEFORE HTTP 202 response, run.accepted omits output_type) -> badge appears once seeded!
  await page.getByRole("button", { name: /回答格式/ }).click();
  await page.getByRole("listbox", { name: "选择回答格式" }).getByRole("option", { name: /daily_brief/ }).click();
  await page.getByRole("textbox", { name: "本轮问题" }).fill("生成今日日报");
  await page.getByRole("button", { name: "发送" }).click();
  await expect.poll(() => !!postFollowup).toBeTruthy();

  await emit("run.accepted", {
    run_id: "R2",
    original_run_id: "R2",
    base_run_id: "R1_RETRY",
    retry_of_run_id: null,
    input: "生成今日日报",
  }, 7, 1);
  await emit("run.started", { run_id: "R2" }, 8, 1);
  await postFollowup.fulfill({ status: 202, json: { session_id: "S1", run_id: "R2" } });
  await expect(page.locator("article#R2 .target-format-badge")).toContainText("目标格式：daily_brief");
  expect(sessionReads).toBe(2);
});

test("standalone side SourcesPanel tracks retry branch switches and closes when a branch has zero citations", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 760 });
  const originalUrls: string[] = [];

  const runs = [
    {
      ...run,
      run_id: "R1",
      original_run_id: "R1",
      retry_of_run_id: null,
      answer: "第一版无引用回答",
      citations: [],
    },
    {
      ...run,
      run_id: "R2",
      original_run_id: "R1",
      retry_of_run_id: "R1",
      answer: "第二版带引用 [1]",
      citations: [
        {
          number: 1,
          library: "ops",
          document_id: "doc-v2",
          chunk_id: "c-v2",
          title: "第二版运维规范",
          location: { page: 5 },
          paths: [],
        },
      ],
    },
    {
      ...run,
      run_id: "R3",
      original_run_id: "R1",
      retry_of_run_id: "R2",
      answer: "第三版带两份引用 [1] [2]",
      citations: [
        {
          number: 1,
          library: "ops",
          document_id: "doc-v3a",
          chunk_id: "c-v3a",
          title: "第三版工艺手册 A",
          location: { page: 10 },
          paths: [],
        },
        {
          number: 2,
          library: "ops",
          document_id: "doc-v3b",
          chunk_id: "c-v3b",
          title: "第三版工艺手册 B",
          location: { page: 12 },
          paths: [],
        },
      ],
    },
  ];

  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) => r.fulfill({ json: { ...snapshot, runs } }));
  await page.route("**/events?*", (r) =>
    r.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }),
  );
  await page.route("**/api/agent/runs/*/citations/*/original", (r) => {
    originalUrls.push(r.request().url());
    return r.fulfill({ status: 403, json: { code: "access_denied", detail: "受限文档" } });
  });

  await page.goto("/chat/S1");
  const turn = page.locator("article").first();
  const switcher = turn.getByRole("group", { name: "重试版本切换" });
  await expect(switcher).toContainText("3 / 3");

  // Open side SourcesPanel on attempt 3 -> shows attempt 3 citations.
  await turn.getByRole("button", { name: "已参考 2 份资料" }).click();
  const panel = page.getByRole("complementary", { name: "参考资料" });
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("第三版工艺手册 A");
  await expect(panel).toContainText("第三版工艺手册 B");

  // Switch to attempt 2 -> side SourcesPanel updates in-place to attempt 2's citation & targets R2 on openOriginal.
  await switcher.getByRole("button", { name: "上一版本" }).click();
  await expect(switcher).toContainText("2 / 3");
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("第二版运维规范");
  await expect(panel).not.toContainText("第三版工艺手册 A");
  await panel.getByRole("button", { name: "打开原文" }).click();
  await expect.poll(() => originalUrls.length).toBe(1);
  expect(originalUrls[0]).toContain("/api/agent/runs/R2/citations/1/original");

  // Switch to attempt 1 (0 citations) -> side SourcesPanel closes automatically.
  await switcher.getByRole("button", { name: "上一版本" }).click();
  await expect(switcher).toContainText("1 / 3");
  await expect(page.getByRole("complementary", { name: "参考资料" })).toHaveCount(0);

  // Switch back to attempt 2 -> side SourcesPanel remains closed until reopened.
  await switcher.getByRole("button", { name: "下一版本" }).click();
  await expect(switcher).toContainText("2 / 3");
  await expect(page.getByRole("complementary", { name: "参考资料" })).toHaveCount(0);
});
test("thinking events and tools form one ordered, recoverable timeline", async ({ page }) => {
  const emit = await controlledStream(page);
  const running = { ...run, status: "running", answer: "" };
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: { ...snapshot, active_run_id: "R1", runs: [running] },
  }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
  const block = { run_id: "R1", reply_id: "rep1", block_index: 0 };
  const tool = { run_id: "R1", tool_call_id: "tool", name: "查询订单" };
  await emit("thinking.started", { ...block, body_status: "available" }, 4);
  await emit("thinking.delta", { ...block, body_status: "available", n: 1, text: "**已授权** [1] ![](https://example.invalid/x) <img src=x>" }, 5);
  const trace = page.locator("article .step-trace");
  const button = trace.locator(".step-trigger");
  await expect(button).toContainText("正在思考");
  await expect(trace.locator(".thinking-raw")).toContainText("**已授权**");
  await expect(trace.locator("img,a")).toHaveCount(0);
  await expect(page.locator(".waiting-box")).toHaveCount(0);
  await emit("thinking.finished", { ...block, duration_ms: 1800 }, 6);
  await emit("tool.started", tool, 7);
  await expect(button).toContainText("正在调用 查询订单");
  await emit("tool.finished", { ...tool, status: "denied" }, 8);
  await emit("answer.delta", { run_id: "R1", first: 1, through: 1, text: "过渡" }, 9);
  await expect(button).toHaveAttribute("aria-expanded", "false");
  await emit("thinking.started", { ...block, block_index: 1 }, 10);
  await expect(button).toContainText("正在思考");
  await expect(trace.locator(".step-list > *")).toHaveCount(3);
  await expect(trace.locator(".step-list > *").nth(1)).toContainText("查询订单");
  await button.press("Enter");
  await emit("thinking.finished", { ...block, block_index: 1, duration_ms: 1200 }, 11);
  await expect(button).toContainText("正在生成回答");
  await expect(button).toContainText("含被拒调用");
  await expect(button).toHaveAttribute("aria-expanded", "false");
});

test("thinking native appends before the answer and respects manual collapse", async ({ page }) => {
  const emit = await controlledStream(page);
  const running = { ...run, status: "running", answer: "" };
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: { ...snapshot, active_run_id: "R1", runs: [running] },
  }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
  const block = { run_id: "R1", reply_id: "rep1", block_index: 0 };
  const trigger = page.locator("article .step-trigger");
  const text = page.locator("article .thinking-raw");
  await emit("thinking.started", { ...block, body_status: "available" }, 4);
  await expect(trigger).toContainText("正在思考");
  await emit("thinking.delta", { ...block, body_status: "available", n: 1, text: "先分组。\n" }, 5);
  await expect(trigger).toContainText("正在思考");
  await expect(text).toBeVisible();
  await expect(text).toHaveText("先分组。");
  await expect(page.locator("article .answer")).toHaveCount(0);
  await trigger.click();
  await emit("thinking.delta", { ...block, body_status: "available", n: 2, text: "再称量。\n" }, 6);
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await trigger.click();
  await expect(text).toHaveText("先分组。 再称量。");
  expect(await text.innerText()).toContain("先分组。\n再称量。");
  await emit("thinking.finished", block, 7);
  await emit("answer.delta", { run_id: "R1", first: 1, through: 1, text: "正式答案" }, 8);
  await expect(page.locator("article .answer")).toHaveText("正式答案");
});

test("thinking native and parallel tool progress stay separate through reverse finishes", async ({ page }) => {
  const emit = await controlledStream(page);
  const running = { ...run, status: "running", answer: "" };
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: { ...snapshot, active_run_id: "R1", runs: [running], cursor: "S1:42" },
  }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:42", active_run_id: "R1", through: 0 });
  const block = { run_id: "R1", reply_id: "rep1", block_index: 0 };
  await emit("thinking.started", { ...block, kind: "outline" }, 43);
  const header = page.locator("article .step-trigger");
  await expect(header).toContainText("处理思路");
  await emit("thinking.delta", { ...block, body_status: "available", n: 1, text: "分别查询两个月。" }, 44);
  await emit("thinking.finished", { ...block, duration_ms: 20000 }, 45);
  const first = { run_id: "R1", tool_call_id: "same", invocation_id: "A", name: "上月" };
  const second = { ...first, invocation_id: "B", name: "本月" };
  await emit("tool.started", first, 46);
  await emit("tool.started", second, 47);
  await emit("tool.output", { ...first, progress_text: "已读取第 1 页" }, 48);
  await emit("tool.output", { ...first, progress_text: "已读取第 1 页" }, 48);
  await emit("tool.output", { ...second, progress_text: "已处理 7 条" }, 49);
  const items = page.locator(".tool-item");
  await expect(items.locator(".tool-progress li")).toHaveText(["已读取第 1 页", "已处理 7 条"]);
  await emit("tool.finished", { ...second, status: "success", output: "本月结果" }, 50);
  await emit("tool.output", { ...first, output: "上月结果" }, 51);
  await emit("tool.finished", { ...first, status: "success" }, 52);
  await expect(items.first()).toContainText("上月结果");
  await expect(items.last()).toContainText("本月结果");
  await expect(items.locator(".tool-progress li")).toHaveText(["已读取第 1 页", "已处理 7 条"]);
  await emit("thinking.started", { ...block, block_index: 1, body_status: "available" }, 53);
  await emit("thinking.delta", { ...block, block_index: 1, body_status: "available", n: 1, text: "计算差额。" }, 54);
  await expect(header).toContainText("正在思考");
  await expect(page.locator(".thinking-step").first()).not.toContainText("秒");
});

test("thinking is server controlled even with legacy browser preferences", async ({ page }) => {
  await controlledStream(page);
  await page.addInitScript(() => localStorage.setItem("agent-chat-thinking:first", "false"));
  await page.route("**/api/agent/app", r => r.fulfill({ json: {
    viewer_key: "A", name: "助手", model_configured: true, tools: [], suggestions: [], local_thinking_preview: true,
    thinking_preference_key: "first", thinking_control: { supported: true, default_enabled: true },
  }}));
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: snapshot }));
  let data: unknown;
  await page.route("**/api/agent/runs/R1/retry", r => {
    data = [r.request().postData(), r.request().headers()["x-local-preview"] ?? null];
    return r.fulfill({ status: 202, json: { run_id: "R2" } });
  });
  await page.goto("/chat/S1");
  await page.getByRole("button", { name: "重新生成" }).click();
  await expect.poll(() => data).toEqual([null, null]);
  await expect(page.getByRole("button", { name: "深度思考" })).toHaveCount(0);
});

test("thinking prototype clears inaccessible bodies", async ({ page }) => {
  await page.goto("file://" + path.resolve("../docs/prototype/thinking-live-preview.html"));
  await page.locator("#lost").click();
  await expect(page.locator(".body")).toHaveCount(0);
  await page.locator("#restore").click();
  await expect(page.locator(".body").first()).toBeVisible();
  await page.locator("#expire").click();
  await expect(page.locator("#title")).toHaveText("思考正文已过期");
  await page.locator("#deny").click();
  await expect(page.locator("#restore")).toBeDisabled();
});

test("thinking history sums only complete timings and keeps copied answers clean", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await controlledStream(page);
  const block = { reply_id: "rep", block_index: 0, status: "finished", text: "说明 [1]", start_seq: 3, duration_ms: 1800 };
  const second = { ...block, block_index: 1, start_seq: 7, duration_ms: 1200 };
  const tool = { name: "预查", tool_call_id: "t", status: "success", output: null, start_seq: 2 };
  const first = { ...run, thinking: [block, second], tools: [tool, { ...tool, name: "旧步骤", tool_call_id: "old", start_seq: undefined }] };
  const runs = [
    first,
    { ...run, run_id: "R2", thinking: [{ ...block, duration_ms: undefined }] },
    { ...run, run_id: "R3", thinking: [{ ...block, status: "interrupted" }] },
    { ...run, run_id: "R4", thinking: [block], status: "stopped" },
    { ...run, run_id: "R5", thinking: [block], status: "failed" },
    { ...run, run_id: "R6", thinking: [block], status: "interrupted" },
    { ...run, run_id: "R7", thinking: [{ ...block, duration_ms: 30 }], answer: "", structured_output: { ok: true } },
  ];
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: { ...snapshot, runs, cursor: "S1:50" } }));
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/chat/S1");
  await expect(page.locator(".step-summary-text")).toHaveText([
    "已思考（用时 3 秒）", "已思考", "思考记录不完整", "已停止", "运行失败", "已中断", "已思考（用时 1 秒）",
  ]);
  const trace = page.locator(".step-trace").first();
  await expect(trace.locator("button")).toHaveAttribute("aria-expanded", "false");
  await trace.locator("button").press("Space");
  const items = trace.locator(".step-list > *");
  await expect(items.first()).toContainText("预查");
  await expect(items.last()).toContainText("旧步骤");
  await page.getByRole("button", { name: "复制回答" }).first().click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(run.answer);
});

test("thinking preserves confirmation visibility and ordering through a decision", async ({ page }) => {
  const emit = await controlledStream(page);
  const active = { ...run, status: "running", answer: "" };
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({
    json: { ...snapshot, active_run_id: "R1", runs: [active] },
  }));
  await page.route("**/api/agent/runs/R1", r => r.fulfill({ json: active }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
  const block = { run_id: "R1", reply_id: "reply", block_index: 0 };
  await emit("thinking.started", { ...block, body_status: "available" }, 4);
  await emit("thinking.delta", { ...block, text: "" }, 5);
  await emit("thinking.finished", block, 6);
  const confirmation = {
    confirmation_id: "c", action: "提交复查", target: "A08", parameters: {}, impact: "将创建申请",
    requested_at: new Date().toISOString(), expires_at: new Date(Date.now() + 60000).toISOString(),
  };
  await emit("confirmation.requested", { run_id: "R1", confirmation }, 7);
  const trigger = page.locator(".step-trigger");
  await expect(trigger).toContainText("等待你的确认");
  await trigger.click();
  await expect(page.getByText("提交复查", { exact: true })).toBeVisible();
  const tool = { run_id: "R1", tool_call_id: "a", name: "查询" };
  await emit("tool.started", tool, 8);
  await emit("confirmation.resolved", { run_id: "R1", confirmation: {
    ...confirmation, resolution: "approved", resolved_at: new Date().toISOString(), execution: "pending",
  } }, 9);
  await expect(trigger).toContainText("正在调用 查询");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await trigger.click();
  await expect(page.locator(".step-list > *").nth(1)).toContainText("提交复查");
  const other = { ...tool, tool_call_id: "b", name: "查询乙" };
  await emit("tool.started", other, 10);
  await expect(trigger).toContainText("正在调用 2 个工具");
  await emit("tool.finished", { ...other, status: "interrupted" }, 11);
  await emit("tool.finished", { ...tool, status: "success" }, 12);
  await expect(page.locator(".step-list .tool-name")).toHaveText(["查询", "查询乙"]);
  await trigger.click();
  await expect(trigger).toContainText("含中断步骤");
  await emit("run.stopping", { run_id: "R1" }, 13);
  await expect(trigger).toContainText("正在停止");
});

test("thinking resumes at cursor 45 and counts each finished block once", async ({ page }) => {
  const emit = await controlledStream(page);
  const first = { reply_id: "rep", block_index: 0, status: "finished", text: "", start_seq: 41, duration_ms: 1800 };
  const second = { reply_id: "rep", block_index: 1, status: "active", text: "", start_seq: 45 };
  const tools = [{ name: "查订单", tool_call_id: "T", status: "success", output: null, start_seq: 43 }];
  const active = { ...run, tools, status: "running", answer: "", thinking: [first, second] };
  const final = { ...run, tools, thinking: [first, { ...second, status: "finished", duration_ms: 1200 }] };
  let finished = false;
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: finished
    ? { ...snapshot, cursor: "S1:48", runs: [final] }
    : { ...snapshot, cursor: "S1:45", active_run_id: "R1", runs: [active] },
  }));
  await page.route("**/api/agent/runs/R1", r => r.fulfill({ json: final }));
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:45", active_run_id: "R1", through: 0 });
  const trace = page.locator(".step-trace");
  const button = trace.locator(".step-trigger");
  await expect(button).toContainText("正在思考");
  const block = { run_id: "R1", reply_id: "rep", block_index: 1 };
  await emit("thinking.started", block, 45);
  await expect(trace.locator(".step-list > *")).toHaveCount(3);
  await expect(trace.locator(".step-list > *").nth(1)).toContainText("查订单");
  await emit("thinking.finished", { ...block, duration_ms: 1200 }, 46);
  await emit("answer.delta", { run_id: "R1", first: 1, through: 1, text: run.answer }, 47);
  await expect(page.getByText("分步操作")).toBeVisible();
  finished = true;
  await emit("run.ended", { run_id: "R1", status: "completed" }, 48);
  await expect(button).toContainText("已思考（用时 3 秒）");
  await expect(button).toHaveAttribute("aria-expanded", "false");
});

test("thinking manual expansion stays with the retry version until refresh", async ({ page }) => {
  await controlledStream(page);
  const thinking = [{ reply_id: "rep", block_index: 0, status: "finished", text: "", start_seq: 1 }];
  const original = { ...run, thinking, original_run_id: "R1" };
  const retry = { ...original, run_id: "R2", retry_of_run_id: "R1" };
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
    ...snapshot, runs: [original, retry],
  } }));
  await page.goto("/chat/S1");
  const trigger = page.locator(".step-trigger");
  await trigger.click();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  await page.getByRole("button", { name: "上一版本" }).click();
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await page.getByRole("button", { name: "下一版本" }).click();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  await page.reload();
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
});

test("thinking invalid identity, orphan end and gap each restore the snapshot", async ({ page }) => {
  const emit = await controlledStream(page);
  let reads = 0;
  await page.route("**/api/agent/sessions/S1", r => {
    reads++;
    return r.fulfill({ json: { ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "" }] } });
  });
  await page.goto("/chat/S1");
  const block = { run_id: "R1", reply_id: "rep", block_index: 0 };
  await emit("thinking.started", { run_id: "R1", reply_id: "rep" }, 4);
  await expect.poll(() => reads).toBe(2);
  await emit("thinking.finished", block, 4, 1);
  await expect.poll(() => reads).toBe(3);
  await emit("thinking.started", block, 5, 2);
  await expect.poll(() => reads).toBe(4);
  await expect(page.locator(".step-trace")).toHaveCount(0);
});

test("thinking timeline and server defaults work in each embedded entry", async ({ page }) => {
  await controlledStream(page);
  await page.route("**/api/agent/app", r => r.fulfill({ json: {
    viewer_key: "A", name: "助手", model_configured: true, tools: [], suggestions: [],
    thinking_preference_key: "entry-user", thinking_control: { supported: true, default_enabled: true },
  } }));
  const thinking = [{ reply_id: "rep", block_index: 0, status: "finished", text: "", start_seq: 1, duration_ms: 2000 }];
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
    ...snapshot, runs: [{ ...run, thinking }],
  } }));
  let sent: unknown;
  await page.route("**/api/agent/runs", r => {
    sent = r.request().postDataJSON();
    return r.fulfill({ status: 202, json: { session_id: "S1", run_id: "R2" } });
  });
  for (const mode of ["panel", "drawer", "widget"]) {
    await page.goto("/embedded?open=1&sid=S1&" + mode);
    if (mode === "drawer") await page.getByRole("button", { name: "Open", exact: true }).click();
    const trace = page.locator(".step-trigger");
    await expect(trace).toContainText("已思考（用时 2 秒）");
    await trace.click();
    await expect(page.locator(".thinking-step")).toContainText("思考结束");
    const toggle = page.getByRole("button", { name: "深度思考", exact: true });
    await expect(toggle).toHaveCount(0);
  }
  await page.getByRole("textbox", { name: "本轮问题" }).fill("追问");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect.poll(() => sent).toEqual({ input: "追问", session_id: "S1" });
});

const coreUrl = "/@fs/" + path.resolve("../frontend-module/core").replaceAll("\\", "/");

test("thinking expiry during restore discards the prefix and checks later runs", async ({ page }) => {
  await page.goto("/embedded?drawer");
  const result = await page.evaluate(async url => {
    const { restoreThinking }: typeof import("../../../frontend-module/core/thinking") = await import(url + "/thinking.ts");
    const block = { reply_id: "rep", block_index: 0, status: "active", text: "", start_seq: 1,
      body_status: "available", through: 2, expires_at: 200 };
    const later = { ...block, text: "later-marker", expires_at: 500 };
    const session = { active_run_id: "R1", runs: [
      { run_id: "R1", thinking: [block] },
      { run_id: "R2", error_code: "access_revoked", thinking: [later] },
    ] };
    let now = 100;
    let n = 0;
    const viewer = { async getThinking() {
      if (++n === 2) now = 201;
      return { body_status: "available", through: 2, next_after: n, expires_at: 200,
        parts: [{ n, seq: n, text: "prefix-marker" }] };
    } };
    const original = Date.now;
    try {
      Date.now = () => now;
      await restoreThinking(viewer as unknown as Parameters<typeof restoreThinking>[0],
        session as unknown as Parameters<typeof restoreThinking>[1], new AbortController().signal);
      return { n, block, later };
    } finally {
      Date.now = original;
    }
  }, coreUrl);
  expect(result.n).toBe(2);
  expect(result.block).toMatchObject({ text: "", through: 0, body_status: "expired" });
  expect(result.later).toMatchObject({ text: "", through: 0, body_status: "status_only" });
});

test("thinking expiry clears stream memory despite a slow client clock", async ({ page }) => {
  await page.goto("/embedded?drawer");
  const result = await page.evaluate(async url => {
    const { restoreThinking }: typeof import("../../../frontend-module/core/thinking") = await import(url + "/thinking.ts");
    const { createStream }: typeof import("../../../frontend-module/core/stream") = await import(url + "/stream.ts");
    const block = { reply_id: "rep", block_index: 0, status: "active", start_seq: 1,
      body_status: "available", text: "", through: 1, expires_at: Date.now() + 305000, remaining_ms: 5000 };
    const session = { session_id: "S1", cursor: "S1:3", active_run_id: "R1", runs: [
      { run_id: "R1", thinking: [block] },
    ] } as unknown as Parameters<typeof restoreThinking>[1];
    const viewer = { async getThinking() {
      return { ...block, next_after: 1, parts: [{ n: 1, seq: 2, text: "memory-marker" }] };
    } };
    await restoreThinking(viewer as unknown as Parameters<typeof restoreThinking>[0], session, new AbortController().signal);
    const stream = createStream(session);
    const before = stream.view().runs[0].thinking![0].text;
    stream.expire(performance.now() + 6000);
    return { before, after: [stream.publishedPrefix(), stream.view()].map(view => view.runs[0].thinking![0]) };
  }, coreUrl);
  expect(result.before).toBe("memory-marker");
  for (const block of result.after) expect(block).toMatchObject({ text: "", through: 0, body_status: "expired" });
});

test("thinking expiry removes the live excerpt with a slow clock and no new events", async ({ page }) => {
  await page.clock.install();
  const emit = await controlledStream(page);
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
    ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "" }],
  } }));
  await page.goto("/chat/S1");
  const block = { run_id: "R1", reply_id: "r", block_index: 0, body_status: "available",
    expires_at: Date.now() + 305000, remaining_ms: 5000 };
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
  await emit("thinking.started", block, 4);
  await emit("thinking.delta", { ...block, n: 1, text: "excerpt-marker" }, 5);
  await expect(page.locator(".thinking-raw")).toHaveText("excerpt-marker");
  await page.locator(".thinking-toggle").click();
  await expect(page.locator(".thinking-excerpt")).toContainText("excerpt-marker");
  await page.clock.fastForward(6000);
  await expect(page.getByText("思考正文已过期")).toBeVisible();
  await expect(page.getByText(/excerpt-marker/)).toHaveCount(0);
  await expect(page.locator(".thinking-toggle")).toHaveCount(0);
});

test("thinking expiry removes open history with a slow clock and no new events", async ({ page }) => {
  await page.clock.install();
  await controlledStream(page);
  const block = { reply_id: "rep", block_index: 0, status: "finished", text: "", start_seq: 1,
    body_status: "available", through: 2, expires_at: Date.now() + 310000, remaining_ms: 10000 };
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
    ...snapshot, runs: [{ ...run, thinking: [block] }],
  } }));
  await page.route("**/api/agent/runs/R1/thinking/rep/0?*", r => {
    const n = Number(new URL(r.request().url()).searchParams.get("after")) + 1;
    return r.fulfill({ json: { ...block, remaining_ms: n === 1 ? 5000 : 9000, next_after: n,
      parts: [{ n, seq: n + 1, text: "history-marker-" + n }] } });
  });
  await page.goto("/chat/S1");
  await page.locator(".step-trigger").click();
  await page.locator(".thinking-toggle").click();
  await expect(page.locator(".thinking-raw")).toHaveText("history-marker-1");
  await page.getByRole("button", { name: "下一页" }).click();
  await expect(page.locator(".thinking-raw")).toHaveText("history-marker-2");
  await page.clock.fastForward(6000);
  await expect(page.getByText("思考正文已过期")).toBeVisible();
  await expect(page.locator(".thinking-raw, .thinking-toggle")).toHaveCount(0);
});

test("thinking history is fetched on expansion and expires while open", async ({ page }) => {
  await controlledStream(page);
  const block = { reply_id: "rep", block_index: 0, status: "finished", text: "", start_seq: 1,
    body_status: "available", through: 1, expires_at: Date.now() + 5000 };
  let pages = 0;
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
    ...snapshot, runs: [{ ...run, thinking: [block] }],
  } }));
  await page.route("**/api/agent/runs/R1/thinking/rep/0?*", r => {
    pages++;
    return r.fulfill({ json: { body_status: "available", expires_at: block.expires_at,
      through: 1, next_after: 1, parts: [{ n: 1, seq: 2, text: "<b>historical text</b>" }] } });
  });
  await page.goto("/chat/S1");
  await page.locator(".step-trigger").click();
  expect(pages).toBe(0);
  await page.locator(".thinking-toggle").click();
  await expect(page.locator(".thinking-raw")).toHaveText("<b>historical text</b>");
  await expect(page.getByText("思考正文已过期")).toBeVisible({ timeout: 7000 });
  await expect(page.locator(".thinking-raw")).toHaveCount(0);
});

test("thinking rechecks earlier runs on focus even if a later run is active", async ({ page }) => {
  await controlledStream(page);
  let denied = false;
  let reads = 0;
  const block = { reply_id: "rep", block_index: 0, status: "finished", text: "", start_seq: 1,
    body_status: "available", through: 1, expires_at: Date.now() + 60000 };
  await page.route("**/api/agent/sessions/S1", r => {
    reads++;
    return r.fulfill({ json: { ...snapshot, active_run_id: "R2", runs: [
      { ...run, thinking: [block], error_code: denied ? "access_revoked" : null },
      { ...run, run_id: "R2", base_run_id: "R1", status: "running", answer: "" },
    ] } });
  });
  await page.route("**/api/agent/runs/R1/thinking/rep/0?*", r => r.fulfill({
    json: { body_status: "available", expires_at: block.expires_at,
      through: 1, next_after: 1, parts: [{ n: 1, seq: 2, text: "first-page-marker" }] },
  }));
  await page.goto("/chat/S1");
  await page.locator(".step-trigger").first().click();
  await page.locator(".thinking-toggle").click();
  await expect(page.getByText("first-page-marker")).toBeVisible();
  denied = true;
  const before = reads;
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.getByText("first-page-marker")).toHaveCount(0);
  await expect.poll(() => reads).toBeGreaterThan(before);
  await expect(page.locator(".thinking-toggle")).toHaveCount(0);
});

test("thinking stream survives opening history in all four hosts", async ({ page }) => {
  const emit = await controlledStream(page);
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
    ...snapshot, active_run_id: "R1", runs: [{ ...run, status: "running", answer: "" }],
  } }));
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  for (const mode of ["page", "panel", "drawer", "widget"]) {
    await page.goto(mode === "page" ? "/chat/S1" : "/embedded?open=1&sid=S1&" + mode);
    if (mode === "drawer") await button("Open").click();
    const block = { run_id: "R1", reply_id: "r", block_index: 0, body_status: "available" };
    await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 });
    await emit("thinking.started", block, 4);
    await emit("thinking.delta", { ...block, n: 1, text: "before-" }, 5);
    await expect(page.locator(".thinking-raw")).toHaveText("before-");
    if (mode === "page") {
      await button("收起会话栏").click();
      await button("展开会话栏").click();
    } else {
      await button("历史记录").click();
      await button("返回当前对话").click();
    }
    await emit("thinking.delta", { ...block, n: 2, text: "after" }, 6);
    await expect(page.locator(".thinking-raw")).toHaveText("before-after");
    expect(await page.evaluate(() => window.streamSignals.map(signal => signal.aborted))).toEqual([false]);
  }
});

test("thinking resumes after four long histories without fetching them for the next answer", async ({ page }) => {
  const emit = await controlledStream(page);
  const expires_at = Date.now() + 60000;
  const runs = Array.from({ length: 4 }, (_, i) => ({
    ...run, run_id: "R" + (i + 1), base_run_id: i ? "R" + i : null,
    thinking: [{ reply_id: "rep", block_index: 0, start_seq: i * 260 + 1, status: "finished",
      body_status: "available", expires_at, through: 256, text: "" }],
  }));
  let pages = 0;
  await page.route("**/api/agent/sessions/S1", r => r.fulfill({ json: {
    ...snapshot, runs, context_head_run_id: "R4", cursor: "S1:1040",
  } }));
  await page.route("**/api/agent/runs/*/thinking/rep/0?*", r => {
    pages++;
    const after = Number(new URL(r.request().url()).searchParams.get("after"));
    const parts = Array.from({ length: 16 }, (_, i) => ({
      seq: 2 + after + i, n: 1 + after + i, text: String.fromCharCode(65 + after / 16).repeat(4096),
    }));
    return r.fulfill({ json: { body_status: "available", expires_at, through: 256, parts, next_after: after + 16 } });
  });
  await page.goto("/chat/S1");
  await emit("stream.ready", { cursor: "S1:1040", active_run_id: null, through: 0 });
  await emit("run.accepted", { run_id: "R5", original_run_id: "R5", input: "第五轮",
    base_run_id: "R4", retry_of_run_id: null }, 1041);
  await emit("run.started", { run_id: "R5" }, 1042);
  const block = { run_id: "R5", reply_id: "next", block_index: 0, body_status: "available", expires_at };
  await emit("thinking.started", block, 1043);
  await emit("thinking.delta", { ...block, n: 1, text: "首片" }, 1044);
  await expect(page.locator(".thinking-raw")).toHaveText("首片");
  expect(pages).toBe(0);
  const oldest = page.locator(".step-trace").first();
  await oldest.locator(".step-trigger").click();
  await oldest.locator(".thinking-toggle").click();
  await expect(oldest.locator(".thinking-raw")).toHaveText("A".repeat(65536));
  await oldest.getByRole("button", { name: "下一页" }).click();
  await expect(oldest.locator(".thinking-raw")).toHaveText("B".repeat(65536));
  expect(pages).toBe(2);
});

test("sanitizeUrl and isSafeUrl block backslash relative paths, control-char bypasses, and invalid schemes", async ({ page }) => {
  await page.route("**/api/agent/**", (r) => r.abort());
  await page.goto("/");
  const parseAstUrl = "/@fs/" + path.resolve("../frontend-module/components/markdown/parseAst.ts").replaceAll("\\", "/");
  const blocked = [
    "",
    "   ",
    "/\\evil.example.com",
    "/\\\\evil.example.com",
    "/%5cevil.example.com",
    "/%5Cevil.example.com",
    "/app/items\\1",
    "#sec\\tion",
    "//evil.example.com",
    "javascript:alert(1)",
    "java\nscript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "https://",
    "https:///evil.example.com",
    "https://good.example.com\\@evil.example.com",
    "https:\\\\evil.example.com",
  ];
  const allowed: Array<[string, string]> = [
    [" \thttps://evil.example.com", "https://evil.example.com"],
    ["\thttps://evil.example.com/login?next=1", "https://evil.example.com/login?next=1"],
    ["/app/items/1", "/app/items/1"],
    [" \t/app/items/1", "/app/items/1"],
    ["#section", "#section"],
    ["https://example.com", "https://example.com"],
    ["http://example.com:8080/docs", "http://example.com:8080/docs"],
    ["mailto:ops@example.com", "mailto:ops@example.com"],
  ];

  const results = await page.evaluate(
    async ({ url, blockedCases, allowedCases }) => {
      const mod = (await import(url)) as {
        sanitizeUrl: (u?: string) => string | undefined;
        isSafeUrl: (u?: string) => boolean;
      };
      return {
        undefSanitized: mod.sanitizeUrl(undefined) ?? null,
        undefSafe: mod.isSafeUrl(undefined),
        blocked: blockedCases.map((raw) => ({
          raw,
          sanitized: mod.sanitizeUrl(raw) ?? null,
          safe: mod.isSafeUrl(raw),
        })),
        allowed: allowedCases.map(([raw]) => ({
          raw,
          sanitized: mod.sanitizeUrl(raw) ?? null,
          safe: mod.isSafeUrl(raw),
        })),
      };
    },
    { url: parseAstUrl, blockedCases: blocked, allowedCases: allowed },
  );

  expect(results.undefSanitized).toBeNull();
  expect(results.undefSafe).toBe(false);
  for (const item of results.blocked) {
    expect(item.sanitized, `expected blocked: ${item.raw}`).toBeNull();
    expect(item.safe, `expected unsafe: ${item.raw}`).toBe(false);
  }
  for (const [index, [raw, expected]] of allowed.entries()) {
    expect(results.allowed[index].sanitized, `expected sanitized: ${raw}`).toBe(expected);
    expect(results.allowed[index].safe, `expected safe: ${raw}`).toBe(true);
  }
});

test("RichMarkdown renders sanitized href/src and enforces target/rel on trimmed external URLs", async ({ page }) => {
  const externalRequests: string[] = [];
  await page.route("**/*evil.example.com/**", (r) => {
    externalRequests.push(r.request().url());
    return r.abort();
  });
  await page.route("https://example.com/**", (r) => r.fulfill({ status: 200, contentType: "image/png", body: "" }));
  await page.route("**/app/items/thumb.png", (r) => r.fulfill({ status: 200, contentType: "image/png", body: "" }));

  const md = [
    "[backslash](/\\evil.example.com)",
    "[double-backslash](/\\\\evil.example.com)",
    "[encoded-backslash](/%5cevil.example.com)",
    "[proto-rel](//evil.example.com)",
    "[js](javascript:alert(1))",
    "[js-nl](java&#10;script:alert(1))",
    "[tab-ext](&#9;https://evil.example.com)",
    "[space-tab-ext](< \thttps://evil.example.com/login>)",
    "[relative](/app/items/1)",
    "[anchor](#section)",
    "[external](https://example.com)",
    "[mail](mailto:ops@example.com)",
    "![bad-backslash](/\\evil.example.com/x.png)",
    "![bad-proto](//evil.example.com/x.png)",
    "![trimmed-img](&#9;https://example.com/ok.png)",
    "![local-img](/app/items/thumb.png)",
  ].join("\n\n");

  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => r.fulfill({ json: [summary] }));
  await page.route("**/api/agent/sessions/S1", (r) =>
    r.fulfill({ json: { ...snapshot, runs: [{ ...run, answer: md }] } }),
  );
  await page.route("**/events?*", (r) =>
    r.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" }),
  );

  await page.goto("/chat/S1");
  const answer = page.locator(".answer");
  await expect(answer).toBeVisible();

  for (const blockedName of ["backslash", "double-backslash", "encoded-backslash", "proto-rel", "js", "js-nl"]) {
    await expect(answer.getByRole("link", { name: blockedName, exact: true })).toHaveCount(0);
    await expect(answer).toContainText(blockedName);
  }

  const tabExt = answer.getByRole("link", { name: "tab-ext", exact: true });
  await expect(tabExt).toHaveAttribute("href", "https://evil.example.com");
  await expect(tabExt).toHaveAttribute("target", "_blank");
  await expect(tabExt).toHaveAttribute("rel", "noopener noreferrer");

  const spaceTabExt = answer.getByRole("link", { name: "space-tab-ext", exact: true });
  await expect(spaceTabExt).toHaveAttribute("href", "https://evil.example.com/login");
  await expect(spaceTabExt).toHaveAttribute("target", "_blank");
  await expect(spaceTabExt).toHaveAttribute("rel", "noopener noreferrer");

  const external = answer.getByRole("link", { name: "external", exact: true });
  await expect(external).toHaveAttribute("href", "https://example.com");
  await expect(external).toHaveAttribute("target", "_blank");
  await expect(external).toHaveAttribute("rel", "noopener noreferrer");

  const relative = answer.getByRole("link", { name: "relative", exact: true });
  await expect(relative).toHaveAttribute("href", "/app/items/1");
  expect(await relative.getAttribute("target")).toBeNull();
  expect(await relative.getAttribute("rel")).toBeNull();

  const anchor = answer.getByRole("link", { name: "anchor", exact: true });
  await expect(anchor).toHaveAttribute("href", "#section");
  expect(await anchor.getAttribute("target")).toBeNull();

  const mail = answer.getByRole("link", { name: "mail", exact: true });
  await expect(mail).toHaveAttribute("href", "mailto:ops@example.com");
  expect(await mail.getAttribute("target")).toBeNull();

  await expect(answer.locator('img[alt="bad-backslash"]')).toHaveCount(0);
  await expect(answer.locator('img[alt="bad-proto"]')).toHaveCount(0);
  await expect(answer.locator('img[alt="trimmed-img"]')).toHaveAttribute("src", "https://example.com/ok.png");
  await expect(answer.locator('img[alt="local-img"]')).toHaveAttribute("src", "/app/items/thumb.png");
  expect(externalRequests).toEqual([]);
});

test("ChatDrawer disconnects SSE on close and reconnects with a fresh snapshot on reopen without stale banners", async ({ page }) => {
  const emit = await controlledStream(page);
  let phase = 1;
  let sessionReads = 0;
  await page.route("**/api/agent/sessions/S1", (r) => {
    sessionReads++;
    if (phase === 1) {
      return r.fulfill({
        json: {
          ...snapshot,
          cursor: "S1:3",
          active_run_id: "R1",
          runs: [{ ...run, status: "running", answer: "初版" }],
        },
      });
    }
    return r.fulfill({
      json: {
        ...snapshot,
        cursor: "S1:5",
        active_run_id: null,
        runs: [{ ...run, status: "completed", answer: "重新打开后已刷新" }],
      },
    });
  });

  await page.goto("/embedded?drawer&sid=S1");
  const openBtn = page.getByRole("button", { name: "Open", exact: true });
  const closeBtn = page.getByRole("button", { name: "收起助手", exact: true });

  await openBtn.click();
  await expect(page.locator(".answer")).toHaveText("初版");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: "R1", through: 0 }, undefined, 0);
  await emit("answer.preview", { run_id: "R1", n: 1, text: "预览" }, undefined, 0);
  await expect(page.locator(".answer")).toHaveText("初版预览");
  expect(await page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([false]);

  // Trigger paused/error banner before closing to verify reopen starts clean.
  await emit("access.closed", { code: "access_revoked" }, undefined, 0);
  await expect(page.getByRole("alert")).toContainText("无权继续访问");

  // Closing ChatDrawer disconnects SSE and clears stale banner state.
  await closeBtn.click();
  await expect(page.getByRole("complementary", { name: "对话助手" })).toBeHidden();
  expect(await page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([true]);
  expect(sessionReads).toBe(1);

  // Reopening fetches fresh snapshot, opens a new SSE stream, and shows no stale error or deleted banner.
  phase = 2;
  await openBtn.click();
  await expect(page.locator(".answer")).toHaveText("重新打开后已刷新");
  await expect.poll(() => page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([true, false]);
  expect(sessionReads).toBe(2);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "本轮问题" })).toBeVisible();

  await closeBtn.click();
  expect(await page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([true, true]);
});

test("ChatPanel active prop pauses SSE while false and connects or reconnects cleanly when toggled true", async ({ page }) => {
  await controlledStream(page);
  let phase = 1;
  let sessionReads = 0;
  let appReads = 0;
  await page.route("**/api/agent/app", (r) => {
    appReads++;
    return r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } });
  });
  await page.route("**/api/agent/sessions/S1", (r) => {
    sessionReads++;
    return r.fulfill({
      json: {
        ...snapshot,
        cursor: phase === 1 ? "S1:3" : "S1:6",
        runs: [{ ...run, answer: phase === 1 ? "面板初始内容" : "面板重新激活内容" }],
      },
    });
  });

  await page.goto("/embedded?panel&active=0&sid=S1");
  await expect.poll(() => appReads).toBe(1);
  // While active=false, neither session snapshot nor SSE stream is opened.
  expect(sessionReads).toBe(0);
  expect(await page.evaluate(() => window.streamSignals.length)).toBe(0);

  // Activating panel connects and opens stream #0.
  await page.getByRole("button", { name: "Resume panel", exact: true }).click();
  await expect(page.locator(".answer")).toHaveText("面板初始内容");
  await expect.poll(() => page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([false]);
  expect(sessionReads).toBe(1);

  // Pausing panel disconnects stream #0 without showing error banners.
  await page.getByRole("button", { name: "Pause panel", exact: true }).click();
  expect(await page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([true]);
  await expect(page.getByRole("alert")).toHaveCount(0);

  // Resuming panel fetches fresh snapshot and opens stream #1.
  phase = 2;
  await page.getByRole("button", { name: "Resume panel", exact: true }).click();
  await expect(page.locator(".answer")).toHaveText("面板重新激活内容");
  await expect.poll(() => page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([true, false]);
  expect(sessionReads).toBe(2);
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("minimized ChatWidget keeps SSE live and updates FAB badge during active runs and pending confirmations", async ({ page }) => {
  const emit = await controlledStream(page);
  const completedR2 = {
    ...run,
    run_id: "R2",
    original_run_id: "R2",
    base_run_id: "R1",
    input: "后台执行",
    answer: "后台已完成",
    status: "completed",
    pending_confirmation: null,
    confirmations: [],
  };
  await page.route("**/api/agent/sessions/S1", (r) => r.fulfill({ json: snapshot }));
  await page.route("**/api/agent/runs/R2", (r) => r.fulfill({ json: completedR2 }));

  await page.goto("/embedded?widget&open=1&sid=S1");
  await expect(page.locator(".answer")).toHaveText("分步操作");
  await emit("stream.ready", { cursor: "S1:3", active_run_id: null, through: 0 }, undefined, 0);

  // Minimize ChatWidget to FAB; SSE stream must remain open.
  await page.getByRole("button", { name: "收起助手", exact: true }).click();
  const fab = page.locator(".ag-launcher-fab");
  await expect(fab).toBeVisible();
  await expect(fab).toHaveAttribute("aria-label", "展开 AI 助手");
  await expect(fab).toHaveAttribute("data-active-runs", "0");
  await expect(fab).toHaveAttribute("data-pending-confirmations", "0");
  expect(await page.evaluate(() => window.streamSignals.map((s) => s.aborted))).toEqual([false]);

  // Active run arrives while minimized -> FAB shows running badge.
  await emit(
    "run.accepted",
    { run_id: "R2", original_run_id: "R2", base_run_id: "R1", retry_of_run_id: null, input: "后台执行" },
    4,
    0,
  );
  await emit("run.started", { run_id: "R2" }, 5, 0);
  await expect(fab).toHaveAttribute("data-active-runs", "1");
  await expect(fab).toHaveAttribute("aria-label", "展开 AI 助手（运行中）");
  await expect(fab.locator(".fab-badge-running")).toBeVisible();

  // Pending confirmation arrives while minimized -> FAB switches to pending-confirmation badge.
  const pendingConfirmation = {
    confirmation_id: "cfm_live_1",
    action: "提交检修工单",
    target: "设备 A08",
    parameters: {},
    impact: "暂停派工",
    requested_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 90_000).toISOString(),
  };
  await emit("confirmation.requested", { run_id: "R2", confirmation: pendingConfirmation }, 6, 0);
  await expect(fab).toHaveAttribute("data-pending-confirmations", "1");
  await expect(fab).toHaveAttribute("aria-label", "展开 AI 助手（1 项待确认）");
  await expect(fab.locator(".fab-badge-confirm")).toHaveText("1");

  // Confirmation resolves and run finishes while minimized -> FAB badge clears.
  await emit(
    "confirmation.resolved",
    {
      run_id: "R2",
      confirmation: {
        confirmation_id: "cfm_live_1",
        action: "提交检修工单",
        target: "设备 A08",
        impact: "暂停派工",
        resolution: "approved",
        execution: "succeeded",
        resolved_at: new Date().toISOString(),
      },
    },
    7,
    0,
  );
  await emit("run.ended", { run_id: "R2", status: "completed" }, 8, 0);
  await expect(fab).toHaveAttribute("data-pending-confirmations", "0");
  await expect(fab).toHaveAttribute("data-active-runs", "0");
  await expect(fab).toHaveAttribute("aria-label", "展开 AI 助手");
});

test("ChatPage polls session list every 60s when visible and refreshes immediately on visibilitychange", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await page.clock.pauseAt(new Date("2026-01-01T00:00:01Z"));
  let listCalls = 0;
  await page.route("**/api/agent/app", (r) =>
    r.fulfill({ json: { model_configured: true, viewer_key: "one", name: "助手", suggestions: [], tools: [] } }),
  );
  await page.route("**/api/agent/sessions", (r) => {
    listCalls++;
    return r.fulfill({
      json: [{ ...summary, title: `列表版本 ${listCalls}` }],
    });
  });

  await page.goto("/");
  await expect(page.locator(".history-row")).toHaveText("列表版本 1");
  expect(listCalls).toBe(1);

  // Relaxed 60s fallback interval: no poll occurs before 60s (old 10s interval would have fired 5 times).
  await page.clock.runFor(59_000);
  expect(listCalls).toBe(1);

  // At 60s, fallback poll fires once.
  await page.clock.runFor(1_000);
  await expect(page.locator(".history-row")).toHaveText("列表版本 2");
  expect(listCalls).toBe(2);

  // While hidden, neither visibilitychange nor the 60s interval refreshes the list.
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { value: true, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await page.clock.runFor(60_000);
  expect(listCalls).toBe(2);

  // Returning to visible triggers an immediate refresh without waiting another 60s.
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { value: false, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await expect(page.locator(".history-row")).toHaveText("列表版本 3");
  expect(listCalls).toBe(3);
});
