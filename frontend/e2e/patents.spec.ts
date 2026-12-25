import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Patent（特許調査・検討）画面。案件の作成 → 案件のページ（/patents/:id）→ 概要 → ヒアリング → 期限 → 請求項 → AI 支援 → 分析、
 *  一覧の「分析」（グラフ）と「公報」を、PC 幅と 320px で通す。
 *  根拠: 2026-11-21 利用者「PatentBuddy のアドオンは不要。Patent 機能をつけて」、同日「新しい特許の開発フローがフローティング
 *  ウィンドウになっている。コントロールデックと統合してほしい」（案件はシートではなくページで開く・戻るで一覧へ）と
 *  「特許の分析をグラフで（推移・書誌・請求項・類似・バブル）」。
 *  検証用インスタンスにはローカルのモデルも公報も無いので、AI 支援は「外部へ送らない」案内、分析は空の案内が出ることを確かめ、
 *  グラフの見た目は分析の API の応答を差し替えて撮る。
 *  ウォッチ・公開データの取得（R3-2）: 検索語は外部へ送られるが、確認のチェックは無く（2026-11-22 に自動の検査へ置き換え）、案件の未公開の文章を 25 文字以上そのまま写した検索語だけをサーバーが止めて言い換えの案を出すこと、
 *  鍵の無い取得先（EPO）は選べないことを、本物の API の取得先一覧で確かめる。外部へは実際には送らない（「いま取得」は押さない）。
 *  AI クレームチャートの判定（R3-3）: 判定の結果（○ △ × ?、引用を確かめられず ? にした行、古い判定の注意）の見え方を、
 *  判定の一覧の応答を差し替えて確かめる。検証用インスタンスにはローカルのモデルが無いので「判定」は押せないこと。 */

const JUDGED = {
  id: 1, claim_no: 1, claim_version: 1, doc_ref: "patents:1", doc_title: "JP 2026-000001 A インバータ", status: "succeeded",
  context_mode: "full", error: "", review_status: "unreviewed", basis: "model_inference", created: 0,
  stale: ["請求項が新しい版になりました"],
  rows: [
    { label: "A", element: "スイッチング素子と、", model_verdict: "○", verdict: "○", quote: "スイッチング素子は窒化ガリウムで構成され",
      where: "【0010】", reason: "スイッチング素子の記載がある。", quote_verified: true, flag: "", human_verdict: "", human_note: "" },
    { label: "B", element: "制御部と、", model_verdict: "○", verdict: "?", quote: "制御部はPWM信号で高速に駆動する",
      where: "", reason: "制御部の記載がある。", quote_verified: false, flag: "引用が原文に見つからないため「?」にしました",
      human_verdict: "", human_note: "" },
    { label: "C", element: "冷却器と、を備えるインバータ。", model_verdict: "×", verdict: "×", quote: "", where: "",
      reason: "冷却器の記載は無い。", quote_verified: false, flag: "", human_verdict: "△", human_note: "図3に放熱板" },
  ],
};

async function noHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(() => {
    const main = document.querySelector<HTMLElement>("[data-shell-main]");
    const doc = document.documentElement;
    return Math.max(doc.scrollWidth - doc.clientWidth, main ? main.scrollWidth - main.clientWidth : 0);
  });
  expect(overflow).toBeLessThanOrEqual(0);
}

/** 本文は殻の main の中で動くので、fullPage では見えている分しか撮れない。いったん画面を本文の高さまで伸ばして撮る。 */
async function shootWhole(page: Page, path: string) {
  const size = page.viewportSize()!;
  const height = await page.evaluate(() => {
    const main = document.querySelector<HTMLElement>("[data-shell-main]");
    return main ? main.scrollHeight + (window.innerHeight - main.clientHeight) : document.documentElement.scrollHeight;
  });
  await page.setViewportSize({ width: size.width, height: Math.min(6000, Math.max(size.height, height)) });
  await page.waitForTimeout(300);
  await page.screenshot({ path, fullPage: true });
  await page.setViewportSize(size);
}

for (const width of [1280, 320]) {
  test(`Patent: 案件のページで期限と請求項を扱う（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.goto("/patents");
    await expect(page.getByRole("heading", { name: "Patent" })).toBeVisible();

    const title = `E2E インバータ ${width}`;
    await page.getByRole("button", { name: "案件を作成" }).first().click();
    await page.getByPlaceholder("発明の名称").fill(title);
    await page.getByRole("button", { name: "作成", exact: true }).click();
    // シート（dialog）ではなくページで開く
    await expect(page).toHaveURL(/\/patents\/\d+$/);
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    const pane = page.locator('section[aria-labelledby="patent-section-title"]');
    const open = async (name: string) => {
      await page.getByRole("button", { name, exact: true }).click();
      await expect(pane.getByRole("heading", { level: 2, name })).toBeVisible();
    };

    await pane.getByLabel("課題", { exact: true }).fill("スイッチング損失が大きい");
    await pane.getByRole("button", { name: "保存", exact: true }).click();
    await expect(page.getByText("保存しました")).toBeVisible();
    await expect(page.getByRole("button", { name: /保存しました/ })).toHaveCount(0, { timeout: 15_000 });   // 撮影にトーストを入れない
    await shootWhole(page, `test-results/patents-case-summary-${width}.png`);

    await open("ヒアリング");
    await expect(pane.getByRole("button", { name: "話して記録する" })).toBeVisible();
    await pane.getByPlaceholder("話した内容がここに入ります。手で書き足したり直したりもできます。").fill("インバータの損失を減らしたい。ゲートの駆動を工夫した。");
    await pane.getByRole("button", { name: "直した内容を保存" }).click();
    await expect(pane.getByText("文字", { exact: false }).first()).toBeVisible();

    await open("期限");
    await pane.locator('input[type="date"]').fill("2026-01-31");
    await pane.getByRole("button", { name: "出来事を記録" }).click();
    await expect(pane.getByText("審査請求期限（出願日から3年）")).toBeVisible();

    await open("請求項");
    await pane.locator("textarea").first().fill("【請求項１】\nスイッチング素子と、制御部と、を備えるインバータ。");
    await pane.getByRole("button", { name: "新しい版で保存" }).click();
    await expect(pane.getByText("構成要件（最新版）")).toBeVisible();
    await expect(pane.getByText("第 1 版（全 1 版）")).toBeVisible();

    // 2026-12-26: 文献・ウォッチ・分析（似た公報）は「先行文献」の 1 区画（登録した文献 → 候補 → 自分で探す → 見張る）
    for (const gone of ["文献", "ウォッチ", "分析"]) await expect(page.getByRole("button", { name: gone, exact: true })).toHaveCount(0);
    await open("先行文献");
    await expect(pane.getByTestId("prior-art")).toBeVisible();
    await expect(pane.getByTestId("prior-candidate-list").or(pane.getByTestId("prior-candidates-none"))).toBeVisible();
    await expect(pane.getByRole("textbox", { name: "先行文献を探す・番号を入れる" })).toBeVisible();
    // 番号だけ分かっている文献は、探す窓からそのまま登録できる
    await pane.getByRole("textbox", { name: "先行文献を探す・番号を入れる" }).fill("特開2026-116114");
    await pane.getByTestId("prior-add-number").click();
    await expect(pane.getByTestId("prior-registered-list")).toContainText("特開2026-116114");

    await open("AI 支援");
    await expect(pane.getByText("ローカル専用のモデルが使えないため実行できません。案件の内容はクラウドへ送りません。")).toBeVisible();
    await page.waitForTimeout(400);   // タブの色の切り替え（transition）が済んでから撮る
    await expect(page.getByRole("button", { name: /保存しました/ })).toHaveCount(0, { timeout: 15_000 });   // 撮影にトーストを入れない
    await shootWhole(page, `test-results/patents-case-${width}.png`);
    await noHorizontalOverflow(page);

    // 区画の切り替えは履歴に積まない。戻ると一覧へ。
    await page.goBack();
    await expect(page).toHaveURL(/\/patents$/);
    // 案件のカードから開く（同じ案件は上の「期限」の線の一覧にも出るので、案件の一覧の中で探す）
    await page.getByRole("list", { name: "案件" }).getByRole("link", { name: new RegExp(title) }).click();
    await expect(page).toHaveURL(/\/patents\/\d+$/);

    // 削除は ⋯ の中だけ、確認つき
    await page.getByRole("button", { name: "案件のその他の操作" }).click();
    await page.getByRole("menuitem", { name: "案件を削除" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "削除する" }).click();
    await expect(page).toHaveURL(/\/patents$/);
    await expect(page.getByRole("link", { name: new RegExp(title) })).toHaveCount(0);
  });

  test(`Patent: 分析のグラフ（応答を差し替え・${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.route("**/api/v1/patents/analytics", (route) => route.fulfill({ json: ANALYTICS }));
    await page.route("**/api/v1/patents/analytics/map", (route) => route.fulfill({ json: MAP }));
    await page.route("**/api/v1/knowledge/documents/**", (route) => route.fulfill({ json: DOCUMENT }));
    await page.goto("/patents?tab=analysis");
    for (const name of ["年別の件数", "出願人ランキング", "IPC サブクラス", "出願人 × IPC", "出願人 × 年", "請求項の数", "国・種別", "類似マップ"]) {
      await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
    }
    await expect(page.getByText("120 件中、書誌が読めたもの", { exact: false })).toBeVisible();
    await expect(page.getByText("近い点ほど内容が似ている", { exact: false })).toBeVisible();
    // 内部の参照（patents:12 など）は出さない
    await expect(page.getByText(/patents:\d+/)).toHaveCount(0);
    await page.waitForTimeout(300);
    await shootWhole(page, `test-results/patents-analysis-${width}.png`);
    await noHorizontalOverflow(page);

    // 点を押すと公報が開き、読み取った書誌は「確認が必要」と出る
    // 点は重なることがあるので、キーボードで開く（押すのと同じ動き）
    await page.getByRole("button", { name: "ゲート駆動回路 1を開く", exact: true }).focus();
    await page.keyboard.press("Enter");
    const sheet = page.getByRole("dialog");
    await expect(sheet.getByText("読み取り（確認が必要）")).toBeVisible();
    await sheet.getByRole("button", { name: "直す" }).click();
    await expect(sheet.getByLabel("出願人（「、」で区切る）")).toHaveValue("パワー電機株式会社");
    if (width === 320) await page.screenshot({ path: `test-results/patents-biblio-${width}.png` });

    // ダークでも読めること（目で見る用の写真）
    await page.keyboard.press("Escape");
    await page.emulateMedia({ colorScheme: "dark" });
    await shootWhole(page, `test-results/patents-analysis-dark-${width}.png`);
  });
}

for (const width of [1280, 320]) {
  test(`Patent: ウォッチは確認のチェックが無く、写した検索語だけ止まる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.goto("/patents");
    const title = `E2E ウォッチ ${width}`;
    await page.getByRole("button", { name: "案件を作成" }).first().click();
    await page.getByPlaceholder("発明の名称").fill(title);
    await page.getByRole("button", { name: "作成", exact: true }).click();
    await expect(page).toHaveURL(/\/patents\/\d+$/);
    const pane = page.locator('section[aria-labelledby="patent-section-title"]');
    const copied = "冷却ファンの回転数を温度に応じて制御する制御部を備える";
    await page.getByRole("button", { name: "請求項", exact: true }).click();
    await pane.locator("textarea").first().fill(`【請求項１】\n${copied}電源装置。`);
    await pane.getByRole("button", { name: "新しい版で保存" }).click();
    await expect(page.getByText("版として保存しました")).toBeVisible();
    await page.getByRole("button", { name: "先行文献", exact: true }).click();        // ウォッチは「先行文献」の中（2026-12-26）
    await expect(pane.getByRole("heading", { level: 2, name: "先行文献" })).toBeVisible();
    await expect(page.getByRole("button", { name: /保存しました/ })).toHaveCount(0, { timeout: 15_000 });   // 撮影にトーストを入れない

    await pane.getByRole("button", { name: "ウォッチを追加" }).click();
    const sheet = page.getByRole("dialog");
    await expect(sheet.locator("option", { hasText: "EPO" })).toHaveJSProperty("disabled", true);       // 鍵が未設定
    await expect(sheet.locator("option", { hasText: "鍵が未設定" }).first()).toBeAttached();
    await sheet.getByRole("combobox").first().selectOption("openalex");
    await sheet.getByRole("textbox", { name: "検索語" }).fill(`common mode noise inverter ${width}`);
    const add = sheet.getByRole("button", { name: "追加", exact: true });
    await expect(sheet.getByRole("checkbox")).toHaveCount(0);          // 確認のチェックボックスは無い
    await expect(sheet.getByText("案件の未公開の文章と重なる語は、自動で止めます")).toBeVisible();
    await expect(add).toBeEnabled();
    // 請求項を写した長い検索語は止まり、理由と言い換えの案が出る
    await sheet.getByRole("textbox", { name: "検索語" }).fill(copied);
    await add.click();
    const alert = sheet.getByRole("alert");
    await expect(alert).toContainText("未公開の文章をそのまま写した部分");
    await expect(alert).toContainText("重なった部分");
    await expect(alert).toContainText("言い換えの案");
    await page.setViewportSize({ width, height: 1100 });             // シートの下の「この言い換えで送る」まで撮る
    await page.screenshot({ path: `test-results/patents-watch-blocked-${width}.png` });
    await page.emulateMedia({ colorScheme: "dark" });
    await page.screenshot({ path: `test-results/patents-watch-blocked-dark-${width}.png` });
    await page.emulateMedia({ colorScheme: "light" });
    await sheet.getByRole("textbox", { name: "検索語" }).fill(`common mode noise inverter ${width}`);
    await expect(alert).toBeVisible();
    // 保存の後の読み直しから、見つかった公報（候補）だけ差し替える。ウォッチの一覧は本物
    await page.route(/\/api\/v1\/patents\/cases\/\d+\/watches$/, async (route) => {
      const real = await (await route.fetch()).json();
      await route.fulfill({ json: { ...real, hits: HITS } });
    });
    await add.click();
    await expect(page.getByText("ウォッチを追加しました")).toBeVisible();
    await expect(pane.getByText(`common mode noise inverter ${width}`)).toBeVisible();
    await expect(pane.locator("li", { hasText: `common mode noise inverter ${width}` }).getByText("OpenAlex（論文） · 1 週間ごと")).toBeVisible();

    // 見つかった公報の並び（候補は差し替え。押すと本物の API に無い ID を送るので、見るだけ）
    await expect(pane.getByText("インバータのコモンモード雑音を抑える回路")).toBeVisible();
    await expect(pane.getByRole("button", { name: /先行文献に登録/ }).first()).toBeVisible();
    await expect(pane.getByRole("button", { name: "処理済み（2）" })).toBeVisible();
    await expect(page.getByText("ウォッチを追加しました")).toBeHidden({ timeout: 15_000 });
    await shootWhole(page, `test-results/patents-watch-${width}.png`);
    await noHorizontalOverflow(page);

    await page.unroute(/\/api\/v1\/patents\/cases\/\d+\/watches$/);
    await page.getByRole("button", { name: "案件のその他の操作" }).click();
    await page.getByRole("menuitem", { name: "案件を削除" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "削除する" }).click();
    await expect(page).toHaveURL(/\/patents$/);
  });

  test(`Patent: AI クレームチャートの判定の表示（応答を差し替え・${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.route(/\/api\/v1\/patents\/cases\/\d+\/charts$/, (route) =>
      route.request().method() === "GET" ? route.fulfill({ json: { charts: [JUDGED] } }) : route.continue());
    await page.goto("/patents");
    const title = `E2E 判定 ${width}`;
    await page.getByRole("button", { name: "案件を作成" }).first().click();
    await page.getByPlaceholder("発明の名称").fill(title);
    await page.getByRole("button", { name: "作成", exact: true }).click();
    await expect(page).toHaveURL(/\/patents\/\d+$/);
    const pane = page.locator('section[aria-labelledby="patent-section-title"]');
    await page.getByRole("button", { name: "請求項", exact: true }).click();
    await pane.locator("textarea").first().fill("【請求項１】\nスイッチング素子と、制御部と、冷却器と、を備えるインバータ。");
    await pane.getByRole("button", { name: "新しい版で保存" }).click();
    await expect(pane.getByText("AI で判定（構成要件ごとに ○ △ × ?）")).toBeVisible();
    await expect(pane.getByText("ローカル専用のモデルが使えないため判定できません", { exact: false })).toBeVisible();

    const card = pane.locator("li", { hasText: "請求項 1 × JP 2026-000001 A インバータ" }).first();
    await expect(card.getByText("モデルの推論 · 未確認")).toBeVisible();
    await expect(card.getByText("古い判定です: 請求項が新しい版になりました。判定し直してください。")).toBeVisible();
    await expect(card.getByText("引用を原文で確かめられなかった 1 件を「?」にしました。")).toBeVisible();
    await expect(card.getByText("引用が原文に見つからないため「?」にしました")).toBeVisible();
    await expect(card.getByText("人の判定（モデルは ×）")).toBeVisible();
    await card.getByText("根拠").first().click();
    await expect(card.getByText("スイッチング素子は窒化ガリウムで構成され")).toBeVisible();
    await expect(card.getByText("【0010】 · 原文で確認")).toBeVisible();
    await expect(card.getByRole("combobox", { name: "構成要件 A の判定を直す" })).toBeVisible();
    await shootWhole(page, `test-results/patents-judge-${width}.png`);
    await noHorizontalOverflow(page);

    await page.getByRole("button", { name: "案件のその他の操作" }).click();
    await page.getByRole("menuitem", { name: "案件を削除" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "削除する" }).click();
    await expect(page).toHaveURL(/\/patents$/);
  });
}

test("Patent: 公報が無いときの分析と公報の画面（1280px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await establishSession(page, context);
  await page.goto("/patents");
  await page.getByRole("button", { name: "分析", exact: true }).click();
  // 2026-12-26: 出せる図が無いときは、空の図を並べず案内 1 つ（公報が無い／書誌が読めていない）。図があればその図だけ
  await expect(page.getByText(/まだ公報がありません|書誌（公開年・出願人・IPC・請求項の数）がまだ読めていません/).or(page.getByTestId("analytics-charts")).first()).toBeVisible();
  await expect(page.getByText("データがありません")).toHaveCount(0);
  await page.getByRole("button", { name: "公報", exact: true }).click();
  // 公報は Knowledge の「資料 › 特許」と同じ一覧。検索しなくても一覧（か、空の案内）が出て、入れる操作は「公報を入れる」1 つ
  const pubs = page.getByTestId("patent-publications");
  await expect(pubs.getByTestId("library")).toBeVisible();
  await expect(pubs.getByRole("group", { name: "資料の種類" })).toHaveCount(0);      // 種類は特許に固定（種類の切り替えは出さない）
  await pubs.getByTestId("patent-add").click();
  const menu = page.getByTestId("patent-add-menu");
  await expect(menu.getByRole("button", { name: /本文・URL を貼って取り込む/ })).toBeVisible();

  // 公開データの取得も、確認のチェックは無い（自動の検査の説明が出る）
  await menu.getByRole("button", { name: /公開データから取得/ }).click();
  const sheet = page.getByRole("dialog");
  await expect(sheet.locator("option", { hasText: "EPO" })).toHaveJSProperty("disabled", true);
  await sheet.getByRole("textbox", { name: "検索語" }).fill("power semiconductor");
  const go = sheet.getByRole("button", { name: "取得する" });
  await expect(sheet.getByRole("checkbox")).toHaveCount(0);          // 確認のチェックボックスは無い
  await expect(sheet.getByText("案件の未公開の文章と重なる語は、自動で止めます")).toBeVisible();
  await expect(go).toBeEnabled();
  // 止められたときの表示（応答を差し替え。言い換えの案は 1 タップで送る）
  const sent: string[] = [];
  await page.route(/\/api\/v1\/patents\/sources\/[a-z]+\/fetch$/, async (route) => {
    const q = route.request().postDataJSON().query as string;
    sent.push(q);
    if (q.includes("長い")) {
      await route.fulfill({ status: 422, json: { detail: { blocked: true, overlap: "冷却ファンの回転数を温度に応じて", suggestion: "冷却ファン 回転数 温度",
        message: "検索語に、案件「試験」の未公開の文章をそのまま写した部分（25 文字以上の連続）があるため、外部へは送りませんでした。重なった部分: 「冷却ファンの回転数を温度に応じて」。キーワードに分けて入れ直してください" } } });
    } else await route.fulfill({ status: 201, json: { job_id: "j" } });
  });
  await sheet.getByRole("textbox", { name: "検索語" }).fill("長い写し");
  await go.click();
  await expect(sheet.getByRole("alert")).toContainText("言い換えの案: 冷却ファン 回転数 温度");
  await page.screenshot({ path: "test-results/patents-fetch-blocked-1280.png" });
  await sheet.getByRole("button", { name: "この言い換えで送る" }).click();
  await expect.poll(() => sent).toEqual(["長い写し", "冷却ファン 回転数 温度"]);
  await expect(sheet).toBeHidden();                                  // 送れたのでシートは閉じる

  // 鍵の設定は Settings の「API キー」にまとめた。公報のタブからはそこへ移る
  await pubs.getByTestId("patent-add").click();
  await page.getByRole("link", { name: "取得先のキー（Settings）" }).click();
  await expect(page).toHaveURL(/\/settings\/keys$/);
  await expect(page.getByText("EPO OPS（世界の公報）")).toBeVisible();
  await page.screenshot({ path: "test-results/patents-source-keys-1280.png" });
});

// ---- 差し替える応答（本物の形: backend/app/patents/analytics.py） ----
const APPLICANTS = ["パワー電機株式会社", "東邦インバータ工業", "Northwind Power Systems Inc.", "日本半導体デバイス", "株式会社グリッドテック",
  "三和モータ", "Contoso Electric GmbH", "大和パワエレ研究所", "旭制御システム", "北辰電子", "瑞穂エナジー", "Fabrikam Semiconductor",
  "青葉電機", "白鷺工業", "富岳デバイス"];
const IPCS = ["H02M", "H01L", "H03K", "H02P", "G05F", "H02J", "B60L", "H05K"];
const YEARS = [2012, 2013, 2014, 2015, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025];
const ANALYTICS = {
  documents: 120,
  coverage: { year: 112, applicant: 104, ipc: 98, claims: 87 },
  by_year: YEARS.map((y, i) => ({ key: String(y), count: [3, 4, 6, 5, 7, 9, 8, 12, 14, 13, 11, 10, 10][i] })),
  applicants: APPLICANTS.map((a, i) => ({ key: a, count: Math.max(1, 22 - i * 1.5 | 0) })),
  ipc_subclasses: IPCS.map((k, i) => ({ key: k, count: [41, 28, 19, 15, 9, 7, 5, 3][i] })),
  countries: [{ key: "JP", count: 74 }, { key: "US", count: 21 }, { key: "WO", count: 11 }, { key: "EP", count: 8 }, { key: "CN", count: 4 }, { key: "DE", count: 2 }],
  kinds: [{ key: "A", count: 82 }, { key: "B", count: 30 }, { key: "U", count: 8 }],
  applicant_ipc: APPLICANTS.slice(0, 8).flatMap((a, i) => IPCS.map((s, j) => ({ applicant: a, ipc: s, count: (i * 3 + j * 5) % 7 === 0 ? 0 : Math.max(0, 9 - i - j + ((i + j) % 3)) })))
    .filter((r) => r.count > 0),
  applicant_year: APPLICANTS.slice(0, 8).flatMap((a, i) => YEARS.map((y, j) => ({ applicant: a, year: String(y), count: (i + j) % 4 === 0 ? 0 : ((i * 7 + j * 3) % 5) })))
    .filter((r) => r.count > 0),
  claims_histogram: [{ key: "1–5", count: 18 }, { key: "6–10", count: 31 }, { key: "11–15", count: 20 }, { key: "16–20", count: 11 }, { key: "21–30", count: 5 }, { key: "31–", count: 2 }],
  note: "取り込んだ公報だけの集計です。選び方によって偏るので、業界全体の傾向とは限りません。書誌が読めていない公報は数えていません。",
};
const MAP = {
  model: "ruri-v3-310m",
  explained: [0.21, 0.12],
  points: Array.from({ length: 60 }, (_, i) => {
    const c = i % 5, a = (i * 2.399) % (Math.PI * 2), r = 0.05 + ((i * 37) % 11) / 60;
    const centers = [[-0.4, 0.2], [0.3, 0.35], [0.1, -0.3], [-0.2, -0.25], [0.45, -0.05]];
    return {
      ref: `patents:${i + 1}`, title: `ゲート駆動回路 ${i + 1}`,
      x: centers[c][0] + Math.cos(a) * r, y: centers[c][1] + Math.sin(a) * r,
      applicant: APPLICANTS[i % 8], ipc: i % 13 === 0 ? "" : IPCS[(c + (i % 3 === 0 ? 1 : 0)) % 7], year: String(YEARS[i % YEARS.length]),
    };
  }),
};
const DOCUMENT = {
  ref: "patents:1", title: "ゲート駆動回路 1", collection: "patents", collection_kind: "patents", source: "", url: "",
  sensitivity: "confidential", basis: "", ai_use: "allowed", text: "【発明の名称】ゲート駆動回路\n【要約】スイッチング損失を減らす。", text_truncated: false,
  chunk_count: 1, meta: { biblio: { applicants: ["パワー電機株式会社"], ipc: ["H02M 1/08", "H03K 17/16"], filing_date: "2021-04-02",
    publication_date: "2022-10-14", claims_count: 8, country: "JP", kind: "A", source: "ocr_extract" } },
  identifiers: [], references: [], assets: [], annotations: [], analysis_kinds: {}, related: [],
};
const HITS = [
  { id: 9001, watch_id: 1, doc_ref: "patents:901", title: "インバータのコモンモード雑音を抑える回路", score: 0.82, status: "new", created: 1795000000 },
  { id: 9002, watch_id: 1, doc_ref: "patents:902", title: "Common-mode noise suppression in multilevel inverters with an extremely long title that must be cut", score: 0.77, status: "new", created: 1794990000 },
  { id: 9003, watch_id: 1, doc_ref: "patents:903", title: "電力変換装置のゲート駆動", score: 0.7, status: "relevant", created: 1794900000 },
  { id: 9004, watch_id: 1, doc_ref: "patents:904", title: "モータ駆動装置", score: 0.6, status: "registered", created: 1794800000 },
  { id: 9005, watch_id: 1, doc_ref: "patents:905", title: "無関係な照明装置", score: 0.3, status: "excluded", created: 1794700000 },
];
