import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession, serverIsMac } from "./support/session";
import { presetExpert } from "./support/expert";
import { mockModelsWorld } from "./support/modelsMock";

/** Models と Settings の作り直し（情報の並び・普段とエキスパートの分け方・重複の解消）の受け入れ E2E。
 *
 *  目的:
 *   - Settings のカテゴリが 3 つのまとまり（自分／AI とニュース／この PC）で並び、まとめる前の URL
 *     （/settings/experience・/settings/hardware・/settings/memory）がまとめた先の該当する所を開くこと。
 *     （カテゴリの並びと名前は 2026-12-26 に組み替えた。その受け入れは settings-ux.spec.ts。）
 *   - エキスパートの切り替えが Settings と Models の両方にあり、1 つの値であること。切のときは細かい設定
 *     （監査ログ・VRAM マージン・Deep Research の上限など）を出さず、隠していることを 1 行で知らせ、その場で開けること。
 *   - Models の「LLM 共通設定」が、普段は 3 枠（既定のランタイム・起動と停止・GPU の譲り方）だけで、
 *     AI アシスタントの設定（名前・会話の自動圧縮・Deep Research）は Settings →「AI の使い方 › チャットと記憶」の 1 か所にあり、
 *     共通設定からはそこへ案内すること。保存は、それぞれの画面が持つ項目だけを送ること（互いに古い値で上書きしない）。
 *   - 320px ではみ出さず、選んでいるカテゴリの札が見えること。写しを 320/1280px・ライト/ダーク・エキスパート切/入で残すこと。
 *
 *  根拠: 2026-11-29 利用者「Models と Settings の全項目の重複や見やすさを確認して、見やすい UI/UX と使いやすさを追求して、
 *  大きく改修して」。決まりは AGENTS.md「UI ルール」（不要な表示は隠しエキスパートで開く・要対応の印は常に出す）。
 *  棚卸しと対応表は docs/research-models-settings-ux-20261129.md。
 *  API は page.route で差し替え（support/modelsMock）、外部へは何も取りに行かない。 */

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test("Settings: カテゴリは 3 つのまとまりで並び、まとめる前の URL はまとめた先を開く（1280px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await page.goto("/settings");
  const nav = page.getByRole("navigation", { name: "設定のカテゴリ" });
  await expect(nav.locator("[data-settings-group]")).toHaveCount(3);
  for (const label of ["自分", "AI とニュース", "この PC"]) await expect(nav.getByText(label, { exact: true })).toBeVisible();

  // 前の「操作性」→ 表示と操作の中の「操作性」
  await page.goto("/settings/experience");
  await expect(page.getByRole("heading", { level: 2, name: "表示と操作" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "表示と操作" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("heading", { name: "操作性", exact: true })).toBeInViewport();
  await expect(page.getByRole("checkbox", { name: "フリックでメニューを開閉" })).toBeVisible();

  // 前の「温度管理」→ 静かさと電力の「ファンと温度」。前の「GPU 設定」→ 同じカテゴリの「性能と電力」
  await page.goto("/settings/hardware");
  await expect(page.getByRole("heading", { level: 2, name: "静かさと電力" })).toBeVisible();
  const faces = page.getByRole("navigation", { name: "静かさと電力" });
  if (await serverIsMac(page)) {          // ファンと GPU は macOS が自動で調整するので、面は無く、その事を 1 行で言う
    await expect(page.getByText("Mac のファンと GPU は macOS が自動で調整します。")).toBeVisible();
    await expect(faces).toHaveCount(0);
  } else {
    await expect(faces.getByRole("link", { name: "ファンと温度" })).toHaveAttribute("aria-current", "page");
    await expect(page.getByTestId("cpu-fan-settings")).toBeVisible();          // 「表示」から移した
    await faces.getByRole("link", { name: "性能と電力" }).click();
    await expect(page).toHaveURL(/\/settings\/gpu$/);
    await expect(faces.getByRole("link", { name: "性能と電力" })).toHaveAttribute("aria-current", "page");
  }

  // 移した設定は、元の場所から辿れる
  await page.goto("/settings/appearance");
  await expect(page.getByTestId("cpu-fan-settings")).toHaveCount(0);
  const fan = page.locator("[data-related-link]", { hasText: "Home に出す CPU ファン" });
  await expect(page.locator("[data-related-link]", { hasText: "ニュースの見た目" })).toBeVisible();
  if (await serverIsMac(page)) await expect(fan).toHaveCount(0);          // ファンの設定が無いので、行き先の無いリンクを出さない
  else await expect(fan).toHaveAttribute("href", "/settings/hardware");

  // 検索は、項目の置き場所まで出す
  const search = page.getByRole("searchbox", { name: "設定を検索" });
  await search.fill("VRAM マージン");
  await expect(page.getByTestId("settings-search-results").locator("[data-search-hit]", { hasText: "VRAM マージン" })).toContainText("AI を動かす場所 › この PC");
  await search.fill("フリック");
  await expect(nav.getByRole("link", { name: /表示と操作/ })).toBeVisible();
});

test("Settings: 320px ではみ出さず、後ろの方のカテゴリを直接開いても選んでいる札が見える", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 320, height: 700 });
  await presetExpert(page, false);
  await establishSession(page, context);
  for (const section of ["system", "gpu", "memory", "appearance"]) {
    await page.goto(`/settings/${section}`);
    const chip = page.locator("[data-settings-categories] a[aria-current='page']");
    await expect(chip).toBeInViewport({ ratio: 0.9 });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    // 題名とエキスパートの切り替えが 1 行に収まる（題名が折り返さない）
    const title = await page.locator("main > header h2").boundingBox();
    expect(title!.height).toBeLessThan(40);
    const box = await page.getByRole("switch", { name: "エキスパート" }).boundingBox();
    expect(box!.height).toBeGreaterThanOrEqual(44);
  }
});

test("エキスパート: 切では細かい設定を隠して 1 行で知らせ、その場で開ける。値は Settings と Models で同じ", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  // 既定は切（新しい端末）。この spec は画面の操作だけで切り替え、ページをまたいで値が残ることを見る
  await establishSession(page, context);
  await mockModelsWorld(page);
  await page.goto("/settings/system");
  const toggle = page.getByRole("switch", { name: "エキスパート" });
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await expect(page.getByRole("heading", { name: "監査ログ" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "バックアップ", exact: true })).toBeVisible();          // 普段使うものは出ている
  const hint = page.locator("[data-expert-hint]").filter({ hasText: "監査ログ" });
  await expect(hint).toBeVisible();
  await hint.getByRole("button", { name: "エキスパートで開く" }).click();
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await expect(page.getByRole("heading", { name: "監査ログ" })).toBeVisible();
  await expect(page.locator("[data-expert-hint]")).toHaveCount(0);

  // Models でも入のまま。共通設定に数値の調整が出る
  await page.goto("/models");
  await expect(page.locator("[data-models-status]").getByRole("switch", { name: "エキスパート" })).toHaveAttribute("aria-checked", "true");
  await page.getByRole("button", { name: "LLM 共通設定", exact: true }).click();
  const sheet = page.getByRole("dialog", { name: "LLM 共通設定", exact: true });
  await expect(sheet.getByLabel("VRAM マージン（GiB）", { exact: true })).toBeVisible();
  await expect(sheet.locator("[data-expert-hint]")).toHaveCount(0);
  // シートの中で切にすると、その場で隠れる
  await sheet.getByRole("switch", { name: "エキスパート" }).click();
  await expect(sheet.getByLabel("VRAM マージン（GiB）", { exact: true })).toHaveCount(0);
  await expect(sheet.locator("[data-expert-hint]")).toContainText("VRAM マージン");
});

test("Models: LLM 共通設定は普段 3 枠だけ。チャットと調査の設定は Settings の 1 か所にあり、保存は互いの項目を送らない", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await presetExpert(page, false);
  await establishSession(page, context);
  const { puts } = await mockModelsWorld(page);
  await page.goto("/models");
  await expect(page.locator("[data-models-status]")).toContainText("既定のランタイム: Strata");
  await page.getByRole("button", { name: "LLM 共通設定", exact: true }).click();
  const sheet = page.getByRole("dialog", { name: "LLM 共通設定", exact: true });
  await expect(sheet.getByRole("heading", { level: 3 })).toHaveText(["既定のランタイム", "起動と停止", "Add-on への GPU の譲り方"]);
  for (const moved of ["会話の自動圧縮", "AIアシスタント", "Deep Research", "GPU メモリ", "モデルの載せ替え"]) {
    await expect(sheet.getByRole("heading", { name: moved })).toHaveCount(0);
  }
  await expect(sheet.getByRole("combobox", { name: "方針" })).toBeVisible();                 // 方針は普段も選べる
  await expect(sheet.getByRole("checkbox", { name: /生成が終わったら LLM を載せ直す/ })).toHaveCount(0);
  const moved = sheet.getByRole("navigation", { name: "ほかの場所にある設定" });
  await expect(moved.getByRole("link", { name: /アシスタントの名前・会話の自動圧縮/ })).toHaveAttribute("href", "/settings/usage");
  await expect(moved.getByRole("link", { name: /Deep Research の上限/ })).toHaveAttribute("href", "/settings/research");
  await expect(moved.getByRole("link", { name: /GPU の電力・静音/ })).toHaveAttribute("href", "/settings/gpu");

  await sheet.getByRole("checkbox", { name: /使っていないモデルを自動で止める/ }).check();
  await sheet.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => puts.length).toBe(1);
  expect(puts[0].idle_unload_enabled).toBe(true);
  for (const key of ["assistant_name", "compaction", "deep_research", "amd_gpu"]) expect(puts[0]).not.toHaveProperty(key);

  // Settings →「AI の使い方 › チャットと記憶」（前の「AI アシスタント」。前の URL のまま開く）: 名前・圧縮・記憶。
  // Deep Research は同じカテゴリの「調査」の面にある。
  await page.goto("/settings/memory");
  await expect(page.getByRole("heading", { level: 2, name: "AI の使い方" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "AI の使い方" }).getByRole("link", { name: "チャットと記憶" })).toHaveAttribute("aria-current", "page");
  await expect(page.locator("[data-settings-moved]")).toContainText("「AI アシスタント」は「AI とニュース › AI の使い方 › チャットと記憶」へ移りました");
  await expect(page.getByRole("heading", { name: "AI の記憶", exact: true })).toBeVisible();     // 記憶は同じカテゴリの中に残る
  await expect(page.getByRole("heading", { name: /Deep Research の上限/ })).toHaveCount(0);
  const name = page.getByRole("textbox", { name: "アシスタントの名前", exact: true });
  await expect(name).toHaveValue("AIアシスタント");
  await expect(page.getByRole("button", { name: "保存", exact: true })).toHaveCount(0);        // 変えるまで保存の帯は出ない
  await name.fill("デッキ");
  await page.getByRole("checkbox", { name: "会話を自動で圧縮する" }).uncheck();
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByText("チャットの設定を保存しました")).toBeVisible();
  expect(puts).toHaveLength(2);
  expect(Object.keys(puts[1]).sort()).toEqual(["assistant_name", "compaction"]);
  expect(puts[1].assistant_name).toBe("デッキ");
  expect((puts[1].compaction as { enabled: boolean }).enabled).toBe(false);
  await expect(name).toHaveValue("デッキ");

  // 調査の面: 自動の切り替えと制限時間は普段から。文字数とトークンの上限・モデルごとの量はエキスパート。
  await page.getByRole("navigation", { name: "AI の使い方" }).getByRole("link", { name: "調査" }).click();
  await expect(page).toHaveURL(/\/settings\/research$/);
  await expect(page.getByRole("heading", { name: /Deep Research の上限/ })).toBeVisible();
  await expect(page.getByLabel("Deep Research の制限時間", { exact: true })).toBeVisible();
  await expect(page.getByLabel("根拠の文字数の上限", { exact: true })).toHaveCount(0);
  await expect(page.locator("[data-expert-hint]")).toContainText("モデルごとに入れる量");
  await page.getByRole("switch", { name: "エキスパート" }).click();
  await expect(page.getByLabel("根拠の文字数の上限", { exact: true })).toBeVisible();
  await expect(page.getByRole("table", { name: "モデルごとの量" })).toBeVisible();
  expect(await overflow(page)).toBeLessThanOrEqual(0);
});

test("Models: Ollama の表示・操作が無い（つながらない知らせ・モデル取得を含む）", async ({ page, context }) => {
  // 目的: Ollama のランタイムを撤去した（2026-12-19）あとの画面に、Ollama の表示・操作が残らないこと。
  // 根拠: 以前は既定が Ollama で、つながらない知らせ・モデル取得・Ollama への登録が Models にあった。
  //   古い設定（selected_runtime=ollama）の読み替えは backend の試験（test_runtime_policy.py）が受け持つ。ここは画面だけを見る。
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 320, height: 700 });
  await presetExpert(page, true);
  await establishSession(page, context);
  await page.goto("/models");
  await expect(page.locator("[data-models-status]")).toBeVisible();
  await expect(page.locator("[data-ollama-unavailable]")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /モデル取得/ })).toHaveCount(0);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await page.getByRole("button", { name: "LLM 共通設定" }).click();
  const dialog = page.getByRole("dialog", { name: "LLM 共通設定", exact: true });
  await expect(dialog.getByRole("heading", { name: "既定のランタイム" })).toBeVisible();
  await expect(page.getByText(/ollama/i)).toHaveCount(0);       // 一覧・共通設定のどこにも Ollama の文字が無い
});

// 写し: 320/1280px × ライト/ダーク × エキスパート切/入（AGENTS.md「E2E は切と入の両方を撮る」）
for (const width of [320, 1280]) {
  for (const theme of ["light", "dark"] as const) {
    for (const expert of [false, true]) {
      test(`写し: Models と Settings（${width}px・${theme}・エキスパート${expert ? "入" : "切"}）`, async ({ page, context }) => {
        test.skip(!hasSession(), "ログイン情報がありません");
        test.setTimeout(90_000);
        await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
        await page.addInitScript((t) => localStorage.setItem("cd-theme", t), theme);
        await presetExpert(page, expert);
        await establishSession(page, context);
        await mockModelsWorld(page);
        const tag = `${width}-${theme}-${expert ? "expert" : "normal"}`;
        for (const section of ["appearance", "memory", "system"]) {
          await page.goto(`/settings/${section}`);
          await expect(page.getByRole("switch", { name: "エキスパート" })).toHaveAttribute("aria-checked", String(expert));
          await page.waitForTimeout(700);        // 一覧・状態の読み込みを待つ（常時つながる通信があるので networkidle は使わない）
          expect(await overflow(page)).toBeLessThanOrEqual(0);
          await page.screenshot({ path: `test-results/models-settings-ux-settings-${section}-${tag}.png`, fullPage: true });
        }
        await page.goto("/models");
        await expect(page.getByRole("button", { name: "qwen-q4ksの個別設定を開く" })).toBeVisible();
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await page.screenshot({ path: `test-results/models-settings-ux-models-${tag}.png`, fullPage: true });
        await page.getByRole("button", { name: "LLM 共通設定", exact: true }).click();
        const sheet = page.getByRole("dialog", { name: "LLM 共通設定", exact: true });
        await expect(sheet.getByRole("heading", { name: "既定のランタイム" })).toBeVisible();
        await expect(sheet.getByRole("heading", { name: "GPU メモリ" })).toHaveCount(expert ? 1 : 0);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await page.screenshot({ path: `test-results/models-settings-ux-common-${tag}.png` });
      });
    }
  }
}
