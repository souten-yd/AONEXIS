import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { e2eDataDirectory } from "./support/dataDir";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";
import { stubDocumentSidecars } from "./support/knowledgeDocs";

/** Knowledge › 資料（旧「資料の管理」）: 分類ごとの文書の一覧・絞り込み・文書の詳細（要約・書誌のカード・見比べ・図と表）。
 *
 *  目的: 最初に特許の一覧が出て、大分類（A〜H）・出願人・絞り込みの言葉で絞れること。規格は発行元で絞れること。絞り込みの欄は
 *    一覧を絞るだけで（候補の先出しは無い。言葉で探す窓は「探す」だけ。2026-12-02 の整理）、言葉を持って「探す」へ移れること。
 *    同じ公報の文書（公開のページと手元の PDF）は 1 行にまとまり、詳細で両方の出どころが見えること。詳細は要約と「課題・解決手段・効果・
 *    独立請求項・書誌」（規格は適用範囲・版・状態）をカードで見せ、データの無い項目は出さず、元の PDF のページと軽量な原本を
 *    並べて（320px は上下）拡大でき、図と表の一覧が出ること。座標・出どころなどの細かい情報はエキスパートのときだけ出ること。
 *    PC 幅と 320px・ライトとダークで横にはみ出さないこと。データが無いときの見せ方が崩れないこと。
 *  評価: 一覧と詳細の応答を meta の約束の形（2026-12-02）で差し替えて画面を確かめる（差し替えは API と同じ絞り込みをする）。
 *    最後に、差し替えなしで検証用インスタンスの見本データ（架空の公報）が本物の API から一覧に出ることを確かめる。
 *    評価用: LIBRARY_PHOTO_DIR（と LIBRARY_SEED に取り込みの script）を渡したとき、本物の API で画面を撮る。
 *  対象: feature:knowledge, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/library/Library.tsx
 *  根拠: 2026-12-02 利用者「Knowledge の資料の管理を大改修して、分類ごとにデータ閲覧ができるようにして。初めには、特許公報の
 *    取得データ加工後の一覧を出して。検索をかけると絞れるように。特許でも大分類を選択できるように。既存文書の検索をやりやすく」
 *    「左が元の PDF・右が軽くして組み直したものを観覧できないか」「両者（特許・規格）とも要約をつけてほしい」。 */

const ONE_PX_WEBP = Buffer.from("UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA", "base64");
const SECTIONS = { A: "生活必需品", B: "処理操作・運輸", C: "化学・冶金", D: "繊維・紙", E: "固定構造物", F: "機械工学・照明・加熱", G: "物理学", H: "電気" };
type Row = Record<string, unknown> & { ref: string; category: string; number: string; title: string; body?: string };

/** 同じ公報の、利用者が入れた PDF（守る資料）。一覧では patents:1 の行にまとまって出る。 */
const COPY = { ref: "patents:9", number: "JPA2099100001", title: "JPA2099100001", collection: "自分の PDF", sensitivity: "confidential", ai_use: "local_only", has_original: true, protected: true };
const base = { collection: "見本", sensitivity: "public", ai_use: "allowed", created: 1_800_000_000, has_original: false, title_ja: "" };
const ROWS: Row[] = [
  { ...base, ref: "patents:1", category: "patent", number: "特開2099-100001", title: "Method for ranking nodes", title_ja: "ノードの順位付け方法", date: "2099-09-04", year: 2099,
    assignees: ["架空検索株式会社", "見本大学"], section: "G", sections: ["G", "H"], cpc: ["G06F16/951"], has_summary: true, has_original: true,
    copies: [COPY], local_pdf: true, local_pdf_protected: true,
    summary_line: "リンクの構造から文書の重要度を計算する。", body: "importance ranks are assigned to nodes in a linked database" },
  { ...base, ref: "patents:2", category: "patent", number: "特開2099-100038", title: "核酸の配列を増やす方法", date: "2098-07-28", year: 2098,
    assignees: ["架空バイオ株式会社"], section: "C", sections: ["C"], cpc: ["C12Q1/686"], has_summary: true,
    summary_line: "特定の核酸の配列を繰り返し増やす。", body: "primer を使って配列を増幅する" },
  { ...base, ref: "patents:3", category: "patent", number: "特開2099-100075", title: "インバータ", date: "2097-01-10", year: 2097,
    assignees: ["架空電機株式会社"], section: "H", sections: ["H"], cpc: [], has_summary: false, summary_line: "", body: "スイッチング損失を減らす" },
  { ...base, ref: "patents:4", category: "patent", number: "", title: "書誌のまだ無い公報", date: "", year: null, assignees: [], section: "", sections: [], cpc: [], has_summary: false, summary_line: "" },
  { ...base, ref: "standards:1", category: "standard", number: "AC 20-999X", title: "Airborne Software Assurance (sample)", title_ja: "機上ソフトウェアの開発保証（見本）",
    publisher: "FAA", revision: "X", status: "current", date: "2099-07-21", year: 2099, has_summary: true, summary_line: "機上ソフトウェアの開発保証の方法を示す。", has_original: true },
  { ...base, ref: "standards:2", category: "standard", number: "MIL-STD-999Z", title: "環境試験の方法（見本）", publisher: "DoD", revision: "Z", status: "cancelled", date: "2098-01-31", year: 2098,
    has_summary: true, summary_line: "装置の環境試験の方法を定める。", body: "振動と温度の試験" },
  { ...base, ref: "general:1", category: "paper", number: "", title: "注意機構だけの系列変換（見本）", date: "", year: null, source: "paper.pdf", has_summary: true, summary_line: "注意機構だけで系列を変換する。" },
  { ...base, ref: "general:2", category: "general", number: "", title: "放熱の設計メモ", date: "", year: null, source: "memo.md", has_summary: false, summary_line: "", body: "熱抵抗と試験の条件" },
];

/** 一覧の API の代わり（backend/app/knowledge/library.py と同じ絞り込み・件数・候補）。rows を空にすると空の状態。 */
function listResponse(url: URL, rows: Row[]) {
  const get = (k: string) => url.searchParams.get(k) ?? "";
  const q = get("q").toLowerCase();
  const found = rows.filter((r) => !q || [r.number, r.title, r.title_ja, r.summary_line, r.body, ...((r.assignees as string[]) ?? [])].join(" ").toLowerCase().includes(q))
    .map((r) => {
      if (!q) return r;
      const exact = r.number.toLowerCase() === q;
      const inTitle = `${r.title} ${r.title_ja}`.toLowerCase().includes(q);
      return { ...r, hit: exact ? { field: "番号", text: r.number, exact: true } : inTitle ? { field: "題名", text: r.title } : { field: "本文", text: `…${r.body ?? r.summary_line}…`, page: 3 } };
    }).sort((a, b) => Number(Boolean((b as Row & { hit?: { exact?: boolean } }).hit?.exact)) - Number(Boolean((a as Row & { hit?: { exact?: boolean } }).hit?.exact)));
  const counts = { patent: 0, standard: 0, paper: 0, book: 0, lecture: 0, code_ref: 0, benchmark: 0, general: 0, research: 0 } as Record<string, number>;
  for (const r of found) counts[r.category] += 1;
  const category = get("category") || "patent";
  const want = category.split(",");      // 種類は複数選べる（空は all＝全部）。2026-12-13
  const scoped = found.filter((r) => want.includes("all") || want.includes(r.category));
  const count = (values: string[]) => Object.entries(values.reduce<Record<string, number>>((m, v) => { if (v) m[v] = (m[v] ?? 0) + 1; return m; }, {})).map(([name, n]) => ({ name, count: n }));
  const picked = scoped.filter((r) => (!get("section") || ((r.sections as string[]) ?? []).includes(get("section")))
    && (!get("assignee") || ((r.assignees as string[]) ?? []).includes(get("assignee"))) && (!get("publisher") || r.publisher === get("publisher"))
    && (!get("year") || String(r.year) === get("year")) && (!get("status") || r.status === get("status")));
  const perPage = Number(get("per_page") || 50), page = Number(get("page") || 1);
  const strip = (r: Row) => { const { body: _body, ...rest } = r; return rest; };
  return {
    items: picked.slice((page - 1) * perPage, page * perPage).map(strip), total: picked.length, page, per_page: perPage, pages: Math.max(1, Math.ceil(picked.length / perPage)),
    category, sort: get("sort") || (q ? "relevance" : "newest"), match: get("match") || "strict", q: get("q").trim(), counts,
    facets: {
      sections: Object.fromEntries(Object.keys(SECTIONS).map((s) => [s, scoped.filter((r) => ((r.sections as string[]) ?? []).includes(s)).length])),
      assignees: count(scoped.flatMap((r) => (r.assignees as string[]) ?? [])), years: count(scoped.map((r) => (r.year ? String(r.year) : ""))),
      publishers: count(scoped.map((r) => String(r.publisher ?? ""))), statuses: count(scoped.map((r) => String(r.status ?? ""))),
    },
    sections: SECTIONS, top: q ? found.slice(0, 6).map(strip) : [],
  };
}

const CSS = ".dx-pg{position:relative;container-type:inline-size;border:1px solid #ccc;width:100%;background:#fff;color:#111}.dx-pg .b{position:absolute;margin:0}";
const PAGE_HTML = `<div class="dx"><div class="dx-pg" data-page="1" style="aspect-ratio:595/842">
<h2 class="b" style="left:10%;top:5%;width:60%;height:3%;font-size:3cqw">ノードの順位付け方法</h2>
<p class="b" style="left:10%;top:10%;white-space:nowrap;height:2%;font-size:2cqw">表 1 に順位の例を示す。</p>
<div class="b" data-block="table" data-id="t1" style="left:10%;top:20%;width:60%;height:10%;font-size:2cqw"><table><tr><td>文書</td><td>順位</td></tr><tr><td>A</td><td>0.42</td></tr></table></div></div></div>`;
const PATENT_META = {
  category: "patent", pub_number: "特開2099-100001", pub_date: "2099-09-04", app_date: "2098-01-09", priority_date: "2097-01-10", app_number: "特願2098-004827",
  country: "JP", title: "Method for ranking nodes", title_ja: "ノードの順位付け方法", assignees: ["架空検索株式会社", "見本大学"], inventors: ["見本 太郎"],
  cpc: ["G06F16/951", "H04L67/02"], ipc: ["G06F17/30"], section: "G",
  summary: "リンクの構造から文書の重要度を計算する。引用の多い文書から張られたリンクほど重く数える。検索の結果をこの重要度で並べる。", summary_model: "見本モデル", summary_at: "2099-12-02 10:00",
  problem: "語の一致だけでは、質の高い文書を上位に出せない。", solution: "文書へのリンクを票とみなし、票を入れた文書の重要度で重みを付けて、繰り返し計算する。", effects: "多く参照される文書が上位に並び、検索の質が上がる。",
  claims: [{ n: 1, independent: true, depends_on: [], text: "リンクされた複数の文書を得る工程と、各文書に順位を割り当てる工程と、を備える方法。" },
    { n: 2, independent: false, depends_on: [1], text: "前記順位を繰り返し計算する、請求項 1 の方法。" },
    { n: 3, independent: true, depends_on: [], text: "請求項 1 の方法を実行する計算機。" }],
  independent_claims: [1, 3], citations: ["US0000001A"], cited_by: ["US0000002A", "US0000003A"], family: ["US0000004B1"], legal_status: "Expired",
  _from: { problem: "llm", solution: "llm", effects: "llm", assignees: "page", cpc: "page" }, source: { name: "gpatents", url: "" },
};
const STANDARD_META = {
  category: "standard", publisher: "FAA", doc_number: "AC 20-999X", title: "Airborne Software Assurance (sample)", title_ja: "機上ソフトウェアの開発保証（見本）",
  revision: "X", issue_date: "2099-07-21", status: "current", distribution: "A", summary: "機上ソフトウェアの開発保証の方法を示す。", scope: "機上のシステムと装置に載るソフトウェアに適用する。",
};

function detail(ref: string) {
  const row = ROWS.find((r) => r.ref === ref)!;
  const meta = ref === "patents:1" ? PATENT_META : ref === "standards:1" ? STANDARD_META : {};
  return {
    ref, title: `${row.number} ${row.title}`.trim(), collection: "見本", collection_kind: row.category, source: "x.pdf", url: "", sensitivity: "public", basis: "source_fact",
    ai_use: "allowed", text: "本文の見本。" + "説明の文。".repeat(30), text_truncated: false, chunk_count: 3, meta,
    identifiers: row.number ? [{ scheme: row.category === "standard" ? "standard" : "patent", value: row.number, edition: "", raw: row.number }] : [], references: [],
    assets: row.has_original ? [{ sha256: "b".repeat(64), role: "original", ord: 0, mime: "application/pdf", bytes: 1, url: "/x.pdf", meta: {} }] : [],
    annotations: [], analysis_kinds: {}, related: ref === "patents:1" ? [{ ref: "patents:2", relation: "cites", via: "", title: "核酸の配列を増やす方法", collection: "見本" }] : [],
  };
}

async function stub(page: Page, rows: Row[] = ROWS) {
  const calls: string[] = [];
  await page.route("**/api/v1/knowledge/assets/**", (route) => route.fulfill({ body: ONE_PX_WEBP, contentType: "image/webp" }));
  await page.route(/\/api\/v1\/knowledge\/documents(\?.*)?$/, (route) => {
    const url = new URL(route.request().url());
    calls.push(url.search);
    return route.fulfill({ json: listResponse(url, rows) });
  });
  await page.route("**/api/v1/knowledge/documents/**", (route) => {
    const url = new URL(route.request().url());
    const ref = decodeURIComponent(url.pathname.split("/documents/")[1].split("/")[0]);
    const rich = ref === "patents:1";
    if (url.pathname.endsWith("/copies")) return route.fulfill({ json: { copies: rich ? [
      { ref: "patents:1", number: "特開2099-100001", title: "ノードの順位付け方法", collection: "見本", sensitivity: "public", ai_use: "allowed", has_original: true, protected: false }, COPY] : [] } });
    if (url.pathname.endsWith("/ranges")) return route.fulfill({ json: { sections: [], english: false, allowed: true, chars: 40 } });   // 訳す・要約するの枠（knowledge-translate.spec で確かめる）
    if (url.pathname.endsWith("/original.webp")) return route.fulfill({ body: ONE_PX_WEBP, contentType: "image/webp" });
    if (url.pathname.endsWith("/rebuilt")) return route.fulfill({ json: { page: 1, mode: url.searchParams.get("mode") ?? "layout", css: CSS, html: PAGE_HTML } });
    if (url.pathname.endsWith("/layout")) return route.fulfill({ json: { layout: rich ? { engine: "light", page_count: 3,
      pages: [1, 2, 3].map((n) => ({ n, w: 595, h: 842, method: "text", tables: n === 1 ? 1 : 0, figures: n === 2 ? 1 : 0 })) } : null } });
    if (url.pathname.endsWith("/figures")) return route.fulfill({ json: { figures: rich ? [{ id: "f1", page: 2, kind: "drawing", caption: "図 1 リンクの構造", axis_text: "", bbox: [60, 100, 400, 380], url: `/api/v1/knowledge/assets/${"a".repeat(64)}` }] : [] } });
    if (url.pathname.endsWith("/tables")) return route.fulfill({ json: { tables: rich ? [{ id: "t1", page: 1, bbox: [60, 170, 420, 250], rows: [["文書", "順位"], ["A", "0.42"], ["B", "0.31"]] }] : [] } });
    return route.fulfill({ json: detail(ref) });
  });
  await stubDocumentSidecars(page);
  return calls;
}

async function noHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
}
const shot = (name: string) => `test-results/knowledge-library-${name}.png`;

for (const width of [1280, 320]) {
  for (const scheme of ["light", "dark"] as const) {
    test(`資料の管理: 特許の一覧を大分類と検索語で絞り、番号で直接開く（${width}px・${scheme}）`, async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
      await page.emulateMedia({ colorScheme: scheme });
      await establishSession(page, context);
      const calls = await stub(page);
      await page.goto("/knowledge");
      await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
      const library = page.getByTestId("library");
      // 最初は全部の種類。特許を選ぶと特許の一覧（分類のタブに件数）
      await library.getByRole("button", { name: /^特許 4$/ }).click();
      await expect(library.getByRole("button", { name: /^特許 4$/ })).toHaveAttribute("aria-pressed", "true");
      const list = library.getByTestId("library-list");
      await expect(list.getByRole("button")).toHaveCount(4);
      const first = list.getByRole("button").first();
      await expect(first).toContainText("特開2099-100001");
      await expect(first).toContainText("ノードの順位付け方法");
      await expect(first).toContainText("架空検索株式会社");
      await expect(first).toContainText("リンクの構造から文書の重要度を計算する。");   // 要約の 1 行目
      await expect(first.getByLabel("大分類 G 物理学")).toBeVisible();
      // 同じ公報の 2 つの文書（公開のページと手元の PDF）は 1 行。手元の PDF（守る資料）の印が出る
      await expect(first.getByTestId("library-copies")).toHaveText("手元の PDF あり（守る資料）");
      await expect(list.getByText("JPA2099100001")).toHaveCount(0);
      await expect(list.getByText("書誌のまだ無い公報")).toBeVisible();                   // 項目が無くても崩れない
      await noHorizontalOverflow(page);
      await page.screenshot({ path: shot(`patents-${width}-${scheme}`), fullPage: true });

      // 大分類で絞る（セクション名つきの札・件数）
      await library.getByRole("button", { name: "H 電気 2 件" }).click();
      await expect(list.getByRole("button")).toHaveCount(2);
      expect(calls.some((c) => c.includes("section=H"))).toBeTruthy();
      await expect(library.getByTestId("library-total")).toHaveText("2 件");
      await library.getByLabel("出願人").selectOption("架空電機株式会社");
      await expect(list.getByRole("button")).toHaveCount(1);
      await library.getByRole("button", { name: "絞り込みを外す" }).click();
      await expect(list.getByRole("button")).toHaveCount(4);

      // 絞り込みの欄に打つとすぐ絞る。この分類に無ければ、当たった分類へ移れる（候補の先出しは無い。言葉で探す窓は「探す」だけ）
      const box = library.getByRole("searchbox", { name: "一覧を絞り込む" });
      await expect(library.getByTestId("library-suggest")).toHaveCount(0);
      await box.fill("振動");
      await expect(library.getByTestId("library-total")).toContainText("0 件");
      await library.getByRole("button", { name: "規格に 1 件" }).click();
      await expect(list.getByRole("button")).toHaveCount(1);
      await expect(list.getByTestId("library-hit")).toContainText("振動と温度の試験");
      await expect(list.getByTestId("library-hit")).toContainText("本文 p.3");
      await expect(library.getByRole("button", { name: "規格を登録" })).toBeVisible();   // 規格の分類には登録の ＋
      await noHorizontalOverflow(page);
      await page.screenshot({ path: shot(`filter-${width}-${scheme}`) });

      // 番号で絞ると 1 件（番号が一致）。押すと詳細が開く
      await box.fill("特開2099-100038");
      const kinds = library.getByRole("group", { name: "資料の種類" });
      await kinds.getByRole("button", { name: /^規格/ }).click();           // 種類のチップは複数選べる: 規格を外し（全部）、特許を選ぶ
      await kinds.getByRole("button", { name: /^特許/ }).click();
      await expect(kinds.getByRole("button", { name: /^特許/ })).toHaveAttribute("aria-pressed", "true");
      await expect(list.getByRole("button")).toHaveCount(1);
      await expect(list.getByText("番号が一致")).toBeVisible();
      await list.getByRole("button").first().click();
      await expect(page.getByTestId("library-document").getByRole("heading", { name: "核酸の配列を増やす方法" })).toBeVisible();
      await expect(page).toHaveURL(/doc=patents%3A2/);
      // 一覧へ戻り、絞り込みの言葉を持って「探す」へ移れる
      await page.getByRole("button", { name: "一覧へ" }).click();
      await page.getByTestId("library").getByRole("searchbox", { name: "一覧を絞り込む" }).fill("振動");
      await page.getByTestId("library").getByRole("button", { name: "すべての種類から探す ›" }).click();
      await expect(page.getByRole("search").getByRole("searchbox")).toHaveValue("振動");
      await expect(page).not.toHaveURL(/tab=collections/);
    });
  }

  test(`資料の管理: 規格の一覧を発行元で絞る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    const calls = await stub(page);
    await page.goto("/knowledge?tab=collections&cat=standard");
    const library = page.getByTestId("library");
    const list = library.getByTestId("library-list");
    await expect(list.getByRole("button")).toHaveCount(2);
    const faa = list.getByRole("button").first();
    for (const text of ["FAA", "AC 20-999X", "機上ソフトウェアの開発保証（見本）", "現行", "機上ソフトウェアの開発保証の方法を示す。"]) await expect(faa).toContainText(text);
    await expect(list.getByRole("button").nth(1)).toContainText("廃止");
    await page.screenshot({ path: shot(`standards-${width}`), fullPage: true });
    await library.getByRole("group", { name: "発行元" }).getByRole("button", { name: /DoD/ }).click();
    await expect(list.getByRole("button")).toHaveCount(1);
    await expect(list.getByRole("button").first()).toContainText("MIL-STD-999Z");
    expect(calls.some((c) => c.includes("publisher=DoD"))).toBeTruthy();
    await noHorizontalOverflow(page);
  });

  for (const expert of [false, true]) {
    test(`資料の管理: 文書の詳細（要約・カード・見比べ・図と表）エキスパート${expert ? "入" : "切"}（${width}px）`, async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
      await page.emulateMedia({ colorScheme: expert ? "dark" : "light" });
      await presetExpert(page, expert);
      await establishSession(page, context);
      await stub(page);
      await page.goto("/knowledge?tab=collections");
      await page.getByTestId("library-list").getByRole("button").first().click();
      const doc = page.getByTestId("library-document");
      await expect(doc.locator("header").getByRole("heading", { name: "ノードの順位付け方法" })).toBeVisible();
      await expect(doc.getByText("Method for ranking nodes")).toBeVisible();              // 元の題名
      // 一覧で 1 件にまとめた同じ公報の、両方の出どころ（公開のページ・手元の PDF〔守る資料〕）。置き場所と参照はエキスパートだけ
      // 2026-12-04: 区画は 読む（既定）・概要・AI の道具。書誌・請求項・同じ公報の文書は「概要」、要約は区画の上に常に出る
      await expect(doc.getByTestId("doc-handling")).toContainText(/公開の資料|守る資料/);
      await doc.getByTestId("doc-tab-info").click();
      const copies = doc.getByTestId("doc-copies");
      await expect(copies.getByRole("button")).toHaveCount(2);
      await expect(copies.getByRole("button").first()).toContainText("表示中");
      await expect(copies.getByRole("button", { name: /JPA2099100001/ })).toContainText("守る資料");
      await expect(copies.getByText(/自分の PDF · patents:9/)).toHaveCount(expert ? 1 : 0);
      await expect(doc.getByTestId("doc-summary")).toContainText("引用の多い文書から張られたリンクほど重く数える。");
      const pso = doc.getByTestId("doc-pso");
      for (const label of ["課題", "解決手段", "効果"]) await expect(pso.getByRole("heading", { name: label, exact: true })).toBeVisible();
      const claims = doc.getByTestId("doc-claims");
      await expect(claims.getByRole("heading", { name: /独立請求項/ })).toContainText("全 3 項 · 独立 2 項");
      await expect(claims.getByRole("listitem")).toHaveCount(2);
      await claims.getByRole("button", { name: "従属項も含めて全部を見る" }).click();
      await expect(claims.getByRole("listitem")).toHaveCount(3);
      const facts = doc.getByTestId("doc-facts");
      for (const text of ["架空検索株式会社", "見本 太郎", "G06F16/951", "2099-09-04"]) await expect(facts).toContainText(text);
      // 細かい情報（出どころ・要約のモデル・座標・参照）はエキスパートのときだけ
      await expect(pso.getByText("ローカル LLM が本文から")).toHaveCount(expert ? 3 : 0);
      await expect(doc.getByText("見本モデル")).toHaveCount(expert ? 1 : 0);
      await expect(facts.getByText("patents:1")).toHaveCount(expert ? 1 : 0);

      // 元の PDF のページと軽量な原本を並べる（320px は上下）。ページ送りと拡大
      await doc.getByTestId("doc-tab-read").click();
      await doc.getByTestId("doc-read-original").click();
      const view = doc.getByTestId("rebuild-view");
      const orig = view.getByAltText("元の PDF の p.1");
      const html = view.getByTestId("rebuilt-html");
      await expect(html.getByText("0.42")).toBeVisible();
      await expect(view.getByText(/文字を直接取り出し/)).toHaveCount(expert ? 1 : 0);
      const a = await orig.boundingBox(), b = await html.boundingBox();
      if (width >= 768) expect(Math.abs((a?.y ?? 0) - (b?.y ?? 0))).toBeLessThan(40);
      else expect(b?.y ?? 0).toBeGreaterThan(a?.y ?? 0);
      await view.getByRole("button", { name: "拡大", exact: true }).click();
      await expect(view.getByTestId("rebuild-zoom")).toHaveText("150%");
      expect((await orig.boundingBox())?.width ?? 0).toBeGreaterThan((a?.width ?? 0) * 1.4);
      await noHorizontalOverflow(page);                                                    // 拡大は枠の中で送る（ページは横へ伸びない）
      await view.getByRole("button", { name: "次のページ" }).click();
      await expect(view.getByAltText("元の PDF の p.2")).toBeVisible();

      // 図と表の一覧
      await doc.getByTestId("doc-read-figures").click();
      const ft = doc.getByTestId("doc-figures-tables");
      await expect(ft.getByRole("button", { name: /図を拡大（p\.2 図 1 リンクの構造）/ })).toBeVisible();
      await ft.getByText("表 1").click();
      await expect(ft.getByRole("cell", { name: "0.31" })).toBeVisible();
      await expect(ft.getByText(/\[60, 170, 420, 250\]/)).toHaveCount(expert ? 1 : 0);
      await ft.getByRole("button", { name: /図を拡大/ }).click();
      await expect(page.getByRole("dialog", { name: "図の拡大" })).toBeVisible();
      await page.keyboard.press("Escape");
      await noHorizontalOverflow(page);
      await page.screenshot({ path: shot(`document-${width}-${expert ? "expert-dark" : "light"}`), fullPage: true });

      // 関係する文書へ移り、戻るボタンで前の文書へ戻る
      await doc.getByTestId("doc-tab-info").click();
      await doc.getByRole("button", { name: /核酸の配列を増やす方法/ }).click();
      await expect(page.getByTestId("library-document").getByRole("heading", { name: "核酸の配列を増やす方法" })).toBeVisible();
      // データの無い文書: 要約は「まだありません」、カードは出さない
      await expect(page.getByTestId("doc-summary")).toHaveCount(0);                        // 無い欄は出さない（概要に 1 行の案内だけ）
      await page.getByTestId("doc-tab-info").click();
      await expect(page.getByTestId("doc-summary-none")).toContainText("要約はまだありません");
      await expect(page.getByTestId("doc-pso")).toHaveCount(0);
      await expect(page.getByTestId("doc-claims")).toHaveCount(0);
      await expect(page.getByTestId("rebuild-view")).toHaveCount(0);
      await page.goBack();
      await expect(page.getByTestId("library-document").locator("header").getByRole("heading", { name: "ノードの順位付け方法" })).toBeVisible();
    });
  }

  test(`資料の管理: 規格の詳細と、文書が無いときの見せ方（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 720 : 900 });
    await establishSession(page, context);
    await stub(page);
    await page.goto("/knowledge?tab=collections&doc=standards%3A1");                       // 文書は URL で直接開ける
    const doc = page.getByTestId("library-document");
    await expect(doc.getByRole("heading", { name: "機上ソフトウェアの開発保証（見本）" })).toBeVisible();
    await doc.getByTestId("doc-tab-info").click();
    await expect(doc.getByTestId("doc-scope")).toContainText("機上のシステムと装置に載るソフトウェアに適用する。");
    for (const text of ["FAA", "AC 20-999X", "X", "2099-07-21", "現行", "A（公開）"]) await expect(doc.getByTestId("doc-facts")).toContainText(text);
    await expect(doc.getByTestId("doc-pso")).toHaveCount(0);
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`standard-document-${width}`), fullPage: true });

    await page.unrouteAll({ behavior: "wait" });
    await stub(page, []);
    await page.goto("/knowledge?tab=collections&cat=patent");
    const library = page.getByTestId("library");
    await expect(library.getByText(/特許公報はまだありません/)).toBeVisible();
    await expect(library.getByRole("button", { name: /^特許 0$/ })).toBeVisible();
    await noHorizontalOverflow(page);
    await page.screenshot({ path: shot(`empty-${width}`), fullPage: true });
    // コレクションの登録・取り込み・巡回・作り直しは「取り込みと設定」の中（今までの画面）
    await page.getByRole("button", { name: "入れる", exact: true }).click();
    await expect(page.getByRole("button", { name: "コレクション作成" })).toBeVisible();
    await expect(page.getByTestId("knowledge-add").getByTestId("add-file")).toBeVisible();   // 2026-12-04: 旧「取り込みと設定」は「入れる」（作り直しはエキスパート）
    await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
    await expect(page.getByTestId("library")).toBeVisible();
  });
}

test("資料の管理: 本物の API で見本の公報が一覧に出て、検索語で絞れる（差し替えなし）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await establishSession(page, context);
  const probe = await page.request.get("/api/v1/knowledge/documents?category=patent&per_page=1");   // 公報だけ（同じ環境で先に流れた試験が、番号の無い資料を入れていることがある）
  expect(probe.ok()).toBeTruthy();
  const total = (await probe.json()).total as number;
  test.skip(total === 0, "検証用インスタンスに見本の公報がありません");
  await page.goto("/knowledge?tab=collections&cat=patent");
  const library = page.getByTestId("library");
  const list = library.getByTestId("library-list");
  await expect(list.getByRole("button").first()).toBeVisible();
  await expect(library.getByTestId("library-total")).toHaveText(`${total.toLocaleString()} 件`);
  const number = ((await list.getByRole("button").first().locator(".font-mono").textContent()) ?? "").trim();
  expect(number).not.toBe("");
  await library.getByRole("searchbox", { name: "一覧を絞り込む" }).fill(number);
  await expect(library.getByTestId("library-total")).toContainText(/^1 件/);
  await expect(list.getByText("番号が一致")).toBeVisible();
  await list.getByRole("button").first().click();
  await expect(page.getByTestId("library-document")).toContainText(number);
  await expect(page.getByTestId("doc-handling")).toBeVisible();
});

test("評価用: 本物の API と取り込んだ題材で、資料の管理の画面を撮る", async ({ page, context }) => {
  const photoDir = process.env.LIBRARY_PHOTO_DIR;
  test.skip(!hasSession() || !photoDir, "評価用の環境変数が無い");
  test.setTimeout(300_000);
  if (process.env.LIBRARY_SEED) {   // 検証用インスタンスの一時の data へ題材を入れる（本番の data には入れない）
    execFileSync(process.env.LIBRARY_PYTHON ?? "python3", [process.env.LIBRARY_SEED, e2eDataDirectory()], { stdio: "inherit" });
  }
  fs.mkdirSync(photoDir!, { recursive: true });
  await establishSession(page, context);
  const snap = (name: string, full = true) => page.screenshot({ path: path.join(photoDir!, `${name}.png`), fullPage: full });
  for (const width of [1280, 320]) {
    for (const scheme of ["light", "dark"] as const) {
      const tag = `${width}-${scheme}`;
      const tall = (height: number) => page.setViewportSize({ width, height });   // 殻の中が送られるので、長い画面は窓を縦に伸ばして撮る
      await tall(width === 320 ? 2200 : 1300);
      await page.emulateMedia({ colorScheme: scheme });
      await page.addInitScript((on) => { try { localStorage.setItem("control-deck:commander-expert", on ? "1" : "0"); } catch { /* 既定のまま */ } }, false);
      await page.goto("/knowledge?tab=collections&cat=patent");
      const library = page.getByTestId("library");
      const list = library.getByTestId("library-list");
      await expect(list.getByRole("button").first()).toBeVisible({ timeout: 30_000 });
      await snap(`01-特許の一覧-${tag}`);
      await library.getByRole("group", { name: "大分類" }).getByRole("button", { name: /^G / }).click();
      await expect(library.getByRole("button", { name: "絞り込みを外す" })).toBeVisible();
      await page.waitForTimeout(400);
      await snap(`02-大分類Gで絞り込み-${tag}`);
      await library.getByRole("button", { name: "絞り込みを外す" }).click();
      const box = library.getByRole("searchbox", { name: "一覧を絞り込む" });
      await box.fill("database");
      await page.waitForTimeout(800);
      await page.screenshot({ path: path.join(photoDir!, `03-言葉で絞り込み-${tag}.png`), clip: { x: 0, y: 0, width, height: 900 } });
      await box.blur();
      await page.waitForTimeout(300);
      await snap(`04-検索で絞った一覧-${tag}`);
      await box.fill("US6285999B1");
      await expect(library.getByTestId("library-suggest").getByText("番号が一致 · Enter で開く")).toBeVisible();
      await page.screenshot({ path: path.join(photoDir!, `05-番号で直接開く-${tag}.png`), clip: { x: 0, y: 0, width, height: 700 } });
      await box.press("Enter");
      await tall(width === 320 ? 6400 : 3400);
      const doc = page.getByTestId("library-document");
      await expect(doc.getByTestId("doc-handling")).toBeVisible();
      if (await doc.getByTestId("doc-read-original").count()) await doc.getByTestId("doc-read-original").click();   // 2026-12-04: 見比べは「読む」の「原本」
      if (await doc.getByTestId("rebuild-view").count()) await expect(doc.getByTestId("rebuilt-html")).toBeVisible();
      await page.waitForTimeout(1200);
      await snap(`06-特許の詳細-${tag}`);
      if (await doc.getByTestId("rebuild-view").count()) {
        await doc.getByTestId("rebuild-view").scrollIntoViewIfNeeded();
        await doc.getByTestId("rebuild-view").screenshot({ path: path.join(photoDir!, `07-見比べ-${tag}.png`) });
        await doc.getByTestId("rebuild-view").getByRole("button", { name: "拡大", exact: true }).click();
        await page.waitForTimeout(600);
        await doc.getByTestId("rebuild-view").screenshot({ path: path.join(photoDir!, `08-見比べの拡大150-${tag}.png`) });
      }
      await tall(width === 320 ? 2200 : 1300);
      await page.goto("/knowledge?tab=collections&cat=standard");
      await expect(list.getByRole("button").first()).toBeVisible({ timeout: 30_000 });
      await snap(`09-規格の一覧-${tag}`);
      await library.getByRole("group", { name: "発行元" }).getByRole("button", { name: /^FAA/ }).click();
      await page.waitForTimeout(400);
      await snap(`10-規格を発行元FAAで絞り込み-${tag}`);
      await list.getByRole("button").first().click();
      await expect(doc.getByTestId("doc-handling")).toBeVisible();
      await page.waitForTimeout(600);
      await snap(`11-規格の詳細-${tag}`);
      await page.goto("/knowledge?tab=collections&cat=paper");
      await expect(library.getByTestId("library-total")).toHaveText(/件/);
      await page.waitForTimeout(400);
      await snap(`12-論文（データが少ないとき）-${tag}`);
    }
  }
  // エキスパート入（出どころ・座標・置き場所）
  await page.setViewportSize({ width: 1280, height: 3400 });
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/knowledge?tab=collections");
  await page.getByRole("switch", { name: "エキスパート" }).click();
  await page.getByTestId("library").getByRole("searchbox", { name: "一覧を絞り込む" }).fill("US6285999B1");
  await expect(page.getByTestId("library-list").getByText("番号が一致")).toBeVisible();
  await page.getByTestId("library-list").getByRole("button").first().click();
  await expect(page.getByTestId("library-document").getByTestId("doc-handling")).toBeVisible();
  await page.waitForTimeout(1200);
  await snap("13-特許の詳細-エキスパート入-1280-light");
});
