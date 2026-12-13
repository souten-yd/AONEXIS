import fs from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";
import { mockSearch, type MockHit } from "./support/searchMock";

/** Knowledge › 探す: 何も探していないときの入口・探している間・結果・0 件・エラーの見せ方。タブは「探す」と「資料」の 2 つ（探すの中の種類は すべて・文書・ニュース）。
 *
 *  2026-12-13 の整理（利用者「技術と知識とかほぼ同じことを言ってると思う。同じであれば統合してほしい」）: 探すの種類は すべて・資料・ニュース の 3 つ。
 *    資料を選ぶと 1 本のチップ（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査。件数 0 は隠す）。要点（旧「知識」）は普段は出さず、エキスパートの「要点」。
 *    チップの細かい動き（複数選び・前回の選択・古い URL の読み替え）は knowledge-search-materials.spec.ts。
 *
 *  2026-12-02 の整理（利用者「さがす、知識の管理とか規格とか特許とかあるけど機能被ってるのあるんじゃないか。整理して」）:
 *    4 タブ（探す・知識の横断・資料の管理・規格）→ 2 タブ。言葉で探す窓は「探す」だけで、知識（旧「知識の横断」）も同じ窓の種類の 1 つ。
 *    規格の登録は「資料 → 規格」の ＋。古い URL（?tab=cross・?tab=standards・?tab=collections）は新しい場所へ移る。
 *    同じ公報の 2 つの文書（公開のページと手元の PDF）は「資料」の一覧で 1 行（本物の API の確かめは backend の test_knowledge_library.py）。
 *    知識の比べる台は knowledge-essence-cross.spec.ts、規格の登録は knowledge.spec.ts が本物の API で見ている。
 *
 *  目的: 何も探していないときに「何も無い画面」にならず、入口（例の問い・分野ごとの件数・新しく入った資料・最近の検索）が
 *    出ること。例の問いを押すとその言葉で探すこと（番号は手元に実在する番号へ差し替わる）。種類のタブに当たった件数が出て、
 *    結果に種類ごとの要点（特許: 番号・出願人・要約／規格: 発行元・番号・版・状態／ニュース）と、当たった所の抜粋の強調が出ること。
 *    探している間・0 件・エラーがそれぞれ別の表示になること。検索のボタンが窓の中に収まり、周りと同じ高さであること
 *    （大きな丸いボタンにしない）。390・320・1280px、ライトとダークで横にはみ出さないこと。
 *  評価: 資料の一覧（GET /knowledge/documents）と検索（GET /api/v1/search。2026-12-04 に POST /knowledge/find から替えた）の応答を約束の形で差し替えて画面を確かめる。
 *    本物の検索を通す道は knowledge.spec.ts（規格を登録して番号で探す）が見ている。
 *    評価用: KSEARCH_PHOTO_DIR を渡したとき、各状態の写真をそこへ撮る。
 *  対象: feature:knowledge, api:GET /api/v1/search, api:GET /api/v1/knowledge/documents,
 *    file:frontend/src/features/knowledge/search/SearchHome.tsx, file:frontend/src/api/searchApi.ts
 *  根拠: 2026-12-02 利用者（iPhone の写真）「なんかレイアウトが杜撰。いい感じに見直して」「この状態だと、何も出てこないのが
 *    おかしいように見える」「丸がデカすぎ」。 */

const PHOTO_DIR = process.env.KSEARCH_PHOTO_DIR ?? "";
const base = { collection: "見本", sensitivity: "public", ai_use: "allowed", created: 1_800_000_000, has_original: false, has_summary: true, title_ja: "" };
const ROWS = [
  { ...base, ref: "patents:1", category: "patent", number: "特開2099-100001", title: "Method for ranking nodes", title_ja: "ノードの順位付け方法", date: "2099-09-04", year: 2099,
    assignees: ["架空検索株式会社", "見本大学"], summary_line: "リンクの構造から文書の重要度を計算する。", section: "G", has_original: true, local_pdf: true, local_pdf_protected: true,
    copies: [{ ref: "patents:9", number: "JPA2099100001", title: "JPA2099100001", collection: "自分の PDF", sensitivity: "confidential", ai_use: "local_only", has_original: true, protected: true }], body: "リンクされたデータベースの各ノードに、試験レベルごとの重要度の順位を割り当てる" },
  { ...base, ref: "patents:2", category: "patent", number: "特開2099-100038", title: "核酸の配列を増やす方法", date: "2098-07-28", year: 2098,
    assignees: ["架空バイオ株式会社"], summary_line: "特定の核酸の配列を繰り返し増やす。", body: "primer を使って配列を増幅する" },
  { ...base, ref: "standards:1", category: "standard", number: "AC 20-999X", title: "Airborne Software Assurance (sample)", title_ja: "機上ソフトウェアの開発保証（見本）",
    publisher: "FAA", revision: "X", status: "current", date: "2099-07-21", year: 2099, summary_line: "機上ソフトウェアの開発保証の方法を示す。", body: "開発保証の水準ごとに試験の目標を定める" },
  { ...base, ref: "standards:2", category: "standard", number: "MIL-STD-999Z", title: "環境試験の方法（見本）", publisher: "DoD", revision: "Z", status: "cancelled", date: "2098-01-31", year: 2098,
    summary_line: "装置の環境試験の方法を定める。", body: "振動と温度の試験の条件" },
  { ...base, ref: "general:1", category: "paper", number: "", title: "注意機構だけの系列変換（見本）", date: "", year: null, source: "paper.pdf", summary_line: "注意機構だけで系列を変換する。", body: "翻訳の試験で従来の方式を上回る" },
  { ...base, ref: "general:2", category: "general", number: "", title: "放熱の設計メモ", date: "", year: null, source: "memo.md", has_summary: false, summary_line: "", body: "熱抵抗と試験の条件" },
];
const NEWS = { ref: "news:7", title: "架空通信: 新しい試験設備が稼働", collection: "news", body: "架空市で新しい環境試験の設備が稼働した。" };

function matches(row: { number?: string; title: string; title_ja?: string; summary_line?: string; body?: string }, q: string) {
  return [row.number, row.title, row.title_ja, row.summary_line, row.body].join(" ").toLowerCase().includes(q.toLowerCase());
}

type Row = (typeof ROWS)[number] | typeof NEWS;
/** 見本の行 → 串刺し検索（GET /api/v1/search）の 1 件。番号がぴったりなら「番号が一致」、ほかは本文の抜粋つき。 */
function toHit(r: Row, q: string): MockHit {
  const row = r as Partial<(typeof ROWS)[number]> & typeof NEWS;
  const exact = Boolean(row.number) && row.number === q;
  return {
    ref: r.ref, type: row.category ?? "news", title: r.title, title_ja: row.title_ja, date: row.date, collection: r.collection, exact,
    excerpt: exact ? "" : `…${r.body}…`, matched_fields: exact ? ["number"] : ["body"],
    detail: { number: row.number, assignees: row.assignees, publisher: row.publisher, revision: row.revision, status: row.status,
      problem: row.category === "patent" ? row.summary_line : undefined, scope: row.category === "standard" ? row.summary_line : undefined, media: row.category ? undefined : "架空通信" },
  };
}
const ALL_MATERIALS = "patent,standard,paper,book,lecture,code_ref,benchmark,general,research";
const OLD_SCOPE: Record<string, string> = { "": "all", [ALL_MATERIALS]: "materials", patent: "patent", "news,thing,event": "news" };
/** 検索の差し替え。calls には { query, scope }（種類の指定を入口の名前で）を残す。講座・参照コード・ベンチマークだけを数える問い（Noesis の件数）は残さない。 */
async function searchRoute(page: Page, calls: { query: string; scope: string }[], pick: (q: string) => MockHit[], opts: { delayMs?: number; fail?: boolean } = {}) {
  await mockSearch(page, (call) => pick(call.q), { before: async (route, call) => {
    if (call.types !== "lecture,code_ref,benchmark") calls.push({ query: call.q, scope: OLD_SCOPE[call.types] ?? call.types });
    if (opts.delayMs) await new Promise((r) => setTimeout(r, opts.delayMs));
    if (opts.fail) { await route.fulfill({ status: 503, json: { detail: "検索の索引を読めません（見本のエラー）" } }); return true; }
    return false;
  } });
}

/** 資料の一覧と検索を差し替える。rows を空にすると資料の無い端末。find に渡った問いを calls に残す。 */
async function mockApis(page: Page, rows = ROWS, opts: { delayMs?: number; fail?: boolean; essences?: object[] } = {}) {
  const calls: { query: string; scope: string }[] = [];
  await page.route(/\/api\/v1\/knowledge\/documents\?/, async (route) => {
    const url = new URL(route.request().url());
    const q = (url.searchParams.get("q") ?? "").trim();
    const found = rows.filter((r) => !q || matches(r, q));
    const counts = { patent: 0, standard: 0, paper: 0, book: 0, lecture: 0, code_ref: 0, benchmark: 0, general: 0, research: 0 } as Record<string, number>;
    for (const r of found) counts[r.category] += 1;
    const perPage = Number(url.searchParams.get("per_page") || 50);
    const category = (url.searchParams.get("category") || "patent").split(",");
    const items = found.filter((r) => category.includes("all") || category.includes(r.category)).slice(0, perPage).map(({ body: _body, ...rest }) => (q && rest.number.toLowerCase() === q.toLowerCase() ? { ...rest, hit: { field: "番号", text: rest.number, exact: true } } : rest));
    await route.fulfill({ json: {
      items, total: items.length, page: 1, per_page: perPage, pages: 1, category: "all", sort: q ? "relevance" : "newest", match: "strict", q, counts,
      facets: { sections: { G: 1 }, assignees: [], years: [], publishers: [{ name: "FAA", count: 1 }, { name: "DoD", count: 1 }], statuses: [] }, sections: {}, top: [],
    } });
  });
  await page.route("**/api/v1/knowledge/essences/search", (route) => route.fulfill({ json: { items: opts.essences ?? [], next_cursor: null, limit: 50, kinds: { problem: "課題", principle: "原理" } } }));
  await searchRoute(page, calls, (q) => [...rows, ...(rows.length ? [NEWS] : [])].filter((r) => matches(r, q)).map((r) => toHit(r, q)), opts);
  return calls;
}

async function shot(page: Page, name: string) {
  if (!PHOTO_DIR) return;
  fs.mkdirSync(PHOTO_DIR, { recursive: true });
  await page.waitForTimeout(250);
  await page.screenshot({ path: `${PHOTO_DIR}/${name}.png` });
}
async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}

for (const width of [390, 320, 1280]) for (const scheme of ["dark", "light"] as const) {
  test(`Knowledge の探す: 入口 → 例の問いで探す → 種類ごとの結果（${width}px・${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 844 });
    await page.emulateMedia({ colorScheme: scheme });
    await presetExpert(page, false);
    await establishSession(page, context);
    const calls = await mockApis(page);
    await page.goto("/knowledge");

    // 入口: 何も探していなくても、例の問い・分野ごとの件数・新しく入った資料が出る（「何も無い画面」にしない）
    const entry = page.getByTestId("search-entry");
    await expect(entry.getByRole("button", { name: "特許 2 件の一覧を開く" })).toBeVisible();
    await expect(entry.getByRole("button", { name: "規格 2 件の一覧を開く" })).toBeVisible();
    await expect(entry.getByTestId("search-newest").getByRole("button")).toHaveCount(5);
    await expect(entry.getByRole("region", { name: "最近の検索" })).toHaveCount(0);   // まだ探していない
    await expect(entry.getByText("見本 · patents:1")).toHaveCount(0);                   // 置き場所と参照番号はエキスパートだけ
    await expect(page.getByText(/資料・特許・規格をまとめて探し/)).toHaveCount(0);   // 上の説明文はやめた
    // 例の番号は、手元に実在する番号に差し替わる
    await expect(entry.getByRole("button", { name: "例: 特許番号 特開2099-100001" })).toBeVisible();
    await expect(entry.getByRole("button", { name: "例: 規格番号 AC 20-999X" })).toBeVisible();
    // 検索のボタンは窓の中・周りと同じ高さ（大きな丸にしない）。案内の帯は 1 行（44px）
    const form = page.getByRole("search");
    const [formBox, buttonBox] = [await form.boundingBox(), await form.getByRole("button", { name: "探す", exact: true }).boundingBox()];
    expect(buttonBox!.height).toBeLessThanOrEqual(36);
    expect(buttonBox!.y).toBeGreaterThanOrEqual(formBox!.y);
    expect(buttonBox!.y + buttonBox!.height).toBeLessThanOrEqual(formBox!.y + formBox!.height);
    expect((await entry.getByRole("link", { name: "資料から知識、アイデアへ進む画面を開く" }).boundingBox())!.height).toBeLessThanOrEqual(48);
    await noOverflow(page);
    await shot(page, `後-空-${width}-${scheme}`);

    // 例の問い（言葉）を押すと、その言葉で探す
    await entry.getByRole("button", { name: "例: 言葉 静電気放電 試験レベル" }).scrollIntoViewIfNeeded();
    await page.unroute(/\/api\/v1\/search\?/);
    const calls2 = await mockFindOnly(page, "試験");   // 見本は「試験」に当たる行を返す
    await entry.getByRole("button", { name: "例: 言葉 静電気放電 試験レベル" }).click();
    const results = page.getByTestId("search-results");
    await expect(results).toBeVisible();
    expect(calls2[0]).toEqual({ query: "静電気放電 試験レベル", scope: "all" });
    expect(calls).toHaveLength(0);
    await expect(page.getByRole("search").getByRole("searchbox")).toHaveValue("静電気放電 試験レベル");
    await expect(page).toHaveURL(/[?&]q=/);
    // 入口は すべて・資料・ニュース の 3 つ（件数つき）。「すべて」のときはチップを出さない。結果に種類ごとの要点と抜粋の強調
    const kinds = page.getByRole("group", { name: "種類", exact: true });
    await expect(kinds.getByRole("button")).toHaveText([/^すべて\s*6$/, /^文書\s*5$/, /^ニュース\s*1$/]);
    await expect(page.getByTestId("material-kinds")).toHaveCount(0);
    const patent = results.getByRole("button", { name: "特開2099-100001 ノードの順位付け方法" });
    await expect(patent).toContainText("架空検索株式会社");
    await expect(patent).toContainText("ほか 1");
    await expect(patent).toContainText("課題");
    await expect(patent.getByTestId("search-origin")).toContainText("手元");   // 出どころの印（2026-12-04）
    await expect(patent.getByTestId("search-excerpt").locator("mark").first()).toHaveText("試験レベル");
    const standard = results.getByRole("button", { name: "AC 20-999X 機上ソフトウェアの開発保証（見本）" });
    await expect(standard).toContainText("FAA");
    await expect(standard).toContainText("版 X");
    await expect(standard).toContainText("現行");
    await expect(results.getByRole("button", { name: /架空通信/ })).toContainText("ニュース");
    await noOverflow(page);
    await shot(page, `後-結果-${width}-${scheme}`);

    // 資料を選ぶとチップが出る（当たった種類だけ。件数 0 の本・講座・参照コード・ベンチマーク・調査は隠す）→ 特許を選ぶとその種類だけ
    await kinds.getByRole("button", { name: /^文書/ }).click();
    const chips = page.getByRole("group", { name: "資料の種類" });
    await expect(chips.getByRole("button")).toHaveText([/^特許\s*1$/, /^規格\s*2$/, /^論文\s*1$/, /^一般\s*1$/]);
    await expect(results.getByRole("button")).toHaveCount(5);
    await chips.getByRole("button", { name: /^特許/ }).click();
    await expect(results.getByRole("button")).toHaveCount(1);
    await expect(page.getByTestId("search-total")).toContainText("1 件");

    // 検索語を消すと入口へ戻り、最近の検索に残る。押すともう一度探す
    await page.getByRole("button", { name: "検索語を消す" }).click();
    const recent = page.getByTestId("search-entry").getByRole("region", { name: "最近の検索" });
    await expect(recent.getByRole("button", { name: "静電気放電 試験レベル", exact: true })).toBeVisible();
    await shot(page, `後-空-最近の検索あり-${width}-${scheme}`);
    await recent.getByRole("button", { name: "静電気放電 試験レベル", exact: true }).click();
    await expect(page.getByTestId("search-results")).toBeVisible();
    await page.getByRole("button", { name: "検索語を消す" }).click();
    await recent.getByRole("button", { name: "「静電気放電 試験レベル」を履歴から消す" }).click();
    await expect(recent).toHaveCount(0);
  });
}

/** 検索だけ差し替える: どの問いにも、見本の中で term に当たる行を返す（例の問いの言葉が見本に無くても結果を出す）。 */
async function mockFindOnly(page: Page, term: string) {
  const calls: { query: string; scope: string }[] = [];
  await searchRoute(page, calls, () => [...ROWS, NEWS].filter((r) => matches(r, term)).map((r) => toHit(r, "")));
  // 項目の重ね（一覧の q つき）は、問いに関わらず見本の全部を返す
  await page.route(/\/api\/v1\/knowledge\/documents\?.*\bq=/, async (route) => {
    const items = ROWS.map(({ body: _body, ...rest }) => rest);
    await route.fulfill({ json: { items, total: items.length, page: 1, per_page: 60, pages: 1, category: "all", sort: "relevance", match: "strict", q: "",
      counts: { patent: 2, standard: 2, paper: 1, book: 0, lecture: 0, code_ref: 0, benchmark: 0, general: 1, research: 0 }, facets: { sections: {}, assignees: [], years: [], publishers: [], statuses: [] }, sections: {}, top: [] } });
  });
  return calls;
}

test("Knowledge の探す: 探している間・0 件・エラー・資料の無い端末・エキスパート", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "dark" });
  await presetExpert(page, false);
  await establishSession(page, context);

  // 探している間: 何を探しているかと骨組みを出す → 0 件: 言葉を添えて次の手を出す
  await mockApis(page, ROWS, { delayMs: 1200 });
  await page.goto("/knowledge");
  const box = page.getByRole("search").getByRole("searchbox");
  await box.fill("どこにも無い言葉");
  await box.press("Enter");
  await expect(page.getByTestId("search-loading")).toContainText("「どこにも無い言葉」を探しています");
  await expect(page.getByTestId("search-entry")).toHaveCount(0);
  await shot(page, "後-検索中-390-dark");
  const empty = page.getByTestId("search-empty");
  await expect(empty).toContainText("「どこにも無い言葉」に当たる資料・ニュースは見つかりませんでした");
  await expect(page.getByRole("group", { name: "種類", exact: true }).getByRole("button", { name: /^すべて\s*0$/ })).toBeVisible();
  await shot(page, "後-0件-390-dark");

  // ある種類では 0 件・ほかの種類にはある → その種類へ移るボタン
  await box.fill("振動");
  await box.press("Enter");
  await expect(page.getByTestId("search-results").getByRole("button")).toHaveCount(1);
  await page.getByRole("group", { name: "種類", exact: true }).getByRole("button", { name: /^文書/ }).click();
  await page.getByRole("group", { name: "資料の種類" }).getByRole("button", { name: /^特許/ }).click();
  await expect(page.getByTestId("search-empty")).toContainText("「振動」に当たる特許は見つかりませんでした");
  await shot(page, "後-0件-ほかの種類にある-390-dark");
  await page.getByTestId("search-empty").getByRole("button", { name: "規格に 1 件" }).click();
  await expect(page.getByTestId("search-results").getByRole("button", { name: /MIL-STD-999Z/ })).toBeVisible();

  // 番号の一致
  await box.fill("AC 20-999X");
  await box.press("Enter");
  await expect(page.getByTestId("search-results").getByRole("button", { name: /AC 20-999X/ })).toContainText("番号が一致");

  // エラー: 理由と「もう一度」
  await page.unrouteAll();
  await mockApis(page, ROWS, { fail: true });
  await box.fill("試験");
  await box.press("Enter");
  const error = page.getByTestId("search-error");
  await expect(error).toContainText("検索できませんでした");
  await expect(error.getByRole("button", { name: "もう一度" })).toBeVisible();
  await shot(page, "後-エラー-390-dark");
  await page.unrouteAll();
  await mockApis(page);
  await error.getByRole("button", { name: "もう一度" }).click();
  await expect(page.getByTestId("search-results")).toBeVisible();

  // 分野の件数を押すと「資料の管理」のその分類へ
  await page.getByRole("button", { name: "検索語を消す" }).click();
  await page.getByTestId("search-entry").getByRole("button", { name: "規格 2 件の一覧を開く" }).click();
  await expect(page).toHaveURL(/tab=collections/);
  await expect(page).toHaveURL(/cat=standard/);

  // 資料の無い端末: 件数は 0、取り込みへの案内
  await page.unrouteAll();
  await mockApis(page, []);
  await page.goto("/knowledge");
  await expect(page.getByTestId("search-no-documents")).toContainText("まだ資料がありません");
  await expect(page.getByTestId("search-entry").getByRole("button", { name: "例: 特許番号 US6285999B1" })).toBeVisible();
  await shot(page, "後-空-資料なし-390-dark");

  // エキスパート: 新しく入った資料の置き場所・参照番号が出る
  await page.unrouteAll();
  await mockApis(page);
  await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
  await page.addInitScript(() => { try { localStorage.setItem("control-deck:commander-expert", "1"); } catch { /* 既定のまま */ } });
  await page.goto("/knowledge");
  await expect(page.getByTestId("search-entry").getByText("見本 · patents:1")).toBeVisible();
  await shot(page, "後-空-エキスパート-390-dark");
});

const ESSENCES = ["試験の水準を上げると故障が見つかりやすい", "試験の前に温度をならす", "試験の記録を残す", "試験の順番を固定する"].map((summary, i) => ({
  essence_ref: `patents:${i + 1}`, item_index: 0, doc_ref: `patents:${i + 1}`, doc_title: i % 2 ? "核酸の配列を増やす方法" : "ノードの順位付け方法",
  kind: i % 2 ? "principle" : "problem", summary, quote: `引用 ${i + 1}`, reviewed_at: 1_800_000_000,
}));

for (const width of [390, 320, 1280]) for (const scheme of ["dark", "light"] as const) {
  test(`Knowledge の 2 タブ: 要点はエキスパートだけ・古い URL の移り先・資料の一覧（${width}px・${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 844 });
    await page.emulateMedia({ colorScheme: scheme });
    await presetExpert(page, false);
    await establishSession(page, context);
    await mockApis(page, ROWS, { essences: ESSENCES });

    // 入口は「探す」「資料」「入れる」。説明文は出さない
    await page.goto("/knowledge");
    const tabs = page.getByRole("button", { name: "探す", exact: true }).first().locator("xpath=..");
    await expect(tabs.getByRole("button")).toHaveText(["探す", "資料", "入れる"]);   // 2026-12-04: 入口は 3 つ
    await expect(page.getByText(/資料・特許・規格をまとめて探し/)).toHaveCount(0);

    // 普段の画面に「知識」「技術」は無い: すべて・資料・ニュースだけ。要点は「すべて」の下にも出さない（機能は消さない。エキスパートの「要点」と資料の詳細）
    const box = page.getByRole("search").getByRole("searchbox");
    await box.fill("試験");
    await box.press("Enter");
    const kinds = page.getByRole("group", { name: "種類", exact: true });
    await expect(kinds.getByRole("button")).toHaveText([/^すべて\s*6$/, /^文書\s*5$/, /^ニュース\s*1$/]);
    await expect(page.getByTestId("search-results").getByRole("button")).toHaveCount(6);
    await expect(page.getByTestId("search-essences")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "知識をすべて見る" })).toHaveCount(0);
    await shot(page, `後-結果-すべて-${width}-${scheme}`);

    // エキスパート: 「要点」が足される。種類を選ぶと要点の一覧（比べる台にのせられる）
    await page.getByRole("switch", { name: "エキスパート" }).click();
    await expect(kinds.getByRole("button")).toHaveText([/^すべて\s*6$/, /^文書\s*5$/, /^ニュース\s*1$/, /^要点$/]);
    await kinds.getByRole("button", { name: /^要点/ }).click();
    await expect(page).toHaveURL(/kind=essence/);
    const cards = page.getByTestId("search-essences").getByRole("listitem");
    await expect(cards).toHaveCount(4);
    await expect(page.getByTestId("search-results")).toHaveCount(0);
    await cards.nth(0).getByRole("button", { name: "比べる台にのせる" }).click();
    const tray = page.getByTestId("compare-tray");
    await expect(tray).toContainText("比べる台 1/3");
    await expect(tray.getByRole("button", { name: "比べる", exact: true })).toBeDisabled();   // 別の文献 2 件から
    await cards.nth(1).getByRole("button", { name: "比べる台にのせる" }).click();
    await expect(tray.getByRole("button", { name: "比べる", exact: true })).toBeEnabled();
    await noOverflow(page);
    await shot(page, `後-結果-要点と比べる台-エキスパート-${width}-${scheme}`);
    await page.getByRole("switch", { name: "エキスパート" }).click();      // エキスパートを切ると、要点の画面は資料へ移る（見えない入口に取り残さない）
    await expect(page).toHaveURL(/kind=materials/);
    await expect(kinds.getByRole("button", { name: /^要点/ })).toHaveCount(0);

    // 古いタブの URL は新しい場所へ（ブックマークが切れない）
    await page.goto("/knowledge?tab=cross");
    await expect(page).toHaveURL(/\/knowledge\?kind=materials&mk=/);   // エキスパートが切なので、要点ではなく資料
    await page.goto("/knowledge?tab=standards");
    await expect(page).toHaveURL(/\/knowledge\?tab=collections&cat=standard$/);
    // 資料 › 規格: 登録の ＋ はここ。言葉で探す窓は無く、一覧の絞り込みだけ
    const library = page.getByTestId("library");
    await expect(library.getByRole("button", { name: "規格を登録" })).toBeVisible();
    await expect(library.getByRole("searchbox", { name: "一覧を絞り込む" })).toBeVisible();
    await expect(page.getByRole("search")).toHaveCount(0);
    await expect(library.getByTestId("library-list").getByRole("button")).toHaveCount(2);
    await noOverflow(page);
    await shot(page, `後-資料-規格-${width}-${scheme}`);
    // 資料 › 特許: 同じ公報は 1 行（手元の PDF〔守る資料〕の印）
    await page.goto("/knowledge?tab=collections&cat=patent");
    await expect(page).toHaveURL(/\/knowledge\?tab=collections&cat=patent$/);
    await expect(library.getByTestId("library-list").getByRole("button")).toHaveCount(2);
    await expect(library.getByTestId("library-copies")).toHaveText("手元の PDF あり（守る資料）");
    await expect(library.getByRole("button", { name: "規格を登録" })).toHaveCount(0);
    await noOverflow(page);
    await shot(page, `後-資料-特許-${width}-${scheme}`);
  });
}
