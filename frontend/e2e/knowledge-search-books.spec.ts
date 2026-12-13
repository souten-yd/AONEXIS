import { expect, test, type Page } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";
import { mockSearch } from "./support/searchMock";

/** Knowledge › 探す: 「本」の分類（種類のタブ・結果の行・入口の「手元の資料」の札）。
 *
 *  目的: 種類のタブに「本」（論文の次）が出て、押すと本だけが並ぶこと。本の行に「本」の印・著者・出版社が出て、一般の行には出ないこと。
 *    入口の「手元の資料」の札「本」を押すと「資料 › 本」へ移ること。320px・1280px で横にはみ出さないこと。
 *  評価: 資料の一覧（GET /knowledge/documents）と検索（GET /api/v1/search）の応答を約束の形で差し替える
 *    （本物の type=book の判定・クラウド向けに返らないことは backend/tests/test_knowledge_books.py）。撮影は test-results/knowledge-search-books-*.png。
 *  対象: feature:knowledge, api:GET /api/v1/search, api:GET /api/v1/knowledge/documents,
 *    file:frontend/src/features/knowledge/search/SearchHome.tsx, file:frontend/src/api/searchApi.ts
 *  根拠: 2026-12-04 利用者「探すに本の分類を足す」（本は #917 で資料に入ったが、探すでは一般に混ざっていた）。 */

const base = { collection: "books", sensitivity: "confidential", ai_use: "local_only", created: 1_800_000_000, has_original: true, has_summary: false, title_ja: "", date: "", year: null, number: "" };
const ROWS = [
  { ...base, ref: "general:1", category: "book", number: "9781234567897", title: "熱設計の基礎と実践", authors: ["山田 太郎", "鈴木 花子"], publisher: "架空技術出版", summary_line: "", chapters: 12 },
  { ...base, ref: "general:2", category: "general", collection: "メモ", sensitivity: "public", ai_use: "allowed", title: "放熱の設計メモ", summary_line: "熱抵抗の覚え書き。" },
];

async function stub(page: Page) {
  await page.route(/\/api\/v1\/knowledge\/documents\?/, (route) => {
    const url = new URL(route.request().url());
    const category = url.searchParams.get("category") ?? "patent";
    const items = ROWS.filter((r) => category === "all" || r.category === category);
    return route.fulfill({ json: {
      items, total: items.length, page: 1, per_page: 50, pages: 1, category, sort: "newest", match: "strict", q: url.searchParams.get("q") ?? "",
      counts: { patent: 0, standard: 0, paper: 0, book: 1, general: 1, research: 0 },
      facets: { sections: {}, assignees: [], years: [], publishers: [], statuses: [] }, sections: {}, top: [] } });
  });
  await page.route("**/api/v1/knowledge/essences/search", (route) => route.fulfill({ json: { items: [], next_cursor: null, limit: 50, kinds: {} } }));
  await mockSearch(page, ROWS.map((r) => ({ ref: r.ref, type: r.category, title: r.title, collection: r.collection, protected: r.sensitivity !== "public", excerpt: `…${r.title} の本文…`, matched_fields: ["body"],
    detail: r.category === "book" ? { authors: (r as { authors?: string[] }).authors, publisher: (r as { publisher?: string }).publisher, isbn: r.number } : {} })));
}
const noOverflow = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

for (const width of [1280, 320]) {
  test(`探す: 資料の「本」のチップに本だけが並び、著者・出版社が出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await presetExpert(page, false);
    await establishSession(page, context);
    await stub(page);
    await page.goto("/knowledge?q=熱");
    await page.getByRole("group", { name: "種類", exact: true }).getByRole("button", { name: /^文書/ }).click();
    const kinds = page.getByRole("group", { name: "資料の種類" });
    await expect(kinds.getByRole("button", { name: /^本\s*1$/ })).toBeVisible();
    await expect(kinds.getByRole("button", { name: /^一般\s*1$/ })).toBeVisible();
    await kinds.getByRole("button", { name: /^本\s*1$/ }).click();
    const results = page.getByTestId("search-results");
    const book = results.getByRole("button", { name: /熱設計の基礎と実践/ });
    await expect(book).toBeVisible();
    await expect(book).toContainText("本");
    await expect(book.getByTestId("search-book-meta")).toContainText("山田 太郎");
    await expect(book.getByTestId("search-book-meta")).toContainText("ほか 1");
    await expect(book.getByTestId("search-book-meta")).toContainText("架空技術出版");
    await expect(results.getByRole("button", { name: /放熱の設計メモ/ })).toHaveCount(0);
    await noOverflow(page);
    await page.screenshot({ path: `test-results/knowledge-search-books-result-${width}.png` });
  });

  test(`探す: 入口の「手元の資料」の「本」から資料 › 本へ移る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await presetExpert(page, false);
    await establishSession(page, context);
    await stub(page);
    await page.goto("/knowledge");
    const bookCard = page.getByRole("button", { name: "本 1 件の一覧を開く" });
    await expect(bookCard).toBeVisible();   // 読み込みが終わってから撮る（読み込み中の画面を撮らない）
    await noOverflow(page);
    await page.screenshot({ path: `test-results/knowledge-search-books-entry-${width}.png` });
    await bookCard.click();
    await expect(page).toHaveURL(/cat=book/);
  });
}
