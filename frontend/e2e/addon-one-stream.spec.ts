/**
 * 目的: AONEXIS のタブを何枚開いても、画面が読み込める。拡張機能の変化の知らせが、ブラウザーの接続の枠を使い切らない。
 * 評価: 知らせの接続は、どの画面でも1本。隠すと閉じ、戻すと1本に戻って、隠れていた間の変化を読み直す。4枚を同時に開いても、
 *       最後の1枚が普通に読み込める（直す前は1枚で3本を開き、2枚で枠の6本を使い切った）。
 * 対象: feature:addons
 * 根拠: 2026-12-27 iPhone の模擬環境で、2枚目のタブの拡張機能が「8秒以内に応答がありませんでした」のまま開けなかった。
 */
import { expect, test, type BrowserContext, type Page } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;
const open = (page: Page) => page.evaluate(() => (window as unknown as { streams: Set<string> }).streams.size);

test.beforeEach(async ({ page, context }) => {
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  await countStreams(context);
  await page.goto("/login");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);
});

/** 開いている間の EventSource だけを数える。 */
async function countStreams(context: BrowserContext) {
  await context.addInitScript(() => {
    const streams = new Set<EventSource>();
    Object.assign(window, { streams });
    window.EventSource = class extends EventSource {
      constructor(url: string | URL, init?: EventSourceInit) {
        super(url, init);
        if (String(url).includes("/addons/effective/events")) streams.add(this);
      }
      close() {
        streams.delete(this);
        super.close();
      }
    };
  });
}

async function hide(page: Page, hidden: boolean) {
  await page.evaluate((value) => {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => value });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
}

test("every page keeps one stream, and a hidden page keeps none", async ({ page }) => {
  // 手元の版を、いつも古い事にする。知らせが届くたびに1回だけ読み直す。
  let reads = 0;
  await page.route("**/api/v1/addons/effective", async (route) => {
    reads++;
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), etag: "old" } });
  });
  for (const path of ["/", "/settings", "/x/none/studio"]) {
    await page.goto(path);
    await expect(page.locator("[data-shell-topbar]")).toBeVisible();
    await expect.poll(() => open(page), { message: path }).toBe(1);
  }
  let before = -1;
  const settled = () => {
    const same = before === reads;
    before = reads;
    return same;
  };
  await expect.poll(settled, { intervals: [600] }).toBe(true);
  await hide(page, true);
  expect(await open(page)).toBe(0);
  await hide(page, false);
  expect(await open(page)).toBe(1);
  await expect.poll(() => reads).toBe(before + 1);
});

test("a fourth tab still loads", async ({ context }) => {
  for (let tab = 1; tab <= 4; tab++) {
    const page = await context.newPage();
    await page.goto("/x/none/studio", { timeout: 10_000 });
    await expect(page.locator("[data-shell-topbar]"), `${tab}枚目`).toBeVisible({ timeout: 10_000 });
    await expect.poll(() => open(page), { message: `${tab}枚目` }).toBeGreaterThan(0);
    const status = await page.evaluate(async () => (await fetch("/api/v1/health", { signal: AbortSignal.timeout(5_000) })).status);
    expect(status, `${tab}枚目`).toBe(200);
  }
});
