import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync } from "node:fs";
import { expect, test } from "@playwright/test";

test("the built Day Grid opens the inbox", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Review inbox" })).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Scan complete · 0 added");
  await expect(page.getByText("0 pending")).toBeVisible();
});

test("an unconfigured inbox explains how to connect a source", async ({ page }) => {
  await page.route("**/api/scan", route => route.fulfill({ json: {
    running: false, added: 0, checked: 0, issues: 0, messages: [], inputs: [],
  } }));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Connect an input folder" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Scan again" })).toHaveCount(0);
});

test("the page reports an unavailable inbox", async ({ page }) => {
  await page.route("**/api/scan", route => route.fulfill({ status: 503 }));
  await page.goto("/");
  await expect(page.getByRole("alert")).toContainText("Could not load the inbox");
});

test("Day Grid restores the selected item when an earlier day arrives", async ({ page }) => {
  const source = "/tmp/pt2-test-input/";
  function media(name: string, color: string) {
    execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", `color=c=${color}:s=64x48`,
      "-frames:v", "1", "-threads", "1", source + name]);
  }
  media("VID_20261003_120000.mp4", "green");
  media("received.jpg", "blue");
  await page.goto("/");
  await page.getByRole("button", { name: "Scan again" }).click();
  await expect(page.getByText("2 pending")).toBeVisible();
  const tile = page.getByRole("button", { name: /VID_20261003/ });
  await tile.click();
  await expect(tile).toHaveAttribute("aria-pressed", "true");
  media("IMG_20260918_120000.jpg", "red");
  copyFileSync(source + "received.jpg", source + "renamed.jpg");
  await page.reload();
  await page.getByRole("button", { name: "Scan again" }).click();
  await expect(page.getByText("3 pending")).toBeVisible();
  await expect(tile).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("section h2").first()).toContainText("September");
  await expect(page.locator("section h2").last()).toContainText("Undated");
  await expect(page.getByRole("status")).toHaveText("Scan complete · 1 added");

  // Pick in reverse order and include all dated tiles between the two day headings.
  await page.getByRole("button", { name: /October.*2026/ }).click();
  await expect(page.getByRole("button", { name: "Start review · 1 item", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: /September.*2026/ }).click();
  await page.getByRole("button", { name: "Start review · 2 items" }).click();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(2);
  await expect(page.getByText("2 to keep · 0 rejected").first()).toBeVisible();
  // Enter opens the large preview overlay; arrows, Del and ratings stay inside it.
  await page.keyboard.press("Enter");
  await expect(page.locator(".overlay .media-stage img")).toHaveJSProperty("naturalWidth", 64);
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Space");
  await page.keyboard.press("3");
  await expect(page.getByText("Item 2 of 2")).toBeVisible();
  await expect(page.getByRole("button", { name: /Favorite/ })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("combobox", { name: "Rating" })).toHaveValue("3");
  await page.keyboard.press("Space");
  await page.keyboard.press("0");
  await expect(page.getByRole("combobox", { name: "Rating" })).toHaveValue("0");
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("Delete");
  await expect(page.getByText("1 to keep · 1 rejected").first()).toBeVisible();
  await expect(page.getByText("Item 2 of 2")).toBeVisible();
  await page.keyboard.press("Delete");
  await expect(page.getByText("0 to keep · 2 rejected").first()).toBeVisible();
  await expect(page.getByText("Item 2 of 2")).toBeVisible();
  await page.keyboard.press("Delete");
  await expect(page.getByText("1 to keep · 1 rejected").first()).toBeVisible();
  await expect(page.getByText("Item 2 of 2")).toBeVisible();
  await page.keyboard.press("ArrowLeft");
  await expect(page.getByText("Item 1 of 2")).toBeVisible();
  await expect(page.getByRole("button", { name: "Undo rejection" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText("1 to keep · 1 rejected").first()).toBeVisible();
  await page.getByRole("combobox", { name: "Rating" }).selectOption("4");
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(page.locator("video")).toBeVisible();
  await page.getByRole("button", { name: /Favorite/ }).click();
  await expect(page.getByText("Item 2 of 2")).toBeVisible();
  // Esc closes the overlay and returns to the contact sheet at the same position.
  await page.keyboard.press("Escape");
  await expect(page.locator(".overlay")).toHaveCount(0);
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(2);
  await expect(tile).toHaveAttribute("aria-pressed", "true");
  await page.reload();
  await expect(tile).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "Pause review" })).toBeVisible();
  media("IMG_20261003_103000.jpg", "yellow");
  await page.getByRole("button", { name: "Scan again" }).click();
  await expect(page.getByRole("status")).toHaveText("Scan complete · 1 added");
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(2);
  await page.getByRole("button", { name: "Finish and publish" }).click();
  // The confirmation is a summary dialog; the sheet already showed every decision.
  await expect(page.getByText(/1 to keep · 1 to reject/).first()).toBeVisible();
  await page.getByRole("button", { name: "Back to review" }).click();
  await page.getByRole("button", { name: "Pause review" }).click();
  await expect(page.getByText("4 pending")).toBeVisible();
  await page.getByRole("button", { name: /IMG_20261003/ }).click();
  await page.reload();
  await page.getByRole("button", { name: "Resume review" }).click();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(2);
  await expect(tile).toHaveAttribute("aria-pressed", "true");
  // The favorite mark is visible on the sheet tile; open the overlay for the rating.
  await expect(page.locator(".contact-sheet .tile", { hasText: "♥" })).toHaveCount(1);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: /Favorite/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Previous" }).click();
  await expect(page.getByRole("combobox", { name: "Rating" })).toHaveValue("4");
  await page.keyboard.press("Delete");
  await expect(page.getByText("2 to keep · 0 rejected").first()).toBeVisible();
  await expect(page.getByText("Item 1 of 2")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Abort review" }).click();
  await expect(page.getByText("4 pending")).toBeVisible();
  await page.getByRole("button", { name: /October.*2026/ }).click();
  await page.getByRole("button", { name: "Start review · 2 items" }).click();
  await expect(page.getByRole("button", { name: /IMG_20261003/ })).toBeVisible();
  await page.getByRole("button", { name: "Finish and publish" }).click();
  await expect(page.getByText(/2 to keep · 0 to reject/).first()).toBeVisible();
  await page.getByRole("button", { name: "Back to review" }).click();
  await page.keyboard.press("Enter");
  await page.getByRole("button", {name: "Reject", exact: true}).click();
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Finish and publish" }).click();
  await expect(page.getByText(/1 to keep · 1 to reject/).first()).toBeVisible();
  await page.getByRole("button", { name: "Confirm publication" }).click();
  await expect(page.getByText("2 pending")).toBeVisible();
  await page.getByRole("button", { name: "Scan again" }).click();
  await expect(page.getByRole("status")).toHaveText("Scan complete · 0 added");
  await page.getByRole("button", { name: "Review undated items" }).click();
  await expect(page.getByRole("heading", { name: "Review · Undated" })).toBeVisible();
  await page.keyboard.press("Enter");
  await page.getByLabel("Archive year").fill("9999");
  await page.getByLabel("Archive year").press("Home");
  await page.keyboard.press("Delete");
  await expect(page.getByLabel("Archive year")).toHaveValue("999");
  await page.getByLabel("Archive year").fill("2012");
  await page.getByRole("button", { name: "Assign year" }).click();
  await expect(page.locator(".filmstrip")).toContainText("2012");
  await page.reload();
  await expect(page.locator(".contact-sheet")).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Archive year")).toHaveValue("2012");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Finish and publish" }).click();
  await expect(page.getByText("2012/ · 1 item")).toBeVisible();
  await page.getByRole("button", { name: "Confirm publication" }).click();
  await expect(page.getByText("1 pending")).toBeVisible();
});

test("the contact sheet filter hides rejected tiles while keeping the counts", async ({ page }) => {
  const source = "/tmp/pt2-test-input/";
  for (const [name, color] of [["IMG_20260505_090000.jpg", "red"], ["IMG_20260505_090001.jpg", "blue"],
      ["IMG_20260505_090002.jpg", "green"]] as const) {
    execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", `color=c=${color}:s=48x36`,
      "-frames:v", "1", "-threads", "1", source + name]);
  }
  await page.goto("/");
  await page.getByRole("button", { name: "Scan again" }).click();
  await page.getByRole("button", { name: /May.*2026/ }).click();
  await page.getByRole("button", { name: "Start review · 3 items" }).click();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(3);
  // Reject the focused tile on the sheet; it dims but stays visible under All.
  await page.keyboard.press("Delete");
  await expect(page.getByText("2 to keep · 1 rejected").first()).toBeVisible();
  await expect(page.locator(".contact-sheet .tile.rejected")).toHaveCount(1);
  // Keepers hides the dimmed tile; counts still show both, focus skips hidden tiles.
  await page.getByRole("button", { name: "Keepers", exact: true }).click();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(2);
  await expect(page.locator(".contact-sheet .tile.rejected")).toHaveCount(0);
  await expect(page.getByText("2 to keep · 1 rejected").first()).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByText("Item 3 of 3")).toBeVisible();
  await page.getByRole("button", { name: "Rejects", exact: true }).click();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(1);
  await page.getByRole("button", { name: "All", exact: true }).click();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(3);
  // The filter is session-only: a reload resets it to All.
  await page.reload();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(3);
  await page.getByRole("button", { name: "Abort review" }).click();
});

test("a pinned reference stays fixed while candidate decisions and navigation are saved", async ({ page }) => {
  const names = ["IMG_20080314_090000.jpg", "VID_20080314_090001.mp4", "IMG_20080314_090002.jpg", "IMG_20080314_090003.jpg"];
  for (const [i, name] of names.entries()) {
    execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", `color=c=${["orange", "purple", "brown", "gray"][i]}:s=96x64`,
      "-frames:v", "1", "-threads", "1", "/tmp/pt2-test-input/" + name]);
  }
  await page.goto("/");
  await page.getByRole("button", { name: "Scan again" }).click();
  await page.getByRole("button", { name: /March.*2008/ }).click();
  await page.getByRole("button", { name: "Start review · 4 items" }).click();
  await expect(page.locator(".contact-sheet .tile")).toHaveCount(4);
  const ref = page.getByRole("figure", { name: "Pinned reference" });
  const candidate = page.getByRole("figure", { name: "Reviewing" });
  const thumb = (i: number) => page.locator(".filmstrip").getByRole("button", { name: new RegExp(names[i]) });
  const sheetThumb = (i: number) => page.locator(".contact-sheet").getByRole("button", { name: new RegExp(names[i]) });
  // Select a tile on the sheet, then pin it and open the comparison overlay.
  await sheetThumb(2).click();
  await page.getByRole("button", { name: "Compare", exact: true }).click();
  await expect(ref.getByRole("img", { name: names[2] })).toHaveJSProperty("naturalWidth", 96);
  await expect(candidate).toContainText(names[3]);
  await expect(thumb(2)).toBeDisabled();
  await expect(thumb(1)).toHaveCount(0);
  await page.keyboard.press("ArrowLeft");
  await expect(candidate).toContainText(names[0]);
  await page.keyboard.press("Delete");
  await expect(candidate).toContainText(names[3]);
  await page.keyboard.press("5");
  await page.keyboard.press("Space");
  await expect(candidate).toContainText("5 ★ · ♥ Favorite");
  await expect(ref).toContainText("Keep");
  await expect(thumb(0)).toContainText("Rejected");
  await page.getByRole("button", { name: "Pin this candidate" }).click();
  await expect(ref).toContainText(names[3]);
  await expect(candidate).toContainText(names[2]);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Pause review" }).click();
  await page.reload();
  await page.getByRole("button", { name: "Resume review" }).click();
  await expect(page.locator(".contact-sheet")).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(ref).toContainText("5 ★ · ♥ Favorite");
  await expect(candidate).toContainText(names[2]);
  await thumb(0).click();
  await page.keyboard.press("Delete");
  await expect(candidate).toContainText(names[0]);
  await expect(page.getByText("4 to keep · 0 rejected").first()).toBeVisible();
  await page.getByRole("button", { name: "Close comparison" }).click();
  await expect(ref).toHaveCount(0);
  await expect(thumb(1)).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Abort review" }).click();
});

test("an inline burst starts its own fixed review with the chosen reference", async ({ page }) => {
  const dir = "/tmp/pt2-test-input/burst-phone";
  mkdirSync(dir, {recursive: true});
  for (const second of ["01", "02", "03", "30"]) {
    const path = dir + "/boat-" + second + ".jpg";
    execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "color=navy:s=48x36", "-frames:v", "1", "-threads", "1", path]);
    execFileSync("exiftool", ["-overwrite_original", "-DateTimeOriginal=2012:07:18 16:42:" + second, path]);
  }
  await page.goto("/");
  await page.getByRole("button", {name: "Scan again"}).click();
  const strip = page.getByRole("region", {name: "Burst of 3 photos"});
  await expect(strip).toContainText("Test phone");
  await strip.getByRole("button", {name: "Collapse"}).click();
  await expect(strip.getByRole("button", {name: /boat-02/})).toHaveCount(0);
  await page.getByRole("button", {name: /July.*2012/}).click();
  await expect(page.getByRole("button", {name: "Start review · 4 items"})).toBeEnabled();
  await strip.getByRole("button", {name: "Expand"}).click();
  await strip.getByRole("button", {name: /boat-02/}).click();
  await strip.getByRole("button", {name: "Compare 3 photos"}).click();
  // The burst review opens on the sheet with the reference already pinned; Enter opens the comparison.
  await expect(page.locator(".contact-sheet")).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("figure", {name: "Pinned reference"})).toContainText("boat-02");
  await expect(page.getByRole("figure", {name: "Reviewing"})).toContainText("boat-03");
  await page.keyboard.press("Delete");
  await page.keyboard.press("Escape");
  await page.getByRole("button", {name: "Pause review"}).click();
  await expect(strip.getByRole("button", {name: /Compare/})).toHaveCount(0);
  await strip.getByRole("button", {name: "Resume existing review"}).click();
  await page.getByRole("button", {name: "Finish and publish"}).click();
  await expect(page.getByText("2 to keep · 1 to reject")).toBeVisible();
  await page.getByRole("button", {name: "Back to review"}).click();
  await page.getByRole("button", {name: "Abort review" }).click();
  await expect(strip.getByRole("button", {name: "Compare 3 photos"})).toBeVisible();
});
