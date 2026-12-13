import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Knowledge: タブは「探す」と「資料」の 2 つ。規格は「資料」の規格の分類の ＋ から登録し、入手経路から保存・AI 利用の判定を見せ、
 *  購入品は番号と題名だけで登録する。「入れる」（エキスパート）の「作り直し」は、実行する前に何を何件作り直すかを見せる。
 *  根拠: 2026-11-21 利用者「規格検索の RAG」「利用者が知らなくていい情報は隠し、必要なら開けるように」、同日 R3-2（ナレッジの作り直し）。
 *    2026-12-02 利用者「さがす、知識の管理とか規格とか特許とかあるけど機能被ってるのあるんじゃないか。整理して」（4 タブ → 2 タブ・「規格」タブは資料へ）。 */
for (const width of [1280, 320]) {
  test(`Knowledge: 規格を資料の ＋ から登録して、一覧と「探す」で見つける（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.goto("/knowledge");
    // タブは 2 つだけ
    await expect(page.getByRole("button", { name: "探す", exact: true }).first()).toBeVisible();
    await expect(page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true })).toBeVisible();
    for (const gone of ["知識の横断", "資料の管理"]) await expect(page.getByRole("button", { name: gone, exact: true })).toHaveCount(0);

    // 登録は「資料 → 規格」の ＋（ライセンスの判定つき）
    await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
    const library = page.getByTestId("library");
    await expect(library.getByRole("button", { name: "規格を登録" })).toHaveCount(0);   // 特許の分類には出さない
    const kinds = library.getByRole("group", { name: "資料の種類" });
    await kinds.getByRole("button", { name: /^特許/ }).click();            // 種類のチップは複数選べる: 特許を外して規格だけにする
    await kinds.getByRole("button", { name: /^規格/ }).click();
    await library.getByRole("button", { name: "規格を登録" }).first().click();
    const sheet = page.getByRole("dialog");
    const number = `IEC 61000-4-${width === 320 ? 3 : 2}:2025`;
    await sheet.getByPlaceholder("規格番号（例: JIS C 61000-4-2:2012）").fill(number);
    await sheet.getByPlaceholder("題名").fill("イミュニティ試験");
    await expect(sheet.getByText("AI には使わない")).toBeVisible();
    await expect(sheet.getByText("IEC Webstore")).toHaveCount(0);           // 理由は既定で隠す
    await sheet.getByRole("button", { name: "理由" }).click();
    await expect(sheet.getByText(/IEC Webstore/)).toBeVisible();
    await sheet.getByRole("button", { name: "登録", exact: true }).click();

    // 一覧に出る（登録は Job。出るまで待つ）。絞り込みの欄に番号を入れると絞れ、AI に使えないことが行に出る
    const list = library.getByTestId("library-list");
    await expect(list.getByText(number.split(":")[0]).first()).toBeVisible({ timeout: 20_000 });
    await library.getByRole("searchbox", { name: "一覧を絞り込む" }).fill(number.split(":")[0]);
    await expect(list.getByText(/イミュニティ試験/).first()).toBeVisible();
    await expect(list.getByText("AI には使わない").first()).toBeVisible();
    await page.waitForTimeout(400);
    await page.screenshot({ path: `test-results/knowledge-standards-${width}.png`, fullPage: true });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);

    // 絞り込みの言葉を持って「探す」へ移れる（言葉で探す窓は「探す」だけ）
    await library.getByRole("button", { name: "すべての種類から探す ›" }).click();
    await expect(page.getByRole("search").getByRole("searchbox")).toHaveValue(number.split(":")[0]);
    await page.getByRole("group", { name: "種類", exact: true }).getByRole("button", { name: /^資料/ }).click();
    await page.getByRole("group", { name: "資料の種類" }).getByRole("button", { name: /^規格/ }).click();
    await page.getByTestId("search-results").getByText(/イミュニティ試験/).first().click();
    const doc = page.getByRole("dialog");
    await expect(doc).toBeVisible();
    await doc.getByRole("link", { name: "全画面で開く" }).click();          // シートから「資料」のページへ（2026-12-04: 旧「資料の詳細」）
    await expect(page).toHaveURL(/tab=collections&doc=standards/);
    await expect(page.getByTestId("library-document")).toContainText(number.split(":")[0]);

    // 「資料」の「取り込みと設定」には規格の資料集を出さない（登録は判定つきの入口 1 本）
    await page.getByRole("button", { name: "一覧へ" }).click();
    await page.getByRole("button", { name: "入れる", exact: true }).click();   // コレクションの一覧は「取り込みと設定」の中（2026-12-02 資料の管理の改修）
    await expect(page.getByRole("button", { name: "コレクション作成" })).toBeVisible();
    await expect(page.getByRole("button", { name: "standards", exact: true })).toHaveCount(0);

    // 古いタブの URL（ブックマーク）は新しい場所へ移る
    await page.goto("/knowledge?tab=standards");
    await expect(page).toHaveURL(/tab=collections&cat=standard/);
    await expect(page.getByTestId("library").getByRole("group", { name: "資料の種類" }).getByRole("button", { name: /^規格/ })).toHaveAttribute("aria-pressed", "true");
  });
}

test("Knowledge: 審査基準のコレクションを作る（詳細設定は既定で隠す）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 320, height: 640 });
  await establishSession(page, context);
  await page.goto("/knowledge");
  await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
  await page.getByRole("button", { name: "入れる", exact: true }).click();
  await page.getByRole("button", { name: "コレクション作成" }).click();
  const sheet = page.getByRole("dialog");
  await sheet.getByPlaceholder("my-docs").fill("guidelines-e2e");
  await sheet.getByRole("combobox").first().selectOption("law");
  await expect(sheet.getByText("チャンク戦略")).toBeHidden();     // 分割の方式は「詳細設定」の中
  await sheet.getByRole("button", { name: "作成", exact: true }).click();
  await expect(page.getByText("guidelines-e2e")).toBeVisible();

  // 作り直しは件数を先に見せる（実行はしない）。2026-12-04: エキスパートの中
  await expect(page.getByRole("button", { name: "作り直し", exact: true })).toHaveCount(0);
  await page.getByRole("switch", { name: "エキスパート" }).click();
  await page.getByRole("button", { name: "作り直し", exact: true }).click();
  const rebuild = page.getByRole("dialog");
  await expect(rebuild.getByText("埋め込みを作り直す")).toBeVisible();
  await expect(rebuild.getByText(/作り直すものはありません|図表を画像モデルで読み取る/)).toBeVisible();
  await page.keyboard.press("Escape");
});
