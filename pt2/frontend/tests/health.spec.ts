import { expect, test } from "@playwright/test";

test("the built page shows the API is ready", async ({ page }) => {
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Photo Triage v2" })).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Service ready");
});

test("the page reports an unavailable API", async ({ page }) => {
  await page.route("**/healthz", (route) => route.fulfill({ status: 503 }));
  await page.goto("/");

  await expect(page.getByRole("status")).toHaveText("Service unavailable");
});
