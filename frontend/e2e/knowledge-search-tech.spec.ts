import fs from "node:fs";
import { expect, test } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";
import { mockSearch, type MockHit } from "./support/searchMock";

/** Knowledge › 探す: 種類のタブ「技術」と、その下の小さなチップ（講座・実装・ベンチマーク）。
 *  目的: 「技術」を選んだときだけチップが出て、複数選べ（全部外すと技術の全部）、選ぶと API の kinds に渡ること。前回の選択を覚えること。
 *    結果の 1 件に資料の種類の印（講座・実装・ベンチマーク）と、家の中だけの印（守る資料）が出ること。1280px・320px・ダークで横にはみ出さず、チップが切れない・重ならないこと。
 *  評価: GET /api/v1/search を約束の形で差し替える（types=tech・kinds）。本物の絞り込みは backend の test_unified_search.py（types=tech）が見ている。
 *    評価用: KSEARCH_TECH_PHOTO_DIR を渡したとき、各状態の写真をそこへ撮る。
 *  対象: feature:knowledge, api:GET /api/v1/search, file:frontend/src/features/knowledge/search/SearchHome.tsx, file:frontend/src/api/searchApi.ts
 *  根拠: 2026-12-13 利用者「通常検索は分野ごとに選択できると思うので」「使い勝手が良くなるように」。講座・ベンチマーク・参照の実装が「一般」にまとまって選べなかった。 */

const PHOTO_DIR = process.env.KSEARCH_TECH_PHOTO_DIR ?? "";
const noesis = { local: false, noesis: true };
const TECH: MockHit[] = [
  { ref: "noesis:n1", noesis_ref: "n1", origin: noesis, type: "general", kind: "lecture", title: "流体力学 第 3 回: 境界層の理論", excerpt: "…境界層の厚さと壁面せん断応力の式を導く…", protected: true, matched_fields: ["body"], detail: { media: "MIT OCW" } },
  { ref: "noesis:n2", noesis_ref: "n2", origin: noesis, type: "general", kind: "benchmark", title: "蓋駆動キャビティ流れの基準解（Re=1000）", excerpt: "…中心線の速度分布の参照値…", matched_fields: ["body"], detail: { media: "simbench" } },
  { ref: "noesis:n3", noesis_ref: "n3", origin: noesis, type: "general", kind: "code_ref", title: "icoFoam: 非圧縮流れソルバの参照実装", excerpt: "…PISO 法の圧力の式の組み立て…", matched_fields: ["body"], detail: { media: "simref" } },
];

async function shot(page: import("@playwright/test").Page, name: string) {
  if (!PHOTO_DIR) return;
  fs.mkdirSync(PHOTO_DIR, { recursive: true });
  await page.waitForTimeout(250);
  await page.screenshot({ path: `${PHOTO_DIR}/${name}.png` });
}

for (const [width, scheme] of [[1280, "light"], [1280, "dark"], [320, "light"], [320, "dark"]] as const) {
  test(`Knowledge の探す: 技術のタブとチップ（${width}px・${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 800 : 844 });
    await page.emulateMedia({ colorScheme: scheme });
    await presetExpert(page, false);
    await establishSession(page, context);
    await page.route(/\/api\/v1\/knowledge\/documents\?/, (route) => route.fulfill({ json: {
      items: [], total: 0, page: 1, per_page: 5, pages: 1, category: "all", sort: "newest", match: "strict", q: "", counts: { patent: 0, standard: 0, paper: 0, book: 0, general: 0, research: 0 },
      facets: { sections: {}, assignees: [], years: [], publishers: [], statuses: [] }, sections: {}, top: [] } }));
    await page.route("**/api/v1/knowledge/essences/search", (route) => route.fulfill({ json: { items: [], next_cursor: null, limit: 50, kinds: {} } }));
    const asked: { types: string; kinds: string }[] = [];
    await mockSearch(page, [], { noesis: "used", before: async (route) => {
      const url = new URL(route.request().url());
      const types = url.searchParams.get("types") ?? "";
      const kinds = url.searchParams.get("kinds") ?? "";
      asked.push({ types, kinds });
      if (types !== "tech") return false;
      const want = kinds ? kinds.split(",") : [];
      const items = TECH.filter((h) => !want.length || want.includes(h.kind!)).map((h) => ({
        type: h.type, kind: h.kind, ref: h.ref, local_ref: "", noesis_ref: h.noesis_ref, title: h.title, title_ja: "", excerpt: h.excerpt, excerpt_marks: [], collection: "", sensitivity: "public",
        matched_fields: h.matched_fields, locator: {}, date: "", exact: false, protected: Boolean(h.protected), origin: { ...noesis, acquired_from: "" }, detail: h.detail }));
      await route.fulfill({ json: { items, related: [], total: items.length, page: 1, per_page: 20, pages: 1, more: false, facets: { types: { general: items.length } }, took_ms: 9, notes: [],
        query: { q: "流体", noesis: "used", noesis_used: true } } });
      return true;
    } });

    await page.goto("/knowledge?q=" + encodeURIComponent("流体"));
    const tabs = page.getByRole("group", { name: "種類", exact: true });
    await expect(tabs.getByRole("button", { name: /^技術/ })).toBeVisible();
    await expect(page.getByTestId("tech-kinds")).toHaveCount(0);                      // 技術を選ぶまでチップは出さない

    await tabs.getByRole("button", { name: /^技術/ }).click();
    const chips = page.getByRole("group", { name: "技術の種類" });
    await expect(chips.getByRole("button")).toHaveCount(3);
    const results = page.getByTestId("search-results");
    await expect(results.getByRole("listitem")).toHaveCount(3);
    expect(asked.at(-1)).toEqual({ types: "tech", kinds: "" });                       // 何も選ばない＝技術の全部
    await expect(results.getByTestId("search-material")).toHaveText(["講座", "ベンチマーク", "実装"]);
    await expect(results.getByText("守る資料")).toHaveCount(1);                         // 家の中だけの講座
    await expect(page.getByTestId("search-total")).toContainText("3 件");
    await shot(page, `技術-全部-${width}-${scheme}`);

    // 実装を選ぶ → その種類だけ・複数選べる
    await chips.getByRole("button", { name: "実装" }).click();
    await expect(chips.getByRole("button", { name: "実装" })).toHaveAttribute("aria-pressed", "true");
    await expect(results.getByRole("listitem")).toHaveCount(1);
    expect(asked.at(-1)).toEqual({ types: "tech", kinds: "code_ref" });
    await chips.getByRole("button", { name: "講座" }).click();
    await expect(results.getByRole("listitem")).toHaveCount(2);
    expect(asked.at(-1)).toEqual({ types: "tech", kinds: "lecture,code_ref" });
    await shot(page, `技術-選択-${width}-${scheme}`);

    // 前回の選択を覚える: 別のタブへ行って技術へ戻しても、同じ選択
    await tabs.getByRole("button", { name: /^すべて/ }).click();
    await expect(page.getByTestId("tech-kinds")).toHaveCount(0);
    await tabs.getByRole("button", { name: /^技術/ }).click();
    await expect(chips.getByRole("button", { name: "講座" })).toHaveAttribute("aria-pressed", "true");
    await expect(chips.getByRole("button", { name: "ベンチマーク" })).toHaveAttribute("aria-pressed", "false");
    await page.goto("/knowledge?kind=tech&q=" + encodeURIComponent("流体"));              // 画面を開き直しても
    await expect(page.getByRole("group", { name: "技術の種類" }).getByRole("button", { name: "実装" })).toHaveAttribute("aria-pressed", "true");

    // 全部外す＝技術の全部
    await chips.getByRole("button", { name: "講座" }).click();
    await chips.getByRole("button", { name: "実装" }).click();
    await expect(results.getByRole("listitem")).toHaveCount(3);
    expect(asked.at(-1)).toEqual({ types: "tech", kinds: "" });

    // 切れない・重ならない・はみ出さない
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    const boxes = await chips.getByRole("button").evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom }; }));
    for (const b of boxes) { expect(b.l).toBeGreaterThanOrEqual(0); expect(b.r).toBeLessThanOrEqual(width); }
    for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i], c = boxes[j];
      expect(a.r <= c.l + 0.5 || c.r <= a.l + 0.5 || a.b <= c.t + 0.5 || c.b <= a.t + 0.5).toBe(true);
    }
    await shot(page, `技術-外す-${width}-${scheme}`);
  });
}
