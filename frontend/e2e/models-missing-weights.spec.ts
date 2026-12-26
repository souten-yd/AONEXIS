import { expect, test, type Page } from "@playwright/test";

/** Models 画面: 重みのファイルが無い登録（weights_missing）の表示。
 * 目的: 重みが消えた登録に「重みが無い」と理由を出し、ロードの代わりに「登録を消す」を出すこと。
 * ディスクが見えないだけのときは「ディスクが見えない」と出し、消す入口は出さないこと。重みのあるものは今までどおり。
 * 320px で横にはみ出さないこと。
 * 根拠: 2026-12-20 qwen3.8-27b-radiance の重みを整理で消したあと、読み込みに失敗して通知が出た。 */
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

const row = (id: string, extra: Record<string, unknown>) => ({
  id, name: id, size_bytes: 0, loaded: false, details: { runtime: "radiance", quantization: "RAD", ...extra },
});

for (const width of [320, 1280]) {
  test(`重みが無い登録の表示 (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    // 入っていないエンジンには一覧を聞かないので、Radiance が入っている PC に見せる（2026-12-23 から）
    await page.route("**/api/v1/models/runtime-environment", (route) => route.fulfill({ json: {
      platform: "linux", gpu: "e2e", runtimes: [{ id: "radiance", runtime: "radiance", label: "Radiance", installed: true, available: true }],
      policy: { selected_runtime: "radiance", selected_backend: "", coexistence: "exclusive", idle_unload_enabled: false, idle_unload_minutes: 30, max_loaded_models: 1, assistant_name: "Assistant" },
    } }));
    await page.route("**/api/v1/models/providers/radiance/models", (route) => route.fulfill({ json: [
      row("qwen3.8-27b-radiance", { weights_missing: true, weights_state: "missing",
        weights_reason: "重みのファイルがありません。登録を消すか、ファイルを戻してください" }),
      row("away-disk", { weights_missing: true, weights_state: "unreachable",
        weights_reason: "重みの保存先のディスクが見えません。ディスクをつなぎ直してください（登録は消していません）" }),
      row("fine-model", {}),
    ] }));
    await login(page);
    await page.goto("/models");
    const badges = page.locator("[data-weights-missing-badge]");
    await expect(badges).toHaveCount(2);
    await expect(badges.nth(0)).toHaveText("重みが無い");
    await expect(badges.nth(1)).toHaveText("ディスクが見えない");
    await expect(page.locator("[data-weights-missing-reason]").first()).toContainText("重みのファイルがありません");
    // 消す入口は「消えた」ものだけ。ディスクが見えないものには出さない
    await expect(page.locator("[data-weights-missing-delete]")).toHaveCount(1);
    // 重みのあるものは今までどおりロードできる
    await expect(page.getByRole("button", { name: "ロード", exact: true })).toHaveCount(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
    await page.screenshot({ path: `test-results/models-missing-weights-${width}.png` });
    await page.locator("[data-weights-missing-delete]").click();
    await expect(page.getByText("「qwen3.8-27b-radiance」を削除しますか？")).toBeVisible();
  });
}
