import fs from "node:fs";
import { expect, test } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";
import { mockSearch } from "./support/searchMock";

/** Knowledge の入口の件数: Noesis にだけある資料（講座など）の件数は後から出る。手元の件数と画面は待たない。
 *  2026-12-26 の刷新（docs/design-knowledge-ux.md §7）: 0 件の種類は札を並べない。読み込み中は種類ごとの「…」の札ではなく 1 行の知らせ、
 *  読めないときは何も並べない（エキスパートだけ 1 行で知らせる）。
 *  目的: 件数の API の応答が Noesis を待たない約束（remote=loading|unavailable）のとき、画面が先に出て、手元の件数は即出ること。
 *    loading の間は数秒おきに取り直し、読み終われば件数に置き換わること。320px と 1280px で横にはみ出さないこと。
 *  評価: GET /knowledge/documents の応答を差し替える。本物の API の速さは backend の test_material_kinds.py（Noesis が遅くても待たない）が見る。
 *  対象: feature:knowledge, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/search/SearchHome.tsx
 *  根拠: 2026-12-18 利用者「knowledge を開いたあと、各項目の件数が出るが、めちゃ重い」。 */
const PHOTO_DIR = process.env.KCOUNT_PHOTO_DIR ?? "";
const ZERO = { patent: 0, standard: 3, paper: 0, book: 1, lecture: 0, code_ref: 0, benchmark: 0, general: 2, research: 0 };

for (const width of [320, 1280]) {
  test(`Knowledge の件数: Noesis の件数は後から出る・読めなければ空の札を並べない（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 700 });
    await presetExpert(page, false);
    await establishSession(page, context);
    let calls = 0;
    let mode: "loading" | "ready" | "unavailable" = "loading";
    await mockSearch(page, () => []);
    await page.route(/\/api\/v1\/knowledge\/documents\?/, async (route) => {
      calls += 1;
      const counts = mode === "ready" ? { ...ZERO, lecture: 9985, code_ref: 101 } : ZERO;
      await route.fulfill({ json: { items: [], total: 0, page: 1, per_page: 8, pages: 1, category: "all", categories: [], sort: "newest", match: "strict", q: "", counts, remote: mode,
        facets: { sections: {}, assignees: [], years: [], publishers: [], statuses: [] }, sections: {}, top: [] } });
    });
    await page.goto("/knowledge");
    const entry = page.getByTestId("search-entry");
    await expect(entry.getByRole("button", { name: "規格 3 件の一覧を開く" })).toBeVisible();      // 手元の件数は先に出る
    await expect(entry.getByTestId("count-pending")).toContainText("講座");                      // 読み込み中は 1 行で知らせる
    await expect(entry.getByRole("button", { name: /^特許 0 件/ })).toHaveCount(0);              // 0 件の種類は札を出さない
    await expect(entry.getByRole("button", { name: /^講座/ })).toHaveCount(0);
    if (PHOTO_DIR) { fs.mkdirSync(PHOTO_DIR, { recursive: true }); await page.screenshot({ path: `${PHOTO_DIR}/loading-${width}.png` }); }
    mode = "ready";
    await expect(entry.getByRole("button", { name: "講座 9985 件の一覧を開く" })).toBeVisible({ timeout: 10_000 });   // 読み終われば置き換わる
    expect(calls).toBeGreaterThan(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await page.unrouteAll();
    await mockSearch(page, () => []);
    mode = "unavailable";
    await page.route(/\/api\/v1\/knowledge\/documents\?/, (route) => route.fulfill({ json: { items: [], total: 0, page: 1, per_page: 8, pages: 1, category: "all", categories: [], sort: "newest", match: "strict", q: "", counts: ZERO, remote: "unavailable",
      facets: { sections: {}, assignees: [], years: [], publishers: [], statuses: [] }, sections: {}, top: [] } }));
    await page.goto("/knowledge");
    await expect(page.getByTestId("search-entry").getByRole("button", { name: "規格 3 件の一覧を開く" })).toBeVisible();
    await expect(page.getByTestId("count-pending")).toHaveCount(0);                               // 読めないときは、待ちの知らせも空の札も出さない
    await expect(page.getByTestId("count-unavailable")).toHaveCount(0);
    await expect(page.getByTestId("search-entry").getByRole("button", { name: /^講座/ })).toHaveCount(0);
    if (PHOTO_DIR) await page.screenshot({ path: `${PHOTO_DIR}/unavailable-${width}.png` });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    // エキスパートには、読めなかったことを 1 行で知らせる
    await page.getByRole("switch", { name: "エキスパート" }).click();
    await expect(page.getByTestId("count-unavailable")).toContainText("講座");
  });
}
