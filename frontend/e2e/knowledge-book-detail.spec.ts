import { expect, test, type Page } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";

/** Knowledge › 資料 › 本の詳細: 著者・出版社・年の表示と「本の情報を補う」・章ごとに読む・取り込み中の段とページの表示。
 *
 *  目的: 本の詳細に著者・出版社・出版年・ISBN が出て（足りなければ「本の情報を補う」が出て Job の進みが見え）、目次から作った章の一覧が出ること。
 *    章を押すと、その章の範囲の原文と訳（並べて）・軽量な原本の見比べ（章のページの範囲だけ）が開き、「この章の全文を訳す」は章の範囲
 *    （start・end）を翻訳キューへ入れること。目次の無い本は章の欄を出さない。節・文字位置・モデルの選択はエキスパートのときだけ。
 *    取り込み中の表示（JobProgress）は、段（文字・配置・表・グラフ・索引）の今の段と「x / y ページ」を出すこと。
 *    320px と PC 幅で横にはみ出さないこと。
 *  評価: 架空の本の応答（API）を差し替えて画面を確かめる（本物の経路は backend/tests/test_book_detail_progress.py）。撮影は test-results/knowledge-book-detail-*.png。
 *  対象: feature:knowledge, file:frontend/src/features/knowledge/library/BookChapters.tsx, file:frontend/src/features/knowledge/JobProgress.tsx
 *  根拠: 2026-12-04 利用者「Knowledge の本まわりの改善を 3 つまとめて行う」。 */

const ONE_PX_WEBP = Buffer.from("UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA", "base64");
const CHAPTERS = [
  { i: 1, title: "Part I  Introduction to Power Electronics", level: 1, first: 1, last: 20, start: 0, end: 4000, chars: 4000 },
  { i: 2, title: "1.1 Scope", level: 2, first: 3, last: 20, start: 200, end: 4000, chars: 3800 },
  { i: 3, title: "Part II  Converter Topologies and Their Control Strategies (a very long chapter title that must wrap)", level: 1, first: 21, last: 60, start: 4000, end: 9000, chars: 5000 },
  { i: 4, title: "付録 A 記号の一覧", level: 1, first: 61, last: 61, start: 9000, end: 9500, chars: 500 },
];
const BOOK = (over: Record<string, unknown> = {}) => ({
  ref: "general:7", title: "架空の電力変換の本", collection: "books", collection_kind: "book", source: "made-up.pdf", url: "", sensitivity: "confidential", basis: "source_fact",
  ai_use: "local_only", text: "本文の見本。", text_truncated: false, chunk_count: 3,
  meta: { book: { title: "Made-up Power Conversion", authors: ["Alice Example", "Bob Sample"], publisher: "Example Press Ltd.", year: 2011, isbn: "9780000000002", edition: "Second Edition",
    toc: [], _from: { authors: "llm", publisher: "rule", year: "rule" } }, ...over },
  identifiers: [], references: [], assets: [{ sha256: "b".repeat(64), role: "original", ord: 0, mime: "application/pdf", bytes: 1, url: "/x.pdf", meta: {} }],
  annotations: [], analysis_kinds: {}, related: [],
});
const CHUNKS = [
  { i: 1, src: "Power converters change the form of electrical energy. This is the made-up first chunk.", ja: "電力変換器は電気エネルギーの形を変える。これは架空の最初の塊。", model: "local-x", at: "2026-12-04T10:00:00", english: true },
  { i: 2, src: "A second made-up chunk about inductors and switching losses.", ja: null, model: "", at: "", english: true },
];

const BY_STAGE = (stale: Record<string, number>) => Object.fromEntries([["text", "文字の読み取り", 3, false], ["layout", "配置", 2, false], ["chunks", "断片の分け方", 2, false], ["tables", "表", 4, true], ["graphs", "グラフ", 1, true]]
  .map(([id, label, version, vlm]) => [id, { label, version, stale: stale[id as string] ?? 0, vlm, tables: vlm && id === "tables" ? 216 : 0, pages: vlm ? 1409 : 0, eta_seconds: id === "tables" ? 324 : null }]));

async function stub(page: Page, opts: { missing?: boolean; noToc?: boolean; big?: boolean } = {}) {
  const posts: { url: string; body: unknown }[] = [];
  await page.route("**/api/v1/knowledge/reader/refresh**", (route) => {
    if (route.request().method() === "POST") { posts.push({ url: route.request().url(), body: route.request().postDataJSON() }); return route.fulfill({ status: 201, json: { job_id: "rr1" } }); }
    posts.push({ url: route.request().url(), body: null });
    return route.fulfill({ json: { todo: 1, done: 0, blocked: 0, not_pdf: 0, stages: [], versions: {}, by_stage: BY_STAGE({ text: 1, layout: 1, chunks: 1, tables: 1 }) } });
  });
  await page.route("**/api/v1/jobs/rr1**", (route) => route.fulfill({ json: { status: "running", error: "", progress: { status: "（1/1）PDF を読んでいます（700/1409 ページ）", completed: 0, total: 5, stage: "text", page: 700, pages: 1409 } } }));
  let queued = false;
  let renamed = "";
  await page.route("**/api/v1/knowledge/books/*/title", async (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    const body = route.request().postDataJSON();
    posts.push({ url: route.request().url(), body });
    if (body.title === "保存失敗") return route.fulfill({ status: 503, json: { detail: "synthetic" } });
    renamed = body.title;
    return route.fulfill({ json: { ref: "general:7", title: renamed } });
  });
  await page.route("**/api/v1/knowledge/assets/**", (route) => route.fulfill({ body: ONE_PX_WEBP, contentType: "image/webp" }));
  await page.route("**/api/v1/knowledge/translate-queue", (route) => {
    if (route.request().method() === "POST") {
      posts.push({ url: route.request().url(), body: route.request().postDataJSON() });
      queued = true;
      return route.fulfill({ status: 201, json: {} });
    }
    return route.fulfill({ json: { items: queued ? [{ id: "q1", ref: "general:7", title: "架空", start: 4000, end: 9000, state: "running", state_label: "実行中", priority: 0, seq: 1, model: "", last_model: "",
      error: "", wait_reason: "", note: "", chunks_total: 10, chunks_done: 3, chunks_todo: 7, eta_seconds: 120, created_at: "", updated_at: "" }] : [],
    status: { others_active: 0, quiet_seconds: null, settings: { yield_enabled: true, idle_seconds: 60, default_model: "" } } } });
  });
  await page.route("**/api/v1/knowledge/books/front", (route) => { posts.push({ url: route.request().url(), body: route.request().postDataJSON() }); return route.fulfill({ status: 201, json: { job_id: "front1" } }); });
  await page.route("**/api/v1/jobs/front1**", (route) => route.fulfill({ json: { status: "running", error: "", progress: { status: "本の著者・出版社・年を補っています（1/1）", completed: 0, total: 1 } } }));
  await page.route("**/api/v1/jobs/ingest1**", (route) => route.fulfill({ json: { status: "running", error: "", progress: { status: "表・図を取り出しています（塊 2/4・p.51-100）", completed: 2, total: 5, stage: "tables", stage_index: 3, stage_count: 5, page: 62, pages: 200 } } }));
  await page.route("**/api/v1/knowledge/documents/**", (route) => {
    const url = new URL(route.request().url());
    const tail = url.pathname.split("/documents/")[1].split("/").slice(1).join("/");
    if ((tail === "figures" || tail === "tables") && opts.big) {
      const off = Number(url.searchParams.get("offset") ?? 0), lim = Number(url.searchParams.get("limit") ?? 60);
      const from = Number(url.searchParams.get("page_from") ?? 1), to = Number(url.searchParams.get("page_to") ?? 1409);
      const total = tail === "figures" ? (url.searchParams.get("page_from") ? 300 : 2742) : (url.searchParams.get("page_from") ? 20 : 216);
      const n = Math.max(0, Math.min(lim, total - off));
      posts.push({ url: route.request().url(), body: { returned: n } });
      if (tail === "figures") return route.fulfill({ json: { total, offset: off, figures: Array.from({ length: n }, (_, k) => ({ id: `f${off + k}`, page: from + ((off + k) % Math.max(1, to - from)), kind: "drawing", caption: `Figure ${off + k}`, axis_text: "", bbox: [0, 0, 10, 10], url: "/api/v1/knowledge/assets/" + "a".repeat(64) })) } });
      return route.fulfill({ json: { total, offset: off, tables: Array.from({ length: n }, (_, k) => ({ id: `t${off + k}`, page: from + k, bbox: [0, 0, 10, 10], rows: [["a", "b"], ["1", "2"]] })) } });
    }
    if (tail === "chapters") return route.fulfill({ json: { chapters: opts.noToc ? [] : CHAPTERS, page_count: 61, format: "pdf" } });
    if (tail === "cited-by") return route.fulfill({ json: { research: [] } });
    if (tail === "copies") return route.fulfill({ json: { copies: [] } });
    if (tail === "ranges") return route.fulfill({ json: { sections: [], english: true, allowed: true, chars: 9500 } });
    if (tail === "text") return route.fulfill({ json: { start: 20, end: 60, text: "（続きの本文）", chars: 1_800_000, next: null } });
    if (tail === "translate-info") return route.fulfill({ json: { allowed: true, reason: null, english: true, chars: 9500, chunks: 20, translated: 4, items: [] } });
    if (tail === "translation") return route.fulfill({ json: { start: Number(url.searchParams.get("start") ?? 0), end: Number(url.searchParams.get("end") ?? 9500), n: 10, translated: 3, offset: 0, chunks: CHUNKS } });
    if (tail.endsWith("original.webp")) return route.fulfill({ body: ONE_PX_WEBP, contentType: "image/webp" });
    if (tail.endsWith("rebuilt")) return route.fulfill({ json: { page: 1, mode: "layout", css: "", html: "<p>軽量な原本の見本</p>" } });
    if (tail === "layout") return route.fulfill({ json: { layout: { engine: "light", page_count: 61, pages: Array.from({ length: 61 }, (_, k) => ({ n: k + 1, w: 595, h: 842, method: "text", tables: 0, figures: 0 })) } } });
    if (tail === "figures") return route.fulfill({ json: { figures: [], total: 0 } });
    if (tail === "tables") return route.fulfill({ json: { tables: [], total: 0 } });
    const doc = BOOK(renamed ? { book_display_title: renamed } : {});
    if (opts.missing) doc.meta = { book: { title: "Made-up Power Conversion", authors: [], publisher: "", year: null, isbn: "", toc: [] } };
    return route.fulfill({ json: doc });
  });
  return posts;
}

async function noHorizontalOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}
const shot = (name: string) => `test-results/knowledge-book-detail-${name}.png`;

for (const width of [1280, 320]) {
  test(`本の詳細: 書誌と章の一覧が出て、章を開くと範囲の原文・訳・見比べが出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, false);
    const posts = await stub(page);
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    const doc = page.getByTestId("library-document");
    await expect(doc.getByText("Alice Example").first()).toBeVisible();
    await expect(doc.getByText("Example Press Ltd.").first()).toBeVisible();
    await expect(doc.getByText("2011").first()).toBeVisible();
    await expect(doc.getByText("9780000000002").first()).toBeVisible();
    await expect(doc.getByTestId("book-front")).toHaveCount(0);                    // 足りていれば「本の情報を補う」は出さない
    const chapters = doc.getByTestId("book-chapters");
    await expect(chapters.getByTestId("book-chapter")).toHaveCount(3);               // 既定は章（階層の浅い物）だけ。節は出さない
    await expect(chapters.getByText("1.1 Scope")).toHaveCount(0);
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`chapters-${width}`), fullPage: true });
    await chapters.getByTestId("book-chapter").nth(1).click();
    const body = chapters.getByTestId("book-chapter-body");
    await expect(body.getByTestId("tr-chunk")).toHaveCount(2);
    await expect(body.getByText("電力変換器は電気エネルギーの形を変える").first()).toBeVisible();
    await expect(body.getByText("訳済み 3 / 10 塊")).toBeVisible();
    await expect(body.getByText("p.21–60").first()).toBeVisible();
    await expect(body.getByText(/本文の位置/)).toHaveCount(0);                     // 文字位置はエキスパートだけ
    await expect(body.getByLabel("モデル")).toHaveCount(0);
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`chapter-open-${width}`), fullPage: true });
    // 見比べは章のページの範囲だけ（p.21–60）
    await body.locator("summary").filter({ hasText: "軽量な原本と元のページの見比べ" }).click();
    await expect(body.getByRole("spinbutton")).toHaveValue("21");
    await expect(body.getByRole("button", { name: "前のページ" })).toBeDisabled();
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`chapter-compare-${width}`), fullPage: true });
    // この章の全文を訳す: 章の範囲をキューへ入れる
    await body.getByTestId("chapter-translate").click();
    await expect(body.getByTestId("chapter-translate-live")).toBeVisible();
    expect(posts.find((p) => p.url.endsWith("/translate-queue"))?.body).toMatchObject({ ref: "general:7", start: 4000, end: 9000 });
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`chapter-translate-${width}`), fullPage: true });
  });

  test(`本の詳細: エキスパートでは節・文字位置・モデルの選択が出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, true);
    await stub(page);
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    const chapters = page.getByTestId("book-chapters");
    await chapters.getByLabel("節も表示する").check();
    await expect(chapters.getByText("1.1 Scope")).toBeVisible();
    await chapters.getByTestId("book-chapter").nth(2).click();
    await expect(chapters.getByText(/本文の位置 4,000–9,000/)).toBeVisible();
    await expect(chapters.getByLabel("モデル")).toBeVisible();
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`expert-${width}`), fullPage: true });
  });

  test(`本の詳細: 目次の無い本は章の欄を出さず、足りない書誌は「本の情報を補う」で補える（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, false);
    const posts = await stub(page, { missing: true, noToc: true });
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    const doc = page.getByTestId("library-document");
    await expect(doc.getByTestId("book-chapters")).toHaveCount(0);
    await doc.getByTestId("book-front").click();
    await expect(doc.getByText("本の著者・出版社・年を補っています")).toBeVisible();
    expect(posts.find((p) => p.url.endsWith("/books/front"))?.body).toMatchObject({ refs: ["general:7"], force: false });
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`front-${width}`), fullPage: true });
  });

  test(`取り込み中の表示: 今の段とページの進み具合が出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, true);
    await stub(page);
    await page.route("**/api/v1/knowledge/books/pdf-jobs", (route) => route.fulfill({ status: 201, json: { job_id: "ingest1" } }));
    await page.goto("/knowledge?tab=collections&cat=book");
    await page.route(/\/api\/v1\/knowledge\/documents(\?.*)?$/, (route) => route.fulfill({ json: {
      items: [], total: 0, page: 1, per_page: 50, pages: 1, category: "book", sort: "newest", match: "strict", q: "",
      counts: { patent: 0, standard: 0, paper: 0, book: 0, general: 0, research: 0 }, facets: { sections: {}, assignees: [], years: [], publishers: [], statuses: [] }, sections: {}, top: [] } }));
    await page.reload();
    await page.getByTestId("library").getByRole("button", { name: "本を入れる" }).first().click();
    const sheet = page.getByRole("dialog");
    await sheet.getByLabel("サーバーのパス").fill("/tmp/made-up.pdf");
    await sheet.getByRole("button", { name: "パスの本を入れる" }).click();
    const stage = sheet.getByTestId("job-stage");
    await expect(stage).toHaveAttribute("data-stage", "tables");
    await expect(stage).toContainText("62 / 200 ページ");
    for (const label of ["文字", "配置", "表", "グラフ", "索引"]) await expect(stage.getByText(label, { exact: true })).toBeVisible();
    await expect(stage.locator('[aria-current="step"]')).toHaveText("表");
    await expect(sheet.getByText(/· 31%/)).toBeVisible();
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`ingest-progress-${width}`), fullPage: true });
  });
}

for (const width of [1280, 320]) {
  test(`本の詳細（1,409 ページ級）: 図・表は 60 件ずつ・章で絞れて、本文は続きを取る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, false);
    const posts = await stub(page, { big: true });
    await page.route("**/api/v1/knowledge/documents/general%3A7", (route) => route.fulfill({ json: { ...BOOK(), text: "冒頭の本文。".repeat(10), text_chars: 1_800_000, text_truncated: true, figure_assets: 2742 } }));
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    await page.getByTestId("doc-read-figures").click();                               // 2026-12-04: 図と表は「読む」の読み方の札の中
    const ft = page.getByTestId("doc-figures-tables");
    await expect(ft.getByTestId("fig-count")).toHaveText("60 / 2742 点");
    await expect(ft.getByTestId("tab-count")).toHaveText("20 / 216 点");
    expect(await ft.locator("img").count()).toBeLessThanOrEqual(60);                  // 全件（2,742 枚）を描かない
    await ft.getByTestId("fig-more").click();
    await expect(ft.getByTestId("fig-count")).toHaveText("120 / 2742 点");
    await ft.getByLabel("図・表を章で絞る").selectOption({ index: 2 });
    await expect(ft.getByTestId("fig-count")).toHaveText("60 / 300 点");
    expect(posts.some((p) => p.url.includes("page_from="))).toBe(true);
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`big-figures-${width}`), fullPage: true });
    await page.getByTestId("doc-read-text").click();
    await expect(page.getByTestId("body-more")).toContainText("1,800,000");
    await page.getByTestId("body-more").click();
    await expect(page.getByTestId("doc-body")).toContainText("（続きの本文）");
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`big-body-${width}`), fullPage: true });
  });

  test(`この本を読み直す: 古い段が既定で選ばれ、1 冊だけを読み直し、進みが出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, false);
    const posts = await stub(page);
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    await page.getByTestId("doc-tab-info").click();                                   // 2026-12-04: 読み直しは「概要」の「手入れ」
    await page.getByTestId("book-reread").click();
    const panel = page.getByTestId("book-reread-panel");
    for (const st of ["text", "layout", "chunks", "tables"]) await expect(panel.getByTestId(`stage-${st}`)).toBeChecked();   // 古い段は既定で全部
    await expect(panel.getByTestId("stage-graphs")).not.toBeChecked();
    await expect(panel.getByText("目安 約 5 分").first()).toBeVisible();
    await expect(panel.getByText("表 216 件")).toBeVisible();
    await panel.getByTestId("stage-tables").uncheck();                                // 表を外すと VLM を使わない
    await expect(panel.getByText(/モデルは使いません/)).toBeVisible();
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`reread-${width}`), fullPage: true });
    await panel.getByTestId("refresh-go").click();
    const post = posts.find((p) => p.body && (p.body as { stages?: string[] }).stages);
    expect(post?.body).toMatchObject({ refs: ["general:7"], stages: ["text", "layout", "chunks"] });
    const stage = page.getByTestId("job-stage");
    await expect(stage).toHaveAttribute("data-stage", "text");
    await expect(stage).toContainText("700 / 1409 ページ");
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`reread-progress-${width}`), fullPage: true });
  });

  test(`作り直しの画面: 段ごとの古い件数と、VLM の段の件数・目安が出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, true);                                                   // 2026-12-04: 作り直しはエキスパートの中（「入れる」）
    const posts = await stub(page);
    await page.route("**/api/v1/knowledge/rebuild", (route) => route.fulfill({ json: { retag_ai_answers: 0, reembed: 0, reingest_pdf: 0, describe_figures: 0 } }));
    await page.goto("/knowledge?tab=collections&view=manage");
    await page.getByRole("button", { name: "作り直し", exact: true }).click();
    const panel = page.getByRole("dialog").getByTestId("refresh-stages");
    await expect(panel.getByText("古い 1 件").first()).toBeVisible();
    await expect(panel.getByText("最新")).toHaveCount(1);                              // グラフだけ最新
    await expect(panel.getByText("モデルで読む")).toHaveCount(2);
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`rebuild-stages-${width}`), fullPage: true });
    await panel.getByTestId("refresh-go").click();
    const post = posts.find((p) => p.body && (p.body as { stages?: string[] }).stages);
    expect(post?.body).toMatchObject({ stages: ["text", "layout", "chunks", "tables"] });
    expect((post?.body as { refs?: string[] }).refs).toBeUndefined();               // 全体（1 冊に絞らない）
  });
}

for (const width of [320, 1280]) {
  test(`本の名前を変更して同じ参照で開ける（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    await presetExpert(page, width === 1280);
    const posts = await stub(page);
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    const doc = page.getByTestId("library-document");
    await doc.getByRole("button", { name: "名前を変更" }).click();
    const input = doc.getByRole("textbox", { name: "本の名前" });
    await expect(input).toHaveValue("Made-up Power Conversion");
    await noHorizontalOverflow(page);
    await input.fill(" ");
    await expect(doc.getByRole("button", { name: "保存", exact: true })).toBeDisabled();
    await doc.getByRole("button", { name: "キャンセル" }).click();
    expect(posts).toEqual([]);
    await doc.getByRole("button", { name: "名前を変更" }).click();
    await input.fill("保存失敗");
    await input.press("Enter");
    expect(posts).toEqual([]);
    await doc.getByRole("button", { name: "保存", exact: true }).click();
    await expect(doc.getByRole("alert")).toBeVisible();
    await expect(input).toHaveValue("保存失敗");
    await input.fill("  架空の改訂表示名  ");
    await doc.getByRole("button", { name: "保存", exact: true }).click();
    await expect(doc.getByRole("heading", { name: "架空の改訂表示名" })).toBeVisible();
    expect(posts.at(-1)?.body).toEqual({ title: "架空の改訂表示名" });
    await page.reload();
    await expect(doc.getByRole("heading", { name: "架空の改訂表示名" })).toBeVisible();
    await expect(doc.getByRole("link", { name: "原本の PDF" })).toHaveAttribute("href", "/x.pdf");
    await noHorizontalOverflow(page);
  });
}
