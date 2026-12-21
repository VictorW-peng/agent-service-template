import { expect, type Page } from "@playwright/test";

export async function positionHost(page: Page) {
  // The React root may mount after the host document's load event.
  await expect(page.getByRole("button", { name: "Health", exact: true })).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 530));
  expect(await page.evaluate(() => window.scrollY)).toBe(530);
}
