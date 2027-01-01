// 目的: 設定 → 自動の予定で毎日の自動更新のオン・時刻を保存でき、オプション機能の面の「今すぐすべて更新」で
//       一括更新の Job が始まり、終わると前回の結果（更新・失敗）が出ること。320px でも横にはみ出さないこと。
// 根拠: 2026-11-20 利用者「オプション機能を 1 日 1 回ぐらい時間を決めて自動でバージョンアップ。ボタンと時間設定を」。
//       API は模擬する（実際の更新は走らせない）。
//       止まっては困る常駐（非公開の目録の印 keep_running）の札には、自動では更新しない理由が 1 行出て、「更新」は押せること。
//       印の無い札には出ないこと（2027-01-01 利用者の依頼。更新で止まる時を人が選ぶ）。
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

for (const width of [320, 1280]) {
  test(`feature auto update settings and run now (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    let settings = { enabled: false, time: "04:00", running: false, last: {} as Record<string, unknown> };
    const saved: unknown[] = [];
    let jobPolls = 0;
    await page.route(/\/api\/v1\/features\/auto-update$/, async (route) => {
      if (route.request().method() === "PUT") {
        const patch = route.request().postDataJSON();
        saved.push(patch);
        settings = { ...settings, ...patch };
      }
      await route.fulfill({ json: settings });
    });
    await page.route(/\/api\/v1\/features\/auto-update\/run-jobs$/, (route) => route.fulfill({ status: 201, json: { job_id: "bulk1" } }));
    await page.route(/\/api\/v1\/jobs\/bulk1$/, (route) => {
      jobPolls += 1;
      if (jobPolls < 2) return route.fulfill({ json: { status: "running", error: "", progress: { status: "OpenCode を確認・更新中" } } });
      settings = { ...settings, last: { finished_at: Date.now() / 1000, trigger: "manual", results: [
        { id: "opencode-v2", name: "OpenCode", before: "1.0", after: "1.1", status: "updated", message: "" },
        { id: "strata", name: "Strata", before: "v1", after: "v1", status: "failed", message: "モデルが稼働中" },
      ] } };
      return route.fulfill({ json: { status: "succeeded", error: "" } });
    });
    await page.goto("/settings/schedule");
    let panel = page.locator("[data-feature-auto-update]");
    await expect(panel).toBeVisible();
    await panel.getByLabel("オプション機能を毎日自動で更新する").click();
    await expect(panel.getByLabel("オプション機能を毎日自動で更新する")).toBeChecked();
    await expect.poll(() => saved).toEqual([{ enabled: true }]);
    await panel.getByLabel("自動更新の時刻").fill("03:30");
    await panel.getByLabel("自動更新の時刻").blur();
    await expect.poll(() => saved).toEqual([{ enabled: true }, { time: "03:30" }]);
    await page.goto("/settings/features");
    panel = page.locator("[data-feature-auto-update]");
    await expect(panel.getByTestId("feature-update-summary")).toContainText("03:30 から");
    await panel.getByRole("button", { name: "今すぐすべて更新" }).click();
    await expect(panel.locator("[data-auto-update-last]")).toContainText("OpenCode 1.0 → 1.1", { timeout: 15_000 });
    await expect(panel.locator("[data-auto-update-last]")).toContainText("失敗 Strata（モデルが稼働中）");
    await expect(panel.getByRole("button", { name: "今すぐすべて更新" })).toBeEnabled();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/feature-auto-update-${width}.png` });
  });
}

const resident = {
  id: "sample-resident", name: "Sample Resident", summary: "見本の常駐", kind: "release-bundle", category: "addon", route_gated: true, parent: "",
  requires: "", preview: false, requires_installed: true, available: true, installed: true, managed: true, enabled: true,
  requested_enabled: true, version: "1.2.3", health: "healthy", error: "", executable: "", pinned: "",
};

for (const width of [320, 1280]) {
  test(`a resident that must keep running says why it is not updated automatically (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    await page.route(/\/api\/v1\/features$/, (route) => route.fulfill({ json: [
      { ...resident, keep_running: true }, { ...resident, id: "sample-plain", name: "Sample Plain" },
    ] }));
    await page.goto("/settings/features");
    const kept = page.locator("#feature-sample-resident");
    await kept.getByText("詳細と操作").click();
    await expect(kept.locator("[data-feature-keep-running]")).toContainText("毎日の自動更新では更新しません");
    await expect(kept.getByRole("button", { name: "更新", exact: true })).toBeEnabled();
    const plain = page.locator("#feature-sample-plain");
    await plain.getByText("詳細と操作").click();
    await expect(plain.getByRole("button", { name: "更新", exact: true })).toBeEnabled();
    await expect(plain.locator("[data-feature-keep-running]")).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await kept.scrollIntoViewIfNeeded();
      await page.screenshot({ path: `test-results/feature-keep-running-${width}-${colorScheme}.png` });
    }
  });
}
