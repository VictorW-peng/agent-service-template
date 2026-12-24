import { execFileSync } from "node:child_process";
import { appendFileSync, existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

test("production build splits katex and mermaid into separate async chunks outside main entry", () => {
  const assetsDir = path.resolve(process.cwd(), "dist", "assets");
  expect(existsSync(assetsDir)).toBe(true);
  const files = readdirSync(assetsDir);
  const entryJs = files.find(f => /^index-.*\.js$/.test(f));
  expect(entryJs).toBeTruthy();
  expect(files.some(f => /^katex-.*\.js$/i.test(f))).toBe(true);
  expect(files.some(f => /^katex-.*\.css$/i.test(f))).toBe(true);
  expect(files.some(f => /mermaid.*\.js$/i.test(f))).toBe(true);
  const entrySource = readFileSync(path.join(assetsDir, entryJs!), "utf8");
  expect(entrySource).not.toContain("katex-mathml");
  expect(entrySource).not.toContain("suppressErrorRendering");
});

test("streams rich markdown end-to-end over real backend SSE (table, task list, code, KaTeX, Mermaid)", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.addInitScript(() => { document.cookie = "session=web-alice; Path=/"; });
  await page.goto("/");
  await page.getByRole("textbox", { name: "本轮问题" }).fill("RICH_MEDIA_STREAM");
  await page.getByRole("button", { name: "发送" }).click();

  const answer = page.locator(".answer").last();
  await expect(page.locator("article").last()).toContainText("已完成", { timeout: 20_000 });
  await expect(answer.locator('input[type="checkbox"]')).toHaveCount(2);
  await expect(answer.locator(".table-wrap table tbody td")).toContainText(["CH1", "98.6"]);
  await expect(answer.locator('.code-card[data-lang="typescript"] pre code .token')).not.toHaveCount(0);
  await expect(answer.locator(".math-inline .katex")).toHaveCount(1);
  await expect(answer.locator(".math-display .katex")).toHaveCount(1);
  await expect(answer.locator('.code-card[data-lang="mermaid"] .mermaid-stage svg')).toBeVisible({ timeout: 15_000 });

  await page.getByRole("button", { name: "复制回答" }).last().click();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).toContain("```mermaid");
  expect(copied).toContain("\\frac{a+b}{2}");
});

for (const auth of ["cookie", "bearer"]) for (const lost of [false, true]) {
  test(auth + " revoked streaming access stops after " + (lost ? "lost close frame" : "close frame"), async ({ page, request }) => {
    if (lost) {
      await page.addInitScript(() => {
        const fetch = window.fetch.bind(window);
        window.fetch = async (input, init) => {
          const response = await fetch(input, init);
          if (!String(input).includes("/events?")) return response;
          let buffer = "";
          const body = response.body!.pipeThrough(new TextDecoderStream()).pipeThrough(new TransformStream({
            transform(chunk, controller) {
              const frames = (buffer + chunk).split("\n\n");
              buffer = frames.pop()!;
              for (const frame of frames) {
                if (!frame.includes("event: access.closed")) controller.enqueue(frame + "\n\n");
              }
            },
          })).pipeThrough(new TextEncoderStream());
          return new Response(body, { headers: response.headers });
        };
      });
    }
    const opened = await request.post("/api/agent/runs", { data: { input: "HOLD_STREAM" } });
    const { session_id, run_id } = await opened.json();
    try {
      await page.addInitScript(() => { document.cookie = "session=web-alice; Path=/"; });
      await page.goto("/chat/" + session_id + "?auth=" + auth);
      await expect(page.locator(".answer")).toHaveText("first");
      const reads: string[] = [];
      page.on("request", r => reads.push(new URL(r.url()).pathname));
      expect((await request.post("/model/admission/deny")).ok()).toBeTruthy();
      await expect(page.getByRole("alert")).toContainText("无权");
      await expect(page.locator("article")).toHaveCount(0);
      expect(reads.includes("/api/agent/app")).toBe(lost);
    } finally {
      await request.post("/model/admission/allow");
      await request.post("/model/release");
    }
    await expect.poll(async () => (await (await request.get("/api/agent/runs/" + run_id)).json()).error_code)
      .toBe("access_revoked");
    await page.getByRole("button", { name: "重新打开助手" }).click();
    await expect(page.locator("article")).toHaveCount(1);
    await expect(page.locator("article")).not.toContainText("second");
  });
}

const stage = process.env.STREAM_STAGE ?? "baseline";
const cases = process.env.STREAM_CASES?.split(",") ?? [];
const count = Number(process.env.STREAM_COUNT ?? 100);
const postgres = Boolean(process.env.BROWSER_TEST_POSTGRESQL_URL);
const revision = cases.length ? execFileSync("git", ["rev-parse", "--short", "HEAD"], { encoding: "utf8" }).trim() : "";
const marker = (n: number) => "M" + String(n).padStart(4, "0") + ".";

type Sample = {scenario: string; history: number; windows: number; delay: number;
  count: number; interval: number; trial: number};
type Capture = {
  click: number; rid: string; ready: boolean; sse: number[]; visible: number[];
  ended: number; terminal: number; committed: string; previews: string;
};
declare global {
  interface Window {
    sample: Capture;
    nativeEvents: typeof EventSource;
    clients: {live: Client; legacy: Client};
  }
}

// Observe the page's own socket without adding an extra subscriber to the 1 vs 5 comparison.
function observe() {
  const s: Capture = window.sample = {
    click: 0, rid: "", ready: false, sse: [], visible: [], ended: 0,
    terminal: 0, committed: "", previews: "",
  };
  document.addEventListener("click", event => {
    if ((event.target as HTMLElement).closest("button")?.textContent?.replace(/\s/g, "") === "发送")
      s.click = performance.now();
  }, true);
  window.nativeEvents = EventSource;
  const fetch = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const response = await fetch(input, init);
    if (!String(input).includes("/events?")) return response;
    s.ready = false;
    const decoder = new TextDecoder();
    let buffer = "";
    const body = response.body!.pipeThrough(new TransformStream({
      transform(chunk, controller) {
        controller.enqueue(chunk);
        const frames = (buffer + decoder.decode(chunk, { stream: true })).split("\n\n");
        buffer = frames.pop()!;
        for (const frame of frames) {
          const line = frame.split("\n").find(value => value.startsWith("data: "));
          if (!line) continue;
          const data = JSON.parse(line.slice(6));
          if (data.type === "stream.ready") s.ready = true;
          if (data.run_id !== s.rid) continue;
          const t = performance.now();
          if (data.type === "run.ended") s.ended = t;
          if (data.type === "answer.preview") s.previews += data.text;
          else if (data.type === "answer.delta") s.committed += data.text;
          else continue;
          for (const [_, n] of data.text.matchAll(/M(\d{4})\./g)) s.sse[Number(n) - 1] ??= t;
        }
      },
    }));
    return new Response(body, { headers: response.headers });
  };
  function paint() {
    const turn = document.getElementById(s.rid);
    if (turn) {
      const answer = turn.querySelector<HTMLElement>(".answer")?.innerText ?? "";
      const t = performance.now();
      for (const [_, n] of answer.matchAll(/M(\d{4})\./g)) s.visible[Number(n) - 1] ??= t;
      if (turn.innerText.includes("已完成") || turn.querySelector('[role="alert"]')) {
        s.terminal = t;
        return;
      }
    }
    requestAnimationFrame(paint);
  }
  requestAnimationFrame(paint);
}

async function calibrate(page: Page) {
  return page.evaluate(async () => {
    const samples = [];
    for (let i = 0; i < 7; i++) {
      const t = performance.now();
      const server = await (await fetch("/model/clock", { cache: "no-store" })).json();
      const error = (performance.now() - t) / 2;
      samples.push({ offset: t + error - server, error });
    }
    return samples.sort((a, b) => a.error - b.error)[0];
  });
}

function metrics(s: Capture, sent: number[]) {
  const lag = s.visible.map((time, i) => time - sent[i]);
  return {
    modelWait: sent[0] - s.click,
    first: lag[0], sseFirst: s.sse[0] - sent[0],
    p95: [...lag].sort((a, b) => a - b)[Math.ceil(lag.length * 0.95) - 1],
    maxGap: Math.max(0, ...s.visible.slice(1).map((time, i) => time - s.visible[i])),
    tail: lag.at(-1), terminalGap: s.terminal - s.visible.at(-1)!,
  };
}

type Client = { preview: string; committed: string; times: number[]; ended: number };

async function connectClients(page: Page, url: string) {
  await page.evaluate(async ({ url, stage }) => {
    function connect(live: boolean) {
      const source = new window.nativeEvents(url + "/events" + (live ? "?live=1" : ""));
      const result: Client = { preview: "", committed: "", times: [], ended: 0 };
      return new Promise<Client>((resolve, reject) => {
        source.onerror = () => reject(new Error("SSE disconnected"));
        if (live && stage === "candidate")
          source.addEventListener("stream.ready", () => resolve(result));
        for (const type of ["run.started", "answer.preview", "answer.delta", "run.ended"]) {
          source.addEventListener(type, event => {
            const data = JSON.parse((event as MessageEvent).data);
            if (data.run_id !== window.sample.rid) return;
            const t = performance.now();
            if (type === "run.started") {
              if (!live || stage === "baseline") resolve(result);
            } else if (type === "run.ended") {
              result.ended = t;
              source.close();
            } else {
              if (type === "answer.preview") result.preview += data.text;
              else result.committed += data.text;
              for (const [_, n] of data.text.matchAll(/M(\d{4})\./g)) result.times[Number(n) - 1] ??= t;
            }
          });
        }
      });
    }
    const [live, legacy] = await Promise.all([connect(true), connect(false)]);
    window.clients = { live, legacy };
  }, { url, stage });
}

function sample(options: Partial<Sample> & { scenario: string }) {
  const cfg = { history: 0, windows: 1, delay: 0, count, interval: 20, trial: 1, ...options };
  const { scenario, windows, history, interval, delay, trial } = cfg;
  if (!cases.includes(scenario)) return;
  test(`${scenario} history=${history} windows=${windows} delay=${delay} trial=${trial}`, async ({ browser, page, request }) => {
    const pause = scenario === "pause";
    if (scenario === "long") test.setTimeout(180_000);
    const get = async (url: string) => (await request.get(url, { failOnStatusCode: true })).json();
    const post = async (url: string, data?: object) =>
      (await request.post(url, { data, failOnStatusCode: true })).json();
    const ask = async (question: string) => {
      await page.getByRole("textbox", { name: "本轮问题" }).fill(question);
      const response = page.waitForResponse("**/api/agent/runs");
      await page.getByRole("button", { name: "发送" }).click();
      return (await response).json();
    };
    await page.addInitScript(observe);
    await page.goto("/");
    let sid;
    if (history) {
      sid = (await ask("LONG_ANSWER")).session_id;
      await expect(page.locator(".answer")).toHaveText("x".repeat(history));
      await expect(page.locator("article")).toContainText("已完成");
    }
    const input = await post(`/model/stream?count=${cfg.count}&interval=${interval}&delay=${delay}&pause=${pause}`);
    const clock = [await calibrate(page)];
    if (sid) await page.evaluate(() => { window.sample.click = performance.now(); });
    const { session_id, run_id } = sid ? await post("/api/agent/runs", { input, session_id: sid }) : await ask(input);
    const url = "/api/agent/sessions/" + session_id;
    const extras: Page[] = [];
    try {
      await page.evaluate(rid => { window.sample.rid = rid; }, run_id);
      await expect(page.locator("article").last()).toHaveAttribute("id", run_id);
      await Promise.all(Array.from({ length: windows - 1 }, async () => {
        const tab = await browser.newPage();
        extras.push(tab);
        await tab.addInitScript(observe);
        await tab.goto(page.url());
      }));
      await page.bringToFront();
      await Promise.all([page, ...extras].map(tab => tab.waitForFunction(() => window.sample.ready)));
      if (pause) await connectClients(page, url);
      const before = pause ? await get(url) : null;
      await post("/model/stream/start?rid=" + run_id);
      let blocked;
      if (pause) {
        try {
          const { sessionLocked } = await post("/model/stream/blocked");
          expect(sessionLocked).toBe(postgres);
          if (stage === "candidate") {
            await page.waitForFunction(() => window.clients.live.preview === "M0001." && window.sample.visible.length === 1);
          }
          const sent = await post("/model/stream/next");
          expect(sent).toHaveLength(2);
          if (stage === "candidate")
            await page.waitForFunction(() => window.clients.live.preview === "M0001.M0002." && window.sample.visible.length === 2);
          const during = await get(url);
          const paused = await page.evaluate(() => ({
            page: document.getElementById(window.sample.rid)?.querySelector(".answer")?.textContent,
            api: window.clients, terminal: window.sample.terminal, at: performance.now(),
          }));
          blocked = { ...paused, cursor: during.cursor, sent, sessionLocked };
          const expected = stage === "candidate" ? "M0001.M0002." : "";
          expect(paused.page ?? "").toBe(expected);
          expect(paused.api.live.preview).toBe(expected);
          expect(paused.api.legacy.preview + paused.api.legacy.committed).toBe("");
          expect(paused.api.live.committed).toBe("");
          expect(paused.terminal || paused.api.live.ended || paused.api.legacy.ended).toBe(0);
          expect(during.cursor).toBe(before.cursor);
          expect(during.context_head_run_id).toBe(before.context_head_run_id);
          expect(during.runs.at(-1).answer).toBe("");
          expect(during.active_run_id).toBe(run_id);
        } finally {
          await post("/model/stream/release");
        }
        await page.waitForFunction(() => window.clients.live.ended && window.clients.legacy.ended);
      }
      await page.waitForFunction(() => window.sample.terminal && window.sample.ended, null, { timeout: 0 });
      clock.push(await calibrate(page));
      const s = await page.evaluate(() => window.sample);
      const { stats, sent, produced, start } = await get("/model/stream");
      const offset = (clock[0].offset + clock[1].offset) / 2;
      const times = sent.map((time: number) => time + offset);
      const snapshot = await get(url);
      const { status, answer, error } = snapshot.runs.at(-1);
      const expected = Array.from({ length: cfg.count }, (_, i) => marker(i + 1)).join("");
      const complete = status === "completed";
      const clients = pause ? await page.evaluate(() => window.clients) : undefined;
      const result = {
        ...cfg, stage, revision, db: postgres ? "postgres" : "sqlite", status, error,
        metrics: complete ? metrics(s, times) : null, stats, clock,
        raw: { ...s, clients, blocked, sent: times, produced, start, serverSent: sent },
      };
      if (process.env.STREAM_OUTPUT)
        appendFileSync(process.env.STREAM_OUTPUT, JSON.stringify(result) + "\n");
      console.log(JSON.stringify({ status, metrics: result.metrics, stats }));
      expect(s.click).toBeGreaterThan(0);
      if (!complete) {
        expect(stage).toBe("baseline");
        expect(status).toBe("failed");
        expect(error).toContain("超时");
        return;
      }
      expect(times).toHaveLength(cfg.count);
      for (const observations of [s.visible, s.sse]) {
        expect(observations).toHaveLength(cfg.count);
        expect([...observations].every(Number.isFinite)).toBe(true);
      }
      if (clients) {
        expect(clients.live.committed).toBe(expected);
        expect(clients.legacy.committed).toBe(expected);
      }
      expect(snapshot.context_head_run_id).toBe(run_id);
      expect(s.committed).toBe(expected);
      expect(answer).toBe(expected);
      expect(stats.bodyEventReads).toBeGreaterThanOrEqual(0);
      expect(stats.bodyWrites).toBeGreaterThan(0);
      await Promise.all(extras.map(tab => expect(tab.locator(".answer").last()).toHaveText(expected)));
      await page.reload();
      await expect(page.locator(".answer").last()).toHaveText(expected);
      if (scenario === "long")
        expect(s.visible.at(-1)! - times[0]).toBeGreaterThan(90_000);
      if (scenario === "long" || pause) {
        await ask("STREAM_RECALL");
        await expect(page.locator(".answer").last()).toHaveText(marker(cfg.count));
      }
    } finally {
      await Promise.all(extras.map(tab => tab.close()));
    }
  });
}

for (const history of [0, 16001])
  sample({ scenario: "pause", history, count: 2 });
sample({ scenario: "long", interval: 1000, count: 101 });
sample({ scenario: "probe", delay: 50 });
sample({ scenario: "dense", interval: 1 });
for (const history of [0, 16001])
  for (const windows of [1, 5])
    for (const delay of [0, 50])
      for (const trial of [0, 1, 2, 3]) {
        sample({ scenario: "matrix", history, windows, delay, trial });
        sample({ scenario: "dense-matrix", history, windows, delay, trial, interval: 1 });
      }
