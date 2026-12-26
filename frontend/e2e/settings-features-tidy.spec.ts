import { expect, test } from "@playwright/test";
import { establishSession, hasSession, serverIsMac } from "./support/session";
import { presetExpert } from "./support/expert";

/** 設定「機能と拡張」の整理（3 つの面・絞り込み・前の URL・検索）。
 *
 *  目的: 機能と拡張が「オプション機能／拡張機能／スキル」の 3 つの面に分かれ（この PC の動きは 2026-12-26 に「静かさと電力」の「サーバーモードと画面」へ）、
 *        前の URL（?tab=skills・?tab=extensions・#feature-<id>）と設定の検索から、移した項目へ行けること。
 *        オプション機能の一覧は、状態と分類の札で絞れ、札に状態が言葉で出ること。
 *  評価: 面の並び・面ごとの中身・前の URL の行き先・絞り込み後に残る分類の見出し・検索結果の場所の表示。
 *        320px で横にはみ出さないこと。
 *  対象: route:/settings, file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/registry.ts
 *  根拠: 2026-12-20 利用者「設定の機能と拡張画面のオプション機能が散乱してきたので、整理して。別のタブを作ってもいい」。 */
test.beforeEach(async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await presetExpert(page, false);
  await establishSession(page, context);
});

for (const width of [1280, 320]) {
  test(`機能と拡張: 3 つの面と前の URL（${width}px）`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await page.goto("/settings/features");
    const faces = page.locator("[data-settings-faces]");
    await expect(faces.getByRole("link")).toHaveText(["オプション機能", "拡張機能", "スキル"]);
    await expect(page.getByRole("heading", { name: "オプション機能" })).toHaveCount(1);
    // サーバーモードなどは「静かさと電力」の面。前の URL はそこへ着く
    await expect(page.locator("[data-server-mode]")).toHaveCount(0);
    await page.goto("/settings/machine");
    await expect(page.locator("[data-server-mode]")).toBeVisible();
    await expect(page.getByRole("heading", { name: /^画面表示/ })).toBeVisible();
    await expect(page.getByRole("heading", { name: "リモートデスクトップ" })).toBeVisible();
    // Mac はこの分類の面が 1 つだけなので、面の切り替えは出ない
    if (await serverIsMac(page)) await expect(faces).toHaveCount(0);
    else await expect(faces.getByRole("link", { name: "サーバーモードと画面" })).toHaveAttribute("aria-current", "page");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    // 前の URL は新しい面を開く
    await page.goto("/settings/features?tab=skills");
    await expect(faces.getByRole("link", { name: "スキル" })).toHaveAttribute("aria-current", "page");
    await page.goto("/settings/features?tab=extensions");
    await expect(faces.getByRole("link", { name: "拡張機能" })).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("button", { name: "manifest登録" })).toBeVisible();
    await page.goto("/settings/skills");
    await expect(faces.getByRole("link", { name: "スキル" })).toHaveAttribute("aria-current", "page");
  });
}

test("機能と拡張: 状態と分類で絞る・札に状態が出る・絞り込み中でも #feature-<id> へ行ける", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/settings/features");
  const filter = page.getByTestId("feature-filter");
  await expect(page.locator("#feature-llama-cpp")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator("#feature-web-extract")).toBeVisible();
  // 札の状態は data-feature-state と言葉で出る（未導入は「導入」のボタンが示す）
  await expect(page.locator("#feature-llama-cpp [data-feature-state]")).toHaveAttribute("data-feature-state", /^(none|on|off|attention)$/);
  // 分類で絞る（URL に残る）
  await filter.locator("[data-feature-filter='runtime']").click();
  await expect(page).toHaveURL(/kind=runtime/);
  await expect(page.locator("#feature-llama-cpp")).toBeVisible();
  await expect(page.locator("#feature-web-extract")).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 3 }).filter({ hasText: "利用中" })).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  // もう一度押すと外れる
  await filter.locator("[data-feature-filter='runtime']").click();
  await expect(page.locator("#feature-web-extract")).toBeVisible();
  // 直接のリンク（?kind=…）と、絞り込みで隠れた札への #feature-<id>
  await page.goto("/settings/features?kind=addon");
  await expect(page.locator("#feature-media-forge")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator("#feature-llama-cpp")).toHaveCount(0);
  await page.goto("/settings/features?kind=addon#feature-android-sdk");
  await expect(page.locator("#feature-android-sdk")).toBeInViewport();
});

test("機能と拡張: 設定の検索で、移した項目と分類へ行ける", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/settings");
  const search = page.getByRole("searchbox", { name: "設定を検索" });
  const results = page.getByTestId("settings-search-results");
  await search.fill("サーバーモード");
  const server = results.locator("[data-search-hit]", { hasText: "サーバーモード（RAM を空ける）" });
  await expect(server.locator("[data-search-where]")).toHaveText("この PC › 静かさと電力 › サーバーモードと画面");
  await server.click();
  await expect(page).toHaveURL(/\/settings\/machine$/);
  await expect(page.locator("[data-server-mode]")).toBeVisible();

  await search.fill("スキル");
  await results.locator("[data-search-hit]", { hasText: "スキル（追加・更新）" }).click();
  await expect(page).toHaveURL(/\/settings\/skills$/);

  await search.fill("Strata");
  const runtime = results.locator("[data-search-hit]", { hasText: "LLM ランタイム" });
  await expect(runtime.locator("[data-search-where]")).toHaveText("機能と拡張 › オプション機能 › ランタイム");
  await runtime.click();
  await expect(page).toHaveURL(/\/settings\/features\?kind=runtime$/);
  await expect(page.locator("#feature-strata")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator("#feature-web-extract")).toHaveCount(0);
});
