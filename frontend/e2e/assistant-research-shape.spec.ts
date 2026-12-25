// 目的: 調査の深さと形の画面。深さ（自動・さっと・しっかり・とことん）と形（自動・表・つながりの図）を小さなボタンで選べ、各選択に時間の目安と向く問いが 1 行で出ること
//   （量の内訳はエキスパートだけ）。選んだ深さ・形・情報源（論文だけ）が送信に載ること。前の版の選択（ブラウザと会話の記録）が読み替わること。
//   表は並べ替えられ、不明の印・引用番号が見え、値を押すと抜き書きと出典（ホスト）が指の位置に出ること。
//   つながりは種類・出典・出典未確認の印が見え、開くと説明と抜き書きが出ること。置いた前提を直して調べ直せること。
//   形の自動は勧めるだけ（計画の確認・止めた調査・終わった調査で、勧めから選び直せる）。320px と 1280px で横にはみ出さないこと。
// 根拠: 2026-12-18 利用者「エアコンの比較なら、各社の最新モデルと価格・性能を比較評価」「深く調べてつながりを示す」「一旦求めていることをブレストしてから調べる」。
//   2026-12-25: 深さ 4 × 検索深度 4 × 調べ方 5 の選択を、深さ 3 段と形に作り直した（docs/design-research-renewal.md §2.1）。前の版の記録は OLD で、今の版の記録は USED で試す。
// 対象: file:frontend/src/features/workflows/ResearchShape.tsx, file:frontend/src/features/workflows/assistantMode.ts, file:backend/app/workflows/research_view.py
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

test.use({ locale: "ja-JP" });
const SHOTS = process.env.CONTROL_DECK_E2E_SHOTS ?? "test-results";
const base = { thinking: "", model: "", error: "", job_id: null, created_at: "2026-12-19T00:00:00Z" };
const cite = (n: number, host: string) => ({ ref: `R${n}`, host, url: `https://${host}/spec` });
const cell = (value: string, unit: string, n: number, host: string) => ({ value, unit, as_of: "2026 年モデル", quote: `通年エネルギー消費効率 ${value} と記載`, ...cite(n, host) });
const comparison = {
  attributes: [{ name: "APF", unit: "", compare: "higher_better" }, { name: "価格", unit: "円", compare: "lower_better" }, { name: "運転音", unit: "dB", compare: "lower_better" }, { name: "主な特徴", unit: "", compare: "text" }],
  rows: [
    { name: "東芝 大清快 N-DR", cells: { APF: cell("7.2", "", 1, "toshiba.test"), 価格: cell("148,000", "円", 1, "toshiba.test"), 運転音: { unknown: true }, 主な特徴: cell("無風感の気流", "", 1, "toshiba.test") } },
    { name: "ダイキン うるさらX", cells: { APF: cell("7.6", "", 2, "daikin.test"), 価格: cell("236,000", "円", 2, "daikin.test"), 運転音: cell("19", "dB", 2, "daikin.test"), 主な特徴: cell("給気換気と加湿", "", 2, "daikin.test") } },
    { name: "三菱 霧ヶ峰 Z", cells: { APF: cell("7.4", "", 3, "mitsubishi.test"), 価格: { unknown: true }, 運転音: cell("21", "dB", 3, "mitsubishi.test"), 主な特徴: { unknown: true } } },
  ],
  unknown: 3, total: 12,
};
const graph = {
  root: "量子コンピュータはどういう原理で動くのか",
  nodes: [
    { name: "ジョセフソン接合", level: 1, parent: "量子コンピュータはどういう原理で動くのか", why: "", link: { relation: "uses", label: "使う", sentence: "量子コンピュータはジョセフソン接合を使う", explanation: "超伝導量子ビットは、ジョセフソン接合の非線形性で 2 準位を作る。", supported: true, quote: "ジョセフソン接合は超伝導体の間に薄い絶縁体を挟んだ構造", ...cite(4, "edu.test") },
      facts: [{ kind: "definition", label: "定義", text: "超伝導体の間に薄い絶縁体を挟んだ構造。", quote: "薄い絶縁体を挟んだ構造", ...cite(4, "edu.test") }] },
    { name: "トンネル効果", level: 2, parent: "ジョセフソン接合", why: "", link: { relation: "rests_on", label: "の上に成り立つ", sentence: "ジョセフソン接合はトンネル効果の上に成り立つ", explanation: "クーパー対が絶縁層を通り抜けることで電流が流れる。", supported: true, quote: "クーパー対がトンネル効果で絶縁層を通り抜ける", ...cite(5, "edu.test") }, facts: [] },
    { name: "デコヒーレンス", level: 1, parent: "量子コンピュータはどういう原理で動くのか", why: "", link: { relation: "limited_by", label: "が限界を決める", sentence: "デコヒーレンスが量子コンピュータの限界を決める", explanation: "環境との相互作用で重ね合わせが壊れる。", supported: false, quote: "", ref: "", host: "", url: "" }, facts: [] },
  ],
};
/** 今の版の記録（深さ・形・勧め）。 */
const USED = (level: string, shape: string, suggested = "") => ({ level, shape, suggested, detail: "集める周 2・検索 28 回まで" });
/** 前の版の記録（調べ方）。保存済みの会話はこの形のまま残る。 */
const OLD = (id: string, label: string, reason: string, suggested = "") => ({ style: id, label, reason, suggested, breadth: "飽和まで＋枠をそろえる", depth: "0 段", sure: "原典を優先" });
const sources = [1, 2, 3, 4, 5].map((n) => ({ title: `資料 ${n}`, url: `https://s${n}.test/`, reference_id: `R${n}`, source: "web" }));
const REPORT_COMPARE = "## 前提\n\nこの調査は、次の前提で進めました。\n\n- 6〜8 畳の寝室・関東\n- 本体と標準工事で 15 万円まで\n\n## 要約\n\n各社の上位機種を比べました [R1]。\n\n## 比べる（表）\n\n| 対象 | APF | 価格（円） |\n|---|---|---|\n| 東芝 | 7.2 [R1] | 148,000 [R1] |\n\n### 用途別のおすすめと差の理由\n\n寝室なら静かな機種が向きます [R2]。";
const REPORT_DIG = "## 要約\n\n超伝導方式の原理をまとめました [R4]。\n\n## 根っこまで（つながり）\n\n鍵の概念を 2 段まで掘りました。\n\n### つなぎ目の説明\n\n- **量子コンピュータ → ジョセフソン接合**: 説明[R4]\n\n### 各層の要点\n\n- **ジョセフソン接合**（1 段目）: 定義[R4]";

async function open(page: Page, cid: string, messages: unknown[], generating: string | null = null) {
  await page.evaluate((id) => localStorage.setItem("cd-chat-conversation", id), cid);
  await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/messages$`), (route) => route.fulfill({ json: { conversation: { id: cid, title: "調査" }, messages } }));
  await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: generating, held: false } }));
  await page.goto("/assistant");
}
const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
const inside = (page: Page, selector: string) => page.locator(selector).evaluate((el) => {
  const r = el.getBoundingClientRect();
  return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight;
});
/** 送信の中身を受け取る（サーバーへは送らない）。 */
async function captureSend(page: Page) {
  const sent: Record<string, unknown>[] = [];
  await page.route(/\/api\/v1\/chat\/conversations\/[^/]+\/send$/, (route) => { sent.push(route.request().postDataJSON()); return route.abort(); });
  return sent;
}

for (const width of [320, 1280]) {
  test(`compare table sorts, marks unknown and shows quote with source (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const sent = await captureSend(page);
    const shape = { query: "家庭用エアコンを比べて", ...USED("standard", "table"), assumptions: ["6〜8 畳の寝室・関東", "本体と標準工事で 15 万円まで"], comparison, graph: null, skipped: {} };
    await open(page, `shape-compare-${width}`, [
      { ...base, id: "q", role: "user", content: "家庭用エアコンを比べて", status: "completed", meta: {} },
      { ...base, id: "a", role: "assistant", content: REPORT_COMPARE, status: "completed", meta: { mode: "deep", sources, shape } },
    ]);
    const table = page.locator("[data-research-table]");
    await expect(table).toBeVisible();
    await expect(page.locator("table")).toHaveCount(1);                     // Markdown の表は差し替わる（二重に出さない）
    await expect(page.getByText("用途別のおすすめと差の理由")).toBeVisible();   // 評価の文は本文のまま
    await expect(table.locator("[data-table-unknown]")).toHaveText("不明 3/12");
    await expect(table.locator('[data-table-cell="unknown"]')).toHaveCount(3);
    const names = () => table.locator("[data-table-row]").evaluateAll((rows) => rows.map((r) => r.getAttribute("data-table-row")));
    await table.getByRole("button", { name: /^APF/ }).click();              // 大きいほど良い → まず大きい順
    expect((await names())[0]).toBe("ダイキン うるさらX");
    await table.getByRole("combobox").selectOption({ label: "価格（小さい順）" });
    expect(await names()).toEqual(["東芝 大清快 N-DR", "ダイキン うるさらX", "三菱 霧ヶ峰 Z"]);   // 不明は最後
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `${SHOTS}/compare-table-${width}.png` });
    await table.locator('[data-table-row="ダイキン うるさらX"] [data-table-cell="known"]').first().click();
    const detail = page.locator("[data-cell-detail]");
    await expect(detail).toContainText("通年エネルギー消費効率 7.6 と記載");
    await expect(detail).toContainText("daikin.test");
    await expect(detail).toContainText("R2");
    await expect(detail).toContainText("2026 年モデル");
    expect(await inside(page, "[data-finger-popover]")).toBe(true);
    await page.screenshot({ path: `${SHOTS}/compare-cell-${width}.png` });
    await page.keyboard.press("Escape");
    await expect(detail).toHaveCount(0);
    await table.locator('[data-table-cell="unknown"]').first().click();
    await expect(page.locator("[data-cell-detail]")).toContainText("確かめられませんでした");
    await page.keyboard.press("Escape");
    // 置いた前提を直して調べ直す
    const strip = page.locator("[data-research-shape]");
    await expect(strip).toContainText("しっかり・表");
    await expect(strip).toContainText("置いた前提 2 件");
    await expect(strip.locator("[data-shape-detail]")).toHaveCount(0);       // 量の内訳はエキスパートだけ
    await strip.locator("[data-assumption-edit]").click();
    await strip.getByLabel("前提 1", { exact: true }).fill("20 畳の居間・北海道");
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `${SHOTS}/assumptions-edit-${width}.png` });
    await strip.getByRole("button", { name: "この前提で調べ直す" }).click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toMatchObject({ content: "家庭用エアコンを比べて", mode: "deep", level: "standard", shape: "table", deep_assumptions: ["20 畳の居間・北海道", "本体と標準工事で 15 万円まで"] });
  });

  // 目的: 集めた資料の文から組んだ表と図（2026-12-25 からの形）が、はみ出さずに読めること。値が 2 つ以上のマスは全部見え、押すとそれぞれの抜き書きと出典が出ること。
  //   埋まらないマスは「資料に見当たらず」と出ること。根とのつながりの無い言葉に「出典未確認」の印を付けないこと。
  test(`cells list several values with their own sources (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const value = (text: string, quote: string, n: number, host: string) => ({ value: text, unit: "", as_of: "", quote, ...cite(n, host) });
    const table = {
      attributes: [{ name: "価格", unit: "", compare: "neutral" }, { name: "重さ", unit: "", compare: "lower_better" }],
      rows: [
        { name: "全固体の電源", cells: { 価格: { unknown: true, note: "資料に見当たらず" }, 重さ: value("7.5 kg（1,000Wh）", "全固体は 7.5 kg", 1, "guide.test") } },
        { name: "リン酸鉄の電源", cells: { 価格: { ...value("149,800円（機種 X1）", "価格: 149,800円", 2, "shop.test"), more: [value("89,800円（機種 Y2）", "価格: 89,800円", 3, "store.test")] }, 重さ: value("11.5 kg（1,000Wh）", "リン酸鉄は 11.5 kg", 1, "guide.test") } },
      ], unknown: 1, total: 4,
    };
    const links = {
      root: "太陽電池の実用化",
      nodes: [
        { name: "劣化", level: 1, parent: "太陽電池の実用化", why: "", facts: [], link: { relation: "blocks_by", label: "を妨げる物", sentence: "劣化が太陽電池の実用化を妨げる", explanation: "", supported: true, quote: "劣化が早いため、実用化は妨げられている", ...cite(4, "edu.test") } },
        { name: "鉛の回収", level: 1, parent: "太陽電池の実用化", why: "", facts: [], link: null },
      ],
    };
    const shape = { query: "電源を比べて", ...USED("standard", "table"), assumptions: [], comparison: table, graph: links, skipped: {} };
    await open(page, `shape-values-${width}`, [
      { ...base, id: "q", role: "user", content: "電源を比べて", status: "completed", meta: {} },
      { ...base, id: "a", role: "assistant", content: "## 結論\n\n- 重さに差があります [R1]。\n\n## 比べる（表）\n\n| 対象 | 価格 |\n|---|---|\n| 全固体の電源 | 資料に見当たらず |\n\n## 根っこまで（つながり）\n\n### つなぎ目の説明\n\n- 劣化が太陽電池の実用化を妨げる [R4]", status: "completed", meta: { mode: "deep", sources, shape } },
    ]);
    const view = page.locator("[data-research-table]");
    await expect(view.locator('[data-table-cell="unknown"]')).toHaveText("資料に見当たらず");
    const two = view.locator('[data-table-row="リン酸鉄の電源"] [data-table-cell="known"]').first();
    await expect(two).toContainText("149,800円（機種 X1）");
    await expect(two.locator("[data-cell-more]")).toHaveText("89,800円（機種 Y2）");
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `${SHOTS}/compare-values-${width}.png` });
    await two.click();
    const detail = page.locator("[data-cell-detail]");
    for (const text of ["価格: 149,800円", "shop.test", "価格: 89,800円", "store.test"]) await expect(detail).toContainText(text);
    expect(await inside(page, "[data-finger-popover]")).toBe(true);
    await page.keyboard.press("Escape");
    const drawn = page.locator("[data-research-graph]");
    await expect(drawn.locator('[data-concept="劣化"] [data-concept-relation="blocks_by"]')).toHaveText(/を妨げる物/);
    await expect(drawn.locator("[data-concept-unsupported]")).toHaveCount(0);      // つながりを作らなかった言葉は、印を付けずに置く
    await expect(drawn.locator('[data-concept="鉛の回収"] [data-concept-relation]')).toHaveCount(0);
  });

  test(`concept links show relation, source and unsupported mark (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const shape = { query: "量子コンピュータはどういう原理で動くのか", ...OLD("dig", "根っこまで掘る", "explicit"), assumptions: [], comparison: null, graph, skipped: {} };
    await open(page, `shape-dig-${width}`, [
      { ...base, id: "q", role: "user", content: "量子コンピュータはどういう原理で動くのか", status: "completed", meta: {} },
      { ...base, id: "a", role: "assistant", content: REPORT_DIG, status: "completed", meta: { mode: "deep", sources, shape } },
    ]);
    const view = page.locator("[data-research-graph]");
    await expect(view).toBeVisible();
    await expect(page.getByText("つなぎ目の説明")).toHaveCount(0);            // 箇条書きは差し替わる
    await expect(view.locator('[data-concept="ジョセフソン接合"] [data-concept-relation="uses"]').first()).toHaveText(/使う/);
    await expect(view.locator('[data-concept="ジョセフソン接合"] [data-concept="トンネル効果"]')).toContainText("の上に成り立つ");   // 2 段目は 1 段目の下
    await expect(view.locator('[data-concept="デコヒーレンス"] [data-concept-unsupported]')).toHaveText("出典未確認");
    await view.getByRole("button", { name: /ジョセフソン接合/ }).first().click();
    const detail = view.locator('[data-concept="ジョセフソン接合"] > [data-concept-detail]');
    await expect(detail).toContainText("量子コンピュータはジョセフソン接合を使う");
    await expect(detail).toContainText("薄い絶縁体を挟んだ構造");
    await expect(detail).toContainText("edu.test");
    await expect(detail.locator('[data-concept-fact="definition"]')).toContainText("定義");
    await expect(page.locator("[data-research-shape]")).toContainText("とことん・つながりの図");       // 前の版の記録（根っこまで掘る）も今の名前で出る
    await expect(page.locator("[data-research-shape] [data-assumption-edit]")).toHaveCount(0);   // 前提が無ければ出さない
    expect(await fits(page)).toBe(true);
    expect(await view.evaluate((el) => el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    await page.screenshot({ path: `${SHOTS}/concept-links-${width}.png`, fullPage: false });
  });

  test(`depth and shape pickers open at the finger and the choices ride on send (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const sent = await captureSend(page);
    await open(page, `shape-picker-${width}`, [
      { ...base, id: "q", role: "user", content: "前の問い", status: "completed", meta: { mode_choice: "investigate", research_depth: "auto" } },
      { ...base, id: "a", role: "assistant", content: "前の答え", status: "completed", meta: { mode: "web" } },
    ]);
    const depth = page.locator('[data-research-choice="depth"]'), shape = page.locator('[data-research-choice="shape"]');
    await expect(depth).toHaveAttribute("data-value", "auto");
    await expect(shape).toHaveCount(0);                                       // 形は、報告を作る深さのときだけ
    await depth.click();
    const menu = page.getByRole("menu", { name: "調べる深さの選択" });
    await expect(menu.getByRole("menuitemradio")).toHaveCount(4);
    await expect(menu.locator('[data-choice="quick"]')).toContainText(/秒.*に$/);
    await expect(menu.locator('[data-choice="standard"]')).toContainText(/分.*問いに$/);
    await expect(menu.locator('[data-choice="thorough"]')).toContainText(/最長 10 分.*原理に$/);
    await expect(menu.locator("[data-choice-detail]")).toHaveCount(0);        // 量の内訳はエキスパートだけ
    expect(await inside(page, "[data-finger-popover]")).toBe(true);
    const gap = await page.evaluate(() => {
      const m = document.querySelector("[data-finger-popover]")!.getBoundingClientRect(), b = document.querySelector('[data-research-choice="depth"]')!.getBoundingClientRect();
      return Math.max(0, b.top - m.bottom, m.top - b.bottom);
    });
    expect(gap).toBeLessThan(40);                                            // 押した所に付いて出る
    await page.screenshot({ path: `${SHOTS}/depth-menu-${width}.png` });
    await menu.locator('[data-choice="quick"]').click();
    await expect(shape).toHaveCount(0);
    await depth.click();
    await page.locator('[data-choice="thorough"]').click();
    await shape.click();
    await expect(page.getByRole("menu", { name: "結果の形の選択" }).getByRole("menuitemradio")).toHaveCount(3);
    await page.screenshot({ path: `${SHOTS}/shape-menu-${width}.png` });
    await page.locator('[data-choice="graph"]').click();
    // 「論文だけ」は情報源の選択の中
    await depth.click();
    await page.locator("[data-choice-more]").click();
    await page.locator("[data-research-sources]").getByRole("checkbox", { name: "論文だけ" }).check();
    await expect(page.locator("[data-research-sources]").getByRole("checkbox", { name: "Web / PDF" })).toBeDisabled();
    await page.screenshot({ path: `${SHOTS}/sources-${width}.png` });
    await page.getByRole("button", { name: "AI設定を閉じる" }).click();
    for (const pill of [depth, shape, page.locator("[data-research-papers]")]) {   // いちばん長い組でも、名前が切れず画面に収まる
      expect(await pill.evaluate((el) => [...el.children].every((c) => c.scrollWidth <= c.clientWidth + 1 || c.clientWidth === 0) && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    }
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `${SHOTS}/choices-${width}.png` });
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.reload();
    await expect(depth).toHaveAttribute("data-value", "thorough");            // 会話ごとに覚えている
    await expect(shape).toHaveAttribute("data-value", "graph");
    await depth.click();
    await expect(menu.locator("[data-choice-detail]")).toHaveCount(2);        // さっとは報告を作らないので、量の内訳は無い
    expect(await inside(page, "[data-finger-popover]")).toBe(true);
    await page.screenshot({ path: `${SHOTS}/depth-menu-expert-${width}.png` });
    await page.keyboard.press("Escape");
    await page.getByRole("textbox").first().fill("量子コンピュータの原理");
    await page.getByRole("button", { name: "送信" }).click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toMatchObject({ mode: "deep", level: "thorough", shape: "graph", deep_sources: ["academic"], deep_assumptions: [], research_depth: "thorough", research_papers: true });
    expect(sent[0]).not.toHaveProperty("deep_style");
    expect(sent[0]).not.toHaveProperty("deep_depth");
  });
}

for (const [name, settings, meta, want] of [
  ["deep", { deepStyle: "compare", deepDepth: "deep" }, { research_depth: "deep" }, { mode: "deep", level: "standard", shape: "table" }],
  ["deep-exhaustive", { deepStyle: "", deepDepth: "exhaustive" }, { research_depth: "deep" }, { mode: "deep", level: "thorough", shape: "" }],
  ["research", {}, { research_depth: "research" }, { mode: "deep", level: "standard", shape: "", deep_sources: ["web", "academic", "github", "direct"] }],
  ["academic", {}, { research_depth: "academic" }, { mode: "academic", level: "quick", deep_sources: ["academic"], research_papers: true }],
  ["web", {}, { research_depth: "web" }, { mode: "web", level: "quick", research_papers: false }],
] as const) {
  test(`choices left by the previous version are read as the new ones (${name})`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    const sent = await captureSend(page);
    await page.evaluate((value) => localStorage.setItem("cd-assistant-settings", JSON.stringify(value)), settings);
    await open(page, `shape-old-${name}`, [
      { ...base, id: "q", role: "user", content: "前の問い", status: "completed", meta: { mode_choice: "investigate", ...meta } },
      { ...base, id: "a", role: "assistant", content: "前の答え", status: "completed", meta: { mode: "deep" } },
    ]);
    await expect(page.locator('[data-research-choice="depth"]')).toHaveAttribute("data-value", want.level);
    await page.getByRole("textbox").first().fill("同じ条件で調べて");
    await page.getByRole("button", { name: "送信" }).click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toMatchObject(want);
  });
}

for (const [width, colorScheme, locale] of [[320, "light", "ja-JP"], [1280, "dark", "ja-JP"], [320, "dark", "en-US"]] as const) {
  test.describe(`overview report ${width}px ${colorScheme} ${locale}`, () => {
    test.use({ colorScheme, locale, viewport: { width, height: 800 } });
    test("every choice says its time and what it fits, and the next questions start a thorough graph", async ({ page, context }) => {
      test.skip(!hasSession(), "E2E credentials required");
      await establishSession(page, context);
      const sent = await captureSend(page);
      const next = ["除霜運転のときのエネルギー消費を機器全体で見ると、寒冷地のヒートポンプ給湯機の実際の効率はどこまで下がるか", "寒冷地仕様の基準値はいくつか"];
      const shape = { query: "給湯機を広く見渡して", ...USED("standard", "auto"), assumptions: [], comparison: null, graph: null, skipped: {}, next };
      await open(page, `shape-next-${width}-${locale}`, [
        { ...base, id: "q", role: "user", content: "給湯機を広く見渡して", status: "completed", meta: { mode_choice: "investigate", research_depth: "standard" } },
        { ...base, id: "a", role: "assistant", content: "## 結論\n\n- 要点。[R1]\n\n## 観点ごとの一覧\n\n### 効率\n\n- 効率の話。[R2]", status: "completed", meta: { mode: "deep", sources, shape } },
      ]);
      await page.locator('[data-research-choice="depth"]').click();
      const notes = page.getByRole("menu", { name: "調べる深さの選択" }).locator("[data-choice-note]");
      await expect(notes).toHaveCount(4);
      for (const [i, pattern] of (locale === "ja-JP" ? [/秒.*最近の出来事に/, /約 3〜5 分.*たいていの問いに/, /最長 10 分.*原理に/] : [/25–45 s.*recent events/, /3–5 min.*most questions/, /10 min.*principles/]).entries()) {
        await expect(notes.nth(i + 1)).toContainText(pattern);
      }
      expect(await inside(page, "[data-finger-popover]")).toBe(true);
      expect(await fits(page)).toBe(true);
      await page.screenshot({ path: `${SHOTS}/depth-note-${width}-${colorScheme}-${locale}.png` });
      await page.keyboard.press("Escape");
      const list = page.locator("[data-shape-next]");
      await expect(list.locator("[data-dig-next]").first()).toBeHidden();     // 報告より先に目立たせない
      await list.locator("summary").click();
      await expect(list.locator("[data-dig-next]")).toHaveCount(2);
      expect(await fits(page)).toBe(true);
      expect(await list.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
      await page.screenshot({ path: `${SHOTS}/next-${width}-${colorScheme}-${locale}.png` });
      await list.locator("[data-dig-next]").nth(1).click();
      await expect.poll(() => sent.length).toBe(1);
      expect(sent[0]).toMatchObject({ content: next[1], mode: "deep", level: "thorough", shape: "graph" });
    });
  });
}

test("auto only suggests: plan confirm, stopped run and finished run let the user switch", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await page.setViewportSize({ width: 320, height: 800 });
  await establishSession(page, context);
  const sent = await captureSend(page);
  // 1) 計画の確認: 勧めは印だけ。押さなければ自動のまま進む
  const plan = { status: "awaiting", query: "家庭用エアコンを比べて", plan: { shape: "compare", intent: { assumptions: ["6〜8 畳"] } }, style: OLD("survey", "標準", "suggested", "compare") };
  await open(page, "shape-plan", [
    { ...base, id: "q", role: "user", content: "家庭用エアコンを比べて", status: "completed", meta: {} },
    { ...base, id: "a", role: "assistant", content: "## 調査計画（確認待ち）\n\n**目的**: 比べる", status: "completed", meta: { mode: "deep_plan", deep_plan: plan } },
  ]);
  const bar = page.locator("[data-plan-confirm]");
  const planShape = bar.locator('[data-research-choice="shape"]');
  await expect(planShape).toHaveAttribute("data-value", "auto");
  await expect(bar.locator("[data-shape-suggest]")).toContainText("「表」が向いています");
  expect(await fits(page)).toBe(true);
  await page.screenshot({ path: `${SHOTS}/plan-confirm-320.png` });
  await bar.getByRole("button", { name: "「表」にする" }).click();
  await expect(planShape).toHaveAttribute("data-value", "table");
  await bar.locator("[data-plan-go]").click();
  await expect.poll(() => sent.length).toBe(1);
  expect(sent[0]).toMatchObject({ content: "続けて", mode: "deep", level: "", shape: "table" });       // 深さは計画のまま（空で送る）
  // 2) 止めた調査: 進捗の中の勧めから調べ直す
  const progress = [
    { phase: "style", label: "深さ: しっかり", iteration: 0, details: { style: { level: "standard", shape: "auto", suggested: "graph" }, research_progress: { stage: "strategy", completed: 0, total: 1, unit: "steps" } } },
    { phase: "plan_ready", label: "計画", iteration: 0, details: { research_progress: { stage: "strategy", completed: 1, total: 1, unit: "steps" } } },
  ];
  await open(page, "shape-stopped", [
    { ...base, id: "q", role: "user", content: "量子コンピュータの原理", status: "completed", meta: {} },
    { ...base, id: "a", role: "assistant", content: "", status: "canceled", meta: { mode: "deep", progress } },
  ]);
  const card = page.getByRole("region", { name: "調査の進捗" });
  await expect(card.locator("[data-research-live]")).toContainText("深さ: しっかり");
  await card.getByRole("button", { name: "「つながりの図」で調べ直す" }).click();
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[1]).toMatchObject({ content: "量子コンピュータの原理", mode: "deep", level: "standard", shape: "graph" });
  // 3) 終わった調査（前の版の記録。標準で調べた）: 報告の上の帯から調べ直す
  const shape = { query: "家庭用エアコンを比べて", ...OLD("survey", "標準", "suggested", "compare"), assumptions: [], comparison: null, graph: null, skipped: {} };
  await open(page, "shape-finished", [
    { ...base, id: "q", role: "user", content: "家庭用エアコンを比べて", status: "completed", meta: {} },
    { ...base, id: "a", role: "assistant", content: "報告の本文", status: "completed", meta: { mode: "deep", shape } },
  ]);
  const strip = page.locator("[data-research-shape]");
  await expect(strip).toContainText("しっかり");
  await page.screenshot({ path: `${SHOTS}/suggest-after-320.png` });
  await strip.getByRole("button", { name: "「表」で調べ直す" }).click();
  await expect.poll(() => sent.length).toBe(3);
  expect(sent[2]).toMatchObject({ content: "家庭用エアコンを比べて", mode: "deep", level: "standard", shape: "table" });
});

test("streaming run shows the suggestion as words only and expert sees the budget split", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
  const mid = "shape-live-message";
  const progress = [{ phase: "style", label: "調べ方: 標準", iteration: 0, details: { style: { style: "survey", label: "標準", reason: "suggested" }, research_progress: { stage: "strategy", completed: 0, total: 1, unit: "steps" } } }];
  let push: ((message: string) => void) | undefined;
  await page.routeWebSocket(new RegExp(`/chat/messages/${mid}/stream`), (socket) => { push = (message) => socket.send(message); });
  await open(page, "shape-live", [
    { ...base, id: "q", role: "user", content: "家庭用エアコンを比べて", status: "completed", meta: {} },
    { ...base, id: mid, role: "assistant", content: "", status: "generating", meta: { mode: "deep", progress } },
  ], mid);
  const card = page.getByRole("region", { name: "調査の進捗" });
  await expect(card.locator("[data-shape-suggest]")).toContainText("止めるか、終わった後に調べ直せます");
  await expect(card.getByRole("button", { name: /調べ直す/ })).toHaveCount(0);
  // 終わりの知らせに調査の形が載る（読み直さなくても表が出る）
  await expect.poll(() => !!push).toBeTruthy();
  const shape = { query: "家庭用エアコンを比べて", ...USED("standard", "table"), assumptions: [], comparison, graph: null, skipped: {} };
  push?.(JSON.stringify({ type: "snapshot", content: REPORT_COMPARE }));
  push?.(JSON.stringify({ type: "done", status: "succeeded", reply_completed: true, shape }));
  await expect(page.locator("[data-research-table]")).toBeVisible();
  await expect(page.locator("[data-research-shape] [data-shape-detail]")).toContainText("検索 28 回まで");
});
