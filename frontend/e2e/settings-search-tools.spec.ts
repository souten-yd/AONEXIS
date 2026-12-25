import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** 機能と拡張の「検索と収集」: Web 本文抽出（resiliparse）の導入ボタン、取得先の設定（特許庁 API を含む）への入口、
 *  分類ごとの「まとめて導入」。導入・まとめて導入は PyPI / npm から取得するので、ここでは押さない（見える・押せることまで）。
 *  根拠: 2026-11-21 利用者「必要なコードやプラグインは、機能と拡張に導入ボタンと更新ボタンを付けて、個別管理・一括導入・更新」
 *  「特許庁などからデータをダウンロードする API の設定はどこ？見当たらない」。 */
for (const width of [1280, 320]) {
  test(`機能と拡張: 検索と収集（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.goto("/settings/features");
    await expect(page.getByRole("heading", { name: /検索と収集/ })).toBeVisible();
    const card = page.locator("#feature-web-extract");
    await expect(card.getByText("Web 本文抽出（resiliparse）")).toBeVisible();
    await expect(card.getByRole("button", { name: "導入", exact: true })).toBeEnabled();
    // 検索の部品にチェックを付けて、選んだものだけまとめて導入できる（押すと PyPI から取るので押さない）
    for (const name of ["robots.txt 解析（Protego）", "Web 本文抽出（resiliparse）"]) {
      await expect(page.getByLabel(`${name} を選ぶ`)).toBeVisible();
    }
    // ブラウザはこの PC の Chrome を使う（別に入れない。チェックも導入ボタンも無い）
    await expect(page.locator("#feature-web-browser").getByText("Web 収集のブラウザ（この PC の Chrome）")).toBeVisible();
    await expect(page.locator("#feature-web-browser").getByRole("button", { name: "導入", exact: true })).toHaveCount(0);
    await expect(page.locator("#feature-searxng").getByText("SearXNG（Web 検索エンジン）")).toBeVisible();
    const installPicked = page.getByRole("button", { name: /選んだものを導入（\d+）/ });
    const searchInstall = page.getByRole("button", { name: "選んだものを導入（0）" });
    await expect(searchInstall.first()).toBeDisabled();
    await page.getByLabel("Web 本文抽出（resiliparse） を選ぶ").check();
    await page.getByLabel("robots.txt 解析（Protego） を選ぶ").check();
    await expect(page.getByRole("button", { name: "選んだものを導入（2）" })).toBeEnabled();
    await expect(installPicked.first()).toBeVisible();

    await expect(page.getByRole("link", { name: "API キーへ" })).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/settings-search-tools-${width}.png` });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
}
