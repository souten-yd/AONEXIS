// 見本の写真を撮る: node docs/ui-mock-ai-map/shoot.mjs [出す先]（frontend/node_modules の playwright・channel "chrome"）
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";
const here = path.dirname(fileURLToPath(import.meta.url));
const { chromium } = createRequire(path.join(here, "../../frontend/package.json"))("playwright");
const out = process.argv[2] || path.join(here, "shots");
const page = pathToFileURL(path.join(here, "index.html")).href;
const shots = [
  ["pc-1440-dark", 1440, 900, 1, "theme=dark&rail=0"],
  ["pc-1440-light-place", 1440, 900, 1, "theme=light&place=pc"],
  ["pc-1280x720-dark-check", 1280, 720, 1, "theme=dark&view=check"],
  ["pc-1280x720-light-open", 1280, 720, 1, "theme=light&open=oc_build"],
  ["iphone-390-dark", 390, 844, 2, "theme=dark"],
  ["iphone-390-light-place", 390, 844, 2, "theme=light&place=pc"],
  ["iphone-320-dark-check", 320, 568, 2, "theme=dark&view=check"],
  ["iphone-320-light", 320, 568, 2, "theme=light"],
];
const browser = await chromium.launch({ channel: "chrome", headless: true });
for (const [name, width, height, scale, query] of shots) {
  const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: scale });
  const p = await ctx.newPage();
  await p.goto(`${page}?${query}`);
  const wide = await p.evaluate(() => document.documentElement.scrollWidth > innerWidth);
  const small = await p.evaluate(() => [...document.querySelectorAll("body *")].filter((e) => e.checkVisibility() && e.childNodes.length && [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()) && parseFloat(getComputedStyle(e).fontSize) < 11).map((e) => e.className + ":" + e.textContent.trim().slice(0, 12)));
  await p.screenshot({ path: path.join(out, `${name}.png`), fullPage: process.env.FULL === "1" });
  console.log(name, wide ? "横にはみ出す" : "ok", small.length ? `11px 未満: ${small.slice(0, 5)}` : "");
  await ctx.close();
}
await browser.close();
