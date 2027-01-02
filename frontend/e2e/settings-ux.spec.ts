import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession, serverIsMac } from "./support/session";
import { presetExpert } from "./support/expert";
import { emptyCloud } from "./support/cloudModels";
import { SETTINGS_CATEGORIES, SETTINGS_ITEMS, searchSettings } from "../src/features/settings/registry";

/** Settings の分類（2026-12-26 の組み替え: 3 まとまり 11 カテゴリ）・名前・検索・前の URL・要対応の印の受け入れ E2E。
 *
 *  目的:
 *   - 左の一覧が 11 カテゴリで並び、AI の使い方（早見表／入り切り／チャットと記憶／調査／資料／開発／AI チーム）と
 *     AI を動かす場所（この機械／別の機械／外部の GPU／クラウドの AI／モデルの共有）が面で切り替わり、面に部品そのものがあること。
 *   - 前の URL が全部、正しい面に着き、名前が変わった面は前の名前を知らせること。
 *   - 検索の目録の全項目が、実在する面と枠を指し、項目ごとに必要な権限が組み替えの前と同じであること。
 *   - 検索が項目に当たり（前の名前でも）、結果に置き場所を出し、開くとその面の枠まで送ること。エキスパートの項目は開くと入になること。
 *   - 守りと費用が、外への送信・守る資料・費用の上限を 1 枚で見せ、要対応（上限なし・RunPod が止まった）を
 *     左の一覧・面の切り替え・面の先頭に、エキスパートが切でも出すこと。値は見るだけで、変える場所へのリンクであること。
 *   - 1280px・390px・320px ではみ出さないこと。
 *  評価: 上の表示・遷移・属性を実画面で確かめる（守りと費用・要対応は API を差し替えて状態を作る）。権限と目録は地図を直接読む。
 *  対象: route:/settings, file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/registry.ts,
 *        file:frontend/src/features/settings/GuardSettings.tsx, file:frontend/src/features/settings/ScheduleSettings.tsx
 *  根拠: 2026-12-04 利用者「Settings の中身や AI 項目の名前や設定も改めて刷新して」、2026-12-26 利用者「設定の統廃合。分類や表示を
 *        整理整頓して、関連する設定を散りばめずに集めて」。設計は docs/design-settings-ux.md。
 *        決まりは AGENTS.md「UI ルール」（不要な表示は隠しエキスパートで開く・要対応の印は常に出す）。
 *  外部へは何も取りに行かない。SETTINGS_SHOT_DIR があれば写しを残す。 */

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const shotDir = process.env.SETTINGS_SHOT_DIR ?? "";
async function shot(page: Page, name: string) {
  if (!shotDir) return;
  mkdirSync(shotDir, { recursive: true });
  await page.screenshot({ path: `${shotDir}/accept-${name}.png`, fullPage: true });
}

const AITASK_FACES = ["入り切り", "チャットと記憶", "調査", "資料", "開発", "AI チーム"];
const MODEL_FACES = ["この機械", "外部の GPU", "クラウドの AI", "モデルの共有"];
const DETAIL_FACES = ["早見表", "仕事の配り方", "別の機械"];      // まかせ方 › くわしく（2027-01-02 に移した。URL は同じ）

test("Settings: 12 のカテゴリと面で並び、面には案内でなく部品がある（1280px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await page.goto("/settings/models");
  const nav = page.getByRole("navigation", { name: "設定のカテゴリ" });
  await expect(nav.getByRole("link").first()).toBeVisible();      // 一覧が描かれる前に読まない
  // PC（1100px〜）は先頭に入口の盤「今の様子」が付く。分類の並びはそのあと
  const names = (await nav.getByRole("link").allInnerTexts()).map((n) => n.trim()).filter((n) => n !== "今の様子");
  expect(names).toEqual(SETTINGS_CATEGORIES.map((c) => c.label));
  expect(names).toEqual(["アカウント", "表示と操作", "時計", "まかせ方", "AI の使い方", "AI を動かす場所", "鍵・守り・費用", "ニュースと Noesis",
    "静かさと電力", "予定と通知", "機能と拡張", "更新と管理"]);

  const models = page.getByRole("navigation", { name: "AI を動かす場所" });
  await expect(models.getByRole("link")).toHaveText(MODEL_FACES);
  await expect(page.getByTestId("models-guide").getByRole("link", { name: /検索に使うモデル/ })).toHaveAttribute("href", "/models?tab=embed");
  await expect(page.getByTestId("llm-common")).toBeVisible();
  // まかせ方: ふだんは面の札を並べず、くわしくの面は下の一覧から。くわしくの面どうしは札で替わる
  await nav.getByRole("link", { name: "まかせ方" }).click();
  await expect(page.getByTestId("prefs")).toBeVisible();
  await expect(page.locator("[data-settings-faces]")).toHaveCount(0);
  await page.getByTestId("prefs-details").getByRole("link", { name: /別の機械/ }).click();
  const detail = page.getByRole("navigation", { name: "まかせ方" });
  await expect(detail.getByRole("link")).toHaveText(DETAIL_FACES);
  await expect(page.getByTestId("inference-nodes")).toBeVisible();
  await expect(page.getByTestId("machine-ledger")).toBeVisible();
  await nav.getByRole("link", { name: "AI を動かす場所" }).click();
  await models.getByRole("link", { name: "クラウドの AI" }).click();
  await expect(page.getByRole("list", { name: "プロバイダ" })).toBeVisible();

  await nav.getByRole("link", { name: "AI の使い方" }).click();
  const usage = page.getByRole("navigation", { name: "AI の使い方" });
  await expect(usage.getByRole("link")).toHaveText(AITASK_FACES);
  await expect(usage.locator("[aria-current='page']")).toHaveText("入り切り");
  await usage.getByRole("link", { name: "入り切り" }).click();
  await expect(page.getByTestId("ai-tasks")).toBeVisible();
  await usage.getByRole("link", { name: "チャットと記憶" }).click();
  await expect(page.getByTestId("usage-rows")).toBeVisible();
  await usage.getByRole("link", { name: "資料" }).click();
  await expect(page.getByTestId("usage-library").getByTestId("research-auto-save")).toBeVisible();
  await expect(page.getByTestId("quality-default")).toBeVisible();
  await usage.getByRole("link", { name: "AI チーム" }).click();
  await expect(page.locator("[data-nexarch-settings]")).toBeVisible();
  await shot(page, "1280-team");

  await nav.getByRole("link", { name: "予定と通知" }).click();
  await expect(page).toHaveURL(/\/settings\/schedule$/);
  await expect(page.getByTestId("schedule-band")).toBeVisible();
  await expect(page.getByTestId("schedule-news-quiet")).toBeVisible();
  await expect(page.locator("[data-quiet-hours]")).toBeVisible();
});

/** 前の URL（と今の URL）→ 開くカテゴリの見出し・選ばれる面。 */
const OLD_URLS: [string, string, string | null][] = [
  ["account", "アカウント", null], ["companion", "時計", null], ["appearance", "表示と操作", null], ["experience", "表示と操作", null],
  ["news", "ニュースと Noesis", null], ["news?tab=display", "ニュースと Noesis", null],
  ["ai-map", "まかせ方", "早見表"], ["prefs", "まかせ方", null], ["aitasks", "AI の使い方", "入り切り"], ["placement", "まかせ方", "仕事の配り方"],
  ["models", "AI を動かす場所", "この機械"], ["compute", "AI を動かす場所", "この機械"], ["nodes", "まかせ方", "別の機械"],
  ["modelshare", "AI を動かす場所", "モデルの共有"], ["runpod", "AI を動かす場所", "外部の GPU"], ["cloud", "AI を動かす場所", "クラウドの AI"],
  ["frontier", "AI を動かす場所", "クラウドの AI"], ["keys", "鍵・守り・費用", "API キー"],
  ["usage", "AI の使い方", "チャットと記憶"], ["assistant", "AI の使い方", "チャットと記憶"], ["memory", "AI の使い方", "チャットと記憶"], ["chat", "AI の使い方", "チャットと記憶"],
  ["research", "AI の使い方", "調査"], ["library", "AI の使い方", "資料"], ["knowledge", "AI の使い方", "資料"],
  ["dev", "AI の使い方", "開発"], ["opencode", "AI の使い方", "開発"], ["team", "AI の使い方", "AI チーム"], ["nexarch", "AI の使い方", "AI チーム"],
  ["guard", "鍵・守り・費用", "守りと費用"], ["privacy", "鍵・守り・費用", "守りと費用"], ["cost", "鍵・守り・費用", "守りと費用"],
  ["notifications", "予定と通知", "通知"], ["gpu", "静かさと電力", "性能と電力"], ["hardware", "静かさと電力", "ファンと温度"], ["machine", "静かさと電力", "サーバーモードと画面"],
  ["features", "機能と拡張", "オプション機能"], ["features?tab=skills", "機能と拡張", "スキル"], ["features?tab=extensions", "機能と拡張", "拡張機能"],
  ["extensions", "機能と拡張", "拡張機能"], ["skills", "機能と拡張", "スキル"], ["?extension=none", "機能と拡張", "拡張機能"],
  ["users", "更新と管理", "ユーザーと権限"], ["system", "更新と管理", "更新とバックアップ"],
];

test("Settings: 前の URL が全部、正しい面に着く", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1280, height: 900 });
  await presetExpert(page, false);
  await establishSession(page, context);
  const mac = await serverIsMac(page);
  for (const [url, category, face] of OLD_URLS) {
    await page.goto(url.startsWith("?") ? `/settings${url}` : `/settings/${url}`);
    await expect(page.getByRole("heading", { level: 2, name: category, exact: true }), url).toBeVisible();
    if (face && !(mac && category === "静かさと電力")) await expect(page.getByRole("navigation", { name: category }).locator("[aria-current='page']"), url).toHaveText(face);
  }
  await page.goto("/settings/assistant");
  await expect(page.locator("[data-settings-moved]")).toContainText("「AI アシスタント」は");
  await page.goto("/settings/usage");
  await expect(page.getByTestId("usage-rows")).toBeVisible();
  await expect(page.locator("[data-settings-moved]")).toHaveCount(0);
});

test("Settings: 目録の全項目が、実在する面と枠を指す", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  test.setTimeout(240_000);
  const faces = SETTINGS_CATEGORIES.flatMap((c) => c.faces?.map((f) => f.id) ?? [c.id]);
  for (const item of SETTINGS_ITEMS) {
    if (item.face) expect(faces, item.label).toContain(item.face);
    else expect(item.to, item.label).toMatch(/^\/(models|knowledge|commander|patents|files\?inbox=|settings\/(news|features)\?)/);
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  await presetExpert(page, true);
  await establishSession(page, context);
  // OpenCode を入れた機械・RunPod の鍵がある機械でだけ出る枠（中身は dev-workspace-settings・runpod-lifecycle の spec が見る）
  // 早見表の枠は、表の応答・場所が 2 つ以上・確かめる行がある時に出る（中身は settings-ai-map の spec が作り物の応答で見る）
  const needsSetup = ["#dev-roles", "#dev-workflow", "[data-testid='runpod-summary']", "[data-testid='runpod-manual']", "[data-testid='ai-map-table']", "[data-testid='ai-map-places']", "[data-testid='ai-map-check']"];
  const macOnlyGone = (await serverIsMac(page)) ? ["gpu", "hardware"] : [];      // Mac に無い面の枠
  const anchored = SETTINGS_ITEMS.filter((i) => i.face && i.anchor && !needsSetup.includes(i.anchor) && !macOnlyGone.includes(i.face));
  for (const face of new Set(anchored.map((i) => i.face!))) {
    await page.goto(`/settings/${face}`);
    for (const item of anchored.filter((i) => i.face === face)) await expect.soft(page.locator(item.anchor!).first(), `${item.label}（${face}）`).toBeAttached();
  }
});

/** 権限の組み合わせ → 検索に出る項目。2026-12-26 の組み替えの前の地図と突き合わせて、同じであることを確かめた表。 */
const PERMISSIONS = ["settings.manage", "workflows.run", "workflows.edit", "system.view", "users.manage", "audit.view"];
const NEEDS: Record<string, string[]> = {
  "誰でも": [
    "パスワードを変える",
    "二要素認証（TOTP）",
    "顔認証・指紋・パスキー",
    "ログイン中の端末",
    "テーマ・アクセントカラー・OLED 完全黒",
    "画面の動き",
    "フリックでメニューを開閉・題名で先頭へ",
    "Home のグラフの履歴",
    "ホームの祝い・試験の失敗をホームに出す",
    "メニューに出す項目・よく使う機能",
    "不具合の切り分けの目印",
    "ニュースのチャンネル・ソース・表示",
    "日刊・週刊のまとめの重点",
    "ニュースの表示・好み（デザイン・関心・ミュート）",
    "Noesis とつなぐ",
    "ニュースを取得しない時間帯",
    "日刊・週刊のまとめを作る時刻と曜日"
  ],
  "workflows.run": [
    "コンパニオン機器（時計）の登録・診断",
    "USB でつないで登録",
    "時計のアプリ（目録・取り込み）",
    "アシスタントの名前",
    "会話の自動圧縮",
    "圧縮を始める大きさ（割合・トークン）",
    "AI の記憶（覚えていること・承認待ち・すべて消す）",
    "Deep Research の上限（根拠の量・制限時間）",
    "調査の動かし方（同時に使う本数・照合の時間・計画の確認）",
    "機械での読み取りを断っているサイトも読む（robots.txt）",
    "モデルごとに入れる量",
    "資料の取り込みの品質（速い・標準・高品質・最高）",
    "資料の翻訳の順番待ち",
    "会話の調査を資料へ自動で入れる",
    "AI チームの既定（チームリーダー・役割・保存先）",
    "AI チームの全体の既定（聞かずに進める・Web の調査・通知・同時並列・スウォーム）",
    "AI チームのアカウント・自動で戻す・再開の文言"
  ],
  "settings.manage": [
    "AI の早見表（どの作業が、どのモデル・どの機械で動くか）",
    "場所ごとに、頼っている作業を見る（推論 PC を止めると何が止まるか）",
    "確かめる AI の設定（鍵が無い・休んでいる機械だけの指定・切）",
    "自分で決めた物（前に決めた指定を見る・おまかせに戻す）",
    "受け取った物の置き場（ほかの機械で作った成果物・外付けの SSD・自動で消す日数）",
    "外付けディスクへの毎日のバックアップ",
    "開ける名前",
    "ほかの機械を使う（許可を頼む・Add-on を選ぶ）",
    "この機械を、ほかの AONEXIS につながせる（6 桁の番号を出す）",
    "この機械の Add-on・チームをほかの機械へ貸す（許可・貸す物・取り消し）",
    "自動で動く AI の作業をまとめて止める",
    "作業ごとの AI の入・切（会話・開発・調査・ニュースなど）",
    "ニュースに使うモデル（まとめ・下ごしらえ・一言要約）",
    "メインの Noesis と、Noesis が使う AI（AONEXIS・OpenRouter）",
    "仕事ごとに、どこで動かすか（自動・この機械・別の機械・何台で）",
    "会話をどの機械で動かすか",
    "使える機械の様子（枠の空き・メモリ・任せられること）",
    "作業ごとに動かす機械",
    "別の機械を登録する",
    "別の機械を起こす・眠らせる・電源を切る（Wake-on-LAN・使っていないとき）",
    "控えと交代（写しを置く・こちらを表にする・戻す・取り残された会話）",
    "機械の状態・この機械の名前",
    "直近の振り分け",
    "RunPod のお任せ・全部止める",
    "RunPod の 1 日の上限・自動停止",
    "RunPod の Pod・endpoint を手動で作る・消す",
    "クラウドの AI を使う（プロバイダ・使うモデル・月の上限・送ってよい機能）",
    "モデルを他の機械へ公開する",
    "公開するフォルダの場所・除く物・つないでよい相手・ポート",
    "外の AI へ送ってよい機能",
    "送った内容の扱い（保存しない・学習に使わせない）",
    "守る資料（規格・未公開の特許・自分のアイデア）",
    "資料の区分（公開・守る資料・自分の案件・AI 利用不可をカテゴリごとに変える）",
    "費用の上限（クラウドの AI・RunPod）",
    "クラウドの AI のキー",
    "特許・論文の公開データのキー",
    "調査のキー（Reddit・フォーラム）",
    "RunPod のキー",
    "開発のキー（OpenCode Zen）",
    "ファンの制御・温度の上限",
    "ファンの効き具合（Kp・Ti）",
    "Home に出す CPU ファンの番号",
    "サーバーモード（RAM を空ける）",
    "画面表示（RAM の解放）",
    "リモートデスクトップ",
    "本体を使われていない時間に自動で更新する",
    "オプション機能を毎日自動で更新する時刻",
    "音声モデルの自動更新",
    "オプション機能の導入・更新・自動更新",
    "アプリ（MediaForge・SonicForge・TaleForge）の導入・更新",
    "LLM ランタイム（llama.cpp・Strata・Maya・Radiance）の導入・更新",
    "OpenCode と開発の道具の導入・更新",
    "AI の CLI（Claude Code・Codex・Gemini）・Android SDK・Lean の導入・更新",
    "音声のエンジン（Supertonic）の導入",
    "検索と収集の道具（本文抽出・SearXNG・RustXNG・ブラウザ）の導入・更新",
    "その他の道具（ニュースの画像生成・下ごしらえ・アプリビルド・OS のパッケージ）の導入",
    "スキル（追加・更新）",
    "拡張機能"
  ],
  "settings.manage | workflows.run": [
    "休んでいる機械を起こすか（自動で起こす・聞いてから・起こさない）",
    "家の外の AI を使うか（使わない・聞いてから・上限まで自動）",
    "役割とモデル・子エージェント",
    "開発ワークフロー（箱・自動レビュー・道具）",
    "接続先（LLM endpoint）",
    "ディスクの下限と自動保存",
    "作業場の権限モード・画面の記録の容量",
    "会話と画像を読むモデル（LLM / VLM）",
    "検索に使うモデル（埋め込み・並べ替え）",
    "声のモデル（読み上げ・聞き取り）",
    "既定のランタイム・起動するモデル",
    "使っていないモデルを自動で止める",
    "モデルの保存場所・載せ替え・VRAM マージン",
    "この機械の GPU をアドオンへ譲る（画像・音楽の生成）"
  ],
  "settings.manage | workflows.edit": [
    "GPU のクロック・電圧・電力・静音"
  ],
  "system.view": [
    "通知のお休み（時間帯）",
    "通知チャンネル・アラートルール"
  ],
  "settings.manage | audit.view": [
    "本体の更新・バックアップ",
    "監査ログ"
  ],
  "users.manage": [
    "ユーザーの追加・ロール・権限"
  ]
};

test("Settings: 検索に出る項目の権限は、組み替えの前から緩めていない", () => {
  const combos = [...Array(2 ** PERMISSIONS.length).keys()].map((n) => PERMISSIONS.filter((_, i) => n & (1 << i)));
  const allows = (rule: string, have: string[]) => rule === "誰でも" || rule.split(" | ").some((p) => have.includes(p));
  const rules = new Map(Object.entries(NEEDS).flatMap(([rule, labels]) => labels.map((label) => [label, rule] as const)));
  expect(SETTINGS_ITEMS.map((i) => i.label).sort()).toEqual([...rules.keys()].sort());
  for (const item of SETTINGS_ITEMS) {
    for (const have of combos) {
      const found = searchSettings(item.label, (p) => have.includes(p)).some((h) => h.item === item);
      expect(found, `${item.label}: ${have.join("+") || "権限なし"}`).toBe(allows(rules.get(item.label)!, have));
    }
  }
});

test("Settings: Mac には無い GPU・ファンの面を、一覧・検索・Ctrl+K のどれにも出さない", async ({ page, context }) => {
  // 2026-12-26 Mac での確認: 一覧からは消えていたのに、検索と Ctrl+K には残り、開くと空の面だった
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1440, height: 900 });
  await presetExpert(page, true);
  await establishSession(page, context);
  await page.route(/\/api\/v1\/meta$/, async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), os: "macos" } });
  });
  await page.goto("/settings/machine");
  await expect(page.getByRole("heading", { level: 2, name: "静かさと電力", exact: true })).toBeVisible();
  await expect(page.locator("[data-settings-faces]")).toHaveCount(0);                 // 残る面は 1 つだけ
  const search = page.getByRole("searchbox", { name: "設定を検索" });
  for (const word of ["ファンの制御", "GPU のクロック", "温度"]) {
    await search.fill(word);
    await expect(page.getByTestId("settings-search-results").locator("[data-search-where]", { hasText: /性能と電力|ファンと温度/ })).toHaveCount(0);
  }
  await search.fill("サーバーモード");
  await expect(page.getByTestId("settings-search-results").locator("[data-search-hit]").first()).toBeVisible();
  await search.fill("");
  await page.keyboard.press("Control+k");
  const palette = page.locator(".lx-pal");
  await palette.getByLabel("コマンド検索").fill("静かさと電力");
  await expect(palette.getByText("サーバーモードと画面")).toBeVisible();
  await expect(palette.getByText(/性能と電力|ファンと温度/)).toHaveCount(0);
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
  await expect(page.getByRole("navigation", { name: "AI の使い方" }).getByRole("link", { name: "調査" })).toHaveAttribute("aria-current", "page");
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
  await page.goto("/settings/account");      // PC の /settings は入口の盤（今の様子）。検索は分類を開いた姿から確かめる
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
  await expect(node.locator("[data-search-where]")).toHaveText("AI とニュース › まかせ方 › くわしく › 別の機械");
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

  // 別の機械の電源は、どの言い方で探しても届き、開くとその機械の所（無ければ、つなぐ所の案内）まで送る
  const powerItem = "別の機械を起こす・眠らせる・電源を切る";
  for (const word of ["シャットダウン", "サスペンド", "スリープ", "眠らせる", "電源", "WOL", "起こす", "Wake"]) {
    await search.fill(word);
    await expect(results.locator("[data-search-hit]", { hasText: powerItem }), word).toBeVisible();
  }
  await results.locator("[data-search-hit]", { hasText: powerItem }).click();
  await expect(page).toHaveURL(/\/settings\/nodes$/);
  await expect(page.locator("[data-node-power]").first()).toBeInViewport();
  // 会話の機械を決める所は 1 か所。前の名前で探しても、仕事の配り方の会話の行へ届く
  await search.fill("チャットの主の機械");
  await results.locator("[data-search-hit]", { hasText: "会話をどの機械で動かすか" }).click();
  await expect(page).toHaveURL(/\/settings\/placement$/);
  await expect(page.locator("[data-placement-kind='llm']")).toBeInViewport();

  // 前は Models の画面にだけあった設定も、「この機械」の面で開く
  await search.fill("自動アンロード");
  const unload = results.locator("[data-search-hit]", { hasText: "使っていないモデルを自動で止める" });
  await expect(unload).toContainText("前の名前: アイドル時に自動アンロード");
  await expect(unload.locator("[data-search-where]")).toHaveText("AI とニュース › AI を動かす場所 › この機械");
  await unload.click();
  await expect(page).toHaveURL(/\/settings\/models$/);
  await expect(page.getByTestId("llm-common").getByText("使っていないモデルを自動で止める")).toBeVisible();

  // 当たらないとき
  await page.goto("/settings/account");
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
    await expect(page.getByRole("heading", { level: 2, name: "鍵・守り・費用" })).toBeVisible();
    const nav = page.getByRole("navigation", { name: "設定のカテゴリ" });
    // 要対応の印: 左の一覧（守りと費用・計算の場所）と、面の先頭
    await expect(nav.getByRole("link", { name: /鍵・守り・費用/ }).locator("[data-attention-dot]")).toHaveCount(1);
    await expect(nav.getByRole("link", { name: /AI を動かす場所/ }).locator("[data-attention-dot]")).toHaveCount(1);
    await expect(nav.getByRole("link", { name: /アカウント/ }).locator("[data-attention-dot]")).toHaveCount(0);
    const attention = page.getByTestId("guard-attention");
    await expect(attention).toContainText("OpenRouter に月の上限がありません");
    await expect(attention).toContainText("今日の上限（5.00 ドル）に達したので、RunPod を止めています");

    // 外への送信: 機能ごとに送る／送らない。変える場所は「クラウドの AI」の 1 つ（ここは見るだけ）。
    const egress = page.getByTestId("guard-egress");
    await expect(egress.locator("[data-guard-egress-summary]")).toHaveText("1 個の機能が、クラウドの AI へ送れます。");
    await expect(egress.locator("[data-guard-caller='opencode']")).toContainText("送る");
    await expect(egress.locator("[data-guard-caller='assistant']")).toContainText("送らない");
    await expect(egress.getByRole("checkbox")).toHaveCount(0);
    await expect(egress.getByTestId("guard-egress-edit")).toHaveAttribute("href", "/settings/cloud");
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
    await page.goto("/settings/models");
    const faces = page.getByRole("navigation", { name: "AI を動かす場所" });
    await expect(faces.getByRole("link", { name: /外部の GPU/ }).locator("[data-attention-dot]")).toHaveCount(1);
    await expect(faces.getByRole("link", { name: "この機械" }).locator("[data-attention-dot]")).toHaveCount(0);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    // 携帯では、後ろの面を直接開いても選んでいる面が見える
    await page.goto("/settings/team");
    await expect(page.getByRole("navigation", { name: "AI の使い方" }).getByRole("link", { name: "AI チーム" })).toBeInViewport({ ratio: 0.9 });
    await expect(nav.getByRole("link", { name: /AI の使い方/ })).toBeInViewport({ ratio: 0.9 });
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
