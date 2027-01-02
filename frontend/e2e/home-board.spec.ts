// 目的: ホームの盤（docs/design-home-three-machines.md）が、機械と作業の枝分かれを 1 画面で見せ、決まりを守ること。
//   - 忙しい（3 台・4 つに枝分かれ・質問待ち 1 件）・静か（その日に終わった作業だけ）・1 台つながらない＋ゲーム中・1 台だけ ×
//     1440×900・390×844・320×568 × 暗い・明るい: 横のはみ出し 0・PC はスクロールなし・機械と行と見出しが出る・押す所は 44px（スマホ）。
//   - エキスパートの切: 細かい計器（GPU とモデル・システム・動いているもの・次の一手）は出ない。入: 出る。機械を押すと、その場で開く。
//   - 要対応が 2 件以上なら、見出しのボタンで一覧が開く。1 件なら、ボタンがその行き先へ。
//   - machines・work の区画が無い本体（古い版）でも、この機械 1 台の盤で崩れない。
//   - スマホ（幅 639px まで）は 1 画面の形（Dense.tsx。枝の絵は無く、行は入るだけ出して残りは「ほか n」、機械はシートで開く）。細かい確認は home-dense-mobile.spec.ts。
//   - 動き: 進行中は光と脈が動き、控えめ・画面が隠れた時は止まる。静かな時は動く物が無い。
// 根拠: docs/design-home-three-machines.md、AGENTS.md「UI ルール」。要約は page.route の作り物（実体は home-summary-calls.spec.ts）。
//   写真: SHOTS_DIR（または frontend/.shots-dir に書いた置き場）を指定すると、そこへ 6 枚撮る（コミットしない）。
import { existsSync, readFileSync } from "node:fs";
import { expect, test, type Page, type Route } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { attentionItems, mockNewHome, presetNewHome, summaryBody, type BoardState, type SummaryOptions } from "./support/new-home-mock";

// 環境変数を渡せない流し方では、frontend/.shots-dir に置き場を書く（コミットしない）
const SHOTS = process.env.SHOTS_DIR || (existsSync(".shots-dir") ? readFileSync(".shots-dir", "utf8").trim() : "");
const open = async (page: Page, w: number, h: number, scheme: "light" | "dark", summary: SummaryOptions, o: Parameters<typeof presetNewHome>[1] = {}) => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: scheme });
  await presetNewHome(page, { theme: scheme, ...o });
  const mock = await mockNewHome(page, { attention: [], appsOk: true, ...summary });
  await page.goto("/");
  await expect(page.getByTestId("home-board")).toBeVisible();
  await expect(page.getByTestId("home-status-head")).not.toHaveText("読み込み中");
  await page.waitForTimeout(500);
  return mock;
};
const overflowX = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
const scrolls = (page: Page) => page.getByTestId("home-grid").evaluate((el) => { const m = el.closest("[data-shell-main]")!; return m.scrollHeight - m.clientHeight; });
/** 動いている CSS アニメーション（盤の中） */
const running = (page: Page) => page.evaluate(() => document.getAnimations().filter((a) => a.playState === "running" && (a.effect as KeyframeEffect | null)?.target?.closest?.("[data-testid=home-board]")).length);
/** 押す所が 44px より小さい物（スマホ） */
const small = (page: Page) => page.evaluate(() => [...document.querySelectorAll<HTMLElement>("[data-testid=home-grid] :is(a, button)")].filter((el) => {
  const r = el.getBoundingClientRect();
  return r.width > 0 && !el.closest(".hm-card") && (r.height < 43.5 || r.width < 43.5);
}).map((el) => `${el.textContent?.trim().slice(0, 14)} ${Math.round(el.getBoundingClientRect().width)}x${Math.round(el.getBoundingClientRect().height)}`));

type Full = "busy" | "quiet" | "down" | "single";
const HEAD: Record<Full, string> = { busy: "質問が 1 件、待っています", quiet: "静かです", down: "推論 PC から応答がありません", single: "2 件の作業が進行中" };
const TRACKS: Record<Full, number> = { busy: 7, quiet: 5, down: 4, single: 4 };
const VIEWS = [[1440, 900], [390, 844], [320, 568]] as const;

for (const state of ["busy", "quiet", "down", "single"] as const) for (const [w, h] of VIEWS) for (const scheme of ["dark", "light"] as const) {
  test(`盤: ${state} ${w}x${h} ${scheme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, w, h, scheme, { board: state }, { motion: "calm" });
    expect(await overflowX(page), "横のはみ出し").toBeLessThanOrEqual(0);
    await expect(page.getByTestId("home-status-head")).toHaveText(HEAD[state]);
    const phone = w < 640;      // スマホの 1 画面: 行は入るだけ。残りは「ほか n」（捨てない）
    if (phone) { const shown = await page.getByTestId("home-track").count(); expect(shown).toBeGreaterThanOrEqual(2); if (shown < TRACKS[state]) await expect(page.getByTestId("home-more")).toHaveText(new RegExp(`ほか ${TRACKS[state] - shown}`)); else await expect(page.getByTestId("home-more")).toHaveCount(0); }
    else await expect(page.getByTestId("home-track")).toHaveCount(TRACKS[state]);
    for (const id of state === "single" ? ["local"] : ["local", "pc", "game"]) await expect(page.getByTestId(`home-machine-${id}`)).toBeVisible();
    if (!phone) await expect(page.getByTestId("home-graph").locator("path").first()).toBeAttached();
    for (const id of ["home-gpu", "home-system", "home-activity", "home-next", "home-attention"]) await expect(page.getByTestId(id), `エキスパート切では ${id} を出さない`).toHaveCount(0);
    if (w >= 1024) {
      expect(await scrolls(page), "PC はスクロールなし").toBeLessThanOrEqual(0);
      // 仕事の無い機械の列は畳む
      const folded = await page.locator(".hb-lane.fold").count();
      expect(folded).toBe(state === "down" ? 2 : 0);
      await expect(page.getByTestId("home-news-brief")).toBeVisible();
    } else {
      expect(await small(page), "押す所は 44px").toEqual([]);
      // 最初の画面に、ひとこと・機械・作業の先頭が入る
      expect(await page.getByTestId("home-track").first().evaluate((el) => el.getBoundingClientRect().bottom)).toBeLessThan(h);
      await expect(page.getByTestId("home-telop")).toBeVisible();      // ニュースは、流れる 1 行
    }
    if (state === "busy") await expect(page.getByTestId("home-status-btn")).toHaveAttribute("href", /part=p-index/);
    if (state === "quiet") { await expect(page.getByTestId("home-status-btn")).toHaveText("作業を始める"); await expect(page.getByTestId("home-graph").locator(".hb-halo, .hb-comet")).toHaveCount(0); }
    if (state === "single" && !phone) await expect(page.getByTestId("home-traces")).toBeVisible();
    if (phone) await expect(page.getByTestId("home-machine-local")).toContainText("qwen-4-32b");      // 載っているモデルは機械の板に。早見表は機械のシートから
    else await expect(page.getByTestId("home-ai").getByRole("link", { name: /早見表/ })).toHaveAttribute("href", "/settings/ai-map");
    const shot = SHOTS && ({ "busy-1440-dark": "work3-pc", "busy-390-dark": "work3-phone", "quiet-1440-light": "pc-1440-light-quiet", "down-320-dark": "iphone-320-dark-down", "single-1440-dark": "pc-1440-dark-single" } as Record<string, string>)[`${state}-${w}-${scheme}`];
    if (shot) await page.screenshot({ path: `${SHOTS}/${shot}.png`, fullPage: w < 1024 });
  });
}

test("盤: 機械を押すと開き（スマホはシート）、この機械は細かい計器（温度とファン・CPU・通信）も出る。寝ている機械は起こせる", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 390, 844, "dark", { board: "quiet" }, { motion: "calm" });
  await page.getByTestId("home-machine-pc").click();
  const detail = page.getByTestId("home-machine-detail");
  await expect(detail).toContainText("02:14 から休んでいます");
  await expect(detail.getByRole("button", { name: "起こす", exact: true })).toBeVisible();      // 休ませた記録（rest = resting）がある
  expect(await overflowX(page)).toBeLessThanOrEqual(0);
  await page.getByRole("dialog").getByRole("button", { name: "閉じる" }).click();
  await page.getByTestId("home-machine-local").click();
  await expect(detail).toContainText("62°C");
  await expect(detail).toContainText("1480");
  await expect(detail).toContainText("↓");
  await expect(page.getByTestId("home-gpu")).toBeVisible();          // GPU とモデル・システムのカードは、この機械を開いた時だけ
  await expect(page.getByTestId("home-system").getByTestId("capacity")).toContainText("52 / 128 GB");
  expect(await small(page)).toEqual([]);
  expect(await page.getByRole("dialog").getByRole("link").evaluateAll((els) => els.filter((el) => el.getBoundingClientRect().height < 43.5).map((el) => el.textContent)), "シートの押す所も 44px").toEqual([]);
  await page.getByRole("dialog").getByRole("button", { name: "閉じる" }).click();
  await expect(detail).toHaveCount(0);
  await expect(page.getByTestId("home-gpu")).toHaveCount(0);
});

test("盤: エキスパートでは細かい計器が下に出る（1440 と 390・横のはみ出し 0）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of [[1440, 900], [390, 844]] as const) {
    await open(page, w, h, "dark", { board: "busy", attention: attentionItems }, { motion: "calm", expert: true });
    for (const id of ["home-attention", "home-gpu", "home-system", "home-activity", "home-next", "home-news"]) await expect(page.getByTestId(id)).toBeVisible();
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
    if (SHOTS && w === 1440) { await page.getByTestId("home-next").scrollIntoViewIfNeeded(); await page.screenshot({ path: `${SHOTS}/pc-1440-dark-busy-expert.png` }); }
  }
});

test("盤: 要対応が 2 件以上なら見出しから一覧が開き、1 件ならボタンがその行き先へ", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const two = [{ key: "app:1", level: "error", title: "収集が失敗しています", message: "ログを確認してください", to: "/logs?app=1&stream=stderr", at: 3 }, { key: "approval:2", level: "attention", title: "変更の取り込み", message: "関門は合格", to: "/?approvals=1", at: 2 }];
  const mock = await open(page, 1440, 900, "dark", { board: "quiet", attention: two }, { motion: "calm" });
  await expect(page.getByTestId("home-status-head")).toHaveText("2 件が待っています");
  await expect(page.getByTestId("home-attention")).toHaveCount(0);
  await page.getByTestId("home-status-btn").click();
  await expect(page.getByTestId("home-attention")).toBeVisible();
  await expect(page.getByTestId("home-notice-pos")).toHaveText("2");
  await expect(page.getByTestId("home-attention").getByRole("link", { name: "確認" })).toBeVisible();
  await page.getByTestId("home-status-btn").click();
  await expect(page.getByTestId("home-attention")).toHaveCount(0);
  mock.set({ board: "quiet", attention: [two[1]], appsOk: true });
  await page.waitForTimeout(2200); await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(page.getByTestId("home-status-head")).toHaveText("許可待ちが 1 件あります");
  await expect(page.getByTestId("home-status-ask")).toHaveText("変更の取り込み");
  await expect(page.getByTestId("home-status-btn")).toHaveAttribute("href", "/?approvals=1");
});

test("盤: machines・work の区画が無い本体でも、この機械 1 台の盤になる（仕事は jobs から）・落ちたアプリは帯に出る", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of [[1440, 900], [320, 568]] as const) {
    await open(page, w, h, "light", { appsOk: false }, { motion: "calm" });
    await expect(page.getByTestId("home-machine-local")).toBeVisible();
    await expect(page.getByTestId("home-track")).toHaveCount(3);          // 実行中・順番待ち・直前に終わった物
    await expect(page.getByTestId("home-app-failed")).toContainText("Noesis");
    await expect(page.getByTestId("home-cloud-running")).toContainText(w < 640 ? "外の AI 1" : "OpenRouter");
    await expect(page.getByTestId(w < 640 ? "home-machine-local" : "home-ai")).toContainText("qwen-4-32b");
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
  }
});

test("盤の動き: 進行中は光と脈が動き、画面が隠れると止まり、控えめでは動かない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1440, 900, "dark", { board: "busy" }, { motion: "full" });
  expect(await running(page)).toBeGreaterThan(0);
  await page.evaluate(() => { Object.defineProperty(document, "hidden", { configurable: true, get: () => true }); document.dispatchEvent(new Event("visibilitychange")); });
  await expect.poll(() => running(page)).toBe(0);
  await page.evaluate(() => { Object.defineProperty(document, "hidden", { configurable: true, get: () => false }); document.dispatchEvent(new Event("visibilitychange")); });
  await expect.poll(() => running(page)).toBeGreaterThan(0);
  await open(page, 1440, 900, "dark", { board: "busy" }, { motion: "calm" });
  expect(await running(page)).toBe(0);
});

test("盤の描き直し: 2 秒ごとの値では、枝の絵を作り直さない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1440, 900, "dark", { board: "busy" }, { motion: "calm" });
  await page.evaluate(() => {
    const w = window as unknown as { __hb: number };
    w.__hb = 0;
    new MutationObserver((list) => { w.__hb += list.length; }).observe(document.querySelector("[data-testid=home-graph]")!.parentElement!.querySelector("svg.hb-graph")!, { childList: true, subtree: true, attributes: true });
  });
  await page.waitForTimeout(3000);          // メトリクスは 700ms ごとに届く
  expect(await page.evaluate(() => (window as unknown as { __hb: number }).__hb)).toBe(0);
});

test("盤: 本物の要約（作り物なし・機械 1 台の使い捨ての AONEXIS）でも崩れない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of [[1440, 900], [390, 844], [320, 568]] as const) {
    await page.setViewportSize({ width: w, height: h });
    await presetNewHome(page, { motion: "calm" });
    const summary = page.waitForResponse((r) => /\/api\/v1\/home\/summary$/.test(new URL(r.url()).pathname) && r.status() === 200);
    await page.goto("/");
    const body = await (await summary).json();
    expect(body.sections.machines?.items?.length, "本物の要約に機械の区画がある").toBe(1);
    expect(Array.isArray(body.sections.work?.items)).toBe(true);
    await expect(page.getByTestId("home-board")).toBeVisible();
    await expect(page.getByTestId("home-status-head")).not.toHaveText("読み込み中");
    await expect(page.getByTestId("home-machine-local")).toContainText(body.sections.machines.items[0].name);
    await expect(page.getByTestId("home-track")).toHaveCount(body.sections.work.items.reduce((n: number, it: { parts: unknown[] }) => n + 1 + it.parts.length, 0));
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
    if (w >= 1024) expect(await scrolls(page)).toBeLessThanOrEqual(0); else expect(await small(page)).toEqual([]);
    await page.getByTestId("home-machine-local").click();
    await expect(page.getByTestId("home-machine-detail")).toBeVisible();
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
  }
});

// 作業が 1 つも無い時（2027-01-02 利用者の普段の姿）: 空の大きな枠を出さず、機械そのものを主役にする。
for (const [w, h, scheme] of [[1440, 900, "dark"], [1440, 900, "light"], [1280, 720, "dark"], [1920, 1080, "dark"], [390, 844, "dark"], [320, 568, "light"]] as const) {
  test(`盤: 作業が無い時は機械が主役 ${w}x${h} ${scheme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, w, h, scheme, { board: "idle" }, { motion: "calm" });
    // 電源が切れているだけの機械は警告にしない
    await expect(page.getByTestId("home-status-head")).toHaveText("静かです");
    await expect(page.getByTestId("home-grid")).toHaveAttribute("data-tone", "calm");
    await expect(page.getByTestId("home-machine-game")).toContainText("応答がありません");
    await expect(page.getByTestId("home-machine-game")).not.toHaveAttribute("data-worry", "1");
    // 動いている機械は、作業が無くても理由を見せる
    await expect(page.getByTestId("home-machine-pc")).toContainText("端末で動いている作業 2 件");
    await expect(page.getByTestId("home-machine-pc")).toContainText("coder-32b");
    await expect(page.getByTestId("home-machine-pc")).toContainText("CPU");
    await expect(page.getByTestId("home-machine-pc")).toContainText("写し");
    await expect(page.getByTestId("home-machine-game").locator(".hb-meter")).toHaveCount(0);      // 値の無い行は出さない
    if (w >= 640) await expect(page.getByTestId("home-traces")).toBeVisible();                      // この機械は直近の線も（スマホの 1 画面は、値と棒だけ）
    await expect(page.getByTestId("home-graph")).toHaveCount(0);                                    // 行き先の無い線を描かない
    await expect(page.getByTestId("home-track")).toHaveCount(0);
    await expect(page.getByTestId("home-starts").getByRole("link", { name: /AI に聞く/ })).toHaveAttribute("href", "/assistant");
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
    if (w >= 1024) {
      expect(await scrolls(page), "PC はスクロールなし").toBeLessThanOrEqual(0);
      // 絵の台は無い。名前の行は 3 台で同じ高さ・切れている機械の枠は狭い・どの枠も下の端まで中身（操作）がある
      const cards = await page.locator(".hf-card").evaluateAll((els) => els.map((el) => { const r = el.getBoundingClientRect(); const kids = [...el.children] as HTMLElement[];
        return { w: Math.round(r.width), name: Math.round(el.querySelector(".hf-name")!.getBoundingClientRect().bottom), icon: Math.round(el.querySelector(".hf-draw svg")!.getBoundingClientRect().height), left: Math.round(r.bottom - Math.max(...kids.map((k) => k.getBoundingClientRect().bottom))) }; }));
      expect(new Set(cards.map((c) => c.name)).size, `名前の高さ ${JSON.stringify(cards)}`).toBe(1);
      for (const c of cards) { expect(c.icon).toBeLessThanOrEqual(72); expect(c.left, "枠の下の空き").toBeLessThanOrEqual(26); }
      expect(cards[2].w, "切れている機械の枠は狭い").toBeLessThan(cards[1].w * 0.7);
      await expect(page.getByTestId("home-traces").locator("svg.hm-spark")).toHaveCount(4);      // GPU・CPU・メモリ・通信の線
      await expect(page.getByTestId("home-machine-game").getByRole("link", { name: "機械の設定" })).toHaveAttribute("href", "/settings/nodes");
      // 大きい画面で間延びしない: 機械の枠は高さの 6 割まで
      expect(await page.getByTestId("home-fleet").evaluate((el) => el.getBoundingClientRect().height)).toBeLessThan(h * 0.6);
      const gap = await page.evaluate(() => document.querySelector("[data-testid=home-strip]")!.getBoundingClientRect().top - document.querySelector("[data-testid=home-starts]")!.getBoundingClientRect().bottom);
      expect(gap, "入口と帯の間").toBeLessThan(40);
    } else expect(await small(page), "押す所は 44px").toEqual([]);
    const shot = SHOTS && ({ "1440-dark": "work0-pc", "390-dark": "work0-phone" } as Record<string, string>)[`${w}-${scheme}`];
    if (shot) await page.screenshot({ path: `${SHOTS}/${shot}.png`, fullPage: w < 1024 });
  });
}

test("盤: 作業が 1 件だけの時は、盤の高さを中身に合わせ、機械の列を畳まない（空白が画面の半分を占めない）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of [[1440, 900], [390, 844]] as const) {
    await open(page, w, h, "dark", { board: "one" }, { motion: "calm" });
    await expect(page.getByTestId("home-status-head")).toHaveText("1 件の作業が 1 台で進行中");
    await expect(page.getByTestId("home-track")).toHaveCount(1);
    await expect(page.getByTestId("home-uses")).toContainText("端末で動いている作業 2 件");
    if (w >= 640) await expect(page.getByTestId("home-graph").locator("path, line").first()).toBeAttached();      // 作業と一緒に初めて出た盤でも、枝が描かれる
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
    if (w >= 1024) {
      await expect(page.locator(".hb-lane.fold")).toHaveCount(0);
      await expect(page.getByTestId("home-starts").getByRole("link")).toHaveCount(4);      // 下の空きに、始める入口
      const m = await page.evaluate(() => { const b = document.querySelector("[data-testid=home-board]")!.getBoundingClientRect(); const l = [...document.querySelectorAll("[data-testid=home-lane]")].pop()!.getBoundingClientRect(); const s = document.querySelector("[data-testid=home-strip]")!.getBoundingClientRect(); return { inside: b.bottom - l.bottom, below: innerHeight - s.bottom }; });
      expect(m.inside, "盤の中に空白を残さない").toBeLessThanOrEqual(2);
      expect(m.below, "下の空白は画面の半分より小さい").toBeLessThan(h / 2);
      expect(await scrolls(page)).toBeLessThanOrEqual(0);
    }
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/work1-${w >= 1024 ? "pc" : "phone"}.png`, fullPage: w < 1024 });
  }
});

// 要約の区画が読めなかった（errors）・前の値を返した（stale）時: 全体は止めず、その場所だけに出す。分からない事を「静かです」と言わない。
test("盤: 作業の区画を読めなかった時は、jobs から作り直さず「読めませんでした」（静かですと言わない）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of [[1440, 900], [390, 844]] as const) {
    await open(page, w, h, "dark", { board: "busy", errors: ["work"] }, { motion: "calm" });
    await expect(page.getByTestId("home-status-head")).toHaveText("作業の様子を読めませんでした");
    await expect(page.getByTestId("new-home")).not.toContainText("静かです");
    await expect(page.getByTestId("new-home")).not.toContainText("動いている作業はありません");
    await expect(page.getByTestId("home-health")).toContainText("作業の様子を読めませんでした");
    await expect(page.getByTestId("home-track")).toHaveCount(0);                 // jobs（3 件）から作り直さない
    for (const id of ["local", "pc", "game"]) await expect(page.getByTestId(`home-machine-${id}`)).toBeVisible();      // 機械は出したまま
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
  }
});

test("盤: 機械の区画を読めなかった時は「読めませんでした」。前の画面の値があれば、古い印を付けて残す", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of [[1440, 900], [390, 844]] as const) {
    // 開いた時から読めない: この機械だけになるが、黙って消さずに言う。作業は出したまま
    await open(page, w, h, "dark", { board: "one", errors: ["machines"] }, { motion: "calm" });
    await expect(page.getByTestId("home-status-head")).toHaveText("機械の様子を読めませんでした");
    await expect(page.getByTestId("home-health")).toContainText("機械の様子を読めませんでした");
    await expect(page.getByTestId("home-track")).toHaveCount(1);
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
    // 読めていた後で読めなくなった: 3 台を残し、古い値と分かる
    const mock = await open(page, w, h, "dark", { board: "one" }, { motion: "calm" });
    await expect(page.getByTestId("home-machine-pc")).toBeVisible();
    mock.set({ board: "one", attention: [], appsOk: true, errors: ["machines"] });
    await page.waitForTimeout(2200); await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await expect(page.getByTestId("home-health")).toContainText(/機械は.*前の値/, { timeout: 10_000 });
    for (const id of ["local", "pc", "game"]) await expect(page.getByTestId(`home-machine-${id}`)).toBeVisible();
    await expect(page.getByTestId("home-status-head")).toHaveText("機械の様子を読めませんでした");
  }
});

test("盤: 前の値を返した区画（stale）は、値を出したまま「◯分前の値」。帯の区画が読めない時は、その場所だけ", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of [[1440, 900], [390, 844]] as const) {
    await open(page, w, h, "dark", { board: "busy", stale: ["machines", "work"], staleMin: { machines: 3 }, errors: ["news", "apps", "addons"] }, { motion: "calm" });
    await expect(page.getByTestId("home-health")).toContainText("機械は 3 分前の値");
    await expect(page.getByTestId("home-health")).toContainText("作業は少し前の値");      // 時刻が無ければ「少し前」
    await expect(page.getByTestId("home-status-head")).toHaveText("質問が 1 件、待っています");
    await expect(page.getByTestId("home-track")).toHaveCount(7);
    await expect(page.getByTestId("home-apps")).toContainText("読めませんでした");
    if (w >= 1024) await expect(page.getByTestId("home-news-brief")).toContainText("読めませんでした");
    await expect(page.getByTestId(w < 640 ? "home-machine-local" : "home-ai")).toContainText("qwen-4-32b");                    // ほかの区画は今までどおり
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/stale-${w}.png` });
  }
});

// 台数が 2・4・5 台でも、静かな形・動いている形が崩れない（20 字の名前も）。
for (const n of [2, 4, 5]) for (const state of ["idle", "busy"] as const) {
  test(`盤: ${n} 台・${state}・長い名前でも崩れない（1440 と 390）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    for (const [w, h] of [[1440, 900], [390, 844]] as const) {
      await open(page, w, h, "dark", { board: state, machines: n, longName: true }, { motion: "calm" });
      await expect(page.locator("[data-testid^=home-machine-]:not([data-testid=home-machine-detail])")).toHaveCount(n);
      expect(await overflowX(page)).toBeLessThanOrEqual(0);
      // 名前・様子が枠からはみ出さない、枠どうしが重ならない
      const bad = await page.evaluate(() => {
        const out: string[] = [];
        const boxes = [...document.querySelectorAll<HTMLElement>(".hf-card, .hb-lane, .hb-mt, .hd-tile")];
        for (const el of boxes) { const r = el.getBoundingClientRect(); for (const k of el.querySelectorAll<HTMLElement>(".hf-name, .hf-state, .hb-mname, .hb-mstate, .hf-stat, .hb-btn")) { const b = k.getBoundingClientRect(); if (b.width && (b.right > r.right + 1 || b.left < r.left - 1 || b.bottom > r.bottom + 1)) out.push(`${k.className}: ${k.textContent?.slice(0, 12)}`); } }
        for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) { const a = boxes[i].getBoundingClientRect(), b = boxes[j].getBoundingClientRect(); if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1) out.push(`重なり ${i}-${j}`); }
        return out;
      });
      expect(bad, "はみ出し・重なり").toEqual([]);
      if (w >= 1024 && n <= 4) expect(await scrolls(page), "PC はスクロールなし").toBeLessThanOrEqual(0);
      if (w < 1024) expect(await small(page), "押す所は 44px").toEqual([]);
      if (SHOTS) await page.screenshot({ path: `${SHOTS}/m${n}-${state}-${w >= 1024 ? "pc" : "phone"}.png`, fullPage: w < 1024 });
    }
  });
}

// ---- 評価のあとの直し: 言葉が事実と違う所（docs/design-home-three-machines.md「ひとこと」） ----
type Sections = Record<string, any>;
/** 作り物の要約を作り、f で区画を書き換える */
const body = (o: SummaryOptions, f?: (s: Sections, q: Record<string, any>) => void) => { const q = summaryBody({ attention: [], appsOk: true, ...o }) as Record<string, any>; f?.(q.sections as Sections, q); return q; };
/** 要約を決めて開く（json か、応答の仕方）。wait = 見出しが「読み込み中」でなくなるまで待つ */
const openWith = async (page: Page, w: number, h: number, json: unknown | ((route: Route) => Promise<void> | void), wait = true, motion: "calm" | "full" = "calm") => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: "dark" });
  await presetNewHome(page, { theme: "dark", motion });
  await mockNewHome(page, { attention: [], appsOk: true });
  await page.route(/\/api\/v1\/home\/summary$/, typeof json === "function" ? (json as (route: Route) => void) : (route) => route.fulfill({ json }));
  await page.goto("/");
  await expect(page.getByTestId("home-status")).toBeVisible();
  if (wait) { await expect(page.getByTestId("home-status-head")).not.toHaveText("読み込み中"); await page.waitForTimeout(300); }
};
const head = (page: Page) => page.getByTestId("home-status-head");
const SIZES = [[1440, 900], [390, 844]] as const;
const secNow = () => Math.floor(Date.now() / 1000);

test("ひとこと: 要対応を読めなかった時・要約が 500 の時も「読み込み中」のままにせず、作業を始められる。古い要対応には印", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of SIZES) {
    await openWith(page, w, h, body({ board: "idle", errors: ["attention"] }));
    await expect(head(page)).toHaveText("要対応を読めませんでした");
    await expect(page.getByTestId("home-status-btn")).toHaveText("作業を始める");
    for (const id of ["local", "pc", "game"]) await expect(page.getByTestId(`home-machine-${id}`)).toBeVisible();      // 盤は出したまま
    // 要約そのものが 500: 盤は骨組みのまま、言い切らない
    await openWith(page, w, h, (route) => route.fulfill({ status: 500, json: { detail: "x" } }), false);
    await expect(head(page)).toHaveText("様子を読めませんでした", { timeout: 15_000 });
    await expect(page.getByTestId("home-status-btn")).toHaveText("作業を始める");
    await expect(page.getByTestId("home-skeleton")).toBeVisible();
    await expect(page.getByTestId("new-home")).not.toContainText("静かです");
    await expect(page.getByTestId("new-home")).not.toContainText("モデルは載っていません");
    // 要対応が前の値: 印を出す
    await openWith(page, w, h, body({ board: "idle", attention: attentionItems, stale: ["attention", "apps"], staleMin: { attention: 240 } }));
    await expect(page.getByTestId("home-health")).toContainText("要対応は 4 時間前の値");
    await expect(page.getByTestId("home-apps").getByTestId("home-old")).toHaveText("前の値");
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
  }
});

test("ひとこと: 初めから一度も読めない時は、取り直しが始まっても「読み込み中」へ戻らない。届いたら盤が出る", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.setTimeout(90_000);
  await establishSession(page, context);
  let failing = true, failed = 0, asked = 0, let_go: () => void = () => {};
  const gate = new Promise<void>((r) => { let_go = r; });
  await openWith(page, 1440, 900, async (route) => {
    if (failing) { failed += 1; return route.fulfill({ status: 500, json: { detail: "x" } }); }
    asked += 1;
    await gate;          // 取り直しは始まったが、まだ返らない
    await route.fulfill({ json: body({ board: "busy" }) });
  }, false);
  await expect(head(page)).toHaveText("様子を読めませんでした", { timeout: 15_000 });
  // ここから見出しの変わり方を全部写す（一瞬だけ戻るのも見逃さない）
  await page.evaluate(() => {
    const seen: string[] = (window as unknown as { heads: string[] }).heads = [];
    const look = () => { const t = document.querySelector('[data-testid="home-status-head"]')?.textContent ?? ""; if (seen.at(-1) !== t) seen.push(t); };
    look();
    new MutationObserver(look).observe(document.body, { subtree: true, childList: true, characterData: true });
  });
  await expect.poll(() => failed, { timeout: 15_000 }).toBeGreaterThan(1);          // すぐのやり直しも失敗し、次の間隔の取り直しを待つ所まで
  await page.waitForTimeout(500);
  failing = false;
  await expect.poll(() => asked, { timeout: 40_000 }).toBeGreaterThan(0);
  await page.waitForTimeout(1500);
  await expect(head(page)).toHaveText("様子を読めませんでした");
  let_go();
  await expect(page.getByTestId("home-board")).toBeVisible();
  expect(await page.evaluate(() => (window as unknown as { heads: string[] }).heads)).not.toContain("読み込み中");
});

test("ひとこと: 順番待ちだけ・外の AI だけの時に「静かです」と言わない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const queued = body({ board: "busy" }, (s) => {
    const one = s.work.items[1];
    s.work = { running: 0, waiting: 3, items: [1, 2, 3].map((i) => ({ ...one, id: `q${i}`, title: `待ち ${i}`, status: "queued", machine: "pc", parts: [], started_at: secNow() - 60 * i, finished_at: null, ask: null })) };
    s.cloud.running = [];
  });
  for (const [w, h] of SIZES) {
    await openWith(page, w, h, queued);
    await expect(head(page)).toHaveText("3 件が順番待ち");
    await expect(page.getByTestId("home-status")).not.toContainText(/静かです|待っていることはありません|動いている作業はありません/);
    await expect(page.getByTestId("home-track")).toHaveCount(3);
    // 作業は無いが、外の AI が実行中
    await openWith(page, w, h, body({ board: "idle" }, (s) => { s.cloud.running = body({ board: "busy" }).sections.cloud.running; }));
    await expect(head(page)).toHaveText("外の AI で 1 件が実行中");
    await openWith(page, w, h, body({ board: "idle" }));
    await expect(head(page)).toHaveText("静かです");
  }
});

test("ひとこと: 台数は、実行中で機械の中で動き、どの機械か分かる物だけ。外の AI・未定の作業を手元に数えない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const mk = (f: (items: any[]) => void) => body({ board: "busy" }, (s) => {
    const one = s.work.items[1];
    s.work.items = ["a", "b"].map((id, i) => ({ ...one, id, title: `作業 ${id}`, status: "running", machine: "local", parts: [], started_at: secNow() - 300 * (i + 1), finished_at: null, ask: null }));
    f(s.work.items); s.work.running = 2; s.work.waiting = 0;
  });
  await openWith(page, 1440, 900, mk((it) => { it[0].via = "OpenRouter"; it[1].via = "OpenRouter"; }));
  await expect(head(page)).toHaveText("2 件の作業が外の AI で進行中");
  await openWith(page, 1440, 900, mk((it) => { it[0].via = "OpenRouter"; it[1].machine = "pc"; }));
  await expect(head(page)).toHaveText("2 件の作業が 1 台と外の AI で進行中");
  await openWith(page, 1440, 900, mk((it) => { it[0].machine = ""; it[1].machine = "gone"; }));
  await expect(head(page)).toHaveText("2 件の作業が進行中");
  await openWith(page, 390, 844, mk((it) => { it[0].machine = "pc"; it[1].machine = "game"; }));
  await expect(head(page)).toHaveText("2 件の作業が 2 台で進行中");
});

test("ひとこと: 要対応があっても質問は消えない（件数に足し、質問を先に、ボタンは「答える」）。1 件だけの要対応は × で閉じられる", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const app = attentionItems.filter((n) => n.key.startsWith("app:")), approval = attentionItems.filter((n) => n.key.startsWith("approval:"));
  for (const [w, h] of SIZES) {
    await openWith(page, w, h, body({ board: "busy", attention: attentionItems }));
    await expect(head(page)).toHaveText("3 件が待っています");
    await expect(page.getByTestId("home-status-ask")).toHaveText("索引を作り直す範囲は？");
    await expect(page.getByTestId("home-status")).toContainText("質問 1・許可 1・ほか 1");
    await expect(page.getByTestId("home-status-btn")).toHaveText("答える");
    await expect(page.getByTestId("home-status-btn")).toHaveAttribute("href", /.+/);
    // 要対応の一覧は、横の小さいボタンで開く
    await expect(page.getByTestId("home-attention")).toHaveCount(0);
    await page.getByTestId("home-status-list").click();
    await expect(page.getByTestId("home-attention")).toBeVisible();
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
    if (w < 1024) expect(await small(page), "押す所は 44px").toEqual([]);
    // 許可待ちだけ
    await openWith(page, w, h, body({ board: "idle", attention: approval }, (s) => { s.cloud.running = []; }));
    await expect(head(page)).toHaveText("許可待ちが 1 件あります");
    await expect(page.getByTestId("home-status-dismiss")).toHaveCount(0);           // 許可待ちは閉じない
    // 1 件だけの要対応: その場で閉じられる
    let closed = "";
    await page.route("**/api/v1/home-notices/dismiss", (route) => { closed = route.request().postDataJSON().key; return route.fulfill({ json: { ok: true } }); });
    await openWith(page, w, h, body({ board: "idle", attention: app }));
    await expect(head(page)).toHaveText("1 件が待っています");
    await expect(page.getByTestId("home-status-btn")).toHaveText("ログ");
    await expect(page.getByTestId("home-status-dismiss")).toHaveAttribute("aria-label", /を閉じる/);
    await page.getByTestId("home-status-dismiss").click();
    await expect.poll(() => closed).toBe("app:1");
    if (w < 1024) expect(await small(page), "押す所は 44px").toEqual([]);
  }
});

test("盤: 最初の応答が届くまでは骨組み（「この機械・空いている」「モデルは載っていません」と言い切らない）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  for (const [w, h] of SIZES) {
    let let_go: () => void = () => {};
    const gate = new Promise<void>((r) => { let_go = r; });
    await openWith(page, w, h, async (route) => { await gate; await route.fulfill({ json: body({ board: "busy" }) }); }, false);
    await expect(head(page)).toHaveText("読み込み中");
    await expect(page.getByTestId("home-skeleton")).toBeVisible();
    await expect(page.getByTestId("home-board")).toHaveCount(0);
    await expect(page.getByTestId("new-home")).not.toContainText(/空いている|モデルは載っていません|静かです/);
    let_go();
    await expect(page.getByTestId("home-board")).toBeVisible();
    await expect(page.getByTestId("home-skeleton")).toHaveCount(0);
    await expect(page.getByTestId("home-track")).toHaveCount(7);
  }
});

test("盤: 控えの側で開いた時、司令塔が答えない・写しが遅れているのに「静かです」と言わない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const side = (state: string) => body({ board: "idle" }, (s) => {
    const [me, mac] = s.machines.items;
    Object.assign(me, { name: "推論 PC", role: "standby", kind: "linux" });
    Object.assign(mac, { name: "Mac mini", role: "node", kind: "mac", state, can_wake: false, uses: [], models: [], seen_at: secNow() - 7200, reason: state === "ready" ? "" : "つながりません。電源が切れているか、離れています" });
    s.machines.items = [me, mac]; s.machines.standby = { active: "pc", standby: "local", copied_at: secNow() - 90_000, state: "late" }; s.cloud.running = [];
  });
  for (const [w, h] of SIZES) {
    await openWith(page, w, h, side("unreachable"));
    await expect(head(page)).toHaveText("Mac mini から応答がありません");
    await expect(page.getByTestId("home-status")).toContainText("写しも遅れています");
    await expect(page.getByTestId("home-machine-pc")).toContainText("司令塔");       // 役が付いていなくても、写しの元は司令塔
    await expect(page.getByTestId("home-machine-pc")).toContainText("最後に見たのは 2 時間前");
    await openWith(page, w, h, side("ready"));
    await expect(head(page)).toHaveText("この機械への写しが遅れています");
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
  }
});

test("盤: 「起こす」は静かな時も作業中も同じ条件（寝ている・電源オフ・つながらないで起こせる機械）。使わない設定の機械・設定を変えられない人には出さない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const wake = page.getByRole("button", { name: /^(起こす|起こしてみる|もう一度起こす)$/ });      // 言葉は様子で変わる（features/machines/mood.ts）
  const make = (board: BoardState, x: Record<string, unknown>) => body({ board }, (s) => { Object.assign(s.machines.items[1], { uses: [], models: [], can_wake: true, reason: "", ...x }); });
  const shows = async (board: BoardState, x: Record<string, unknown>, w: number, h: number) => {
    await openWith(page, w, h, make(board, x));
    if (!(await wake.count()) && w < 1024 && board !== "idle") { await page.getByTestId("home-machine-pc").click(); await page.waitForTimeout(200); }      // スマホの作業中は、板を押した中
    return wake.count();
  };
  for (const [w, h] of SIZES) for (const board of ["idle", "quiet"] as const) {
    for (const state of ["asleep", "unreachable"]) expect(await shows(board, { state }, w, h), `${state}/${board}/${w}`).toBe(1);
    // 使わない設定（state が off。理由の文は見ない）・起こしても意味が無い時（電源の操作中・AONEXIS が動いていない）には出さない
    expect(await shows(board, { state: "off", reason: "" }, w, h), `使わない/${board}/${w}`).toBe(0);
    await expect(page.getByTestId("home-grid")).toContainText("使わない設定");
    await expect(page.getByTestId("home-grid")).not.toContainText("電源オフ");
    for (const hold of ["power", "server_down"]) expect(await shows(board, { state: "unreachable", hold, reason: hold === "power" ? "電源の操作中です" : "AONEXIS が動いていません" }, w, h), `${hold}/${board}/${w}`).toBe(0);
    if (board === "idle") await expect(page.getByTestId("home-machine-pc")).toContainText("AONEXIS が動いていない");
    expect(await shows(board, { state: "asleep", can_wake: false }, w, h), `起こせない/${board}/${w}`).toBe(0);
  }
  // 応答の無い機械に作業が残る: 休ませた記録が無ければ「応答がありません」、あれば「休んでいます」
  await openWith(page, 1440, 900, body({ board: "busy" }, (s) => { Object.assign(s.machines.items[1], { state: "asleep", can_wake: true, uses: [], models: [] }); }));
  await expect(head(page)).toContainText(/3 件が待っています|質問が 1 件/);
  await openWith(page, 1440, 900, body({ board: "one" }, (s) => { Object.assign(s.machines.items[1], { state: "asleep", can_wake: true, uses: [], models: [] }); s.work.items[0].machine = "pc"; }));
  await expect(head(page)).toHaveText("推論 PC から応答がありません");
  await expect(page.getByTestId("home-status")).toContainText("動いている作業が残っています");
  await openWith(page, 1440, 900, body({ board: "one" }, (s) => { Object.assign(s.machines.items[1], { state: "asleep", rest: "resting", can_wake: true, uses: [], models: [] }); s.work.items[0].machine = "pc"; }));
  await expect(head(page)).toHaveText("推論 PC は休んでいます");
  await expect(page.locator('[data-mood="resting"]').first()).toBeAttached();
  // 設定を変えられない人: 「起こす」も「機械の設定」も出さない
  await page.route("**/api/v1/auth/me", async (route) => { const r = await route.fetch(); const me = await r.json(); return route.fulfill({ json: { ...me, permissions: (me.permissions as string[]).filter((p) => p !== "settings.manage") } }); });
  for (const [w, h] of SIZES) for (const board of ["idle", "quiet"] as const) {
    expect(await shows(board, { state: "asleep" }, w, h), `権限なし/${board}/${w}`).toBe(0);
    await expect(page.getByRole("link", { name: "機械の設定" })).toHaveCount(0);
  }
});

test("盤: 作業が多い時は機械ごとに「ほか n」（押すと開く）。1440×900 で 1 画面を大きく超えない。常駐の言葉は事実どおり", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const many = body({ board: "busy" }, (s) => {
    const ids = ["local", "pc", "game"], one = s.work.items[1];
    const item = (id: string, i: number, extra = {}) => ({ ...one, id, title: `とても長い題名の仕事 ${i} の部品を組み立てて確かめる`, status: i % 3 === 0 ? "queued" : "running", machine: ids[i % 3], parts: [], started_at: secNow() - 3000 + i * 60, finished_at: null, ask: null, ...extra });
    s.work.items = Array.from({ length: 30 }, (_, i) => item(`w${i}`, i, i === 0 ? { status: "running", parts: Array.from({ length: 24 }, (_, k) => { const { parts: _p, ...p } = item(`p${k}`, k + 1) as any; return p; }), parts_total: 30 } : {}));
    s.work.running = 20; s.work.waiting = 10;
    // 常駐: 設定待ち・不調・切を含む時は「すべて動いています」と言わない
    s.addons.items = [{ id: "a", name: "A", state: "setup_required", pending: 0 }, { id: "b", name: "B", state: "degraded", pending: 0 }, { id: "c", name: "C", state: "installed_disabled", pending: 0 }, { id: "d", name: "D", state: "healthy", pending: 0 }];
  });
  await openWith(page, 1440, 900, many);
  const rows = await page.getByTestId("home-track").count();
  expect(rows).toBeLessThanOrEqual(10);
  await expect(page.getByTestId("home-more")).toHaveCount(3);
  expect(await scrolls(page), "1 画面を大きく超えない").toBeLessThanOrEqual(120);
  expect(await overflowX(page)).toBeLessThanOrEqual(0);
  await expect(page.getByTestId("home-apps")).not.toContainText("すべて動いています");
  await expect(page.getByTestId("home-apps-others")).toHaveText("設定待ち 1・不調 1・切 1");
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/many-pc.png` });
  await page.getByTestId("home-more").first().click();
  expect(await page.getByTestId("home-track").count()).toBeGreaterThan(rows);
  await expect(page.getByTestId("home-more").first()).toHaveText("畳む");
  await page.getByTestId("home-more").first().click();
  await expect(page.getByTestId("home-track")).toHaveCount(rows);
  // スマホ
  await openWith(page, 390, 844, many);
  expect(await page.getByTestId("home-track").count()).toBeLessThanOrEqual(14);
  expect(await overflowX(page)).toBeLessThanOrEqual(0);
  expect(await small(page), "押す所は 44px").toEqual([]);
  // 時刻（行の下の最後の言葉）が切れない
  const cut = await page.evaluate(() => [...document.querySelectorAll<HTMLElement>(".hb-meta > :last-child")].filter((el) => { const r = el.getBoundingClientRect(), p = el.parentElement!.getBoundingClientRect(); return r.width > 0 && r.right > p.right + 1; }).length);
  expect(cut, "時刻が切れない").toBe(0);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/many-phone.png`, fullPage: true });
});

test("静かな形: 1024 幅で 4 台でも名前と値が重ならない。1 台だけの時は役を言わない。線は流さない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await openWith(page, 1024, 768, body({ board: "idle", machines: 4, longName: true }), true, "full");
  const bad = await page.evaluate(() => {
    const out: string[] = [];
    for (const card of document.querySelectorAll<HTMLElement>(".hf-card")) {
      const kids = [...card.querySelectorAll<HTMLElement>(".hf-stat p > span, .hf-stat > b, .hf-name > *")].filter((k) => k.getBoundingClientRect().width > 0);
      for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) { const a = kids[i].getBoundingClientRect(), b = kids[j].getBoundingClientRect(); if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1) out.push(`${kids[i].textContent} × ${kids[j].textContent}`); }
      const name = card.querySelector<HTMLElement>(".hf-name > :first-child")!;
      if (name.getBoundingClientRect().width < 60) out.push(`名前が狭い: ${name.textContent}`);
    }
    return out;
  });
  expect(bad, "重なり").toEqual([]);
  expect(await overflowX(page)).toBeLessThanOrEqual(0);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/m4-idle-1024.png` });
  // 静かな時の線は、値が来た時に差し替えるだけ（流す動きを作らない）
  await page.waitForTimeout(1800);
  expect(await page.evaluate(() => document.getAnimations().filter((a) => (a.effect as KeyframeEffect | null)?.target?.closest?.(".hm-spark")).length), "線の動き").toBe(0);
  // 1 台だけ: 「司令塔」と出さない
  await openWith(page, 1440, 900, body({ board: "single" }, (s) => { s.machines.items[0].role = "command"; s.work = { running: 0, waiting: 0, items: [] }; }));
  await expect(page.getByTestId("home-board")).not.toContainText("司令塔");
});

// ---- v0.489 の直し ----
test("盤: 「ほか n」は失敗を隠さない。隠れる時は「ほか n（失敗 m）」", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const many = (fails: number) => body({ board: "busy" }, (s) => {
    const one = s.work.items[1];
    const item = (id: string, i: number, status: string) => ({ ...one, id, title: `仕事 ${id}`, status, machine: "pc", parts: [], started_at: secNow() - 3000 + i * 60, finished_at: status === "failed" || status === "done" ? secNow() - 120 : null, ask: null });
    s.work.items = [...Array.from({ length: 6 }, (_, i) => item(`d${i}`, i, "done")), ...Array.from({ length: fails }, (_, i) => item(`f${i}`, 6 + i, "failed")), ...Array.from({ length: 12 }, (_, i) => item(`r${i}`, 20 + i, "running"))];
    s.work.running = 12; s.work.waiting = 0;
  });
  for (const [w, h] of SIZES) {
    await openWith(page, w, h, many(2));
    await expect(page.getByTestId("home-track").filter({ hasText: "失敗" })).toHaveCount(2);      // 失敗は 2 件とも見える
    await expect(page.getByTestId("home-more")).toHaveText(/ほか 1\d$/);
    await openWith(page, w, h, many(14));
    await expect(page.getByTestId("home-more")).toHaveText(/ほか \d+（失敗 \d+）$/);
    expect(await overflowX(page)).toBeLessThanOrEqual(0);
  }
});

test("盤: 新しい値が 45 秒届かなければ「新しい様子を読めていません」（返らない応答・オフラインでも）。1 台だけの時の線も流さない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.setTimeout(200_000);
  await establishSession(page, context);
  // 応答が返らなくなる（失敗の応答ではない）
  let hang = false;
  const held: (() => void)[] = [];
  await openWith(page, 1440, 900, async (route) => { if (hang) await new Promise<void>((r) => held.push(r)); await route.fulfill({ json: body({ board: "single" }) }).catch(() => {}); }, true, "full");
  await expect(page.getByTestId("home-health")).toHaveCount(0);
  // 1 台だけの時の線: 値が来ても、流す動きを作らない
  await page.waitForTimeout(1800);
  expect(await page.evaluate(() => document.getAnimations().filter((a) => (a.effect as KeyframeEffect | null)?.target?.closest?.(".hm-spark")).length), "線の動き").toBe(0);
  hang = true;
  await expect(page.getByTestId("home-health")).toContainText("新しい様子を読めていません", { timeout: 75_000 });
  await expect(page.getByTestId("home-track").first()).toBeVisible();      // 値は出したまま
  // 戻ると消える
  // 返らない応答は 20 秒で切れ、次の取り直しが始まる（返らない物を待ち続けない）
  hang = false;
  await expect(page.getByTestId("home-health")).toHaveCount(0, { timeout: 70_000 });
  for (const go of held) go();
});
