import fs from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";
import { mockSearch, type MockHit } from "./support/searchMock";

/** Knowledge › 探す・資料: 資料の種類の 1 本のチップ（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査）。
 *  目的: 「資料」を選んだときだけチップが出て、複数選べ（全部外すと資料の全部）、選ぶと API の types に渡ること。件数 0 のチップは隠し（まだ探していないときは全部出す）、
 *    前回の選択を覚えること。古い URL（kind=patent|standard|paper|book|general|research・kind=tech&tk=…・kind=essence）が資料＋そのチップ（要点はエキスパートのときだけ）へ読み替わること。
 *    結果の 1 件に種類の印（講座・参照コード・ベンチマーク）と家の中だけの印が出ること。「技術」「知識」のタブが無いこと。
 *    資料の画面（ライブラリ）も同じチップ・同じ名前・同じ並びで、Noesis にだけある講座などが同じ一覧に並び（題・種類・出どころ・家の中だけの印）、開くと Noesis の小さなシートが出ること。
 *    1280px・320px・ダークで横にはみ出さず、チップが切れない・重ならないこと。
 *  評価: GET /api/v1/search と GET /knowledge/documents を約束の形で差し替える。本物の種類の見分け・読み替えは backend の test_material_kinds.py・test_unified_search.py が見ている。
 *    評価用: KSEARCH_PHOTO_DIR を渡したとき、各状態の写真をそこへ撮る。
 *  対象: feature:knowledge, api:GET /api/v1/search, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/search/SearchHome.tsx, file:frontend/src/features/knowledge/library/Library.tsx, file:frontend/src/api/searchApi.ts
 *  根拠: 2026-12-13 利用者「探すの項目がめっちゃ増えてきてる。分けてる意味あるんですか？技術と知識とかほぼ同じことを言ってると思う。同じであれば統合してほしい。資料のところも、探すのところにないようなものもある。被っているものがあったら統一して」。 */

const PHOTO_DIR = process.env.KSEARCH_PHOTO_DIR ?? "";
const ALL_MATERIALS = "patent,standard,paper,book,lecture,code_ref,benchmark,general,research";
const noesis = { local: false, noesis: true };
const HITS: MockHit[] = [
  { ref: "patents:1", type: "patent", title: "流体の混合装置", title_ja: "流体の混合装置", matched_fields: ["title"], detail: { number: "特開2099-100001", assignees: ["架空検索株式会社"], problem: "流体の混ざりを均一にする。" } },
  { ref: "standards:1", type: "standard", title: "流体機器の試験方法（見本）", matched_fields: ["title"], detail: { publisher: "FAA", number: "AC 20-999X", revision: "X", status: "current" } },
  { ref: "noesis:n1", noesis_ref: "n1", origin: noesis, type: "lecture", title: "流体力学 第 3 回: 境界層の理論", excerpt: "…境界層の厚さと壁面せん断応力の式を導く…", protected: true, matched_fields: ["body"], detail: { media: "MIT OCW" } },
  { ref: "noesis:n2", noesis_ref: "n2", origin: noesis, type: "benchmark", title: "蓋駆動キャビティ流れの基準解（Re=1000）", excerpt: "…中心線の速度分布の参照値…", matched_fields: ["body"], detail: { media: "simbench" } },
  { ref: "noesis:n3", noesis_ref: "n3", origin: noesis, type: "code_ref", title: "icoFoam: 非圧縮流れソルバの参照実装", excerpt: "…PISO 法の圧力の式の組み立て…", matched_fields: ["body"], detail: { media: "simref" } },
];
const EMPTY_COUNTS = { patent: 0, standard: 0, paper: 0, book: 0, lecture: 0, code_ref: 0, benchmark: 0, general: 0, research: 0 };
const NAMES = ["特許", "規格", "論文", "本", "講座", "参照コード", "ベンチマーク", "一般", "調査"];

async function shot(page: Page, name: string) {
  if (!PHOTO_DIR) return;
  fs.mkdirSync(PHOTO_DIR, { recursive: true });
  await page.waitForTimeout(250);
  await page.screenshot({ path: `${PHOTO_DIR}/${name}.png` });
}
async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}
/** 資料の一覧（GET /knowledge/documents）。counts は渡した行から数える。category は複数（カンマ区切り）。 */
async function mockLibrary(page: Page, rows: Record<string, unknown>[]) {
  const asked: string[] = [];
  await page.route(/\/api\/v1\/knowledge\/documents\?/, async (route) => {
    const url = new URL(route.request().url());
    const category = url.searchParams.get("category") || "patent";
    asked.push(category);
    const want = category.split(",");
    const counts = { ...EMPTY_COUNTS } as Record<string, number>;
    for (const r of rows) counts[r.category as string] += 1;
    const items = rows.filter((r) => want.includes("all") || want.includes(r.category as string));
    await route.fulfill({ json: { items, total: items.length, page: 1, per_page: 50, pages: 1, category: want.includes("all") ? "" : category, categories: want.includes("all") ? [] : want,
      sort: "newest", match: "strict", q: "", counts, facets: { sections: {}, assignees: [], years: [], publishers: [], statuses: [] }, sections: {}, top: [] } });
  });
  return asked;
}
const base = { collection: "見本", sensitivity: "public", ai_use: "allowed", created: 1_800_000_000, has_original: false, has_summary: false, summary_line: "", title_ja: "", number: "", year: null };
const LIB_ROWS = [
  { ...base, ref: "patents:1", category: "patent", number: "特開2099-100001", title: "ノードの順位付け方法", date: "2099-09-04", section: "G", assignees: ["架空検索株式会社"] },
  { ...base, ref: "standards:1", category: "standard", number: "AC 20-999X", title: "機上ソフトウェアの開発保証（見本）", publisher: "FAA", revision: "X", status: "current", date: "2099-07-21" },
  { ...base, ref: "general:2", category: "general", title: "放熱の設計メモ", source: "memo.md", date: "" },
  { ...base, ref: "k:engineering/11", category: "lecture", origin: "noesis", ident: "ocw:mit/fluid", title: "流体力学の講義（見本）", source: "MIT OCW", collection: "engineering", sensitivity: "public", ai_use: "local_only", local_only: true, date: "2020-01-01", year: 2020 },
  { ...base, ref: "k:software/12", category: "code_ref", origin: "noesis", ident: "simref:of:icoFoam", title: "icoFoam の参照実装（見本）", source: "simref", collection: "software", date: "" },
];

for (const [width, scheme] of [[1280, "light"], [1280, "dark"], [320, "light"], [320, "dark"]] as const) {
  test(`Knowledge の探す: 資料のチップ（${width}px・${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 844 });
    await page.emulateMedia({ colorScheme: scheme });
    await presetExpert(page, false);
    await establishSession(page, context);
    await mockLibrary(page, []);
    await page.route("**/api/v1/knowledge/essences/search", (route) => route.fulfill({ json: { items: [], next_cursor: null, limit: 50, kinds: {} } }));
    const calls = await mockSearch(page, HITS, { noesis: "used" });
    const lastTypes = () => calls.filter((c) => c.types && c.types !== "lecture,code_ref,benchmark").at(-1)?.types;      // 講座・参照コード・ベンチマークの 3 つ全部の問いは、チップの件数を数える添えもの

    // まだ探していないとき: 資料のチップは全部出る（9 つ・表の順）。「技術」「知識」のタブは無い
    await page.goto("/knowledge?kind=materials");
    const tabs = page.getByRole("group", { name: "種類", exact: true });
    await expect(tabs.getByRole("button")).toHaveText(["すべて", "文書", "ニュース"]);
    const chips = page.getByRole("group", { name: "資料の種類" });
    await expect(chips.getByRole("button")).toHaveText(NAMES);
    await expect(page.getByRole("button", { name: /^(技術|知識)/ })).toHaveCount(0);
    await shot(page, `探す-資料-探す前-${width}-${scheme}`);

    // 探すと、当たった種類だけ（件数 0 の論文・本・一般・調査は隠す）。何も選ばない＝資料の全部
    await page.goto("/knowledge?kind=materials&q=" + encodeURIComponent("流体"));
    await expect(chips.getByRole("button")).toHaveText([/^特許\s*1$/, /^規格\s*1$/, /^講座\s*1$/, /^参照コード\s*1$/, /^ベンチマーク\s*1$/]);
    await expect(chips.getByRole("button", { pressed: true })).toHaveCount(0);
    expect(lastTypes()).toBe(ALL_MATERIALS);
    const results = page.getByTestId("search-results");
    await expect(results.getByRole("listitem")).toHaveCount(5);
    await expect(results.getByTestId("search-material")).toHaveText(["講座", "ベンチマーク", "参照コード"]);
    await expect(results.getByText("守る資料")).toHaveCount(1);                         // 守る資料の講座
    await shot(page, `探す-資料-全部-${width}-${scheme}`);

    // すべて・ニュースも同じ窓（写真だけ撮る。ニュースの見本は無いので 0 件の見せ方）
    await tabs.getByRole("button", { name: /^すべて/ }).click();
    await expect(results.getByRole("listitem")).toHaveCount(5);
    await shot(page, `探す-すべて-${width}-${scheme}`);
    await tabs.getByRole("button", { name: /^ニュース/ }).click();
    await expect(page.getByTestId("search-empty")).toBeVisible();
    await shot(page, `探す-ニュース-${width}-${scheme}`);
    await tabs.getByRole("button", { name: /^文書/ }).click();

    // 参照コードを選ぶ → その種類だけ。講座も足す → 2 つ（複数選べる）
    await chips.getByRole("button", { name: /^参照コード/ }).click();
    await expect(chips.getByRole("button", { name: /^参照コード/ })).toHaveAttribute("aria-pressed", "true");
    await expect(results.getByRole("listitem")).toHaveCount(1);
    expect(lastTypes()).toBe("code_ref");
    await chips.getByRole("button", { name: /^講座/ }).click();
    await expect(results.getByRole("listitem")).toHaveCount(2);
    expect(lastTypes()).toBe("lecture,code_ref");                                      // 表の順
    await shot(page, `探す-資料-選択-${width}-${scheme}`);

    // 前回の選択を覚える: 別の入口へ行って資料へ戻しても・画面を開き直しても同じ選択
    await tabs.getByRole("button", { name: /^すべて/ }).click();
    await expect(page.getByTestId("material-kinds")).toHaveCount(0);
    await tabs.getByRole("button", { name: /^文書/ }).click();
    await expect(chips.getByRole("button", { name: /^講座/ })).toHaveAttribute("aria-pressed", "true");
    await expect(chips.getByRole("button", { name: /^ベンチマーク/ })).toHaveAttribute("aria-pressed", "false");
    await page.goto("/knowledge?q=" + encodeURIComponent("流体") + "&kind=materials");
    await expect(chips.getByRole("button", { name: /^参照コード/ })).toHaveAttribute("aria-pressed", "true");

    // 全部外す＝資料の全部
    await chips.getByRole("button", { name: /^講座/ }).click();
    await chips.getByRole("button", { name: /^参照コード/ }).click();
    await expect(results.getByRole("listitem")).toHaveCount(5);
    expect(lastTypes()).toBe(ALL_MATERIALS);

    // 選んだチップは、件数が 0 になっても隠さない（外せるように）
    await page.goto("/knowledge?kind=materials&mk=book&q=" + encodeURIComponent("流体"));
    await expect(chips.getByRole("button", { name: /^本/ })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("search-empty")).toContainText("本は見つかりませんでした");
    await page.getByTestId("search-empty").getByRole("button", { name: "資料の全部で探す" }).click();
    await expect(results.getByRole("listitem")).toHaveCount(5);

    // 切れない・重ならない・はみ出さない
    await noOverflow(page);
    const boxes = await chips.getByRole("button").evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom }; }));
    for (const b of boxes) { expect(b.l).toBeGreaterThanOrEqual(0); expect(b.r).toBeLessThanOrEqual(width); }
    for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i], c = boxes[j];
      expect(a.r <= c.l + 0.5 || c.r <= a.l + 0.5 || a.b <= c.t + 0.5 || c.b <= a.t + 0.5).toBe(true);
    }
  });
}

test("Knowledge の探す: 古い URL は資料＋そのチップへ読み替わる", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await mockLibrary(page, []);
  await page.route("**/api/v1/knowledge/essences/search", (route) => route.fulfill({ json: { items: [], next_cursor: null, limit: 50, kinds: {} } }));
  const calls = await mockSearch(page, HITS, { noesis: "used" });
  const q = "&q=" + encodeURIComponent("流体");
  const pressed = async () => page.getByRole("group", { name: "資料の種類" }).getByRole("button", { pressed: true }).evaluateAll((els) => els.map((e) => e.getAttribute("data-kind")));

  for (const kind of ["patent", "standard", "paper", "book", "general", "research"]) {
    await page.goto(`/knowledge?kind=${kind}${q}`);
    await expect(page).toHaveURL(new RegExp(`kind=materials.*mk=${kind}$`));
    expect(await pressed()).toEqual([kind]);
  }
  await page.goto(`/knowledge?kind=tech&tk=lecture,code_ref${q}`);                    // 旧「技術」の選び（旧 code_ref＝参照コード）
  await expect(page).toHaveURL(/kind=materials.*mk=lecture%2Ccode_ref$/);
  expect(await pressed()).toEqual(["lecture", "code_ref"]);
  expect(calls.filter((c) => c.types !== "lecture,code_ref,benchmark").at(-1)?.types).toBe("lecture,code_ref");
  for (const url of [`/knowledge?kind=tech${q}`, `/knowledge?kind=tech&tk=all${q}`]) {     // tk が無い・all は技術の全部＝講座・参照コード・ベンチマーク
    await page.goto(url);
    await expect(page).toHaveURL(/kind=materials.*mk=lecture%2Ccode_ref%2Cbenchmark$/);
    expect(await pressed()).toEqual(["lecture", "code_ref", "benchmark"]);
  }
  await page.goto(`/knowledge?kind=news${q}`);                                        // ニュースはそのまま
  await expect(page).toHaveURL(/kind=news/);
  await page.goto(`/knowledge?kind=essence${q}`);                                     // エキスパートが切なら資料（前回の選択）
  await expect(page).toHaveURL(/kind=materials/);
  await expect(page.getByRole("group", { name: "種類", exact: true }).getByRole("button", { name: /^要点/ })).toHaveCount(0);
});

test("Knowledge の探す: エキスパートなら kind=essence は要点のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await presetExpert(page, true);
  await establishSession(page, context);
  await mockLibrary(page, []);
  await page.route("**/api/v1/knowledge/essences/search", (route) => route.fulfill({ json: { items: [], next_cursor: null, limit: 50, kinds: { problem: "課題" } } }));
  await mockSearch(page, HITS, { noesis: "used" });
  await page.goto("/knowledge?kind=essence&q=" + encodeURIComponent("流体"));
  await expect(page).toHaveURL(/kind=essence/);
  await expect(page.getByRole("group", { name: "種類", exact: true }).getByRole("button", { name: /^要点/ })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByLabel("要点の種類")).toBeVisible();
});

for (const [width, scheme] of [[1280, "light"], [1280, "dark"], [320, "light"], [320, "dark"]] as const) {
  test(`Knowledge の資料: 探すと同じチップ・Noesis の講座も同じ一覧（${width}px・${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 844 });
    await page.emulateMedia({ colorScheme: scheme });
    await presetExpert(page, false);
    await establishSession(page, context);
    const asked = await mockLibrary(page, LIB_ROWS);

    await page.goto("/knowledge?tab=collections");
    const kinds = page.getByTestId("library").getByRole("group", { name: "資料の種類" });
    // 件数 0 の種類（論文・本・ベンチマーク・調査）は隠す。並びは探すと同じ（特許・規格・講座・参照コード・一般）
    await expect(kinds.getByRole("button")).toHaveText([/^特許\s*1$/, /^規格\s*1$/, /^講座\s*1$/, /^参照コード\s*1$/, /^一般\s*1$/]);
    await expect(kinds.getByRole("button", { pressed: true })).toHaveCount(0);     // 最初は全部の種類（何も選ばない）
    expect(asked.at(-1)).toBe("all");
    await expect(page.getByTestId("library-list").getByRole("button")).toHaveCount(5);

    // 特許・講座・参照コードを選ぶ → 複数の種類の共通の列。Noesis の資料には「Noesis」と、守る資料の印
    await kinds.getByRole("button", { name: /^特許/ }).click();
    await kinds.getByRole("button", { name: /^講座/ }).click();
    await kinds.getByRole("button", { name: /^参照コード/ }).click();
    await expect(page).toHaveURL(/cat=patent%2Clecture%2Ccode_ref/);
    expect(asked.at(-1)).toBe("patent,lecture,code_ref");
    const list = page.getByTestId("library-list");
    await expect(list.getByRole("button")).toHaveCount(3);
    await expect(list.getByTestId("library-noesis-marks")).toHaveCount(2);
    await expect(list.getByText("守る資料")).toHaveCount(1);
    await shot(page, `資料-複数-${width}-${scheme}`);

    // 特許を外して講座だけ → 種類ごとの列。押すと Noesis の小さなシート（手元の詳細ではない）
    await kinds.getByRole("button", { name: /^特許/ }).click();
    await kinds.getByRole("button", { name: /^参照コード/ }).click();
    await expect(list.getByRole("button")).toHaveCount(1);
    await list.getByRole("button", { name: /流体力学の講義/ }).click();
    const sheet = page.getByTestId("noesis-preview");
    await expect(sheet).toContainText("講座");
    await expect(sheet).toContainText("守る資料");
    await expect(sheet).toContainText("ocw:mit/fluid");
    await shot(page, `資料-講座を開く-${width}-${scheme}`);
    await page.keyboard.press("Escape");

    // 全部外す＝資料の全部。URL は cat を持たない
    await kinds.getByRole("button", { name: /^講座/ }).click();
    await expect(page).not.toHaveURL(/cat=/);
    // 最初に開いたときと同じ問い（all）なので、キャッシュから出て新しい要求は出ない。5 件が全部の種類の印
    await expect(list.getByRole("button")).toHaveCount(5);
    await shot(page, `資料-全部-${width}-${scheme}`);
    await noOverflow(page);
    const boxes = await kinds.getByRole("button").evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right }; }));
    for (const b of boxes) expect(b.l).toBeGreaterThanOrEqual(-0.5);
    if (width === 1280) for (const b of boxes) expect(b.r).toBeLessThanOrEqual(width);
  });
}

for (const [width, scheme] of [[1280, "light"], [1280, "dark"], [320, "light"], [320, "dark"]] as const) {
  test(`Knowledge の入れる: 種類の名前は資料と同じ（${width}px・${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 844 });
    await page.emulateMedia({ colorScheme: scheme });
    await presetExpert(page, false);
    await establishSession(page, context);
    await mockLibrary(page, []);
    await page.goto("/knowledge?tab=add");
    const add = page.getByTestId("knowledge-add");
    await expect(add.getByTestId("add-book")).toContainText(/^本/);
    await expect(add.getByTestId("add-standard")).toContainText(/^規格/);
    await expect(add.getByTestId("add-patent")).toContainText(/^特許/);
    await expect(add.getByTestId("add-patent")).not.toContainText("特許公報");
    await noOverflow(page);
    await shot(page, `入れる-${width}-${scheme}`);
  });
}
