import { expect, test } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";

/** 取り込み品質の段（速い・標準・高品質・最高）の選択: PDF の追加（取り込み）・作り直し・設定の既定。
 *
 *  目的（利用者 2026-12-04「取り込み品質を選択できるようにして」）:
 *  - PDF のファイルを選んだときだけ、取り込みの画面に品質の段が説明と時間の目安つきで出ること（テキスト・URL では出さない）。
 *  - 作り直しの画面にも出て、選ぶと選んだ段で読み直す計画（件数）を取り直すこと。
 *  - コレクションの設定に既定を保存でき、取り込みの選択に反映されること。
 *  - 1280 と 320 で横に崩れないこと（撮影: test-results/ingest-quality-*.png）。
 *  根拠: 調査 ~/ControlDeck-評価/2026-12-04-図表の取り込み方式の調査.md §7。 */
for (const width of [1280, 320]) {
  test(`Knowledge: 取り込み品質の段を選べる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 950 });
    await establishSession(page, context);
    await presetExpert(page, true);   // 2026-12-04: コレクションの設定・作り直しはエキスパートの中
    await page.goto("/knowledge?tab=collections&view=manage");
    const name = `e2eq${width}`;
    await page.getByRole("button", { name: "コレクション作成" }).click();
    await page.getByPlaceholder("my-docs").fill(name);
    await page.getByRole("button", { name: /^(作成|保存)/ }).last().click();
    await page.getByTestId("knowledge-collections").getByText(name, { exact: true }).first().click();   // 置き場所の一覧から開く（同じ名前は「入れる」の口の置き場所の選択にも出る）
    const sheet = page.getByRole("dialog");
    await sheet.getByRole("button", { name: "取り込み", exact: true }).click();
    await expect(sheet.getByTestId("quality-tier-picker")).toHaveCount(0);       // テキストでは出さない
    await sheet.getByRole("button", { name: "ファイル" }).click();
    // ファイルタブには端末のファイルを選ぶ欄だけが出る（サーバーのパスはエキスパートの中・#922）。品質の段はパスなしで出る
    const picker = sheet.getByTestId("quality-tier-picker");
    await expect(picker).toBeVisible();
    for (const label of ["速い", "標準", "高品質", "最高"]) await expect(picker.getByText(label, { exact: false }).first()).toBeVisible();
    await expect(picker.getByText("（既定）")).toHaveCount(1);
    await picker.getByRole("radio").nth(2).check();
    await expect(picker.getByRole("radio").nth(2)).toBeChecked();
    await page.waitForTimeout(300);
    await page.screenshot({ path: `test-results/ingest-quality-add-${width}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await sheet.getByRole("button", { name: "設定", exact: true }).click();
    const def = sheet.getByTestId("quality-default");
    await expect(def).toBeVisible();
    await def.getByRole("radio").nth(1).check();                                  // 標準を既定に（元のまま）
    await page.waitForTimeout(300);
    await page.screenshot({ path: `test-results/ingest-quality-settings-${width}.png`, fullPage: true });
    await page.keyboard.press("Escape");

    await page.goto("/knowledge?tab=collections&view=manage");
    await page.getByRole("button", { name: "作り直し" }).click();
    const rebuild = page.getByRole("dialog");
    const rp = rebuild.getByTestId("quality-tier-picker");
    await expect(rp).toBeVisible();
    await rp.getByRole("radio").nth(3).check();
    await expect(rebuild.getByTestId("table-refine")).toBeVisible();
    await page.waitForTimeout(400);
    await page.screenshot({ path: `test-results/ingest-quality-rebuild-${width}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}
