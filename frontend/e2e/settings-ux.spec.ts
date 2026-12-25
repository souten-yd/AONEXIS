import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";
import { emptyCloud } from "./support/cloudModels";

/** Settings の作り直し（2026-12-04）: AI の項目の分類・名前・検索・移した項目の案内・要対応の印の受け入れ E2E。
 *
 *  目的:
 *   - AI のまとまりが 5 つ（モデル・計算の場所・API キー・機能ごとの AI・守りと費用）で並び、計算の場所と機能ごとの AI は
 *     面（この PC／別の機械／外部の GPU／クラウドの AI、チャットと記憶／調査／資料／開発／AI チーム）で切り替わること。
 *   - 前の URL（/settings/memory・/settings/assistant・/settings/nodes・/settings/runpod・/settings/dev）が移した先を開き、
 *     名前が変わった面は前の名前を知らせること。
 *   - 検索が項目に当たり（前の名前でも）、結果に置き場所を出し、開くとその面の枠まで送ること。エキスパートの項目は開くと入になること。
 *   - 調査の動かし方（前の「調べる量」。2026-12-25 に、読むページ数などの量の欄をやめて名前を変えた）が「調査」の面にあり、鍵の一覧に案内が残ること。
 *   - 守りと費用が、外への送信・守る資料・費用の上限を 1 枚で見せ、要対応（上限なし・RunPod が止まった）を
 *     左の一覧・面の切り替え・面の先頭に、エキスパートが切でも出すこと。値は見るだけで、変える場所へのリンクであること。
 *   - 390px・320px ではみ出さないこと。
 *  評価: 上の表示・遷移・属性を実画面で確かめる（守りと費用・要対応は API を差し替えて状態を作る）。
 *  対象: route:/settings, file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/registry.ts,
 *        file:frontend/src/features/settings/GuardSettings.tsx, file:frontend/src/features/settings/AiGuides.tsx
 *  根拠: 2026-12-04 利用者「Settings の中身や AI 項目の名前や設定も改めて刷新して」。設計は docs/design-settings-ux.md。
 *        決まりは AGENTS.md「UI ルール」（不要な表示は隠しエキスパートで開く・要対応の印は常に出す）。
 *  外部へは何も取りに行かない。SETTINGS_SHOT_DIR があれば写しを残す。 */

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const shotDir = process.env.SETTINGS_SHOT_DIR ?? "";
async function shot(page: Page, name: string) {
  if (!shotDir) return;
  mkdirSync(shotDir, { recursive: true });
  await page.screenshot({ path: `${shotDir}/accept-${name}.png`, fullPage: true });
}

test("Settings: AI は 6 つのカテゴリと面で並び、前の URL は移した先を開く（1280px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await page.goto("/settings/models");
  const nav = page.getByRole("navigation", { name: "設定のカテゴリ" });
  await expect(nav.getByRole("link").first()).toBeVisible();      // 一覧が描かれる前に読まない
  const names = (await nav.getByRole("link").allInnerTexts()).map((n) => n.trim());
  expect(names.slice(0, 4)).toEqual(["アカウント", "コンパニオン機器", "表示と操作", "ニュースと Noesis"]);
  expect(names.slice(4, 10)).toEqual(["AI を使う作業", "モデル", "計算の場所", "API キー", "機能ごとの AI", "守りと費用"]);

  // モデル: 値を変える画面（Models）への案内の行。共通設定は URL で直接開く。
  await expect(page.getByRole("heading", { level: 2, name: "モデル" })).toBeVisible();
  const models = page.getByTestId("models-guide");
  await expect(models.locator("[data-guide-row]")).toHaveCount(3);
  await expect(models.getByRole("link", { name: /検索に使うモデル/ })).toHaveAttribute("href", "/models?tab=embed");
  await expect(page.getByTestId("models-runtime-guide").getByRole("link", { name: /使っていないモデルを自動で止める/ })).toHaveAttribute("href", "/models?settings=1");

  // 計算の場所: 4 つの面。前の「推論の機械」「外部の GPU（RunPod）」の URL は面としてそのまま開く。
  await nav.getByRole("link", { name: "計算の場所" }).click();
  await expect(page).toHaveURL(/\/settings\/compute$/);
  const compute = page.getByRole("navigation", { name: "計算の場所" });
  await expect(compute.getByRole("link")).toHaveText(["この PC", "別の機械", "用途ごとの割り当て", "モデルの共有", "外部の GPU（RunPod）", "クラウドの AI"]);
  await expect(page.getByTestId("compute-local")).toBeVisible();
  await page.goto("/settings/nodes");
  await expect(page.getByRole("heading", { level: 2, name: "計算の場所" })).toBeVisible();
  await expect(compute.getByRole("link", { name: "別の機械" })).toHaveAttribute("aria-current", "page");
  await expect(nav.getByRole("link", { name: "計算の場所" })).toHaveAttribute("aria-current", "page");
  await expect(page.locator("[data-face-was]")).toContainText("前の名前: 推論の機械");
  await expect(page.getByTestId("inference-nodes")).toBeVisible();
  await page.goto("/settings/runpod");
  await expect(compute.getByRole("link", { name: "外部の GPU（RunPod）" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByTestId("runpod-settings")).toBeVisible();
  await compute.getByRole("link", { name: "クラウドの AI" }).click();
  await expect(page.getByTestId("compute-cloud")).toContainText("いまは使っていません");
  await expect(page.getByTestId("compute-cloud").getByRole("link", { name: /プロバイダと使うモデルを選ぶ/ })).toHaveAttribute("href", "/models?tab=frontier");

  // 機能ごとの AI: 5 つの面。前の「AI アシスタント」の URL はチャットと記憶を開き、移ったことを知らせる。
  await page.goto("/settings/assistant");
  const usage = page.getByRole("navigation", { name: "機能ごとの AI" });
  await expect(usage.getByRole("link")).toHaveText(["チャットと記憶", "調査", "資料（Knowledge）", "開発（OpenCode）", "AI チーム（Nexarch）"]);
  await expect(usage.getByRole("link", { name: "チャットと記憶" })).toHaveAttribute("aria-current", "page");
  await expect(page.locator("[data-settings-moved]")).toContainText("「AI アシスタント」は");
  await expect(page.getByRole("textbox", { name: "アシスタントの名前", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "AI の記憶", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: /Deep Research の上限/ })).toHaveCount(0);
  // 新しい URL で開いたときは、移った知らせを出さない
  await page.goto("/settings/usage");
  await expect(page.getByRole("textbox", { name: "アシスタントの名前", exact: true })).toBeVisible();
  await expect(page.locator("[data-settings-moved]")).toHaveCount(0);
  await page.goto("/settings/dev");
  await expect(usage.getByRole("link", { name: "開発（OpenCode）" })).toHaveAttribute("aria-current", "page");
  await expect(page.locator("#dev-workspace")).toBeVisible();
  await usage.getByRole("link", { name: "資料（Knowledge）" }).click();
  await expect(page).toHaveURL(/\/settings\/library$/);
  await expect(page.getByTestId("library-quality")).toHaveAttribute("href", "/knowledge");
  await usage.getByRole("link", { name: "AI チーム（Nexarch）" }).click();
  await expect(page.getByTestId("team-leader")).toHaveAttribute("href", "/commander");
  await shot(page, "1280-team");
});

test("Settings: 調査の動かし方は API キーから調査の面へ移り、鍵の一覧に案内が残る", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await page.goto("/settings/keys");
  const research = page.locator("section[aria-labelledby='keys-research']");
  await expect(research).toBeVisible();
  await expect(research.getByRole("listitem").filter({ hasText: "調査の動かし方" })).toHaveCount(0);
  await expect(research.locator("[data-moved-note]").getByRole("link")).toHaveAttribute("href", "/settings/research");
  await research.locator("[data-moved-note]").getByRole("link").click();
  await expect(page.getByRole("navigation", { name: "機能ごとの AI" }).getByRole("link", { name: "調査" })).toHaveAttribute("aria-current", "page");
  // 普段: 自動の切り替え・制限時間・調査の動かし方。数値の上限はエキスパート。
  await expect(page.getByTestId("research-caps").getByRole("checkbox", { name: "Deep Research の量を自動で決める" })).toBeVisible();
  await expect(page.getByLabel("Deep Research の制限時間", { exact: true })).toBeVisible();
  await expect(page.getByLabel("根拠の文字数の上限", { exact: true })).toHaveCount(0);
  const limits = page.getByTestId("research-limits");
  await expect(limits.getByRole("heading", { name: "調査の動かし方", exact: true })).toBeVisible();
  await limits.getByRole("button", { name: "数を変える" }).click();
  await expect(limits.getByLabel(/LLM を同時に使う本数/)).toBeVisible();
  await expect(limits.getByRole("textbox")).toHaveCount(4);                    // やめた 18 個の欄は出さない（量は深さで決まる）
  await shot(page, "1280-research");
});

test("Settings: 検索は項目に当たり、前の名前でも探せて、結果からその枠を開く", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await page.goto("/settings");
  // 「/」で検索欄へ
  await page.getByRole("heading", { level: 2, name: "アカウント" }).click();
  await page.keyboard.press("/");
  const search = page.getByRole("searchbox", { name: "設定を検索" });
  await expect(search).toBeFocused();
  const results = page.getByTestId("settings-search-results");

  // 前の名前で探す → いまの場所が出る
  await search.fill("推論の機械");
  const node = results.locator("[data-search-hit]", { hasText: "別の機械を登録する" });
  await expect(node).toContainText("前の名前: 推論の機械");
  await expect(node.locator("[data-search-where]")).toHaveText("AI › 計算の場所 › 別の機械");
  // 全角・半角・大文字小文字は区別しない。語は空白で区切って全部に当てる
  await search.fill("ｒｕｎｐｏｄ 上限");
  await expect(results.locator("[data-search-hit]").first()).toContainText("RunPod の 1 日の上限・自動停止");
  await shot(page, "1280-search");
  // Enter で最初の結果を開き、その枠まで送る
  await search.press("Enter");
  await expect(page).toHaveURL(/\/settings\/runpod$/);
  await expect(search).toHaveValue("");
  await expect(page.getByTestId("runpod-settings")).toHaveAttribute("data-settings-focus", "");
  await expect(page.getByTestId("runpod-settings")).toBeInViewport();

  // エキスパートの項目は札が付き、開くとエキスパートが入になる
  await search.fill("監査ログ");
  const audit = results.locator("[data-search-hit]", { hasText: "監査ログ" });
  await expect(audit).toContainText("エキスパート");
  await audit.click();
  await expect(page).toHaveURL(/\/settings\/system$/);
  await expect(page.getByRole("switch", { name: "エキスパート" })).toHaveAttribute("aria-checked", "true");
  await expect(page.getByRole("heading", { name: "監査ログ" })).toBeVisible();

  // Settings の外にある設定は、画面の名前を出してそこへ送る
  await search.fill("自動アンロード");
  const unload = results.locator("[data-search-hit]", { hasText: "使っていないモデルを自動で止める" });
  await expect(unload).toContainText("前の名前: アイドル時に自動アンロード");
  await expect(unload.locator("[data-search-where]")).toHaveText("Models › LLM 共通設定");
  await unload.click();
  await expect(page).toHaveURL(/\/models/);
  await expect(page.getByRole("dialog", { name: "LLM 共通設定", exact: true })).toBeVisible();

  // 当たらないとき
  await page.goto("/settings");
  await search.fill("zzzz-no-such-setting");
  await expect(results).toContainText("一致する項目はありません");
  await search.press("Escape");
  await expect(page.getByRole("heading", { level: 2, name: "アカウント" })).toBeVisible();
});

/** 守りと費用・要対応の印のための状態: OpenRouter を使う設定（月の上限なし・OpenCode だけ送る）、RunPod は上限で止まっている。 */
async function mockGuardWorld(page: Page) {
  const cloud = emptyCloud();
  Object.assign(cloud.providers[0], { configured: true, key_hint: "••••abcd", enabled: true, models: ["anthropic/claude-test"], monthly_budget_usd: 0, spent_this_month_usd: 1.25 });
  cloud.egress.opencode = true;
  await page.route("**/api/v1/models/cloud", (route) => route.request().method() === "GET" ? route.fulfill({ json: cloud }) : route.fallback());
  await page.route("**/api/v1/runpod", (route) => route.request().method() === "GET" ? route.fulfill({ json: {
    key_set: true, daily_limit_usd: 5, idle_stop_min: 10, cold_start_wait_s: 180, max_pods: 1, delete_stopped_after_h: 24, auto_enabled: true,
    blocked: true, block_reason: "今日の上限（5.00 ドル）に達したので、RunPod を止めています", spend_today: 5.02,
  } }) : route.fallback());
}

for (const width of [1280, 390, 320]) {
  test(`Settings: 守りと費用は 1 枚で見渡せ、要対応の印はエキスパートが切でも出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width >= 1000 ? 900 : 800 });
    await presetExpert(page, false);
    await establishSession(page, context);
    await mockGuardWorld(page);
    await page.goto("/settings/guard");
    await expect(page.getByRole("heading", { level: 2, name: "守りと費用" })).toBeVisible();
    const nav = page.getByRole("navigation", { name: "設定のカテゴリ" });
    // 要対応の印: 左の一覧（守りと費用・計算の場所）と、面の先頭
    await expect(nav.getByRole("link", { name: /守りと費用/ }).locator("[data-attention-dot]")).toHaveCount(1);
    await expect(nav.getByRole("link", { name: /計算の場所/ }).locator("[data-attention-dot]")).toHaveCount(1);
    await expect(nav.getByRole("link", { name: /アカウント/ }).locator("[data-attention-dot]")).toHaveCount(0);
    const attention = page.getByTestId("guard-attention");
    await expect(attention).toContainText("OpenRouter に月の上限がありません");
    await expect(attention).toContainText("今日の上限（5.00 ドル）に達したので、RunPod を止めています");

    // 外への送信: 機能ごとに送る／送らない。変える場所は Models › Frontier の 1 つ（ここは見るだけ）。
    const egress = page.getByTestId("guard-egress");
    await expect(egress.locator("[data-guard-egress-summary]")).toHaveText("1 個の機能が、クラウドの AI へ送れます。");
    await expect(egress.locator("[data-guard-caller='opencode']")).toContainText("送る");
    await expect(egress.locator("[data-guard-caller='assistant']")).toContainText("送らない");
    await expect(egress.getByRole("checkbox")).toHaveCount(0);
    await expect(egress.getByTestId("guard-egress-edit")).toHaveAttribute("href", "/models?tab=frontier");
    await expect(egress.getByRole("link", { name: /送った内容の扱い（OpenRouter）/ })).toContainText("学習に使う提供元へは送らない");

    // 守る資料: 資料ごとの区分の変更は下の「資料の区分」の 1 か所（この枠には切り替えを置かない）。扱える機械はこの PC だけ。
    const guarded = page.getByTestId("guard-protected");
    await expect(guarded).toContainText("下の「資料の区分」で変えられます");
    await expect(guarded.getByRole("checkbox")).toHaveCount(0);
    await expect(guarded.getByRole("link", { name: /守る資料を扱える別の機械/ })).toHaveAttribute("href", "/settings/nodes");

    // 費用の上限
    const cost = page.getByTestId("guard-cost");
    const openrouter = cost.getByRole("link", { name: /OpenRouter（月）/ });
    await expect(openrouter).toContainText("今月 1.25 ドル");
    await expect(openrouter.locator("[data-attention]")).toHaveText("上限なし");
    await expect(cost.getByTestId("guard-runpod")).toContainText("上限 5.00 ドル");
    await expect(cost.getByTestId("guard-runpod").locator("[data-attention]")).toHaveText("止まっています");
    await expect(cost.getByTestId("guard-runpod")).toHaveAttribute("href", "/settings/runpod");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `${width}-guard`);

    // 面の切り替えにも印（外部の GPU）。別の面には付かない。
    await page.goto("/settings/compute");
    const faces = page.getByRole("navigation", { name: "計算の場所" });
    await expect(faces.getByRole("link", { name: /外部の GPU/ }).locator("[data-attention-dot]")).toHaveCount(1);
    await expect(faces.getByRole("link", { name: "この PC" }).locator("[data-attention-dot]")).toHaveCount(0);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    // 携帯では、後ろの面を直接開いても選んでいる面が見える
    await page.goto("/settings/team");
    await expect(page.getByRole("navigation", { name: "機能ごとの AI" }).getByRole("link", { name: "AI チーム（Nexarch）" })).toBeInViewport({ ratio: 0.9 });
    await expect(nav.getByRole("link", { name: /機能ごとの AI/ })).toBeInViewport({ ratio: 0.9 });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await shot(page, `${width}-team`);
  });
}

test("Settings: 何も使っていないとき、守りと費用に要対応は出ない", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 800 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await page.route("**/api/v1/models/cloud", (route) => route.request().method() === "GET" ? route.fulfill({ json: emptyCloud() }) : route.fallback());
  await page.route("**/api/v1/runpod", (route) => route.request().method() === "GET" ? route.fulfill({ json: { key_set: false, daily_limit_usd: null, idle_stop_min: 10, cold_start_wait_s: 180 } }) : route.fallback());
  await page.goto("/settings/guard");
  await expect(page.getByTestId("guard-egress").locator("[data-guard-egress-summary]")).toHaveText("クラウドの AI は使っていません。外へは何も送りません。");
  await expect(page.getByTestId("guard-cost").getByTestId("guard-runpod")).toContainText("使っていません");
  await expect(page.getByTestId("guard-attention")).toHaveCount(0);
  await expect(page.locator("[data-attention-dot]")).toHaveCount(0);
  await expect(page.locator("[data-attention]")).toHaveCount(0);
});
