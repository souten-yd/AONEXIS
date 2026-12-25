import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";

/** Knowledge › 資料: 資料を選んで消す・ごみ箱から戻す。
 *
 *  目的: 「選ぶ」か長押しで複数選択でき、「消す（n 件）」で確かめの小窓（件数・30 日間は戻せる）が出ること。消すと一覧から外れ、
 *    ごみ箱（エキスパート）に入り、「戻す」で一覧へ戻ること。同じ公報のまとめの行は、消す写しを選べること（既定は全部）。
 *    「この分類を全部選ぶ」で、ページに関係なく全部が選ばれること。詳細の「…」から 1 件を消せること。
 *    390・320・1280px で横にはみ出さないこと。
 *  評価: 一覧・消す・戻す・ごみ箱の API を状態つきの差し替えで確かめる（本物の削除は backend/tests/test_knowledge_trash.py）。
 *    DELETE_PHOTO_DIR を渡すと、各画面の写真をそこへ撮る。
 *  対象: feature:knowledge, api:POST /api/v1/knowledge/documents/delete, file:frontend/src/features/knowledge/library/DeleteDocs.tsx
 *  根拠: 2026-12-02 利用者「資料について、一般の項目は全て削除して。各資料選択して削除できる機能をつけて」。 */

const SECTIONS = { A: "生活必需品", B: "処理操作・運輸", C: "化学・冶金", D: "繊維・紙", E: "固定構造物", F: "機械工学・照明・加熱", G: "物理学", H: "電気" };
type Item = Record<string, unknown> & { ref: string; category: string };
const base = { collection: "見本", sensitivity: "public", ai_use: "allowed", created: 1_800_000_000, has_original: false, has_summary: false, summary_line: "", number: "", title_ja: "", date: "", year: null };
const COPY = { ref: "patents:9", number: "JPA2099100001", title: "JPA2099100001", collection: "自分の PDF", sensitivity: "confidential", ai_use: "local_only", has_original: true, protected: true };
const initial = (): Item[] => [
  { ...base, ref: "patents:1", category: "patent", number: "特開2099-100001", title: "ノードの順位付け方法", assignees: ["架空検索株式会社"], sections: ["G"], section: "G", copies: [COPY], local_pdf: true, local_pdf_protected: true },
  { ...base, ref: "general:1", category: "general", title: "放熱の設計メモ", source: "memo.md" },
  { ...base, ref: "general:2", category: "general", title: "冷却の別のメモ", source: "memo2.md" },
  { ...base, ref: "general:3", category: "general", title: "会議の議事録", source: "minutes.md" },
];

/** 一般だけにする（最初は全部の種類。チップで一般を選ぶ）。 */
async function onlyGeneral(library: import("@playwright/test").Locator) {
  await library.getByRole("button", { name: /^一般 3$/ }).click();
  await expect(library.getByTestId("library-list").getByRole("listitem")).toHaveCount(3);   // 絞り込みが届いてから（前の一覧の位置を測って、隣の行を押すことがあった）
}

async function stub(page: Page) {
  let rows = initial();
  let trash: { ref: string; item: Item }[] = [];
  const sent: { delete: string[][]; restore: string[][] } = { delete: [], restore: [] };
  await page.route("**/api/v1/knowledge/trash", (route) => route.fulfill({ json: {
    retention_days: 30, items: trash.map((t) => ({ ref: t.ref, category: t.item.category, number: t.item.number ?? "", title: t.item.title, sensitivity: "public", from: "notes", deleted_at: 1, purge_at: 2, days_left: 30 })) } }));
  await page.route("**/api/v1/knowledge/documents/delete", (route) => {
    const refs = (route.request().postDataJSON() as { refs: string[] }).refs;
    sent.delete.push(refs);
    for (const row of rows) if (refs.includes(row.ref) || ((row.copies as { ref: string }[]) ?? []).some((c) => refs.includes(c.ref))) trash.push({ ref: row.ref, item: row });
    rows = rows.filter((r) => !refs.includes(r.ref));
    return route.fulfill({ json: { trashed: refs, missing: [], retention_days: 30 } });
  });
  await page.route("**/api/v1/knowledge/documents/restore", (route) => {
    const refs = (route.request().postDataJSON() as { refs: string[] }).refs;
    sent.restore.push(refs);
    rows = [...rows, ...trash.filter((t) => refs.includes(t.ref)).map((t) => t.item)];
    trash = trash.filter((t) => !refs.includes(t.ref));
    return route.fulfill({ json: { restored: refs, missing: [], conflicts: [] } });
  });
  await page.route(/\/api\/v1\/knowledge\/documents(\?.*)?$/, (route) => {
    const url = new URL(route.request().url());
    const category = url.searchParams.get("category") || "patent";
    const want = category.split(",");      // 種類は複数選べる（空は all＝全部）。2026-12-13
    const scoped = rows.filter((r) => want.includes("all") || want.includes(r.category));
    if (url.searchParams.get("refs_only")) return route.fulfill({ json: { refs: scoped.flatMap((r) => [r.ref, ...((r.copies as { ref: string }[]) ?? []).map((c) => c.ref)]), rows: scoped.length, category } });
    const counts = { patent: 0, standard: 0, paper: 0, book: 0, lecture: 0, code_ref: 0, benchmark: 0, general: 0, research: 0 } as Record<string, number>;
    for (const r of rows) counts[r.category] += 1;
    return route.fulfill({ json: { items: scoped, total: scoped.length, page: 1, per_page: 50, pages: 1, category, sort: "newest", match: "strict", q: "", counts,
      facets: { sections: Object.fromEntries(Object.keys(SECTIONS).map((s) => [s, 0])), assignees: [], years: [], publishers: [], statuses: [] }, sections: SECTIONS, top: [] } });
  });
  await page.route("**/api/v1/knowledge/documents/*/copies", (route) => route.fulfill({ json: { copies: [] } }));
  await page.route("**/api/v1/knowledge/documents/general%3A*", (route) => {
    const ref = decodeURIComponent(new URL(route.request().url()).pathname.split("/documents/")[1]);
    const row = rows.find((r) => r.ref === ref);
    return route.fulfill({ json: { ref, title: row?.title ?? "", collection: "notes", collection_kind: "general", source: "memo.md", url: "", sensitivity: "public", basis: "source_fact", ai_use: "allowed",
      text: "本文", text_truncated: false, chunk_count: 1, meta: {}, identifiers: [], references: [], assets: [], annotations: [], analysis_kinds: {}, related: [] } });
  });
  return sent;
}

async function noHorizontalOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}
const photo = async (page: Page, name: string) => {
  const dir = process.env.DELETE_PHOTO_DIR;
  if (dir) { fs.mkdirSync(dir, { recursive: true }); await page.screenshot({ path: path.join(dir, `${name}.png`), fullPage: true }); }
};

for (const width of [1280, 390, 320]) {
  test(`資料を選んで消す・ごみ箱から戻す（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 900 : 760 });
    await presetExpert(page, true);
    await establishSession(page, context);
    const sent = await stub(page);
    await page.goto("/knowledge");
    await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
    const library = page.getByTestId("library");
    await onlyGeneral(library);
    const list = library.getByTestId("library-list");
    await expect(list.getByRole("button")).toHaveCount(3);
    await photo(page, `${width}-1-一覧`);

    // 「選ぶ」→ 2 件選ぶ → 消す（2 件）→ 確かめの小窓
    await library.getByRole("button", { name: "選ぶ", exact: true }).click();
    await list.getByRole("checkbox", { name: /放熱の設計メモ/ }).check();
    await list.getByRole("checkbox", { name: /冷却の別のメモ/ }).check();
    await photo(page, `${width}-2-選択`);
    await page.getByRole("button", { name: "消す（2 件）" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("2 件の資料を消しますか");
    await expect(dialog).toContainText("30 日間");
    await noHorizontalOverflow(page);
    await photo(page, `${width}-3-確かめ`);
    await dialog.getByRole("button", { name: "消す（2 件）" }).click();
    await expect(list.getByRole("button")).toHaveCount(1);
    await expect.poll(() => sent.delete).toEqual([["general:1", "general:2"]]);
    await expect(library.getByRole("button", { name: /^一般 1$/ })).toBeVisible();

    // ごみ箱（エキスパート）から 1 件戻す
    await library.getByRole("button", { name: "ごみ箱", exact: true }).click();
    const sheet = page.getByTestId("trash-sheet");
    await expect(sheet).toContainText("放熱の設計メモ");
    await expect(sheet).toContainText("あと 30 日");
    await noHorizontalOverflow(page);
    await photo(page, `${width}-4-ごみ箱`);
    await sheet.getByRole("listitem").filter({ hasText: "放熱の設計メモ" }).getByRole("button", { name: "戻す" }).click();
    await expect.poll(() => sent.restore).toEqual([["general:1"]]);
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("trash-sheet")).toHaveCount(0);
    await expect(list.getByText("放熱の設計メモ")).toBeVisible();
  });
}

test("同じ公報のまとめの行は、消す写しを選べる・この分類を全部選ぶ・詳細の「…」から消す（390px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 800 });
  await presetExpert(page, false);
  await establishSession(page, context);
  const sent = await stub(page);
  await page.goto("/knowledge");
  await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
  const library = page.getByTestId("library");
  await expect(library.getByRole("button", { name: "ごみ箱", exact: true })).toHaveCount(0);   // 入口はエキスパートだけ
  // 特許（まとめた行）: 最初は全部の種類なので、特許のチップで絞ってから。写しのうち守る資料だけを外して消す
  await library.getByRole("button", { name: /^特許/ }).click();
  await library.getByRole("button", { name: "選ぶ", exact: true }).click();
  await library.getByTestId("library-list").getByRole("checkbox").check();
  await page.getByRole("button", { name: /^消す（2 件）$/ }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog.getByRole("group")).toContainText("同じ公報の文書");
  await dialog.getByRole("checkbox", { name: /守る資料/ }).uncheck();
  await photo(page, "390-5-写しを選ぶ");
  await dialog.getByRole("button", { name: "消す（1 件）" }).click();
  await expect.poll(() => sent.delete).toEqual([["patents:1"]]);
  // 一般: この分類を全部選ぶ（確かめまで。ここでは消さない）
  await onlyGeneral(library);
  await library.getByRole("button", { name: "選ぶ", exact: true }).click();
  await page.getByRole("button", { name: "この分類を全部選ぶ" }).click();
  await expect(page.getByRole("button", { name: "消す（3 件）" })).toBeVisible();
  await photo(page, "390-6-全部選ぶ");
  await page.getByRole("button", { name: "やめる" }).click();
  // 詳細の「…」から 1 件消す
  await library.getByTestId("library-list").getByRole("button", { name: /会議の議事録/ }).click();
  await page.getByRole("button", { name: "その他の操作" }).click();
  await photo(page, "390-7-詳細のメニュー");
  await page.getByRole("menuitem", { name: "この資料を消す" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "消す（1 件）" }).click();
  await expect.poll(() => sent.delete.at(-1)).toEqual(["general:3"]);
  await expect(page.getByTestId("library")).toBeVisible();   // 消したあとは一覧へ戻る
});

test("長押しで選択に入る（390px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 800 });
  await establishSession(page, context);
  await stub(page);
  await page.goto("/knowledge");
  await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
  const library = page.getByTestId("library");
  await onlyGeneral(library);
  const row = library.getByTestId("library-list").getByRole("button", { name: /放熱の設計メモ/ });
  const box = (await row.boundingBox())!;
  await page.mouse.move(box.x + 40, box.y + 20);
  await page.mouse.down();
  await page.waitForTimeout(700);
  await page.mouse.up();
  await expect(page.getByTestId("select-bar")).toBeVisible();
  await expect(library.getByTestId("library-list").getByRole("checkbox", { name: /放熱の設計メモ/ })).toBeChecked();
  await expect(page.getByRole("button", { name: "消す（1 件）" })).toBeVisible();
});
