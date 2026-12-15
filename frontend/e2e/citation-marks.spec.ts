import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { annotate, citationMatches, highlightParts, numberMatches, parseCitationIds, textFragmentUrl } from "../src/features/knowledge/citations";

/** 出典の印（[R12]）・数値の根拠の印（?）。
 *  目的（利用者 2026-12-03「数値などに引用マークをつけてタップすると移動できるように」「エビデンスの確認と紐付けデータの保存は重要」）:
 *  - 解析（画面なしの単体）: [R1]・[R1, R3]・全角［R1］・数値＋単位・根拠なしの印・Text Fragment（守る資料には付けない）。
 *  - 画面（調査の詳細。チャットの回答も同じ部品）: 印を押す → 小窓（種類・抜き書きの数値を強調）→ 「出典へ移動」で Text Fragment つきの新しいタブ・
 *    「一覧の項目へ」で一覧の項目を強調。根拠のない数値の「?」を押すと根拠なしの説明。320px と 1280px で横にはみ出さない。
 *  対象: feature:knowledge, file:frontend/src/features/knowledge/CitationMarks.tsx, file:frontend/src/features/knowledge/citations.ts */

const all = () => true;

test("解析: 出典の印は半角・全角・複数番号を読む", () => {
  expect(parseCitationIds("R1, R3")).toEqual(["R1", "R3"]);
  expect(parseCitationIds("R1, 3")).toEqual(["R1", "R3"]);
  expect(citationMatches("損失は 3.2 dB［R12］です。[R1, R3]").map((m) => m.ids)).toEqual([["R12"], ["R1", "R3"]]);
  expect(citationMatches("配列 a[0] と [1]").length).toBe(0);
});

test("解析: 数値は数＋単位だけ（年・番号は数えない）", () => {
  const found = (t: string) => numberMatches(t).map((n) => n.text);
  expect(found("効率は 80% で、損失 3.2 dB、幅 5 µm、価格 1,200 円、2.4 GHz。")).toEqual(["80%", "3.2 dB", "5 µm", "1,200 円", "2.4 GHz"]);
  expect(found("2026 年に 3 つの案。第 2 章。R1 と A4")).toEqual([]);
});

test("解析: 印のある文の数値は印が根拠、無い文は根拠なしの印、結び付きがあればその根拠", () => {
  const known = (id: string) => ["R1", "R3"].includes(id);
  const a = annotate("損失は 3.2 dB です[R1]。幅は 5 µm です。", { numbers: true, known });
  expect(a.filter((s) => s.t === "cite").length).toBe(1);
  expect(a.filter((s) => s.t === "nocite").map((s) => (s as { num: string }).num)).toEqual(["5 µm"]);
  const cite = a.find((s) => s.t === "cite") as { near: string[] };
  expect(cite.near).toEqual(["3.2 dB"]);
  const b = annotate("幅は 5 µm です。", { numbers: true, known, fallbackIds: ["R3"] });
  expect(b.find((s) => s.t === "cite")).toMatchObject({ ids: ["R3"], near: ["5 µm"] });
  // 句点の後ろに付いた印も、前の文の根拠
  expect(annotate("損失は 3.2 dB です。[R1]", { numbers: true, known }).some((s) => s.t === "nocite")).toBe(false);
  // 引けない番号の印は文字のまま
  expect(annotate("x [R99]", { numbers: true, known }).every((s) => s.t === "text")).toBe(true);
  expect(annotate("幅は 5 µm", { numbers: false, known }).every((s) => s.t === "text")).toBe(true);
  void all;
});

test("解析: DeepResearch の [1]・[1, 3]（数字だけ）は出典の一覧がある本文だけで印にする", () => {
  const known = (id: string) => ["1", "2"].includes(id);
  expect(citationMatches("[1] と [1, 3]", false).length).toBe(0);
  expect(citationMatches("a [1]。b［1, 2］", true).map((m) => m.ids)).toEqual([["1"], ["1", "2"]]);
  expect(parseCitationIds("R1, 3", true)).toEqual(["R1", "R3"]);
  const segs = annotate("効率は 80 % です [3]。ずれは 1 mm [1, 2]。", { numbers: true, known, numeric: true });
  // 一覧に無い [3] は印にしない（文字のまま）。その文の数値は根拠なし。[1, 2] は印
  expect(segs.filter((g) => g.t === "cite").map((g) => (g as { ids: string[] }).ids)).toEqual([["1", "2"]]);
  expect(segs.filter((g) => g.t === "nocite").length).toBe(1);
  expect(segs.map((g) => (g.t === "text" ? g.s : "")).join("")).toContain("[3]");
});

test("解析: 印の前後の隙間は詰める・未検証の数値は ? と区別する", () => {
  const known = () => true;
  const segs = annotate("80 % に下がる [R1] 。", { numbers: true, known });
  expect(segs.map((g) => (g.t === "text" ? g.s : "|")).join("")).toBe("80 % に下がる|。");
  const un = annotate("幅は 5 µm です。", { numbers: true, known, fallbackIds: ["R1"], unchecked: true });
  expect(un.find((g) => g.t === "nocite")).toMatchObject({ unchecked: true, ids: ["R1"], num: "5 µm" });
  expect(un.some((g) => g.t === "cite")).toBe(false);
});

test("解析: 抜き書きの該当の数値を強調・Text Fragment は公開の Web にだけ", () => {
  expect(highlightParts("効率は 80 % から 5 mm で下がる", ["5 mm"]).filter((p) => p.hit).map((p) => p.s)).toEqual(["5 mm"]);
  const web = { id: "R1", title: "t", kind: "web" as const, url: "https://example.com/a", excerpt: "位置ずれが 5 mm を超えると効率が下がる" };
  expect(textFragmentUrl(web, ["5 mm"])).toContain("#:~:text=");
  expect(textFragmentUrl({ ...web, protectedDoc: true }, ["5 mm"])).toBe("https://example.com/a");
  expect(textFragmentUrl({ ...web, kind: "patent" }, ["5 mm"])).toBe("https://example.com/a");
  expect(textFragmentUrl({ ...web, url: undefined }, [])).toBeNull();
});

const PAGE = "ワイヤレス給電の効率は、コイルの位置ずれが 5 mm を超えると 80 パーセントから急に下がる。光学センサで位置を合わせると、ずれを 1 mm 以内に抑えられる。";
for (const width of [1280, 320]) {
  test(`出典の印: 押す → 小窓 → 出典へ移動・一覧の項目へ・根拠なしの ?（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    const res = await page.request.post("/api/v1/knowledge/research", {
      headers: { "X-Requested-With": "ControlDeck" },
      data: { question: `印の確認（${width}）`, answer: "位置ずれが 5 mm を超えると効率が下がる [R1]。センサの損失は 3 dB です。",
        evidence: [{ type: "web", label: "R1", title: "給電の効率の資料", url: `https://example.com/cite-${width}`, excerpt: PAGE.slice(0, 60), body: PAGE }] },
    });
    expect(res.status()).toBe(201);
    await page.goto("/knowledge?tab=collections&cat=research");
    await page.getByRole("button", { name: new RegExp(`印の確認（${width}）`) }).first().click();
    const answer = page.getByTestId("research-answer");
    const mark = answer.getByTestId("cite-mark").first();
    await expect(mark).toHaveAttribute("aria-label", "出典 R1");
    const box = await mark.boundingBox();
    expect(box!.width).toBeGreaterThanOrEqual(24);
    expect(box!.height).toBeGreaterThanOrEqual(24);
    const shot = process.env.CITE_SHOT_DIR;
    if (shot) fs.mkdirSync(shot, { recursive: true });
    if (shot) await page.screenshot({ path: path.join(shot, `cite-answer-${width}.png`) });
    await mark.click();
    const card = page.getByTestId("cite-card");
    await expect(card.getByTestId("cite-kind")).toHaveText("Web");
    await expect(card).toContainText("給電の効率の資料");
    await expect(card.getByTestId("cite-excerpt").locator("mark").first()).toContainText("5 mm");
    if (shot) await page.screenshot({ path: path.join(shot, `cite-sheet-${width}.png`) });
    // 知識の資料になっている根拠は、資料の画面の該当箇所（抜き書きに印）へ（Web の Text Fragment は解析の試験と、資料の無い出典で）
    await card.getByTestId("cite-go").click();
    await expect(page.getByTestId("cite-sheet")).toHaveCount(0);
    await expect(page.getByTestId("doc-focus-body").locator("mark")).toContainText("ワイヤレス給電の効率は");
    if (shot) await page.screenshot({ path: path.join(shot, `cite-doc-${width}.png`) });
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("doc-focus-body")).toHaveCount(0);
    await mark.click();
    await page.getByTestId("cite-list").click();
    await expect(page.locator('[data-cite-id="R1"]')).toHaveClass(/cite-flash/);
    await answer.getByTestId("nocite-mark").first().click();
    await expect(page.getByTestId("cite-none")).toContainText("3 dB");
    if (shot) await page.screenshot({ path: path.join(shot, `cite-none-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}

const REPORT = "ワイヤレス給電の効率は 80 % を超える [1] 。位置ずれは 1 mm 以内に収まる [1, 2]。重量は 3 kg である。";
for (const width of [1280, 320]) {
  test(`DeepResearch のレポート: [1]・[1, 2] が印になり、小窓・一覧の項目へ・根拠なしの ?（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    const sources = [
      { reference_id: "R7", title: "給電の効率の資料", url: "https://example.com/wpt", kind: "page", excerpt_preview: "コイルの位置ずれが 5 mm を超えると効率は 80 % から下がる。" },
      { reference_id: "R9", title: "位置合わせの論文", url: "https://example.com/paper", kind: "paper", excerpt_preview: "光学センサでずれを 1 mm 以内に抑えた。" },
    ];
    const m = (id: string, role: string, content: string, meta = {}) => ({ id, role, content, thinking: "", status: "completed", job_id: null, model: "", error: "", meta, created_at: "2026-12-03T00:00:00Z" });
    await page.route(/\/api\/v1\/chat\/conversations\/dr\/messages$/, (route) => route.fulfill({ json: {
      conversation: { id: "dr", title: "レポート" }, messages: [m("u1", "user", "給電の効率は"), m("a1", "assistant", REPORT, { sources, mode: "deep" })] } }));
    await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "dr"));
    await page.goto("/assistant");
    const shell = page.locator("[data-assistant-shell]");
    const marks = shell.getByTestId("cite-mark");
    await expect(marks).toHaveCount(2);
    await expect(marks.nth(1)).toHaveAttribute("aria-label", "出典 1, 2");
    await expect(shell.locator("details[data-cite-list]")).not.toHaveAttribute("open", "");     // 一覧は既定で閉じている
    const paragraph = shell.locator("p", { has: page.getByTestId("cite-mark") }).first();
    expect(((await paragraph.textContent()) ?? "")).not.toMatch(/\s。/);   // 印の後ろの句点の前に隙間を出さない
    const shot = process.env.CITE_SHOT_DIR;
    if (shot) { fs.mkdirSync(shot, { recursive: true }); await page.screenshot({ path: path.join(shot, `cite-report-${width}.png`) }); }
    await marks.first().click();
    const card = page.getByTestId("cite-card");
    await expect(card).toHaveCount(1);
    await expect(card.getByTestId("cite-kind")).toHaveText("Web");
    await expect(card.getByTestId("cite-excerpt").locator("mark").first()).toContainText("80 %");
    await page.getByTestId("cite-list").click();
    await expect(shell.locator('[data-cite-id="R7"]')).toHaveClass(/cite-flash/);
    await marks.nth(1).click();
    await expect(page.getByTestId("cite-card")).toHaveCount(2);
    await expect(page.getByTestId("cite-kind").nth(1)).toHaveText("論文");
    await page.keyboard.press("Escape");
    await shell.getByTestId("nocite-mark").first().click();
    await expect(page.getByTestId("cite-none")).toContainText("3 kg");
    if (shot) await page.screenshot({ path: path.join(shot, `cite-report-none-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}

for (const width of [1280, 320]) {
  test(`調査の主張: 未検証の数値は「未」の印、根拠なしの数値は「?」（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    const res = await page.request.post("/api/v1/knowledge/research", {
      headers: { "X-Requested-With": "ControlDeck" },
      data: { question: `未検証の印（${width}）`, answer: "位置ずれが 5 mm を超えると効率が下がる [R1]。重さは 3 kg だ [R1]。",
        claims: [
          { text: "位置ずれが 5 mm を超えると効率が下がる", evidence: [{ id: "e1", quote: "位置ずれが 5 mm を超えると", at: 0 }], verdict: { label: "not_checked", scores: {}, note: "", by: "", at: "" } },
          { text: "重さは 3 kg だ", evidence: [{ id: "e1", quote: "", at: -1 }], verdict: { label: "not_found", scores: {}, note: "", by: "", at: "" } },
        ],
        evidence: [{ id: "e1", type: "web", label: "R1", title: "給電の効率の資料", url: `https://example.com/unchecked-${width}`, excerpt: PAGE.slice(0, 60), body: PAGE }] },
    });
    expect(res.status()).toBe(201);
    await page.goto("/knowledge?tab=collections&cat=research");
    await page.getByRole("button", { name: new RegExp(`未検証の印（${width}）`) }).first().click();
    const claims = page.getByTestId("research-claims");
    const un = claims.getByTestId("unchecked-mark");
    await expect(un).toHaveCount(1);
    await expect(un).toHaveAttribute("aria-label", "未検証 5 mm");
    await expect(claims.getByTestId("nocite-mark")).toHaveCount(1);
    await expect(claims.getByTestId("cite-mark")).toHaveCount(0);
    const shot = process.env.CITE_SHOT_DIR;
    if (shot) { fs.mkdirSync(shot, { recursive: true }); await page.screenshot({ path: path.join(shot, `cite-unchecked-${width}.png`) }); }
    await un.click();
    await expect(page.getByTestId("cite-unchecked")).toContainText("まだ確かめていません");
    await expect(page.getByTestId("cite-card")).toHaveCount(1);          // 結び付いた出典は小窓で見られる
    if (shot) await page.screenshot({ path: path.join(shot, `cite-unchecked-sheet-${width}.png`) });
    await page.keyboard.press("Escape");
    await claims.getByTestId("nocite-mark").click();
    await expect(page.getByTestId("cite-none")).toContainText("3 kg");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}


test("mixed named citation families do not infer a naked number", () => {
  expect(citationMatches("[D1, R2, 3]")[0]).toMatchObject({ ids:["D1","R2"], ambiguous:["3"] });
  expect(citationMatches("[D1,3] [R2,3]").map(x=>x.ids)).toEqual([["D1","D3"],["R2","R3"]]);
  const known = (id:string) => ["D1","D3","R2","R3","3"].includes(id);
  expect(annotate("[D1,R2,3]", {known,numbers:true,numeric:true})).toMatchObject([
    {t:"cite",ids:["D1","R2"]},{t:"text",s:" [3]"},
  ]);
});
