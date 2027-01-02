// 見本の写真を撮る。使い方: node docs/ui-mock-home-machines/shots.mjs [出力先]
// frontend/node_modules の playwright と、手元の Chrome を使う（何も取得しない）。
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(here, "../../frontend/package.json"));
const { chromium } = require("playwright");
const out = process.argv[2] ?? path.join(here, "shots");
const page0 = pathToFileURL(path.join(here, "index.html")).href;

// [名前, 幅, 高さ, 状態, 明暗, 倍率, 全体, 開く機械]
const SHOTS = [
  ["pc-1440-dark-busy", 1440, 900, "busy", "dark", 1],
  ["pc-1280x720-light-busy", 1280, 720, "busy", "light", 1],
  ["pc-1920-dark-gaming", 1920, 1080, "gaming", "dark", 1],
  ["pc-1440-dark-quiet", 1440, 900, "quiet", "dark", 1],
  ["pc-1440-light-single", 1440, 900, "single", "light", 1],
  ["iphone-390-dark-busy", 390, 844, "busy", "dark", 2],
  ["iphone-390-dark-busy-full-open", 390, 844, "busy", "dark", 2, true, "pc"],
  ["iphone-320-light-busy", 320, 568, "busy", "light", 2],
  ["iphone-320-dark-gaming-full", 320, 568, "gaming", "dark", 2, true],
  ["iphone-390-light-quiet-full", 390, 844, "quiet", "light", 2, true, "pc"],
];
const only = process.env.ONLY;
const extra = process.env.EXTRA ? JSON.parse(process.env.EXTRA) : [];

const browser = await chromium.launch({ channel: "chrome", headless: true });
for (const [name, width, height, state, theme, scale, full, open] of [...SHOTS, ...extra]) {
  if (only && !name.includes(only)) continue;
  const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: scale, isMobile: width < 768, hasTouch: width < 768 });
  const page = await ctx.newPage();
  await page.goto(`${page0}?state=${state}&theme=${theme}${open ? `&open=${open}` : ""}`);
  await page.waitForTimeout(700);
  const over = await page.evaluate(() => ({ x: document.documentElement.scrollWidth - innerWidth, y: document.documentElement.scrollHeight - innerHeight }));
  await page.screenshot({ path: path.join(out, `${name}.png`), fullPage: !!full });
  console.log(name, `はみ出し 横 ${over.x} 縦 ${over.y}`);
  await ctx.close();
}
await browser.close();
