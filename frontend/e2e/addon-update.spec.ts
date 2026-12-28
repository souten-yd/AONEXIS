/**
 * 目的: 設定の「オプション機能」から、導入済みの機能を更新できる。
 * 評価: 新しい版があれば札の前に「更新する」、無ければ「詳細と操作」の中に「更新」が出る。押すと更新中の表示のあと、
 *       版の変わり方（v1 から v2・すでに最新・失敗の理由）が知らせに出る。320px と 1280px で画面幅に収まる。
 *       外部からは取得しない（一覧・更新の作業・その進みは見本の返事）。
 * 対象: feature:addons, feature:features-registry
 * 根拠: 前の試験は、無くした OpenCode v1 の札（#feature-opencode）を探し、npm から実際に取得していた（2026-12-26 に作り直し）。
 */
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const feature = {
  id: "opencode-v2", name: "OpenCode v2", summary: "見本", kind: "npm", category: "opencode", route_gated: true, parent: "", requires: "",
  preview: false, requires_installed: true, available: true, installed: true, managed: true, enabled: true, requested_enabled: true,
  version: "2.0.0", health: "ok", error: "", executable: "", pinned: "",
};

async function mock(page: Page, latest: string, end: Record<string, unknown>) {
  const asked: string[] = [];
  let looks = 0;
  await page.route(/\/api\/v1\/features$/, (route) => route.fulfill({ json: [feature] }));
  await page.route(/\/api\/v1\/features\/opencode-v2\/release-status$/, (route) => route.fulfill({ json: {
    id: "opencode-v2", current: "2.0.0", latest, update_available: latest !== "2.0.0", error: "", note: "",
  } }));
  await page.route(/\/api\/v1\/features\/opencode-v2\/update-jobs$/, (route) => { asked.push(route.request().method()); return route.fulfill({ json: { job_id: "job-u" } }); });
  await page.route(/\/api\/v1\/jobs\/job-u$/, (route) => {
    looks += 1;
    return route.fulfill({ json: looks < 2 ? { id: "job-u", status: "running", error: "", progress: { status: "取得しています" } } : { id: "job-u", error: "", ...end } });
  });
  return asked;
}

for (const width of [320, 1280]) {
  test(`オプション機能: 新しい版があれば札から更新できる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 800 });
    await presetExpert(page, false);
    await establishSession(page, context);
    const asked = await mock(page, "2.1.0", { status: "succeeded", result: { previous_version: "v2.0.0", version: "v2.1.0" } });
    await page.goto("/settings/features");
    const card = page.locator("#feature-opencode-v2");
    await card.getByRole("button", { name: "更新する", exact: true }).click();
    await expect(card.getByText("取得しています — サーバー側で実行中")).toBeVisible();
    await expect(card.getByRole("button", { name: "更新中…" })).toBeDisabled();      // 二度押しできない
    await expect(page.getByText("v2.0.0 から v2.1.0 へ更新しました")).toBeVisible();
    expect(asked).toEqual(["POST"]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  });
}

test("オプション機能: 新しい版が無くても手で確かめられ、失敗は理由が出る", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 800 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await mock(page, "2.0.0", { status: "succeeded", result: { previous_version: "2.0.0", version: "2.0.0" } });
  await page.goto("/settings/features");
  const card = page.locator("#feature-opencode-v2");
  await expect(card.getByRole("button", { name: "更新する", exact: true })).toHaveCount(0);
  await card.getByText("詳細と操作").click();
  await card.getByRole("button", { name: "更新", exact: true }).click();
  await expect(page.getByText("すでに最新版です（v2.0.0）")).toBeVisible();

  await page.unrouteAll({ behavior: "ignoreErrors" });
  await mock(page, "2.0.0", { status: "failed", error: "取得できませんでした（見本）" });
  await page.reload();
  await card.getByText("詳細と操作").click();
  await card.getByRole("button", { name: "更新", exact: true }).click();
  await expect(page.getByText("取得できませんでした（見本）")).toBeVisible();
});
