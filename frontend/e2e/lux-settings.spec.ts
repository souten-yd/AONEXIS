// 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の、設定の画面の PC の姿が守られていること。
//   - 入口: 幅 1100px〜 で分類を選んでいない /settings は「今の様子」の盤。要対応があればそれが主役（押すとその面へ）、無ければ「順調」。
//     携帯は前のまま（入口は最初の分類。盤は出ない）。
//   - 分類を開く: 左＝分類・中＝設定・右＝この面の目次（1500px〜。押すとその枠へ・見ている所に印）。面の切り替えは .lx-seg の形。
//   - 入り切り: 1360px〜 は 1 つの作業＝1 行の表（入切と機械が同じ行）。細かい物は行を開いて出す。それより狭い幅は縦の並び。
//   - スイッチの入／切は色だけに頼らない（入は｜、切は○の印）。
//   - 自動の予定: 1100px〜 は 1 日の帯の図（読み上げの文は残る）。携帯は前の帯。
//   - Ctrl+K: 画面は名前だけ＋分類。前の「Open …」でも当たり、設定の面へ直に行ける。
// 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。
//   値は検証用インスタンスの実物。要対応と更新の有無だけ応答を差し替える。
// 対象: file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/SettingsOverview.tsx, file:frontend/src/features/settings/FaceToc.tsx, file:frontend/src/features/settings/settings.css, file:frontend/src/features/settings/UsageRows.tsx, file:frontend/src/features/settings/AiTasksSettings.tsx, file:frontend/src/features/settings/ScheduleSettings.tsx, file:frontend/src/components/CommandPalette.tsx
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const SHOTS = process.env.SHOTS_DIR;
const shot = async (page: Page, name: string) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.jpg`, type: "jpeg", quality: 84 }); };
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
const open = async (page: Page, path: string, w: number, h: number, theme: "light" | "dark", expert = false) => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: theme });
  await page.addInitScript(([t, e]) => { try { localStorage.setItem("cd-theme", t); localStorage.setItem("control-deck:commander-expert", e); } catch { /* 無視 */ } }, [theme, expert ? "1" : "0"]);
  await page.goto(path);
};
/** 要対応が 1 件（別の機械が応答しない）・新しい版がある、という姿を作る。 */
const needsAttention = async (page: Page) => {
  await page.route(/\/api\/v1\/inference-nodes$/, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    try {
      const res = await route.fetch(); const body = await res.json();
      body.nodes = [...(body.nodes ?? []), { ...(body.local ?? {}), id: "example-node", name: "例の機械", enabled: true, provider: "", on_demand: false, status: "down", effective_trust: "home_lan" }];
      await route.fulfill({ response: res, json: body });
    } catch { /* 試験の終わりに届いた応答 */ }
  });
  await page.route(/\/api\/v1\/system\/control-deck-update$/, (route) => route.request().method() === "GET" ? route.fulfill({ json: {
    channel: "main", current_sha: "1111111aaaa", remote_sha: "2222222bbbb", update_available: true, can_update: true, release_tag: "ControlDeck_v9.2", current_release_tag: "ControlDeck_v9.1", error: "" } }) : route.continue());
};

test("設定の入口: PC は「今の様子」の盤。要対応が主役で、押すとその面へ。無ければ順調。携帯は前のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await needsAttention(page);
  await open(page, "/settings", 1920, 1080, "light");
  await expect(page.getByTestId("settings-page")).toHaveAttribute("data-layout", "pc");
  const board = page.getByTestId("settings-overview");
  await expect(board.getByTestId("so-verdict")).toContainText("要対応 1 件");
  await expect(board.getByTestId("so-need")).toContainText("例の機械 が応答しません");
  await expect(board.getByTestId("so-update")).toContainText("新しい版があります（v9.2）");
  await expect(board.getByTestId("so-auto")).toBeVisible();
  await expect(page.getByTestId("settings-overview-link")).toHaveAttribute("aria-current", "page");
  expect(await noOverflow(page)).toBe(true);
  await page.waitForTimeout(400);
  await shot(page, "settings-overview-1920-light-attention");
  await board.getByTestId("so-need").click();
  await expect(page).toHaveURL(/\/settings\/nodes$/);
  await expect(page.getByTestId("settings-overview")).toHaveCount(0);
  // 要対応が無ければ「順調」
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await page.route(/\/api\/v1\/system\/control-deck-update$/, (route) => route.request().method() === "GET" ? route.fulfill({ json: {
    channel: "main", current_sha: "1111111aaaa", remote_sha: "1111111aaaa", update_available: false, can_update: true, current_release_tag: "ControlDeck_v9.1", error: "" } }) : route.continue());
  await open(page, "/settings", 1440, 900, "dark");
  await expect(page.getByTestId("so-verdict")).toHaveText("順調");
  await expect(page.getByTestId("so-update")).toContainText("最新です");
  expect(await noOverflow(page)).toBe(true);
  await page.waitForTimeout(400);
  await shot(page, "settings-overview-1440-dark");
  await open(page, "/settings", 2560, 1440, "dark");
  await expect(page.getByTestId("so-verdict")).toHaveText("順調");
  await page.waitForTimeout(400);
  await shot(page, "settings-overview-2560-dark");
  // 携帯: 盤は出さず、前と同じく最初の分類が開く
  await open(page, "/settings", 390, 844, "dark");
  await expect(page.getByTestId("settings-page")).toHaveAttribute("data-layout", "column");
  await expect(page.getByTestId("settings-overview")).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 2, name: "アカウント" })).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
});

test("設定の面: 右に目次（見ている所に印・押すとその枠へ）・面の切り替えは溝と駒・1 日の帯は図。携帯は前の帯", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, "/settings/schedule", 1920, 1080, "dark");
  const toc = page.getByTestId("settings-toc");
  await expect(toc.getByRole("button").first()).toHaveText("1 日の流れ");
  await expect.poll(() => toc.getByRole("button").count()).toBeGreaterThanOrEqual(3);      // カードは読めた順に増える
  await expect(toc.getByRole("button").first()).toHaveAttribute("aria-current", "location");
  await expect(page.locator("[data-settings-faces]")).toHaveClass(/lx-seg/);
  await expect(page.locator("[data-settings-faces] a[aria-current='page']")).toHaveText("自動の予定");
  // 帯: 図は見取り図（読み上げには文を渡す）
  await expect(page.getByTestId("schedule-chart")).toBeVisible();
  await expect(page.getByTestId("schedule-chart")).toHaveAttribute("aria-hidden", "true");
  await expect(page.getByTestId("schedule-band-text")).not.toBeEmpty();
  expect(await noOverflow(page)).toBe(true);
  await page.waitForTimeout(600);
  await shot(page, "settings-schedule-1920-dark");
  const last = toc.getByRole("button").last();
  await last.click();
  await expect(last).toHaveAttribute("aria-current", "location");
  // 目次の無い幅（1100px）でも並びは 2 列で、はみ出さない
  await open(page, "/settings/schedule", 1100, 800, "light");
  await expect(page.getByTestId("settings-toc")).toBeHidden();
  await expect(page.getByTestId("schedule-chart")).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "settings-schedule-1100-light");
  await open(page, "/settings/schedule", 390, 844, "dark");
  await expect(page.getByTestId("schedule-band")).toBeVisible();
  await expect(page.getByTestId("schedule-chart")).toHaveCount(0);
  await expect(page.getByTestId("settings-toc")).toHaveCount(0);
  expect(await noOverflow(page)).toBe(true);
});

for (const [w, h, theme, expert] of [[1920, 1080, "dark", false], [2560, 1440, "light", true]] as const) {
  test(`入り切りの表 ${w}x${h} ${theme}${expert ? "（エキスパート）" : ""}: 入切と機械が同じ行・細かい物は行を開く・スイッチは印つき`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, "/settings/aitasks", w, h, theme, expert);
    await expect(page.getByTestId("ai-usage-list")).toHaveAttribute("data-layout", "table");
    const row = page.getByTestId("ai-usage-news");
    const power = page.getByTestId("ai-usage-switch-news");
    await expect(power).toBeVisible();
    // 入切と「動かす機械」は横に並ぶ（同じ高さ）
    const place = row.locator("[data-usage-row='news'] select").first();
    if (await place.count()) {
      const a = (await power.boundingBox())!, b = (await place.boundingBox())!;
      expect(Math.abs((a.y + a.height / 2) - (b.y + b.height / 2))).toBeLessThan(24);
      expect(b.x).toBeGreaterThan(a.x + 200);
    }
    // 細かい物（自動の作業）は、行を開くと出る
    await expect(page.getByTestId("ai-task-news_digest_daily")).toHaveCount(0);
    await page.getByTestId("ai-usage-more-news").click();
    await expect(page.getByTestId("ai-task-news_digest_daily")).toBeVisible();
    // 入／切は色だけに頼らない: 入は細い縦の印（｜）、切は丸い輪（○）
    const mark = (testId: string) => page.getByTestId(testId).evaluate((el) => { const s = getComputedStyle(el, "::after"); return `${(el as HTMLInputElement).checked ? "on" : "off"}:${s.width}`; });
    expect(["on:2px", "off:7px"]).toContain(await mark("ai-usage-switch-news"));
    expect(await noOverflow(page)).toBe(true);
    await page.waitForTimeout(400);
    await shot(page, `settings-aitasks-${w}-${theme}${expert ? "-expert" : ""}`);
  });
}

test("入り切り: 1360px より狭い幅は縦の並びのまま（自動の作業は開かなくても見える）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, "/settings/aitasks", 1280, 900, "dark");
  await expect(page.getByTestId("ai-usage-list")).toHaveAttribute("data-layout", "column");
  await expect(page.getByTestId("ai-task-news_digest_daily")).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
});

test("Ctrl+K: 画面は名前と分類・前の「Open …」でも当たる・設定の面へ直に行ける", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, "/models", 1440, 900, "dark");
  await expect(page.getByTestId("models-page")).toBeVisible();
  await page.keyboard.press("Control+k");
  const input = page.getByRole("textbox", { name: "コマンド検索" });
  await expect(page.getByRole("option").first()).toContainText("Home");
  await expect(page.getByRole("option").first()).not.toContainText("Open");
  await expect(page.getByRole("option").first().locator("[data-kind]")).toHaveText("開く");
  await page.waitForTimeout(500);
  await shot(page, "palette-1440-dark");
  await input.fill("Open Know");
  await expect(page.getByRole("option").first()).toContainText("Knowledge");
  await input.fill("入り切り");
  await expect(page.getByRole("option").first().locator("[data-kind]")).toHaveText("設定");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/settings\/aitasks$/);
});
