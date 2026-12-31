import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Settings › 更新と管理 ›「開ける名前」。目的: 自分のドメインで開いて断られた人が、理由を見て、画面から直せること。
 *  評価: 本物の口で、断る → 理由の画面 → 設定に出る → 足す → 開ける → 消す、の順に確かめ、幅からはみ出さないこと。
 *  根拠: 2026-12-28 の設計「今使えている物を止める変更は、止まる場面と直し方を必ず画面に出す」。 */
const OURS = "aonexis-e2e.example.com";

for (const width of [1280, 320]) {
  test(`Settings: 開ける名前（${width}px）`, async ({ page, context, playwright, baseURL }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    const other = await playwright.request.newContext({ baseURL, extraHTTPHeaders: { Host: OURS } });        // ログインしていない、別の名前のブラウザの役
    await page.setViewportSize({ width, height: 800 });
    const refused = await other.get("/");
    expect(refused.status()).toBe(403);
    await page.setContent(await refused.text());
    await expect(page.getByRole("heading")).toHaveText(`この名前（${OURS}）では開けません。AONEXIS が知らない名前です。`);
    await page.screenshot({ path: `test-results/known-hosts-refused-${width}.png` });

    await establishSession(page, context);
    await page.goto("/settings/system");
    const card = page.getByTestId("known-hosts");
    await card.getByRole("button", { name: `${OURS} を足す` }).click();
    await expect(card.getByRole("button", { name: `${OURS} を消す` })).toBeVisible();
    await card.screenshot({ path: `test-results/known-hosts-${width}.png` });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    expect((await other.get("/")).status()).toBe(200);

    await card.getByRole("button", { name: `${OURS} を消す` }).click();
    await expect(card.getByRole("button", { name: `${OURS} を消す` })).toHaveCount(0);
    expect((await other.get("/")).status()).toBe(403);
    await card.getByRole("textbox", { name: "足す名前" }).fill("192.168.1.5");                              // 番地は、足さなくても開ける
    await card.getByRole("button", { name: "足す", exact: true }).click();
    await expect(page.getByText("aonexis.example.com のような、ドメイン名を入れてください")).toBeVisible();
    await other.dispose();
  });
}
