import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

/** 設定「守りと費用」の「資料の区分」（資料のカテゴリごとに、公開・守る資料・自分の案件・AI 利用不可を選ぶ）の受け入れ E2E。
 *
 *  目的:
 *   - ふだん（エキスパート切）は、カテゴリの行ごとに区分を選ぶ・件数が出る・保存と既定へ戻すだけ。条件・順番・行の追加は出ない。
 *   - 区分を変えて保存すると表が変わり（再読み込みしても残る）、既定へ戻せる。
 *   - AI 利用不可（ライセンスで AI 利用が禁じられた資料）を別の区分へ緩める保存は、理由と確認が出て、確認するまで保存されない。
 *   - エキスパートでは条件・順番・行の追加が出る。320px・1280px ではみ出さない。
 *  評価: 検証用インスタンスの実 API（GET/PUT/DELETE /knowledge/access-rules）を通して、画面の表示・確認・保存を確かめる。
 *  対象: route:/settings, api:GET /knowledge/access-rules, api:PUT /knowledge/access-rules, api:DELETE /knowledge/access-rules,
 *        file:frontend/src/features/settings/AccessCategories.tsx, file:frontend/src/features/settings/GuardSettings.tsx
 *  根拠: 2026-12-20 利用者「公開、非公開の判定をカテゴリごとに設定で変更できるように」。決まりは AGENTS.md「UI ルール」。
 *  検証用インスタンスの架空のデータだけを使う。SETTINGS_SHOT_DIR があれば写しを残す。 */

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const shotDir = process.env.SETTINGS_SHOT_DIR ?? "";
async function shot(page: Page, name: string) {
  if (!shotDir) return;
  mkdirSync(shotDir, { recursive: true });
  await page.screenshot({ path: `${shotDir}/${name}.png`, fullPage: true });
}

async function shotEl(page: Page, selector: string, name: string) {
  if (!shotDir) return;
  mkdirSync(shotDir, { recursive: true });
  await page.locator(selector).first().scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${shotDir}/${name}.png` });        // 内側がスクロールする画面なので、要素を見える所へ出して表示のまま撮る
}

for (const width of [1280, 320]) {
  test(`資料の区分: 選んで保存・確認・既定へ戻す（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width >= 1000 ? 900 : 800 });
    await presetExpert(page, false);
    await establishSession(page, context);
    await page.goto("/settings/guard");
    const card = page.getByTestId("guard-categories");
    await card.scrollIntoViewIfNeeded();
    await expect(card.getByRole("heading", { name: /資料の区分/ })).toBeVisible();
    const rows = card.locator("[data-category-row]");
    await expect(rows).toHaveCount(20);
    await expect(rows.nth(0)).toContainText("ライセンスで AI 利用が禁じられた資料");       // ライセンスで禁止は一番上
    await expect(card.locator("[data-category-row='news']")).toContainText("ニュース");
    await expect(card.locator("[data-category-row='news'] [data-category-count]")).toContainText("件が当てはまります");   // 件数 0 の行も出る
    await expect(card.getByTestId("categories-legend")).toContainText("人が画面で読むだけ");     // 区分の説明は凡例に 1 回
    expect(await rows.nth(0).getByRole("combobox").locator("option").allTextContents()).toEqual(["公開", "守る資料", "自分の案件", "AI 利用不可"]);
    await expect(rows.nth(0).locator("[data-category-count]")).toContainText("件が当てはまります");
    await expect(card.locator("[data-category-when]")).toHaveCount(0);        // 条件はエキスパートだけ
    await expect(card.getByTestId("categories-add")).toHaveCount(0);
    await expect(card.getByTestId("categories-save")).toBeDisabled();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `${width}-1-ふだん`);

    // 買った本の行を「自分の案件」へ → 保存 → 再読み込みしても残る
    const books = card.locator("[data-category-row='books-local-only']");
    await books.getByRole("combobox").selectOption("patent_idea");
    await expect(books.locator("[data-category-badge]")).toHaveText("自分の案件");
    await card.getByTestId("categories-save").click();
    await expect(card.getByTestId("categories-reset")).toBeVisible();
    await page.reload();
    await expect(page.getByTestId("guard-categories").locator("[data-category-row='books-local-only'] [data-category-badge]")).toHaveText("自分の案件");
    await shot(page, `${width}-2-保存後`);

    // AI 利用不可を緩める → 確認が出る（確認するまで保存されない）
    const again = page.getByTestId("guard-categories");
    await again.locator("[data-category-row]").nth(0).getByRole("combobox").selectOption("protected");
    await again.getByTestId("categories-save").click();
    const confirm = again.getByTestId("categories-confirm");
    await expect(confirm).toBeVisible();
    await expect(confirm).toContainText("守る資料・AI 利用不可の扱いを緩める変更です");
    await expect(confirm).toContainText("が「守る資料」に当たるようになります");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `${width}-3-確認`);
    await confirm.getByRole("button", { name: "やめる" }).click();
    await expect(confirm).toHaveCount(0);
    await page.reload();
    await expect(page.getByTestId("guard-categories").locator("[data-category-row]").nth(0).locator("[data-category-badge]")).toHaveText("AI 利用不可");

    // 既定へ戻す
    await page.getByTestId("guard-categories").getByTestId("categories-reset").click();
    await expect(page.getByTestId("guard-categories").locator("[data-category-row='books-local-only'] [data-category-badge]")).toHaveText("守る資料");
    await expect(page.getByTestId("guard-categories").getByTestId("categories-reset")).toHaveCount(0);
  });
}

test("資料の区分: エキスパートでは条件・順番・行の追加が出て、足した行を保存できる", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 1000 });
  await presetExpert(page, true);
  await establishSession(page, context);
  await page.goto("/settings/guard");
  const card = page.getByTestId("guard-categories");
  await card.scrollIntoViewIfNeeded();
  await expect(card.locator("[data-category-when]").nth(0)).toContainText("AI 利用が不可");
  await expect(card.locator("[data-category-when]").last()).toContainText("どれにも当たらない資料すべて");
  await card.getByLabel("条件の事実").selectOption("shard");
  await card.getByLabel("条件の値").selectOption("news");
  await card.getByLabel("区分", { exact: true }).selectOption("public");
  await card.getByTestId("categories-add-button").click();
  const rows = card.locator("[data-category-row]");
  await expect(rows).toHaveCount(21);
  await expect(rows.nth(19)).toContainText("分野がニュース");        // 最後の「どれにも当たらない」行の前に入る
  await shot(page, "1280-4-エキスパート");
  await card.getByTestId("categories-save").click();
  await expect(card.getByTestId("categories-reset")).toBeVisible();
  await card.getByTestId("categories-reset").click();
  await expect(card.locator("[data-category-row]")).toHaveCount(20);
});

for (const width of [1280, 320]) {
  test(`資料の区分: 行を開いて取得の処理と保護の方針を変える・カスタムの印・行ごとに既定へ戻す・緩める変更は確認（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width >= 1000 ? 900 : 800 });
    await presetExpert(page, false);
    await establishSession(page, context);
    await page.goto("/settings/guard");
    const card = page.getByTestId("guard-categories");
    await card.scrollIntoViewIfNeeded();
    const row = card.locator("[data-category-row='general-public']");
    await expect(row.locator("[data-category-custom]")).toHaveCount(0);
    await card.getByTestId("category-open-general-public").click();
    const detail = card.getByTestId("category-detail-general-public");
    await expect(detail).toBeVisible();
    await expect(detail.locator("[data-processing]")).toHaveCount(6);
    await expect(detail.locator("[data-protection]")).toHaveCount(6);
    await expect(detail.locator("[data-processing='noesis_sync'] select")).toHaveValue("auto");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shotEl(page, "[data-testid='category-detail-general-public'] [data-processing='fts']", `${width}-5-詳細-取得の処理`);
    await shotEl(page, "[data-testid='category-detail-general-public'] [data-protection='noesis_query']", `${width}-5-詳細-保護の方針`);

    // 取得の処理を 1 つ切る → 雛形から変更の印・カスタム → 保存（緩めないので確認なし）→ 再読み込みで残る
    await detail.locator("[data-processing='embed'] input").uncheck();
    await expect(detail.locator("[data-processing='embed'] [data-changed]")).toBeVisible();
    await expect(row.locator("[data-category-custom]")).toBeVisible();
    await card.getByTestId("categories-save").click();
    await expect(card.getByTestId("categories-reset")).toBeVisible();
    await page.reload();
    const again = page.getByTestId("guard-categories");
    await again.getByTestId("category-open-general-public").click();
    await expect(again.getByTestId("category-detail-general-public").locator("[data-processing='embed'] input")).not.toBeChecked();
    await expect(again.locator("[data-category-row='general-public'] [data-category-custom]")).toBeVisible();

    // 行ごとに既定へ戻す → カスタムが消える（保存まで効かない）
    await again.getByTestId("category-reset-general-public").click();
    await expect(again.locator("[data-category-row='general-public'] [data-category-custom]")).toHaveCount(0);
    await again.getByTestId("categories-save").click();

    // 守る資料を外部のモデルへ出す上書きは、理由を見せて確認する
    await again.getByTestId("category-open-books-local-only").click();
    const books = again.getByTestId("category-detail-books-local-only");
    await books.locator("[data-protection='llm_context'] [data-tier='external'] select").selectOption("allow");
    await again.getByTestId("categories-save").click();
    const confirm = again.getByTestId("categories-confirm");
    await expect(confirm).toBeVisible();
    await expect(confirm).toContainText("外部");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shotEl(page, "[data-testid='categories-confirm']", `${width}-6-緩める確認`);
    await confirm.getByRole("button", { name: "やめる" }).click();
    // 全部を既定へ戻す
    await page.reload();
    const reset = page.getByTestId("guard-categories").getByTestId("categories-reset");
    if (await reset.count()) await reset.click();
    await expect(page.getByTestId("guard-categories").locator("[data-category-custom]")).toHaveCount(0);
  });
}
