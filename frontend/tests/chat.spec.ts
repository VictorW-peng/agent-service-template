import { expect, test, type Page } from "@playwright/test";

async function ask(page: Page, question: string) {
  await page.getByRole("textbox").fill(question);
  await page.getByRole("button", { name: "发送" }).click();
}

test("page navigation falls back to HTML and missing API and assets return 404", async ({ page, request }) => {
  await page.goto("/conversation/example");
  await expect(page.getByRole("textbox")).toBeVisible();
  expect((await request.get("/api/missing")).status()).toBe(404);
  expect((await request.get("/assets/missing.js")).status()).toBe(404);
  const health = await (await request.get("/api/health")).json();
  expect(health.template_version).toMatch(/^\d+\.\d+\.\d+$/);
});

test("streaming, follow-up, new chat and refresh", async ({ page, request }) => {
  await page.goto("/");
  await ask(page, "HOLD_STREAM");
  await expect(page.locator(".answer").last()).toHaveText("first");
  await request.post("/model/release");
  await expect(page.locator(".answer").last()).toHaveText("first second");
  await ask(page, "recall");
  await expect(page.locator(".answer").last()).toHaveText("remembered");
  await page.reload();
  await ask(page, "recall");
  await expect(page.locator(".answer").last()).toHaveText("fresh");
  await ask(page, "HOLD_STREAM");
  await expect(page.locator(".answer").last()).toHaveText("remembered");
  await page.getByRole("button", { name: "新对话" }).click();
  await ask(page, "recall");
  await expect(page.locator(".answer").last()).toHaveText("fresh");
});

test("partial model replies stay out of subsequent history", async ({ page }) => {
  await page.goto("/");
  await ask(page, "TRUNCATE_STREAM");
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.locator(".answer")).toHaveText("partial");
  await ask(page, "recall");
  await expect(page.locator(".answer").last()).toHaveText("fresh");
});

test("the displayed answer matches the executed tool result", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /UTC/ }).click();
  await expect(page.locator(".answer")).toHaveText(/^\d{4}-\d\d-\d\dT.*\+00:00$/);
  await page.locator("summary").click();
  const answer = await page.locator(".answer").innerText();
  await expect(page.locator("details pre")).toHaveText("get_current_time " + answer);
});

test("a long answer can be used in the next turn", async ({ page }) => {
  await page.goto("/");
  await ask(page, "LONG_ANSWER");
  await expect(page.locator(".answer")).toHaveText("x".repeat(16001));
  await ask(page, "continue");
  await expect(page.locator(".answer").last()).toHaveText("continued");
});
