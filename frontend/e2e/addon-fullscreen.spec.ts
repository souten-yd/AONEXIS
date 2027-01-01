/**
 * 目的: 自分の上の行を持つ Add-on が、スマホの画面の端までを使え、それでも AONEXIS のメニューへ必ず戻れる。
 * 評価: 合図の後に殻の上の行が消えて iframe が画面いっぱいになり、余白の px が Add-on へ 1 度だけ渡る。メニューの合図で
 *       ドロワーが開く。返す・処理中・画面を離れる・別の nonce の合図で、殻の上の行と余白が正しい側に戻る。
 * 対象: feature:addons
 * 根拠: 2026-12-23 利用者「無駄なエリアが多い。ホームボタンの表示エリアをもっとコンパクトに、全画面表示としたい」
 */
import { expect, test, type Page } from "@playwright/test";
import { fakeAddonManifest, fakeAddonRunning } from "./support/fakeAddon";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

async function addonRequest(page: Page, path: string, method: string, body?: unknown) {
  return page.evaluate(async ({ path, method, body }) => {
    const response = await fetch(`/api/v1${path}`, {
      method,
      credentials: "same-origin",
      headers: { "X-Requested-With": "ControlDeck", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return response.status;
  }, { path, method, body });
}

test.afterEach(async ({ page }) => {
  await addonRequest(page, "/addons/fake-addon", "DELETE").catch(() => undefined);
});

test("an Add-on with its own top bar gets the whole phone screen and a way back", async ({ page, request }, testInfo) => {
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  test.skip(!(await fakeAddonRunning(request)), "the fake add-on service must be running");
  await page.setViewportSize({ width: 390, height: 844 });
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setSafeAreaInsetsOverride" as never, { insets: { top: 59, bottom: 34, left: 0, right: 0 } } as never);
  await page.goto("/login");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);

  const manifest = await fakeAddonManifest<{ host_capabilities: string[]; contributions: { embedded_views: { mobile: string }[] } }>();
  for (const view of manifest.contributions.embedded_views) view.mobile = "embedded";
  await addonRequest(page, "/addons/fake-addon", "DELETE");
  expect(await addonRequest(page, "/addons", "POST", manifest)).toBe(201);
  expect(await addonRequest(page, "/addons/fake-addon/enable", "POST", { granted_capabilities: manifest.host_capabilities })).toBe(200);

  await page.evaluate(() => localStorage.setItem("cd-theme", "system"));
  await page.goto("/x/fake-addon/workspace");
  const iframe = page.locator('iframe[title="Control Deck Fake Add-on — workspace"]');
  const addon = iframe.contentFrame();
  const html = addon.locator("html");
  const bar = page.locator("[data-shell-topbar]");
  await expect(addon.getByText("Host Bridge ready")).toBeVisible();
  await expect(bar).toBeVisible();
  await expect(html).toHaveAttribute("data-safe-area", '{"top":0,"right":0,"bottom":0,"left":0}');
  const load = await html.getAttribute("data-load-id");
  // 固定表示の土台の中だと、iPhone の Safari は frame の短い箱を描かない（2026-12-26、短い知らせの画面が真っ暗に見えた）。置き場所は変えない。
  const root = page.locator("#root");
  await expect(root).toHaveCSS("position", "absolute");
  expect(await root.boundingBox()).toEqual({ x: 0, y: 0, width: 390, height: 844 });

  // 別の nonce の合図は無視する。
  await html.evaluate(() => (0, eval)('port.postMessage({type:"shell",action:"own_top_bar",session_nonce:"other"})'));
  await addon.getByRole("button", { name: "Own top bar" }).click();
  await expect(bar).toHaveCount(0);
  expect(await iframe.boundingBox()).toEqual({ x: 0, y: 0, width: 390, height: 844 });
  await expect(html).toHaveAttribute("data-top-bar", "addon");
  await expect(html).toHaveAttribute("data-safe-area", '{"top":59,"right":0,"bottom":34,"left":0}');
  expect(await html.getAttribute("data-load-id")).toBe(load);

  for (const [width, height] of [[320, 700], [1280, 800], [390, 844]]) {
    await page.setViewportSize({ width, height });
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await expect(html).toHaveAttribute("data-scheme", colorScheme);
      const frame = (await iframe.boundingBox())!;
      expect([frame.y, frame.x + frame.width, frame.height]).toEqual([0, width, height]);
      await page.screenshot({ path: testInfo.outputPath(`addon-fullscreen-${width}-${colorScheme}.png`) });
    }
  }

  await addon.getByRole("button", { name: "Host menu" }).click();
  const close = page.getByRole("button", { name: "メニューを閉じる" });
  await expect(close).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(close).toBeHidden();

  // PC ではドロワーが見えないので、メニューの合図は左の一覧を畳む／開く。全画面は、押した操作の中でだけ使える。
  await page.setViewportSize({ width: 1280, height: 800 });
  const wide = (await iframe.boundingBox())!.width;
  await addon.getByRole("button", { name: "Host menu" }).click();
  await expect.poll(async () => (await iframe.boundingBox())!.width).not.toBe(wide);
  await addon.getByRole("button", { name: "Host menu" }).click();
  await expect.poll(async () => (await iframe.boundingBox())!.width).toBe(wide);
  expect(await html.evaluate(() => document.fullscreenEnabled)).toBe(true);
  await page.setViewportSize({ width: 390, height: 844 });

  // 殻が言うことのある間は、その行が時計の余白を持つ。
  await addon.getByRole("button", { name: "Toggle unsaved" }).click();
  await expect(page.getByText("処理中", { exact: true })).toBeVisible();
  expect((await page.getByText("処理中", { exact: true }).boundingBox())!.y).toBeGreaterThanOrEqual(59);
  await expect(html).toHaveAttribute("data-safe-area", '{"top":0,"right":0,"bottom":34,"left":0}');
  await addon.getByRole("button", { name: "Toggle unsaved" }).click();

  await addon.getByRole("button", { name: "Return top bar" }).click();
  await expect(bar).toBeVisible();
  await expect(html).toHaveAttribute("data-safe-area", '{"top":0,"right":0,"bottom":0,"left":0}');

  await addon.getByRole("button", { name: "Own top bar" }).click();
  await expect(bar).toHaveCount(0);
  await addon.getByRole("button", { name: "Host menu" }).click();
  await page.getByRole("dialog").getByRole("link", { name: /ホーム|Home/ }).first().click();
  await expect(page).not.toHaveURL(/fake-addon/);
  await expect(bar).toBeVisible();
});
