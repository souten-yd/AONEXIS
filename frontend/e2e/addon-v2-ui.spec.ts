/**
 * 目的: Add-on v2 の寄与（画面・クイック操作・状態）が、ホストの再読み込み無しに設定やドロワーへ現れる
 *       。
 * 評価: 設定の機能に Add-on の行と許可の確認が出る。ドロワーに画面、アカウントと操作にクイック操作が出る
 *       。無効化・状態の変化が再読み込み無しで反映される。
 * 対象: feature:addons, feature:settings
 */
import { expect, test, type Page } from "@playwright/test";
import { fakeAddonManifestText, fakeAddonRunning, fakeAddonUrl } from "./support/fakeAddon";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

async function deleteFakeAddon(page: Page) {
  await page.evaluate(async () => {
    await fetch("/api/v1/addons/fake-addon", {
      method: "DELETE",
      credentials: "same-origin",
      headers: { "X-Requested-With": "ControlDeck" },
    });
  });
}

test.afterEach(async ({ page, request }) => {
  await request.post(`${fakeAddonUrl}/test/health`, {
    data: { status: "healthy", video_available: true },
  }).catch(() => undefined);
  await deleteFakeAddon(page).catch(() => undefined);
});

test("renders v2 contributions and state without a host reload", async ({ page, request }) => {
  test.setTimeout(90_000);
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  test.skip(!(await fakeAddonRunning(request)), "the fake add-on service must be running (CONTROL_DECK_E2E_FAKE_ADDON_URL, default port 9130)");

  const manifest = await fakeAddonManifestText();
  await login(page);
  await deleteFakeAddon(page);
  await page.goto("/settings/features");
  await page.locator("[data-settings-faces]").getByRole("link", { name: "拡張機能" }).click();   // 2026-12-20: 拡張機能は面（/settings/extensions）になった

  await page.getByRole("button", { name: "manifest登録" }).click();
  await page.getByLabel("Extension manifest JSON").fill(manifest);
  await page.getByRole("button", { name: "検証して登録" }).click();
  const extensionsSection = page.getByRole("heading", { name: "拡張機能", exact: true })
    .locator("xpath=ancestor::section[1]");
  const extensionRow = extensionsSection.locator("div.rounded-xl.border")
    .filter({ hasText: "Control Deck Fake Add-on" }).first();
  await expect(extensionRow).toBeVisible();
  await extensionRow.getByRole("button", { name: "有効化" }).click();
  const permissionReview = page.getByRole("dialog", { name: "要求する権限を確認" });
  await expect(permissionReview).toContainText("files.pick");
  await permissionReview.getByRole("button", { name: "許可して有効化" }).click();
  await expect(extensionRow.getByRole("button", { name: "無効化" })).toBeVisible();

  await page.setViewportSize({ width: 320, height: 700 });
  await page.goto("/");
  // 画面の移動はドロワー、実行する操作は「アカウントと操作」。
  await page.getByRole("button", { name: "メニューを開く" }).click();
  const drawer = page.getByRole("dialog", { name: "メニュー" });
  await expect(drawer.getByRole("link", { name: /Fake Add-on/ })).toBeVisible();
  await drawer.getByRole("button", { name: "アカウントと操作" }).click();
  const quickActions = page.getByRole("dialog", { name: "アカウントと操作" });
  await expect(quickActions.getByRole("button", { name: "Quick fake generate" })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "メニューを開く" }).click();
  await drawer.getByRole("link", { name: /Fake Add-on/ }).click();
  await expect(page).toHaveURL(/\/x\/fake-addon\/workspace$/);
  await expect(page.getByRole("heading", { level: 1, name: "Control Deck Fake Add-on" })).toBeVisible();
  const mobileLayout = await page.evaluate(() => ({ viewport: innerWidth, document: document.documentElement.scrollWidth }));
  expect(mobileLayout.document).toBeLessThanOrEqual(mobileLayout.viewport);

  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/");
  const addonNavigation = page.getByRole("link", { name: /Fake Add-on/ });
  await expect(addonNavigation).toBeVisible();
  await page.keyboard.press("Control+k");
  await page.getByLabel("コマンド検索").fill("Fake generate");
  await page.getByRole("option").getByRole("button", { name: /^Fake generate/ }).click();
  // command は宣言された endpoint を実行する（5c9f75f2）。route が返らなければ画面は移らず、完了の通知だけが出る。
  await expect(page.getByText("操作を実行しました")).toBeVisible();
  await expect(page).not.toHaveURL(/\/x\/fake-addon\/generate/);

  await request.post(`${fakeAddonUrl}/test/health`, {
    data: { status: "degraded", video_available: false },
  });
  await page.goto("/settings?extension=fake-addon");
  const details = page.getByRole("dialog", { name: "Control Deck Fake Add-on" });
  await details.getByRole("button", { name: "再確認" }).click();
  await expect(details.getByText("一部機能が利用できません")).toBeVisible();
  await details.getByRole("button", { name: "閉じる" }).click();

  const degradedNavigation = page.getByRole("link", { name: /Fake Add-on.*一部機能が利用できません/ });
  await expect(degradedNavigation).toBeVisible();
  await degradedNavigation.click();
  const embedded = page.frameLocator('iframe[title="Control Deck Fake Add-on — workspace"]');
  await expect(embedded.getByText("Host Bridge ready")).toBeVisible();
  await expect(embedded.getByText(/WebSocket: .*ready/)).toBeVisible();
  await page.getByRole("button", { name: /状態詳細:/ }).click();
  const openDetails = page.getByRole("dialog", { name: "Control Deck Fake Add-on" });
  await expect(openDetails.getByText("一部機能が利用できません")).toBeVisible();
  await page.evaluate(() => { (window as Window & { addonReloadSentinel?: string }).addonReloadSentinel = "present"; });
  await openDetails.getByRole("button", { name: "無効化" }).click();
  await expect(page.getByRole("link", { name: /Fake Add-on/ })).toHaveCount(0);
  expect(await page.evaluate(() => (window as Window & { addonReloadSentinel?: string }).addonReloadSentinel)).toBe("present");
});
