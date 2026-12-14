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
