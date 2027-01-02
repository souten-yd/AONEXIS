// 目的: ホームの盤（docs/design-home-three-machines.md）が、機械と作業の枝分かれを 1 画面で見せ、決まりを守ること。
//   - 忙しい（3 台・4 つに枝分かれ・質問待ち 1 件）・静か（その日に終わった作業だけ）・1 台つながらない＋ゲーム中・1 台だけ ×
//     1440×900・390×844・320×568 × 暗い・明るい: 横のはみ出し 0・PC はスクロールなし・機械と行と見出しが出る・押す所は 44px（スマホ）。
//   - エキスパートの切: 細かい計器（GPU とモデル・システム・動いているもの・次の一手）は出ない。入: 出る。機械を押すと、その場で開く。
//   - 要対応が 2 件以上なら、見出しのボタンで一覧が開く。1 件なら、ボタンがその行き先へ。
//   - machines・work の区画が無い本体（古い版）でも、この機械 1 台の盤で崩れない。
//   - 動き: 進行中は光と脈が動き、控えめ・画面が隠れた時は止まる。静かな時は動く物が無い。
// 根拠: docs/design-home-three-machines.md、AGENTS.md「UI ルール」。要約は page.route の作り物（実体は home-summary-calls.spec.ts）。
//   写真: SHOTS_DIR（または frontend/.shots-dir に書いた置き場）を指定すると、そこへ 6 枚撮る（コミットしない）。
import { existsSync, readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { attentionItems, mockNewHome, presetNewHome, type BoardState, type SummaryOptions } from "./support/new-home-mock";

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
const HEAD: Record<Full, string> = { busy: "質問が 1 件、待っています", quiet: "静かです", down: "推論 PC につながりません", single: "2 つの作業が進行中" };
const TRACKS: Record<Full, number> = { busy: 7, quiet: 5, down: 4, single: 4 };
const VIEWS = [[1440, 900], [390, 844], [320, 568]] as const;

for (const state of ["busy", "quiet", "down", "single"] as const) for (const [w, h] of VIEWS) for (const scheme of ["dark", "light"] as const) {
  test(`盤: ${state} ${w}x${h} ${scheme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, w, h, scheme, { board: state }, { motion: "calm" });
    expect(await overflowX(page), "横のはみ出し").toBeLessThanOrEqual(0);
    await expect(page.getByTestId("home-status-head")).toHaveText(HEAD[state]);
    await expect(page.getByTestId("home-track")).toHaveCount(TRACKS[state]);
    for (const id of state === "single" ? ["local"] : ["local", "pc", "game"]) await expect(page.getByTestId(`home-machine-${id}`)).toBeVisible();
    await expect(page.getByTestId("home-graph").locator("path").first()).toBeAttached();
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
      await expect(page.getByTestId("home-news")).toBeVisible();
    }
    if (state === "busy") await expect(page.getByTestId("home-status-btn")).toHaveAttribute("href", /part=p-index/);
    if (state === "quiet") { await expect(page.getByTestId("home-status-btn")).toHaveText("作業を始める"); await expect(page.getByTestId("home-graph").locator(".hb-halo, .hb-comet")).toHaveCount(0); }
    if (state === "single") await expect(page.getByTestId("home-traces")).toBeVisible();
    await expect(page.getByTestId("home-ai").getByRole("link", { name: /早見表/ })).toHaveAttribute("href", "/settings/ai-map");
    const shot = SHOTS && ({ "busy-1440-dark": "work3-pc", "busy-390-dark": "work3-phone", "quiet-1440-light": "pc-1440-light-quiet", "down-320-dark": "iphone-320-dark-down", "single-1440-dark": "pc-1440-dark-single" } as Record<string, string>)[`${state}-${w}-${scheme}`];
    if (shot) await page.screenshot({ path: `${SHOTS}/${shot}.png`, fullPage: w < 1024 });
  });
}

test("盤: 機械を押すとその場で開き、この機械は細かい計器（温度とファン・CPU・通信）も出る。寝ている機械は起こせる", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 390, 844, "dark", { board: "quiet" }, { motion: "calm" });
  await page.getByTestId("home-machine-pc").click();
  const detail = page.getByTestId("home-machine-detail");
  await expect(detail).toContainText("02:14 から寝ています");
  await expect(detail.getByRole("button", { name: "起こす" })).toBeVisible();
  expect(await overflowX(page)).toBeLessThanOrEqual(0);
  await page.getByTestId("home-machine-local").click();
  await expect(detail).toContainText("62°C");
  await expect(detail).toContainText("1480");
  await expect(detail).toContainText("↓");
  await expect(page.getByTestId("home-gpu")).toBeVisible();          // GPU とモデル・システムのカードは、この機械を開いた時だけ
  await expect(page.getByTestId("home-system").getByTestId("capacity")).toContainText("52 / 128 GB");
  expect(await small(page)).toEqual([]);
  await page.getByTestId("home-machine-local").click();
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
  const mock = await open(page, 1440, 900, "dark", { board: "busy", attention: two }, { motion: "calm" });
  await expect(page.getByTestId("home-status-head")).toHaveText("2 件が待っています");
  await expect(page.getByTestId("home-attention")).toHaveCount(0);
  await page.getByTestId("home-status-btn").click();
  await expect(page.getByTestId("home-attention")).toBeVisible();
  await expect(page.getByTestId("home-notice-pos")).toHaveText("2");
  await expect(page.getByTestId("home-attention").getByRole("link", { name: "確認" })).toBeVisible();
  await page.getByTestId("home-status-btn").click();
  await expect(page.getByTestId("home-attention")).toHaveCount(0);
  mock.set({ board: "busy", attention: [two[1]], appsOk: true });
  await page.waitForTimeout(2200); await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(page.getByTestId("home-status-head")).toHaveText("1 件が待っています");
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
    await expect(page.getByTestId("home-cloud-running")).toContainText("OpenRouter");
    await expect(page.getByTestId("home-ai")).toContainText("qwen-4-32b");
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
    await expect(page.getByTestId("home-machine-game")).toContainText("切れているか、離れています");
    await expect(page.getByTestId("home-machine-game")).not.toHaveAttribute("data-worry", "1");
    // 動いている機械は、作業が無くても理由を見せる
    await expect(page.getByTestId("home-machine-pc")).toContainText("端末で動いている作業 2 件");
    await expect(page.getByTestId("home-machine-pc")).toContainText("coder-32b");
    await expect(page.getByTestId("home-machine-pc")).toContainText("CPU");
    await expect(page.getByTestId("home-machine-pc")).toContainText("写し");
    await expect(page.getByTestId("home-machine-game").locator(".hb-meter")).toHaveCount(0);      // 値の無い行は出さない
    await expect(page.getByTestId("home-traces")).toBeVisible();                                    // この機械は直近の線も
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
    await expect(page.getByTestId("home-status-head")).toHaveText("1 つの作業が 1 台で進行中");
    await expect(page.getByTestId("home-track")).toHaveCount(1);
    await expect(page.getByTestId("home-uses")).toContainText("端末で動いている作業 2 件");
    await expect(page.getByTestId("home-graph").locator("path, line").first()).toBeAttached();      // 作業と一緒に初めて出た盤でも、枝が描かれる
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
    await expect(page.getByTestId("home-ai")).toContainText("qwen-4-32b");                    // ほかの区画は今までどおり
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
        const boxes = [...document.querySelectorAll<HTMLElement>(".hf-card, .hb-lane, .hb-mt")];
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
