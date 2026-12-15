/**
 * 目的: 設定 › アカウント › コンパニオン機器の「配布中のアプリ」に、機種ごと（StopWatch・CoreS3）の版が出て、未登録の機種も分かる。
 *       コンパニオン（StopWatch だけ）は CoreS3 の欄を出さない。古い応答（boards なし）でも StopWatch の版を出す。M5OS ELF のみは従来の版と区別する。PC 幅と 320px・ライトとダークで崩れない。
 * 評価: /companion/apps と取り込みは模擬（GitHub へは行かない）。取り込みのボタンが該当のアプリの id で呼ばれること、横にはみ出さないことを確かめる。
 * 根拠: 2026-12-06 利用者「M5CoreS3 用の ChaosWatch を ControlDeck に登録しておいて。繋げた機器に対応するアプリだけ選択できるようにして」。
 * 対象: route:companion-apps-github, file:frontend/src/features/settings/CompanionSettings.tsx, file:frontend/e2e/companion-apps.spec.ts
 */
import { expect, test, type Page } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

async function login(page: Page) {
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  await page.goto("/login");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

const fw = (version: string, size: number) => ({ version, size, sha256: "a".repeat(64), published_at: "2026-12-06T14:00:00Z" });

test("shows the app versions per board", async ({ page }) => {
  await login(page);
  const imports: string[] = [];
  await page.route("**/api/v1/companion/apps", (route) => route.fulfill({ json: { apps: [
    { id: "companion", name: "ControlDeck コンパニオン", repo: "souten-yd/ControlDeckWatchCompanion", importable: true, device: true,
      latest: fw("0.5.2", 1_400_000), boards: { stopwatch: fw("0.5.2", 1_400_000) } },
    { id: "chaoswatch", name: "ChaosWatch", repo: "souten-yd/ChaosWatch", importable: true, device: true,
      latest: fw("0.4.0", 2_100_000), boards: { stopwatch: fw("0.4.0", 2_100_000), cores3: fw("0.4.0", 2_300_000) } },
    { id: "splashbox", name: "SplashBox", repo: "souten-yd/SplashBox", importable: true, device: true,
      latest: fw("0.2.0", 2_225_456), boards: { stopwatch: fw("0.2.0", 2_225_456), cores3: null } },
    { id: "m5elf", name: "M5OS専用", repo: "souten-yd/M5Example", importable: true, device: true, latest: null,
      boards: {}, elf_boards: { cores3: fw("0.6.0", 1_584_672) } },
    { id: "oldform", name: "古い応答", repo: "x/y", importable: false, device: true, latest: fw("0.1.0", 70_000) },
    { id: "launcher", name: "ランチャー", repo: "", importable: false, device: false, latest: null, boards: {} },
  ] } }));
  await page.route("**/api/v1/companion/apps/*/import", async (route) => {
    imports.push(route.request().url().split("/apps/")[1].split("/")[0]);
    await route.fulfill({ json: { latest: fw("0.4.0", 2_100_000), boards: {} } });
  });

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/settings/companion");
  const box = page.locator("[data-watch-apps]");
  await expect(box).toBeVisible();
  await expect(box.getByRole("heading", { name: "配布中のアプリ" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "GitHub から目録に追加" })).toBeVisible();
  await expect(box.locator('[data-watch-app="chaoswatch"]')).toContainText("StopWatch 版 0.4.0");
  await expect(box.locator('[data-watch-app="chaoswatch"]')).toContainText("CoreS3 版 0.4.0");
  await expect(box.locator('[data-watch-app="splashbox"]')).toContainText("CoreS3 未登録");
  await expect(box.locator('[data-watch-app="companion"]')).not.toContainText("CoreS3");
  await expect(box.locator('[data-watch-app="m5elf"]')).toContainText("CoreS3 M5OS 0.6.0");
  await expect(box.locator('[data-watch-app="m5elf"]')).not.toContainText("StopWatch");
  await expect(box.locator('[data-watch-app="oldform"]')).toContainText("StopWatch 版 0.1.0");
  await expect(box.locator('[data-watch-app="launcher"]')).toContainText("記録のみ");

  for (const width of [1280, 320]) {
    for (const scheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height: 900 });
      await box.scrollIntoViewIfNeeded();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await box.screenshot({ path: `test-results/companion-apps-${width}-${scheme}.png` });
    }
  }
  // 取り込みは押したアプリの id で呼ぶ（通知が撮影に重ならないよう、撮った後で押す）
  await box.locator('[data-watch-app="chaoswatch"]').getByRole("button", { name: "最新を取り込む" }).click();
  await expect.poll(() => imports).toEqual(["chaoswatch"]);
});
