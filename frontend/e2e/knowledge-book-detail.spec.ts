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

  test(`本の目次を画面内で絞り、今の章・節の範囲を開く（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, true);
    await stub(page);
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    const panel = page.getByTestId("book-chapters");
    const input = panel.getByRole("searchbox");
    const rows = panel.getByTestId("book-chapter");
    await expect(rows).toHaveCount(3);
    const requests: string[] = [];
    page.on("request", r => { if (r.url().includes("/api/v1/knowledge/")) requests.push(r.url()); });
    await input.fill("Ｓｃｏｐｅ");
    await expect(panel.getByRole("status")).toHaveText("一致する見出しはありません。");
    await panel.getByLabel("節も表示する").check();
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("1.1 Scope");
    expect(requests).toEqual([]);
    const received = page.waitForResponse(r => r.url().includes("/translation?") && new URL(r.url()).searchParams.get("limit") === "20");
    await rows.first().click();
    const url = new URL((await received).url());
    expect(url.searchParams.get("start")).toBe("200");
    expect(url.searchParams.get("end")).toBe("4000");
    await expect(panel.getByTestId("book-chapter-body")).toBeVisible();
    await input.fill("不存在");
    await expect(panel.getByRole("status")).toBeVisible();
    await expect(panel.getByTestId("book-chapter-body")).toHaveCount(0);
    await input.fill("");
    await expect(rows).toHaveCount(4);
    await panel.getByLabel("節も表示する").uncheck();
    await expect(rows).toHaveCount(3);
    await noHorizontalOverflow(page);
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

  /** 目的: 本文は読み物として読める（2026-12-26 の刷新。前は等幅の箱の中だけが送れて、探す・見出し・続きからが無かった）。
   *  評価: 行の長さが 42rem（672px）以内・枠の中の送りが無い → 文書の中を探すと件数と今の位置が出て、次へ・前へで移れる → 見出しを 3 つ以上拾えたら「見出しへ移る」が出る →
   *        字の大きさを変えると本文の字が大きくなり、開き直しても覚えている → 続きがあるとき「全部読み込んで探す」で残りも探せる → 読んだ所を覚え、開き直すと「続きから読む」が出る。
   *  根拠: 利用者の指摘（資料の詳細は読むことが主役。行の長さ・字の大きさ・章の移動・文書の中の検索・続きから読む）・docs/design-knowledge-ux.md §7。
   *  対象: feature:knowledge, file:frontend/src/features/knowledge/library/Reader.tsx, api:GET /api/v1/knowledge/documents/{ref}/text */
  test(`本文を読む: 探す・見出し・字の大きさ・続きから（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, false);
    await stub(page, { big: true });
    const head = ["1 適用範囲", "この文書は架空の試験の決まりです。", "", "2 引用規格", "架空の引用はありません。", "", "3 試験の方法", "3.1 試験の環境", "温度は 23 度とする。"].join("\n");
    const filler = Array.from({ length: 120 }, (_, i) => `供試品 ${i + 1} に架空の信号を加える。`).join("\n");
    const text = `${head}\n${filler}`;
    await page.route("**/api/v1/knowledge/documents/general%3A7", (route) => route.fulfill({ json: { ...BOOK(), text, text_chars: text.length + 30, text_truncated: true } }));
    await page.route("**/api/v1/knowledge/documents/general%3A7/text**", (route) => route.fulfill({ json: { start: text.length, end: text.length + 30, text: "\n4 判定\n試験の後に確かめる（続きの本文）。", chars: text.length + 30, next: null } }));
    await page.goto("/knowledge?tab=collections&doc=general%3A7");
    await page.getByTestId("doc-read-text").click();
    const body = page.getByTestId("doc-body");
    const prose = body.getByTestId("reader-text");
    await expect(prose).toContainText("1 適用範囲");
    // 読み物の形: 行は 42rem まで、本文の箱の中だけが送れる作りではない
    const box = await prose.evaluate((el) => ({ width: el.getBoundingClientRect().width, overflowY: getComputedStyle(el).overflowY, maxHeight: getComputedStyle(el).maxHeight }));
    expect(box.width).toBeLessThanOrEqual(672.5);
    expect(box.overflowY).toBe("visible");
    expect(box.maxHeight).toBe("none");

    // 見出しへ移る（3 つ以上拾えた）
    const toc = body.getByTestId("reader-toc");
    await expect(toc.locator("option")).toHaveCount(5);            // 「見出し 4」＋ 4 件（1・2・3・3.1）
    await toc.selectOption({ label: "3 試験の方法" });
    await expect(prose.getByRole("heading", { name: "3 試験の方法" })).toBeInViewport();

    // 字の大きさ（この端末に覚える）
    const size = () => prose.evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
    const before = await size();
    await body.getByRole("button", { name: "字を大きく" }).click();
    expect(await size()).toBeGreaterThan(before);
    const bigger = await size();

    // 文書の中を探す: 読み込んだ範囲 → 全部読み込んで探す
    const find = body.getByRole("searchbox", { name: "文書の中を探す" });
    await find.fill("試験");
    await expect(body.getByTestId("reader-find-count")).toHaveText("1 / 3");
    await expect(prose.locator("mark")).toHaveCount(3);
    await body.getByRole("button", { name: "次の当たりへ" }).click();
    await expect(body.getByTestId("reader-find-count")).toHaveText("2 / 3");
    await find.press("Enter");
    await expect(body.getByTestId("reader-find-count")).toHaveText("3 / 3");
    await expect(prose.locator("mark[data-find-current]")).toBeInViewport();
    await body.getByRole("button", { name: "前の当たりへ" }).click();
    await expect(body.getByTestId("reader-find-count")).toHaveText("2 / 3");
    await page.screenshot({ path: shot(`reader-find-${width}`) });
    await body.getByTestId("reader-load-all").click();
    await expect(body.getByTestId("reader-find-count")).toContainText("/ 4");        // 続き（「試験の後に…」）も当たる
    await expect(body.getByTestId("reader-load-all")).toHaveCount(0);
    await body.getByRole("button", { name: "探すのをやめる" }).click();
    await expect(prose.locator("mark")).toHaveCount(0);
    await noHorizontalOverflow(page);

    // 続きから読む: 下まで読んでから開き直す
    await prose.getByText("供試品 110 に架空の信号を加える。").scrollIntoViewIfNeeded();
    await page.mouse.wheel(0, 200);
    await expect.poll(() => page.evaluate(() => Object.keys(JSON.parse(localStorage.getItem("controldeck.reader.positions") ?? "{}"))), { timeout: 5000 }).toEqual(["general:7"]);
    await page.reload();
    await page.getByTestId("doc-read-text").click();
    expect(await page.getByTestId("reader-text").evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBe(bigger);
    const resume = page.getByTestId("reader-resume");
    await expect(resume).toContainText("続きから読む");
    await resume.getByRole("button", { name: /続きから読む/ }).click();
    // 読んでいた所（後ろの方の行）が画面に出る。冒頭ではない
    const seen = () => page.getByTestId("reader-text").evaluate((el) => [...el.querySelectorAll("[data-o]")].filter((e) => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.bottom <= window.innerHeight; })
      .map((e) => Number(/^供試品 (\d+) /.exec(e.textContent ?? "")?.[1] ?? 0)).filter(Boolean));
    await expect.poll(async () => Math.min(...(await seen()), 999)).toBeGreaterThan(60);
    await expect.poll(async () => (await seen()).length).toBeGreaterThan(0);
    await expect(resume).toHaveCount(0);
    await page.screenshot({ path: shot(`reader-${width}`) });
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
    const find = () => posts.find((p) => p.body && (p.body as { stages?: string[] }).stages);
    await expect.poll(() => Boolean(find())).toBe(true);      // 押してから届くまで待つ
    const post = find();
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

/** 目的: 読み込んだ本文に見える規格・公報の見出し候補だけを端末内で絞り、既存の行に移る。
 *  評価: 架空の番号・括弧見出し、全角・半角、空件、本文との区別、資料の切替、320/1280幅、追加通信なし。
 *  対象: feature:knowledge, file:frontend/src/features/knowledge/library/Reader.tsx
 *  根拠: 2026-12-16 利用者「規格・本・特許の章節項の名称で検索」。本試験は完全な章節取得を保証しない。 */
for (const width of [320, 1280]) {
  test(`本文の見出し候補を端末内で絞る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await presetExpert(page, false);
    await stub(page, { noToc: true });
    const docs = [
      { ref: "standards:11", category: "standard", title: "架空規格A", search: "３．１", target: "3.1 試験環境 Scope", text: "1 適用範囲\n架空の説明\n2 引用規格\n説明のみの識別子 9876\n3 試験方法\n3.1 試験環境 Scope\n確認する。" },
      { ref: "patents:12", category: "patent", title: "架空公報B", search: "効果", target: "発明の効果", text: "【技術分野】\n架空の説明\n【課題】\n説明のみの識別子 9876\n【発明の効果】\n確認する。" },
    ];
    for (const doc of docs) {
      const encoded = encodeURIComponent(doc.ref);
      await page.route(`**/api/v1/knowledge/documents/${encoded}`, (route) => route.fulfill({ json: {
        ...BOOK(), ref: doc.ref, title: doc.title, collection_kind: doc.category, meta: { category: doc.category },
        assets: [], text: doc.text + "\n" + "架空の続く説明。\n".repeat(40), text_chars: doc.text.length + 30 + "架空の続く説明。\n".repeat(40).length, text_truncated: true,
      } }));
    }
    const requests: string[] = [];
    page.on("request", (req) => { if (req.url().includes("/api/v1/knowledge/")) requests.push(req.url()); });
    for (const doc of docs) {
      const initial = ["layout", "figures", "tables", "copies"].map((tail) => page.waitForResponse((r) => {
        const u = new URL(r.url());
        return u.pathname.endsWith(`/documents/${encodeURIComponent(doc.ref)}/${tail}`);
      }));
      await page.goto(`/knowledge?tab=collections&doc=${encodeURIComponent(doc.ref)}`);
      await Promise.all(initial);
      const textMode = page.getByTestId("doc-read-text");
      if (await textMode.isVisible()) await textMode.click();
      const body = page.getByTestId("doc-body");
      const filter = body.getByTestId("reader-heading-filter");
      const toc = body.getByTestId("reader-toc");
      await expect(filter).toHaveValue("");
      await expect(toc.locator("option")).toHaveCount(doc.category === "standard" ? 5 : 4);
      // 初期の既存図表・配置の応答が終わってから、絞り込みだけの通信を数える。
      const before = requests.length;
      await filter.fill("9876"); // 本文の行であり見出し候補ではない
      await expect(toc).toBeDisabled();
      await expect(body.getByRole("status")).toContainText("一致する見出し候補はありません");
      await filter.fill(doc.search);
      await expect(toc.locator("option")).toHaveCount(2);
      await expect(toc.locator("option").nth(1)).toContainText(doc.target);
      await toc.selectOption({ index: 1 });
      const landed = body.getByTestId("reader-text").getByRole("heading", { name: new RegExp(doc.target) });
      await expect(landed).toBeInViewport();
      await expect.poll(() => landed.evaluate((el) => el.getBoundingClientRect().top - (document.querySelector('[data-testid="reader-tools"]')?.getBoundingClientRect().bottom ?? 0))).toBeGreaterThanOrEqual(0);
      await expect(toc).toHaveValue("");
      await expect(body.getByTestId("body-more")).toBeVisible();
      const find = body.getByTestId("reader-find");
      await find.fill("9876");
      await expect(body.getByTestId("reader-find-count")).toHaveText("1 / 1");
      await expect(filter).toHaveCount(0);
      await body.getByRole("button", { name: "探すのをやめる" }).click();
      await expect(filter).toHaveValue("");
      await expect(toc.locator("option")).toHaveCount(doc.category === "standard" ? 5 : 4);
      await noHorizontalOverflow(page);
      await page.screenshot({ path: shot(`reader-heading-filter-${doc.category}-${width}`) });
      expect(requests.slice(before)).toEqual([]);
      // 次の文書には検索語を持ち越さない。
      await filter.fill(doc.search);
    }
  });
}
