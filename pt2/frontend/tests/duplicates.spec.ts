import { execFileSync } from "node:child_process";
import { expect, test, type APIRequestContext } from "@playwright/test";

const source = "/tmp/pt2-test-input/";
const tag = `${process.pid}-${Math.random().toString(36).slice(2, 8)}`;
const originalName = `dup-orig-${tag}.jpg`;
const copyName = `dup-copy-${tag}.jpg`;

async function scanUntilDone(request: APIRequestContext) {
  await request.post("/api/scan");
  await expect.poll(async () => {
    const status = await (await request.get("/api/scan")).json();
    return status.running;
  }, { timeout: 60000 }).toBe(false);
}

async function inboxItem(request: APIRequestContext, name: string) {
  const inbox = await (await request.get("/api/inbox")).json();
  return inbox.items.find((item: { name: string }) => item.name === name);
}

test("a resized copy of a published photo is offered as a possible duplicate", async ({ page, request }) => {
  // Original: structured test pattern with an embedded capture date, published to 2024/.
  execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=1",
    "-frames:v", "1", "-threads", "1", source + originalName]);
  execFileSync("exiftool", ["-overwrite_original", "-DateTimeOriginal=2024:05:06 12:00:00",
    source + originalName]);
  await scanUntilDone(request);
  const original = await inboxItem(request, originalName);
  expect(original, `scanned ${originalName}`).toBeTruthy();
  const started = await (await request.post("/api/reviews", { data: {
    first: "2024-05-06", last: "2024-05-06", count: 1,
  } })).json();
  const summary = await (await request.get(`/api/reviews/${started.id}/publication`)).json();
  expect(summary.blocker).toBeNull();
  const published = await request.post(`/api/reviews/${started.id}/publication`);
  expect(published.status(), "publication confirmed").toBe(204);

  // Messenger-style copy: same scene at a quarter of the resolution.
  execFileSync("ffmpeg", ["-v", "error", "-i", source + originalName, "-vf", "scale=160:120",
    "-threads", "1", source + copyName]);
  await scanUntilDone(request);
  expect(await inboxItem(request, copyName), `scanned ${copyName}`).toBeTruthy();

  const groups = (await (await request.get("/api/duplicates")).json()).groups;
  const group = groups.find((g: { duplicates: { name: string }[] }) =>
    g.duplicates.some((c: { name: string }) => c.name === copyName));
  expect(group, `a group containing ${copyName}`).toBeTruthy();
  expect(group.reference.kind).toBe("published");
  expect(group.reference.year).toBe("2024");
  expect(group.reference.name).toBe(originalName);
  expect(group.duplicates).toHaveLength(1);
  expect(group.duplicates[0].dist).toBeLessThanOrEqual(10);

  // Variant A row: published reference on the left, first pending copy beside it, Compare starts the review.
  await page.goto("/#duplicates");
  await expect(page.getByRole("heading", { name: "Duplicates" })).toBeVisible();
  const row = page.locator(".dup-row", { hasText: copyName });
  await expect(row).toBeVisible();
  await expect(row).toContainText(originalName);
  await expect(row).toContainText("Possible copy · 1 pending copy");
  await row.getByRole("button", { name: "Compare" }).click();

  await expect(page.getByRole("heading", { name: "Duplicates review" })).toBeVisible();
  await expect(page.locator(".contact-sheet").getByText("1 to keep · 0 rejected")).toBeVisible();
  // The reference is already pinned; Enter opens the comparison overlay on the sheet.
  await page.keyboard.press("Enter");
  await expect(page.getByRole("figure", { name: "Pinned reference" })).toContainText(originalName);
  await expect(page.getByRole("figure", { name: "Pinned reference" })).toContainText("Published · 2024/");
  await page.keyboard.press("Delete");
  await expect(page.locator(".overlay").getByText("0 to keep · 1 rejected")).toBeVisible();
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Finish and publish" }).click();
  await page.getByRole("button", { name: "Confirm publication" }).click();
  await expect(page.getByRole("heading", { name: "Review inbox" })).toBeVisible();

  await scanUntilDone(request);
  expect(await inboxItem(request, copyName)).toBeUndefined();
  const after = (await (await request.get("/api/duplicates")).json()).groups;
  expect(after.some((g: { duplicates: { name: string }[] }) =>
    g.duplicates.some((c: { name: string }) => c.name === copyName))).toBe(false);
});
