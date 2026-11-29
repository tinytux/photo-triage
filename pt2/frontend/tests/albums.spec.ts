import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, readdirSync, renameSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

test("year albums browse legacy media and reflect manual archive changes", async ({ page, request }) => {
  const root = "/tmp/pt2-test-archive";
  const dir = root + "/2004";
  mkdirSync(dir, { recursive: true });
  const name = "Summer #1.jpg";
  const path = dir + "/" + name;
  for (const file of [path, dir + "/Walk.mp4"]) {
    execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x48",
      "-frames:v", "1", "-threads", "1", file]);
  }
  writeFileSync(dir + "/Summer #1.xmp", '<x:xmpmeta xmlns:x="adobe:ns:meta/" ' +
    'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:xmp="http://ns.adobe.com/xap/1.0/" ' +
    'xmlns:dc="http://purl.org/dc/elements/1.1/"><rdf:Description xmp:Rating="4">' +
    '<dc:subject><rdf:Bag><rdf:li>Holiday</rdf:li><rdf:li>Favorite</rdf:li></rdf:Bag></dc:subject></rdf:Description></x:xmpmeta>');
  symlinkSync(path, dir + "/alias.jpg");
  symlinkSync(dir, root + "/1999");
  const modified = statSync(path, { bigint: true }).mtimeNs;
  const names = readdirSync(dir);
  const album = await request.get("/api/albums");
  expect((await album.json()).year).toBe(String(new Date().getFullYear()));
  expect((await request.get("/api/albums/1999/media?name=Walk.mp4")).status()).toBe(404);
  expect((await request.get("/api/albums/2004/media?name=alias.jpg")).status()).toBe(404);

  await page.goto("/");
  await page.getByRole("link", { name: "Accepted years" }).click();
  const cover = page.getByRole("button", { name: "2004 · 2 accepted" });
  await cover.click();
  await expect(cover).toHaveAttribute("aria-pressed", "true");
  const photo = page.getByRole("button", { name: /Summer #1.jpg/ });
  await expect(photo).toContainText("4 ★ · ♥ Favorite");
  await expect(photo.locator("img")).toHaveJSProperty("naturalWidth", 64);
  await photo.click();
  await expect(page.locator(".media-stage img")).toHaveJSProperty("naturalWidth", 64);
  await page.keyboard.press("Space");
  await page.keyboard.press("5");
  await expect(photo).toContainText("5 ★");
  await expect(photo).not.toContainText("Favorite");
  await page.keyboard.press("0");
  await expect(page.getByRole("combobox", { name: "Rating" })).toHaveValue("0");
  const saved = readFileSync(dir + "/Summer #1.xmp", "utf8");
  expect(saved).toContain("Holiday");
  expect(saved).not.toContain(">Favorite<");
  await page.keyboard.press("ArrowLeft");
  await expect(page.locator(".album-detail h3")).toHaveText("Walk.mp4");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator(".album-detail h3")).toHaveText(name);
  await page.keyboard.press("ArrowRight");
  await expect(page.locator(".album-detail h3")).toHaveText(name);
  await page.getByRole("button", { name: "Close preview" }).click();
  await page.getByRole("button", { name: /Walk.mp4/ }).click();
  await expect(page.locator("video")).toHaveJSProperty("videoWidth", 64);
  expect(readdirSync(dir)).toEqual(names);
  expect(statSync(path, { bigint: true }).mtimeNs).toBe(modified);
  renameSync(path, path + ".removed");
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(photo).toHaveCount(0);
  await expect(page.getByRole("button", { name: "2004 · 1 accepted" })).toBeVisible();
  await page.getByRole("link", { name: "Review inbox" }).click();
  await expect(page.getByRole("link", { name: "Review inbox" })).toHaveAttribute("aria-current", "page");
});
