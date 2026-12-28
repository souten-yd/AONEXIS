/**
 * 目的: この画面の外で動かし、登録だけしてある Add-on に「導入」を出さず、管理する場所（拡張機能）へ案内する。
 * 評価: 札が「利用中」になり、導入・無効化・アンインストールのボタンが無い。「拡張機能で管理」でその Add-on の面へ移る。
 *       つながらないときは「要対応」と理由、無効のときは「切」が出る。320px と 1280px で画面幅に収まる。
 *       一覧は見本の返事（本物の Add-on には触らない）。
 * 対象: feature:addons, feature:features-registry, file:frontend/src/pages/Settings.tsx
 * 根拠: 2026-12-27 利用者「導入されているはずなのに、ボタン出てるよ」。
 */
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const feature = {
  id: "sample-deck", name: "Sample Deck", summary: "見本のアプリ", kind: "release-bundle", category: "addon", route_gated: true, parent: "",
  requires: "", preview: false, requires_installed: true, available: true, installed: true, managed: false, enabled: true,
  requested_enabled: true, version: "1.2.3", health: "healthy", error: "", executable: "", pinned: "", outside: "sample-deck",
};

async function open(page: Page, change: Partial<typeof feature> = {}) {
  await page.route(/\/api\/v1\/features$/, (route) => route.fulfill({ json: [{ ...feature, ...change }] }));
  await page.goto("/settings/features");
  return page.locator("#feature-sample-deck");
}

test.beforeEach(async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await presetExpert(page, false);
  await establishSession(page, context);
});

for (const width of [320, 1280]) {
  test(`オプション機能: 外で動かしている Add-on は導入済みに見える（${width}px）`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    const card = await open(page);
    await expect(card.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "on");
    await expect(card.getByText("この画面の外で動かしています")).toBeVisible();
    await expect(card.getByRole("button")).toHaveCount(0);
    await expect(card.getByText("詳細と操作")).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await page.screenshot({ path: `test-results/feature-outside-${width}-${colorScheme}.png` });
    }
    await card.getByRole("link", { name: "拡張機能で管理" }).click();
    await expect(page).toHaveURL(/extension=sample-deck/);
    await expect(page.getByRole("button", { name: "manifest登録" })).toBeVisible();
  });
}

test("オプション機能: 外で動かしている Add-on の不調と無効が分かる", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const down = await open(page, { enabled: false, health: "error", error: "サービスに接続できません" });
  await expect(down.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "attention");
  await expect(down.getByText("サービスに接続できません")).toBeVisible();
  await expect(down.getByRole("button")).toHaveCount(0);
  await page.unrouteAll();
  const off = await open(page, { enabled: false, requested_enabled: false });
  await expect(off.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "off");
  await expect(off.getByRole("button")).toHaveCount(0);
});
