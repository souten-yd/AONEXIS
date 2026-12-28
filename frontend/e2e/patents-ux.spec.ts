import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { CASE_DETAIL, mockKnowledge, mockPatents } from "./fixtures/patents-mock";

/** Patent の「見やすさ」と、資料 → 知識 → アイデアの 3 段の画面（K5）。
 *
 *  目的（どれも、中身のある状態でないと確かめられないので、応答は e2e/fixtures/patents-mock.ts へ差し替える）:
 *  1. 一覧: 期限を超過した案件・14 日以内の案件が、上の「期限」の線と、期限が近い順のカードの先頭に出ること
 *     （作成順の一覧に埋もれない）。並べ方を「更新が新しい順」に替えられること。
 *  2. 案件: どの幅でも、上の「いま」のカードに段階・次にやること・いちばん近い期限が見え、押すと「期限」が開くこと。区画のタブは 6 個とも
 *     ラベルが切れず、横へ送らずに全部見えること（390px で「概…ヒア…請…」と読めず、8 個のうち後ろが隠れていた。2026-12-26 に
 *     文献・ウォッチ・分析を「先行文献」へまとめ、右の欄をやめた。2026-12-26 の PC の刷新で、1360px〜 だけ右に「いま」の列を戻した。この試験は 1280px 以下）。「期限」は 出来事 → 今日 → 期限 の順に 1 本の線で並ぶこと。
 *  3. 請求項: 構成要件 × 文献の対応表が出て、どの文献にも ○ が無い構成要件（相違点の候補）が分かり、
 *     印からその文献の判定（根拠）へ移れること。狭い幅でもページは横に崩れないこと（表の中だけ横へ送る）。
 *  4. 3 段の画面: 資料を探す → 資料を選ぶと知識 → 引用元へ行って戻る（ボタンでも、ブラウザの戻るでも、押した知識へ戻る）→
 *     承認済みの知識だけを根拠に選べる → アイデアを書いて案件にする（作成・概要・先行文献の 3 つの API へ、書いた内容と根拠が渡る）。
 *     PC は 2 列（知識とアイデアが同時に見える）、iPhone は 1 列（段を切り替える）。
 *
 *  根拠: 2026-11-29 利用者「特許の開発もクロードが進めて。特に使いやすい UI/UX を心がけて、見てて楽しくなるデザインにして」、
 *  docs/HANDOFF-knowledge-platform.md §6 の K5「資料 → 知識 → アイデアの 3 段の画面（PC 2 列・iPhone 1 列、引用元へ行って戻る）」、
 *  計画 §10.2 の 1（3 層を混ぜない: 根拠にできるのは承認済みの知識だけ）。
 *  本物の API での案件の操作（作成・保存・削除）は patents.spec.ts と button-sweep.spec.ts が確かめる。ここでは外部へ何も送らない。 */

async function noHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(() => {
    const main = document.querySelector<HTMLElement>("[data-shell-main]");
    const doc = document.documentElement;
    return Math.max(doc.scrollWidth - doc.clientWidth, main ? main.scrollWidth - main.clientWidth : 0);
  });
  expect(overflow).toBeLessThanOrEqual(0);
}

for (const width of [1280, 320]) {
  test(`Patent 一覧: 期限の線と、期限が近い順のカード（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    await mockPatents(page);
    await page.goto("/patents");

    // 上の「期限」: 手を打つ 2 件（超過が先）
    const rail = page.locator('section[aria-labelledby="patent-rail-title"]');
    await expect(rail.getByText("手を打つ期限が 2 件あります")).toBeVisible();
    const urgent = rail.getByRole("link");
    await expect(urgent).toHaveCount(2);
    await expect(urgent.nth(0)).toContainText("冷却ファンの段階制御");
    await expect(urgent.nth(0)).toContainText("3 日超過");
    await expect(urgent.nth(1)).toContainText("あと 9 日");

    // カード: 期限が近い順（超過 → 9 日 → 120 日 → 期限なし）。期限なしは新しい順
    const cards = page.getByRole("list", { name: "案件" }).getByRole("link");
    await expect(cards).toHaveCount(5);
    await expect(cards.nth(0)).toContainText("冷却ファンの段階制御");
    await expect(cards.nth(1)).toContainText("低損失ゲート駆動インバータ");
    await expect(cards.nth(2)).toContainText("コモンモード雑音の低減回路");
    await expect(cards.nth(1)).toContainText("9/11");                      // 段階の進み具合
    await page.screenshot({ path: `test-results/patents-ux-list-${width}.png`, fullPage: true });
    await noHorizontalOverflow(page);

    await page.getByRole("group", { name: "並べ方" }).getByRole("button", { name: "更新が新しい順" }).click();
    await expect(cards.nth(0)).toContainText("温度の上がり方に応じて");
    await expect(cards.nth(4)).toContainText("低損失ゲート駆動インバータ");

    // 線の一覧から、その案件の「期限」へ
    await rail.getByRole("link", { name: "低損失ゲート駆動インバータ の期限を開く" }).click();
    await expect(page).toHaveURL(/\/patents\/101\?s=deadlines$/);
    await expect(page.getByRole("heading", { level: 2, name: "期限" })).toBeVisible();
  });

  test(`案件: 期限の帯・切れないタブ・期限の時系列・対応表（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    await mockPatents(page);
    await page.goto("/patents/101");
    const pane = page.locator('section[aria-labelledby="patent-section-title"]');
    await expect(pane.getByRole("heading", { level: 2, name: "概要" })).toBeVisible();

    if (width === 320) {
      // 区画のタブ: 6 個ともラベルが切れず、横へ送らなくても全部が画面の中にある
      const tabs = page.getByRole("group", { name: "案件の区画" }).getByRole("button");
      await expect(tabs).toHaveCount(6);
      const cut = await tabs.evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent));
      expect(cut).toEqual([]);
      const outside = await tabs.evaluateAll((els) => els.filter((el) => { const r = el.getBoundingClientRect(); return r.left < 0 || r.right > window.innerWidth; }).map((el) => el.textContent));
      expect(outside).toEqual([]);
      await expect(tabs.nth(1)).toHaveText("ヒアリング");
      await expect(tabs.nth(3)).toHaveText(/^先行文献/);          // 新しい候補の数が付く
      // いちばん近い期限が、区画を開かなくても見える。押すと「期限」
      const strip = page.getByRole("button", { name: "期限を開く" });
      await expect(strip).toContainText("拒絶理由通知への応答期限");
      await expect(strip).toContainText("あと 9 日");
      await strip.click();
    } else {
      // 右の欄は無い（1360px 未満）。「いま」のカードに段階・次にやること・期限が出る
      await expect(page.getByRole("complementary", { name: "案件の要点" })).toHaveCount(0);
      const now = page.getByTestId("patent-now");
      await expect(now).toContainText("拒絶理由対応");
      await expect(now.getByTestId("patent-now-goal")).toContainText("意見書・手続補正書（応答期間内）");
      await expect(now.getByTestId("patent-now-action")).toHaveText(/AI 支援で応答を下書きする/);
      await expect(now).toContainText("あと 9 日");
      await page.getByRole("button", { name: "期限を開く" }).click();
    }
    await expect(pane.getByRole("heading", { level: 2, name: "期限" })).toBeVisible();

    // 時系列: 出来事 3 件 → 今日 → 期限 4 件
    const items = pane.locator('section[aria-labelledby="patent-timeline-title"] ol > li');
    await expect(items).toHaveCount(8);
    await expect(items.nth(0)).toContainText("出願日");
    await expect(items.nth(2)).toContainText("拒絶理由通知 発送日");
    await expect(items.nth(3)).toContainText("今日");
    await expect(items.nth(4)).toContainText("拒絶理由通知への応答期限（発送日から60日）");
    await expect(items.nth(4)).toContainText("あと 9 日");
    await page.screenshot({ path: `test-results/patents-ux-deadlines-${width}.png`, fullPage: true });
    await noHorizontalOverflow(page);

    // 対応表
    await page.getByRole("button", { name: "請求項", exact: true }).click();
    const table = pane.getByRole("table");
    await expect(pane.getByRole("heading", { name: "対応表（請求項 1）" })).toBeVisible();
    await expect(pane.getByText("どの文献にも ○ が無い構成要件: B・C")).toBeVisible();
    await expect(table.getByText("相違点の候補")).toHaveCount(2);
    await expect(table.getByRole("columnheader")).toHaveCount(3);          // 構成要件 + 文献 2 件
    await expect(table.getByRole("button", { name: /^構成要件 A × 特開2024-012345 ゲート駆動回路: 開示。/ })).toBeVisible();
    await expect(table.getByRole("button", { name: /^構成要件 B × 特開2024-012345 ゲート駆動回路: 判断できない。/ })).toBeVisible();
    await page.screenshot({ path: `test-results/patents-ux-matrix-${width}.png`, fullPage: true });
    await noHorizontalOverflow(page);
    // 人が直した印（モデルは ×、人は △）から、その文献の判定へ
    await table.getByRole("button", { name: /^構成要件 B × US 2023\/0123456 A1 Gate driver: 一部・示唆（人の判定）。/ }).click();
    await expect(page.locator("#patent-chart-2")).toBeFocused();
    await expect(page.locator("#patent-chart-2")).toContainText("人の判定（モデルは ×）");
  });

  /** 目的: 先行文献の仕事（登録した文献・ウォッチの新着・請求項に近い公報・自分で探す・見張る）が 1 つの区画の 1 つの流れで出来る。
   *        古い区画の URL（?s=refs・?s=watch・?s=similar）は「先行文献」へ移る。「いま」のカードから新しい候補へ行ける。
   *  評価: 登録した文献 3 件 → 候補（新着 2 件が先・近い公報は登録済みと重複を除く 2 件）→ 分類を選んで登録すると POST /refs に doc_ref と分類が載る →
   *        探す窓で「ほかの資料も探す」を入れると POST /search の scope が all になり、結果に公報・規格の種類が出る。320px・1280px で横にはみ出さない。
   *  根拠: 利用者の指摘（文献・ウォッチ・分析が別の区画で、同じ公報を 3 か所で見ていた）・docs/design-knowledge-ux.md §7・司令塔の連絡（search の scope と行の kind）。
   *  対象: feature:patents, api:POST /api/v1/patents/cases/{id}/refs, POST /api/v1/patents/search */
  test(`案件: 先行文献は 1 つの流れ（登録・候補・探す・見張る）（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    await mockPatents(page);
    const added: Record<string, unknown>[] = [];
    await page.route(/\/api\/v1\/patents\/cases\/101\/refs$/, async (route) => { added.push(route.request().postDataJSON()); await route.fulfill({ json: CASE_DETAIL }); });
    const searches: Record<string, unknown>[] = [];
    await page.route(/\/api\/v1\/patents\/search$/, async (route) => {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      searches.push(body);
      const hit = (n: number, kind: string, title: string, number: string) => ({ doc_ref: `x:${n}`, chunk_ref: `x:${n}:0`, collection: "c", title, source: "", url: "", score: 0.5, snippet: "抜き書き", sensitivity: "public", kind, number, date: "2025-01-01", assignees: ["架空電機"], title_ja: "" });
      await route.fulfill({ json: { results: body.scope === "all" ? [hit(1, "patent", "ゲート駆動の公報", "特開2025-000001"), hit(2, "standard", "架空の試験の規格", "DEMO-STD 0001")] : [hit(1, "patent", "ゲート駆動の公報", "特開2025-000001")] } });
    });

    await page.goto("/patents/101?s=watch");                       // 古い URL
    await expect(page).toHaveURL(/\/patents\/101\?s=prior$/);
    const pane = page.locator('section[aria-labelledby="patent-section-title"]');
    await expect(pane.getByRole("heading", { level: 2, name: "先行文献" })).toBeVisible();
    await expect(page.getByTestId("patent-now-pending")).toContainText("2");

    await expect(pane.getByTestId("prior-registered-list").locator("> li")).toHaveCount(3);
    const cands = pane.getByTestId("prior-candidate-list").locator("> li");
    await expect(cands).toHaveCount(4);
    await expect(cands.nth(0)).toHaveAttribute("data-from", "watch");
    await expect(cands.nth(0)).toContainText("インバータのコモンモード雑音を抑える回路");
    await expect(cands.nth(2)).toHaveAttribute("data-from", "similar");
    await expect(pane.getByTestId("prior-candidate-list")).not.toContainText("特開2024-012345 ゲート駆動回路");     // 登録済みは候補に出さない
    await expect(pane.getByTestId("prior-watches")).toContainText("gate driver temperature switching loss");

    await pane.getByTestId("prior-category").selectOption("Y");
    await pane.getByRole("button", { name: "先行文献に登録（Y）: 特開2022-777777 電力変換装置" }).click();
    await expect.poll(() => added).toEqual([expect.objectContaining({ doc_ref: "patents:3", category: "Y" })]);

    const query = pane.getByRole("textbox", { name: "先行文献を探す・番号を入れる" });
    await query.fill("ゲート駆動");
    await query.press("Enter");
    await expect(pane.getByTestId("prior-hits").locator("> li")).toHaveCount(1);
    expect(searches.at(-1)).toMatchObject({ query: "ゲート駆動", scope: "patent" });
    await pane.getByTestId("prior-scope-all").check();
    await expect(pane.getByTestId("prior-hits").locator("> li")).toHaveCount(2);
    expect(searches.at(-1)).toMatchObject({ scope: "all" });
    await expect(pane.getByTestId("prior-hit-kind").nth(1)).toHaveText("規格");
    await page.screenshot({ path: `test-results/patents-ux-prior-${width}.png`, fullPage: true });
    await noHorizontalOverflow(page);
  });

  test(`資料 → 知識 → アイデア: 引用元へ行って戻り、根拠を選んで案件にする（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    await mockPatents(page);
    await mockKnowledge(page);
    // 案件を作る 3 つの書き込みは受け止めて、渡った内容を確かめる（本物へは送らない）
    const sent: { method: string; path: string; body: Record<string, unknown> }[] = [];
    await page.route(/\/api\/v1\/patents\/cases(\/101(\/refs)?)?$/, async (route) => {
      const req = route.request();
      if (req.method() === "GET") return route.fallback();
      sent.push({ method: req.method(), path: new URL(req.url()).pathname.replace("/api/v1/patents", ""), body: req.postDataJSON() });
      await route.fulfill({ status: req.method() === "PATCH" ? 200 : 201, json: CASE_DETAIL });
    });

    // 入口は Knowledge（Patent の一覧にも同じものがある）
    await page.goto("/knowledge");
    await page.getByRole("link", { name: "資料から知識、アイデアへ進む画面を開く" }).click();
    await expect(page).toHaveURL(/\/knowledge\/flow$/);
    const steps = page.getByRole("navigation", { name: "進め方" });
    await expect(steps.getByRole("button")).toHaveCount(3);
    await expect(steps.getByRole("button", { name: /^1\. 資料/ })).toHaveAttribute("aria-current", "step");

    // 1 段目: 資料
    await page.getByRole("textbox", { name: "資料と知識を探す" }).fill("ゲート");
    await page.getByRole("button", { name: "探す", exact: true }).click();
    await expect(page.locator('section[aria-labelledby="flow-source-title"]').getByRole("listitem")).toHaveCount(3);
    await page.screenshot({ path: `test-results/patents-ux-flow-source-${width}.png`, fullPage: true });
    await page.getByRole("button", { name: "特開2024-012345 ゲート駆動回路 の知識を見る" }).click();

    // 2 段目: 知識。承認済みの 2 件だけ根拠にできる（未承認の 1 件は見えるが選べない）
    await expect(steps.getByRole("button", { name: /^2\. 知識（3 件）/ })).toHaveAttribute("aria-current", "step");
    const knowledge = page.locator('section[aria-labelledby="flow-knowledge-title"]');
    await expect(knowledge.getByRole("listitem")).toHaveCount(3);
    await expect(knowledge.getByRole("button", { name: "根拠にする" })).toHaveCount(2);
    await expect(knowledge.getByText("未承認")).toHaveCount(1);
    await expect(knowledge.getByRole("button", { name: "資料を開いて承認する" })).toHaveCount(1);

    // 引用元へ行って戻る（ボタン）: 本文の引用した所に印、戻ると押したカードの「引用元を見る」へ
    const cite = knowledge.getByRole("button", { name: "引用元を見る" }).nth(1);
    await cite.click();
    const source = page.locator('section[aria-labelledby="flow-cite-title"]');
    await expect(source.getByRole("heading", { name: "特開2024-012345 ゲート駆動回路" })).toBeVisible();
    await expect(source.locator("mark")).toHaveText("素子の温度が上がったらゲート抵抗を小さくして速く切り替え");
    await expect(source.locator("mark")).toBeInViewport();
    await expect(source).toContainText("【課題】高速に切り替えると");           // 前後の本文も読める
    await page.screenshot({ path: `test-results/patents-ux-flow-cite-${width}.png`, fullPage: true });
    await source.getByRole("button", { name: "知識へ戻る" }).click();
    await expect(source).toHaveCount(0);
    await expect(cite).toBeFocused();
    // ブラウザの戻るでも同じ
    await cite.click();
    await expect(source.locator("mark")).toBeVisible();
    await page.goBack();
    await expect(page).toHaveURL(/\/knowledge\/flow\?/);
    await expect(knowledge.getByRole("listitem")).toHaveCount(3);
    await expect(cite).toBeFocused();

    // 根拠を 2 件選ぶ
    await knowledge.getByRole("button", { name: "根拠にする" }).first().click();
    await knowledge.getByRole("button", { name: "根拠にする" }).first().click();
    await expect(knowledge.getByRole("button", { name: "根拠にした（外す）" })).toHaveCount(2);
    await expect(steps.getByRole("button", { name: /^3\. アイデア（2 件）/ })).toBeVisible();
    await page.screenshot({ path: `test-results/patents-ux-flow-knowledge-${width}.png`, fullPage: true });
    await noHorizontalOverflow(page);

    // 3 段目: PC は知識の右にアイデアが出たまま（2 列）。iPhone は下の帯から進む（1 列）
    const idea = page.locator('section[aria-labelledby="flow-idea-title"]');
    if (width === 320) {
      await expect(idea).toBeHidden();
      await page.getByRole("button", { name: /根拠 2\/3 件でアイデアへ進む/ }).click();
      await expect(knowledge).toBeHidden();
    } else {
      await expect(knowledge).toBeVisible();
    }
    await expect(idea).toBeVisible();
    await expect(idea.getByRole("button", { name: /を根拠から外す$/ })).toHaveCount(2);
    await idea.getByLabel("発明の名称").fill("温度で切り替えるゲート駆動");
    await idea.getByLabel("課題（何に困っているか）").fill("速く切り替えると損失とノイズが増える。");
    await idea.getByLabel("解決の着想（どう解くか）").fill("素子の温度でゲート抵抗を切り替える。");
    await page.screenshot({ path: `test-results/patents-ux-flow-idea-${width}.png`, fullPage: true });
    await page.emulateMedia({ colorScheme: "dark" });
    await page.screenshot({ path: `test-results/patents-ux-flow-idea-dark-${width}.png`, fullPage: true });
    await page.emulateMedia({ colorScheme: "light" });
    await noHorizontalOverflow(page);

    await idea.getByRole("button", { name: "案件にして続ける" }).click();
    await expect(page).toHaveURL(/\/patents\/101$/);
    await expect(page.getByText("案件を作りました")).toBeVisible();
    expect(sent.map((s) => `${s.method} ${s.path}`)).toEqual(["POST /cases", "PATCH /cases/101", "POST /cases/101/refs"]);
    expect(sent[0].body).toEqual({ title: "温度で切り替えるゲート駆動" });
    expect(sent[1].body).toEqual({ data: { problem: "速く切り替えると損失とノイズが増える。", solution: "素子の温度でゲート抵抗を切り替える。" } });
    // 根拠の 2 件は同じ資料なので、先行文献は 1 件（参考 A）にまとめ、何を根拠にしたかを関連のメモに残す
    expect(sent[2].body).toEqual({
      doc_ref: "patents:1", ref: "特開2024-012345 ゲート駆動回路", category: "A",
      relevance: "課題: 速く切り替えると損失とノイズが増える / 原理: 温度でゲート抵抗を切り替える",
    });
  });
}

test("動きを減らす設定でも、期限の明滅は残り、線の流れは止まる（320px）", async ({ page, context }) => {
  // 根拠: frontend/src/lib/motion.ts の決まり（意味のある小さな動きは残し、流れる動きは止める）。
  // 期限の点の明滅は「見落とさない」ための動きなので残す。3 段の帯の線の流れは飾りなので止める。
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 320, height: 700 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await establishSession(page, context);
  await mockPatents(page);
  await page.goto("/patents");
  await expect(page.locator("html")).toHaveAttribute("data-motion", "reduce");
  const dot = page.getByRole("list", { name: "案件" }).getByRole("link").first().locator(".nx-breathe");
  await expect(dot).toHaveCSS("animation-name", "nx-breathe");
  expect(parseFloat(await dot.evaluate((el) => getComputedStyle(el).animationDuration))).toBeGreaterThan(1);
  await page.goto("/knowledge/flow");
  const line = page.getByRole("navigation", { name: "進め方" }).locator("line").first();
  await expect(line).toHaveCSS("animation-name", "none");
});
