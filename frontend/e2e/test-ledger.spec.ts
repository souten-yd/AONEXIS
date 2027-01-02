// 目的: 診断の「試験（台帳）」欄が台帳の新しい失敗・期限切れの隔離・3 日動かない失敗を出し、失敗を押すとログの本文が出ること。
//       ホームの要対応へ同じ失敗が出て、設定 → 表示と操作の「試験の失敗をホームに出す」を切ると消え、入にすると戻ること。
// 根拠: 2026-12-01 テスト管理ハーネス T2。失敗を放置させない（docs/design-test-harness.md 2.3）。
// 見本の台帳は ./deck.sh e2e が spec 名に test-ledger を含むときだけ入れる（devdata.seed_test_ledger）。
import { expect, test, type Page } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;
const shots = process.env.CONTROL_DECK_E2E_SHOTS;

async function login(page: Page) {
  await page.goto("/");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page.getByLabel("ユーザー名")).toBeHidden();
}

for (const width of [1280, 320]) {
  test(`diagnostics test ledger and home notices follow the setting (${width}px)`, async ({ page }) => {
    test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height: 900 });
    await login(page);
    // 診断: 既定（エキスパート切）で要対応の 3 群が見え、揺れの上位はエキスパートで出る
    await page.goto("/diagnostics");
    const ledger = page.getByTestId("test-ledger");
    await expect(ledger).toBeVisible({ timeout: 60_000 });
    await expect(ledger.getByTestId("test-new")).toContainText("見本: この変更で新しく落ちた");
    await expect(ledger.getByTestId("test-expired")).toBeVisible();
    await expect(ledger.getByTestId("test-stalled")).toBeVisible();
    await expect(ledger.getByTestId("test-flaky")).toHaveCount(0);
    await ledger.getByTestId("test-new").getByRole("button").first().click();
    await ledger.getByRole("button", { name: /tail（本文を見る）/ }).click();
    await expect(ledger.getByTestId("test-artifact-text")).toContainText("見本のログ");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.reload();
    await expect(page.getByTestId("test-ledger").getByTestId("test-flaky")).toBeVisible();
    await page.evaluate(() => localStorage.removeItem("control-deck:commander-expert"));
    if (shots) await page.screenshot({ path: `${shots}/test-ledger-${width}.png`, fullPage: true });
    // ホーム: 試験の行が要対応に出る（2 件以上は、見出しのボタンで一覧が開く）
    await page.goto("/");
    await expect(page.getByTestId("home-status-head")).toHaveText(/件が待っています/, { timeout: 30_000 });
    await page.getByTestId("home-status-btn").click();
    const attention = page.getByTestId("home-attention");
    await expect(attention).toContainText("試験: この変更で新しく落ちた 1 件", { timeout: 30_000 });
    await expect(attention).toContainText("試験: 期限切れの隔離 1 件");
    // 設定で切ると消え、入にすると戻る
    await page.goto("/settings/appearance");
    const sw = page.getByTestId("home-test-failures-switch");
    await expect(sw).toBeChecked();
    await sw.click();
    await expect(sw).not.toBeChecked();
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));      // 一覧をいつも出して確かめる
    await page.goto("/");
    await expect(page.getByTestId("home-status-head")).not.toHaveText("読み込み中", { timeout: 30_000 });
    await expect(page.getByTestId("new-home")).not.toContainText("試験:", { timeout: 30_000 });
    await expect(page.getByTestId("home-notice")).toHaveCount(0);
    await page.goto("/settings/appearance");
    await page.getByTestId("home-test-failures-switch").click();
    await page.goto("/");
    await expect(page.getByTestId("home-attention")).toContainText("試験: この変更で新しく落ちた", { timeout: 30_000 });
    await page.evaluate(() => localStorage.removeItem("control-deck:commander-expert"));
    if (shots) await page.screenshot({ path: `${shots}/test-ledger-home-${width}.png`, fullPage: true });
  });
}
