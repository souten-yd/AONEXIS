// 目的: スマホのホーム（幅 639px まで。features/home/board/Dense.tsx）が、スクロールせずに必要な物を全部見せること。
//   2027-01-02 利用者「モバイルのホーム画面は高集積化しても良いので、必要な情報はスクロールせずに見れるようにしてみて」。
// 評価:
//   - ふだん・忙しい（作業 12 件・3 台・長い名前）・静か（推論 PC は休み）・異常あり × iPhone の Safari 相当（390×664・375×640・430×740）と
//     ホーム画面に足した形（393×852・上 59px と下 34px の safe-area）× 明るい・暗い: スクロールの要る高さ 0・横のはみ出し 0。
//     待っている事・機械 3 台・作業・始める入口・常駐とニュースの全部が、見えている範囲に入る。
//   - 読める: 文字は 11px から・押す所は高さ 44px から・数字が途中で切れない・作業の名前と右の様子が重ならない。
//   - あふれた作業は捨てず「ほか n」に畳む（出ている行 + n = 全部）。押すと全部出て、もう一度で畳む。質問待ちと失敗は先に残す。
//   - 静かな時に空の枠を並べない（作業の欄を出さず、機械を横長に・余りはニュースの見出し）。寝ている機械はその場で起こせる。
//   - 機械を押すとシートで詳しい値（温度・メモリ・モデル・早見表への入口）。
//   - 320×568 では、横にはみ出さず、何も捨てない（少しのスクロールはよい）。PC（1440）と タブレット（768）の形は変えない。
//   - 動きを控える設定では、繰り返しの動きが無い（ニュースの流れる 1 行は、止めて省略表示）。
// 対象: frontend/src/features/home/board/Dense.tsx・dense.css、NewHome.tsx の切り替え、model.ts の pickRows。
// 根拠: docs/design-home-three-machines.md「3. 置き方」、AGENTS.md「UI ルール」。要約は作り物（support/home-dense-mock.ts。名前は全部が架空）。
//   写真: frontend/.shots-dir に置き場を書くと、390×664 の 4 つ（after-<様子>.png と暗い色の -dark）を 3 倍の画素で撮る（コミットしない）。
import { existsSync, readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome } from "./support/new-home-mock";
import { DENSE_STATES, mockDenseHome, type DenseState } from "./support/home-dense-mock";

const SHOTS = process.env.SHOTS_DIR || (existsSync(".shots-dir") ? readFileSync(".shots-dir", "utf8").trim() : "");
test.use({ deviceScaleFactor: 3 });

type Size = { w: number; h: number; pwa?: boolean };
const SAFARI: Size = { w: 390, h: 664 }, PWA: Size = { w: 393, h: 852, pwa: true };
const SIZES: Size[] = [SAFARI, { w: 375, h: 640 }, { w: 430, h: 740 }, PWA];

async function open(page: Page, state: DenseState, size: Size, scheme: "light" | "dark" = "light", o: Parameters<typeof presetNewHome>[1] = {}) {
  await page.setViewportSize({ width: size.w, height: size.h });
  await page.emulateMedia({ colorScheme: scheme });
  await presetNewHome(page, { theme: scheme, motion: "calm", ...o });
  await mockDenseHome(page, state);
  await page.goto("/");
  // ホーム画面に足した形: 上下の safe-area（殻が使う名前）を、その端末の値にする
  if (size.pwa) await page.addStyleTag({ content: ":root { --cd-safe-area-top: 59px; --cd-safe-area-bottom: 34px; }" });
  await expect(page.getByTestId("home-board")).toBeVisible();
  await expect(page.getByTestId("home-status-head")).not.toHaveText("読み込み中");
  await page.waitForTimeout(600);
}
/** スクロールの要る高さ・横のはみ出し・見えている範囲の下の端 */
const measure = (page: Page) => page.evaluate(() => {
  const main = document.querySelector<HTMLElement>("[data-shell-main]")!;
  const pad = parseFloat(getComputedStyle(main).paddingBottom) || 0;
  return { scroll: main.scrollHeight - main.clientHeight, x: document.documentElement.scrollWidth - window.innerWidth, bottom: main.getBoundingClientRect().bottom - pad, view: main.clientHeight };
});
const bottomOf = (page: Page, id: string) => page.getByTestId(id).first().evaluate((el) => el.getBoundingClientRect().bottom);
/** 11px より小さい文字（見えている物だけ） */
const tiny = (page: Page) => page.evaluate(() => {
  const out: string[] = [];
  const walk = document.createTreeWalker(document.querySelector("[data-testid=home-grid]")!, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const el = walk.currentNode.parentElement!;
    if (!walk.currentNode.textContent?.trim() || !el.getClientRects().length) continue;
    const px = parseFloat(getComputedStyle(el).fontSize);
    if (px < 10.99) out.push(`${walk.currentNode.textContent.trim().slice(0, 12)} ${px}px`);
  }
  return out;
});
/** 押す所が 44px より低い・狭い物 */
const small = (page: Page) => page.evaluate(() => [...document.querySelectorAll<HTMLElement>("[data-testid=home-grid] :is(a, button)")].filter((el) => {
  const r = el.getBoundingClientRect();
  return r.width > 0 && !el.closest(".hm-card") && (r.height < 43.5 || r.width < 43.5);
}).map((el) => `${el.textContent?.trim().slice(0, 14)} ${Math.round(el.getBoundingClientRect().width)}x${Math.round(el.getBoundingClientRect().height)}`));
/** 途中で切れた数字（桁が消えると意味が変わる）・作業の名前と右の様子の重なり・機械の板からはみ出した中身 */
const broken = (page: Page) => page.evaluate(() => {
  const out: string[] = [];
  const grid = document.querySelector("[data-testid=home-grid]")!;
  for (const el of grid.querySelectorAll<HTMLElement>(".num")) if (el.getClientRects().length && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow !== "visible") out.push(`数字が切れた: ${el.textContent}`);
  for (const row of grid.querySelectorAll<HTMLElement>("[data-testid=home-track]")) {
    const text = row.querySelector(".hb-tt")!.getBoundingClientRect(), right = row.querySelector(":scope > :last-child:not(.hb-tt)")?.getBoundingClientRect();
    if (right && text.right > right.left + 1) out.push(`重なり: ${row.textContent?.slice(0, 16)}`);
  }
  for (const tile of grid.querySelectorAll<HTMLElement>(".hd-tile")) {
    const box = tile.getBoundingClientRect();
    for (const el of tile.querySelectorAll<HTMLElement>(".hd-t-main > *")) { const r = el.getBoundingClientRect(); if (r.width && (r.right > box.right + 1 || r.bottom > box.bottom + 1)) out.push(`板からはみ出し: ${el.textContent?.slice(0, 16)}`); }
  }
  return out;
});
const TOTAL: Record<DenseState, number> = { normal: 5, busy: 15, quiet: 0, alert: 5 };
const HEAD: Record<DenseState, string> = { normal: "3 件の作業が 2 台で進行中", busy: "質問が 1 件、待っています", quiet: "静かです", alert: "4 件が待っています" };

for (const state of DENSE_STATES) for (const size of SIZES) for (const scheme of (size === SAFARI || size === PWA ? ["light", "dark"] : ["light"]) as ("light" | "dark")[]) {
  test(`1 画面: ${state} ${size.w}x${size.h}${size.pwa ? "（ホーム画面に足した形）" : ""} ${scheme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, state, size, scheme);
    await expect(page.getByTestId("home-grid")).toHaveAttribute("data-view", "dense");
    const m = await measure(page);
    expect(m.scroll, `スクロールの要る高さ（見える高さ ${m.view}）`).toBeLessThanOrEqual(0);
    expect(m.x, "横のはみ出し").toBeLessThanOrEqual(0);
    await expect(page.getByTestId("home-status-head")).toHaveText(HEAD[state]);
    // 全部の区画が、見えている範囲の中にある
    for (const id of ["home-status", "home-machine-local", "home-machine-pc", "home-machine-game", "home-starts", "home-apps", "home-telop"]) {
      await expect(page.getByTestId(id), id).toBeVisible();
      expect(await bottomOf(page, id), `${id} の下の端`).toBeLessThanOrEqual(m.bottom + 0.5);
    }
    await expect(page.getByTestId("home-starts").getByRole("link")).toHaveCount(5);
    expect(await tiny(page), "11px より小さい文字").toEqual([]);
    expect(await small(page), "押す所は 44px から").toEqual([]);
    expect(await broken(page), "切れ・重なり").toEqual([]);
    // 機械の様子: 温度・GPU・メモリ・載っているモデルと速さ
    if (state !== "quiet") {
      await expect(page.getByTestId("home-machine-local")).toContainText(/GPU\s*\d+%/);
      await expect(page.getByTestId("home-machine-local")).toContainText(/\d+°C/);
      await expect(page.getByTestId("home-machine-local")).toContainText("gemma-4-26b");
      await expect(page.getByTestId("home-machine-local")).toContainText(/\d+ tok\/s/);
    }
    // メモリ: GPU のメモリが別にある機械は GPU → VRAM → RAM の 3 段。共用の機械（Mac）は「メモリ」1 段（2 重に出さない）。値が無い機械は段を出さない
    const labels = (id: string) => page.getByTestId(`home-machine-${id}`).locator(".hb-meter > span:first-child").allTextContents();
    expect((await labels("local")).filter((l) => l !== "CPU")).toEqual(["GPU", "メモリ"]);
    if (state === "normal" || state === "busy") {
      expect(await labels("pc")).toEqual(["GPU", "VRAM", "RAM"]);
      await expect(page.getByTestId("home-machine-pc")).toContainText(/RAM\s*\d+\/128 GB/);
    }
    if (state === "busy") expect(await labels("game")).toEqual(["GPU", "VRAM", "RAM"]);
    if (state === "quiet") for (const id of ["pc", "game"]) expect(await labels(id), "寝ている・つながらない機械は今のまま").toEqual([]);
    if (state !== "quiet") {                                                          // 板の高さは機械どうしでそろう
      const hs = await page.locator(".hd-tile").evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().height)));
      expect(new Set(hs).size, `板の高さ ${hs}`).toBe(1);
    }
    // 作業: 入るだけ出して、残りは「ほか n」（捨てない）
    const rows = await page.getByTestId("home-track").count();
    if (state === "quiet") {
      expect(rows).toBe(0);
      await expect(page.getByTestId("home-work-counts")).toHaveCount(0);      // 空の作業の欄を出さない
      await expect(page.getByTestId("home-heads").getByRole("link").first()).toBeVisible();
      await expect(page.getByTestId("home-tiles").getByRole("button", { name: /^(起こす|起こしてみる|もう一度起こす)$/ })).toBeVisible();
      await expect(page.getByTestId("home-machine-pc")).toContainText("休んでいます");
    } else {
      expect(rows).toBeGreaterThanOrEqual(3);
      const more = page.getByTestId("home-more");
      if (rows < TOTAL[state]) await expect(more).toHaveText(new RegExp(`ほか ${TOTAL[state] - rows}(（失敗 \\d+）)?$`)); else await expect(more).toHaveCount(0);
      expect(await page.getByTestId("home-track").last().evaluate((el) => el.getBoundingClientRect().bottom), "最後の行の下の端").toBeLessThanOrEqual(m.bottom + 0.5);
    }
    if (state === "busy") {
      await expect(page.getByTestId("home-work-counts")).toHaveText(/進行 11.*待機 1.*質問 1/);
      await expect(page.getByTestId("home-track").filter({ hasText: "索引の設計" })).toContainText("質問");      // 質問待ちは隠さない
      await expect(page.getByTestId("home-status-btn")).toHaveText("答える");
    }
    if (state === "alert") {
      await expect(page.getByTestId("home-todo").getByRole("link")).toHaveCount(3);
      await expect(page.getByTestId("home-todo")).toContainText("Tidewatch が止まりました");
      await expect(page.getByTestId("home-todo")).toContainText("許可");
      await expect(page.getByTestId("home-track").filter({ hasText: "資料の取り込み" })).toContainText("失敗");      // 失敗は色だけでなく言葉でも
      await expect(page.getByTestId("home-app-failed")).toContainText("Tidewatch が止まりました");
      await expect(page.getByTestId("home-machine-pc")).toHaveAttribute("aria-label", /応答がありません/);
      await expect(page.getByTestId("home-machine-pc")).toContainText("応答がありません");
    }
    if (SHOTS && size === SAFARI) await page.screenshot({ path: `${SHOTS}/after-${state}${scheme === "dark" ? "-dark" : ""}.png` });
    if (SHOTS && size === PWA && scheme === "light") await page.screenshot({ path: `${SHOTS}/pwa-${state}.png` });
  });
}

test("1 画面: 「ほか n」を押すと全部の作業が出て、もう一度で畳む。一覧で見る は要対応の一覧を開く", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, "busy", SAFARI);
  const before = await page.getByTestId("home-track").count();
  expect(before).toBeLessThan(TOTAL.busy);
  await page.getByTestId("home-more").click();
  await expect(page.getByTestId("home-track")).toHaveCount(TOTAL.busy);
  await expect(page.getByTestId("home-more")).toHaveText("畳む");
  expect((await measure(page)).x).toBeLessThanOrEqual(0);
  expect(await broken(page)).toEqual([]);
  await page.getByTestId("home-more").click();
  await expect(page.getByTestId("home-track")).toHaveCount(before);
  expect((await measure(page)).scroll).toBeLessThanOrEqual(0);
  await open(page, "alert", SAFARI);
  await expect(page.getByTestId("home-attention")).toHaveCount(0);
  await page.getByTestId("home-status-list").click();
  await expect(page.getByTestId("home-attention")).toBeVisible();
  await expect(page.getByTestId("home-notice-pos")).toHaveText("3");
  await expect(page.getByTestId("home-todo")).toHaveCount(0);      // 一覧を開いている間は、同じ物を 2 つ出さない
});

test("1 画面: 機械を押すとシートで詳しい値が開く（温度・メモリ・モデル・早見表）。寝ている機械は起こせる", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, "normal", SAFARI, "dark");
  await page.getByTestId("home-machine-pc").click();
  const sheet = page.getByRole("dialog", { name: "推論 PC" });
  await expect(sheet.getByTestId("home-machine-detail")).toContainText("71°C");
  await expect(sheet).toContainText("41/128 GB");
  await expect(sheet).toContainText("coder-32b");
  await expect(sheet).toContainText("チームの作業");
  await sheet.getByRole("button", { name: "閉じる" }).click();
  await expect(sheet).toHaveCount(0);
  await page.getByTestId("home-machine-local").click();
  const here = page.getByRole("dialog", { name: "Mac mini" });
  await expect(here.getByRole("link", { name: "早見表" })).toHaveAttribute("href", "/settings/ai-map");
  await expect(here.getByTestId("home-gpu")).toBeVisible();      // この機械の計器（GPU とモデル・システム）は、シートの中
  await expect(here.getByTestId("home-system")).toBeVisible();
  expect((await measure(page)).x).toBeLessThanOrEqual(0);
  await here.getByRole("button", { name: "閉じる" }).click();
  await page.getByTestId("home-machine-game").click();
  await expect(page.getByRole("dialog", { name: "ゲーム PC" })).toContainText("21:40 から休んでいます");
});

test("1 画面: 320×568 でも横にはみ出さず、何も捨てない（4 つの様子）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const state of DENSE_STATES) {
    await open(page, state, { w: 320, h: 568 });
    const m = await measure(page);
    expect(m.x, `${state}: 横のはみ出し`).toBeLessThanOrEqual(0);
    expect(m.scroll, `${state}: スクロールは少しだけ`).toBeLessThanOrEqual(160);
    expect(await tiny(page), state).toEqual([]);
    expect(await small(page), state).toEqual([]);
    expect(await broken(page), state).toEqual([]);
    for (const id of ["home-machine-local", "home-machine-pc", "home-machine-game", "home-starts", "home-apps"]) await expect(page.getByTestId(id), `${state} ${id}`).toBeVisible();
    if (state !== "quiet") {
      const rows = await page.getByTestId("home-track").count();
      expect(rows).toBeGreaterThanOrEqual(2);
      if (rows < TOTAL[state]) await expect(page.getByTestId("home-more")).toHaveText(new RegExp(`ほか ${TOTAL[state] - rows}`));
    }
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/small-${state}.png`, fullPage: true });
  }
});

test("1 画面: 機械が 4 台・5 台でも板を 2 列に折り返して崩れない（名前・様子・値 1 本。細かい値はシート）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const n of [4, 5]) {
    await page.setViewportSize({ width: SAFARI.w, height: SAFARI.h });
    await presetNewHome(page, { theme: "light", motion: "calm" });
    await mockNewHome(page, { board: "busy", machines: n, longName: true, attention: [], appsOk: true });
    await page.goto("/");
    await expect(page.getByTestId("home-tiles")).toHaveAttribute("data-layout", "grid");
    await expect(page.getByTestId("home-tiles").getByRole("button")).toHaveCount(n);
    await page.waitForTimeout(500);
    const m = await measure(page);
    expect(m.x, "横のはみ出し").toBeLessThanOrEqual(0);
    expect(await tiny(page)).toEqual([]);
    expect(await small(page)).toEqual([]);
    expect(await broken(page)).toEqual([]);
    const rows = await page.getByTestId("home-track").count();
    expect(rows).toBeGreaterThanOrEqual(2);
    if (rows < 7) await expect(page.getByTestId("home-more")).toHaveText(new RegExp(`ほか ${7 - rows}`));
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/machines-${n}.png`, fullPage: true });
  }
});

test("1 画面: PC（1440）とタブレット（768）の形は変えない・エキスパートでは細かい計器が下に続く", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, "busy", { w: 1440, h: 900 });
  await expect(page.getByTestId("home-grid")).toHaveAttribute("data-view", "pc");
  await expect(page.locator(".hd-board, .hd-starts, .hd-foot")).toHaveCount(0);
  await expect(page.locator(".hb-board")).toBeVisible();
  await expect(page.getByTestId("home-news-brief")).toBeVisible();
  // PC の板にも RAM（GPU のメモリが別にある機械だけ）
  await expect(page.getByTestId("home-machine-pc").locator("xpath=ancestor-or-self::*[contains(@class,'hb-')][1]/..")).toContainText("RAM");
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/pc-1440-busy.png`, scale: "css" });
  await open(page, "busy", { w: 768, h: 1024 });
  await expect(page.getByTestId("home-grid")).toHaveAttribute("data-view", "mobile");
  await expect(page.locator(".hd-board")).toHaveCount(0);
  await expect(page.getByTestId("home-graph").locator("path").first()).toBeAttached();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/tablet-768-busy.png`, scale: "css" });
  await open(page, "busy", SAFARI, "light", { expert: true });
  for (const id of ["home-gpu", "home-system", "home-activity", "home-next", "home-news", "home-ai"]) await expect(page.getByTestId(id), id).toBeVisible();
  await expect(page.getByTestId("home-track")).toHaveCount(TOTAL.busy);      // エキスパートは畳まない
  await expect(page.getByTestId("home-telop")).toHaveCount(1);              // 流れる 1 行は、ニュースのカードの 1 つだけ
  expect((await measure(page)).x).toBeLessThanOrEqual(0);
});

test("1 画面: 動きを控える設定では繰り返しの動きが無く、流れる 1 行は止めて省略表示。動かす設定でも 1 画面のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, "busy", SAFARI, "dark", { motion: "calm" });
  const infinite = () => page.evaluate(() => document.getAnimations().filter((a) => {
    const el = (a.effect as KeyframeEffect | null)?.target as Element | null;
    return a.effect?.getTiming().iterations === Infinity && a.playState === "running" && el?.closest("[data-testid=home-grid]") && !el.closest(".cd-calm") && !el.classList.contains("cd-calm");
  }).length);
  expect(await infinite()).toBe(0);
  await expect(page.locator("[data-testid=home-telop] [data-marquee=run]")).toHaveCount(0);
  await open(page, "busy", SAFARI, "dark", { motion: "full" });
  expect((await measure(page)).scroll).toBeLessThanOrEqual(0);
  expect(await broken(page)).toEqual([]);
});
