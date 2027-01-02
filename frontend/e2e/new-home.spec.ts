// 目的: ホームの細かい計器（GPU とモデル・システム・要対応・動いているもの・ニュース・次の一手）が、盤の下で今までどおり読めて、動きの決まりを守ること。
//   盤そのもの（機械・作業の枝・見出し・帯）は home-board.spec.ts。ここは、ふだんは隠してエキスパート（と機械を開いた時）で出すカードの中身を守る。
//   - 320・390・1280×720・1440×900 × ライト・ダーク × エキスパート入 × 動き「控えめ」: 横にはみ出さない・カードの中の切れが無い・
//     主要な testid（home-notice・home-notice-pos・metrics-dual・capacity・home-telop・home-digest・home-lead・home-rows）が見える。切では計器を出さない（PC はスクロールなし）。
//   - 文字が「…」で切れていない。ニュースの訳した題。今月の電気代・通信の速さ・外部 AI の費用。旧い画面と切り替えは無い。
//   - 祝い: 要対応が 0 になった時に粒 12 個。10 秒に 1 回まで・最初の表示・設定を切った時・控えめでは出ない。
//   - 画面が隠れたら動く CSS アニメーションがゼロになる（data-paused）。控えめでは繰り返しの動きが無い。見えていないカードは止まる。
//   - 要対応は、見出しから開いた一覧でも × で閉じられる（承認待ちは除く）。
// 根拠: docs/design-home-three-machines.md 2・5、docs/design-home-redesign.md 3・4（見た目と動きの決まり）。API は要約とメトリクスを模擬（実体は home-summary-calls.spec.ts）。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession, serverIsMac } from "./support/session";
import { attentionItems, mockNewHome, presetNewHome } from "./support/new-home-mock";

const open = async (page: Page, w: number, h: number, scheme: "light" | "dark", o: Parameters<typeof presetNewHome>[1] = {}, summary = {}) => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: scheme });
  await presetNewHome(page, { theme: scheme, ...o });
  const mock = await mockNewHome(page, summary);
  await page.goto("/");
  await expect(page.getByTestId("home-status")).toBeVisible();
  await expect(page.getByTestId("home-board")).toBeVisible();
  await expect(page.getByTestId("home-status-head")).not.toHaveText("読み込み中");
  await page.waitForTimeout(900);          // カードが入り切る（520ms + 45ms × 6）
  return mock;
};

const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth && !!document.querySelector("[data-new-home], [data-testid=new-home]"));
/** カードの中の切れ: 中身が入れ物をはみ出している子が無い（カードは overflow: hidden なので、はみ出す＝切れる）。 */
const clipped = (page: Page) => page.evaluate(() => {
  const out: string[] = [];
  for (const card of document.querySelectorAll<HTMLElement>(".hm-card")) {
    const box = card.getBoundingClientRect();
    if (card.scrollHeight > card.clientHeight + 1 || card.scrollWidth > card.clientWidth + 1) out.push(`${card.dataset.testid}: scroll ${card.scrollWidth}x${card.scrollHeight} > ${card.clientWidth}x${card.clientHeight}`);
    for (const el of card.querySelectorAll<HTMLElement>("*")) {
      if (el.closest(".hm-burst")) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0 || getComputedStyle(el).position === "absolute") continue;
      if (r.bottom > box.bottom + 1 || r.right > box.right + 1) out.push(`${card.dataset.testid}: ${el.className.toString().slice(0, 30)} は入れ物の外（${Math.round(r.bottom - box.bottom)}px 下）`);
    }
  }
  return out.slice(0, 6);
});
/** 文字が `…` で省略されていない（切れていない）ことを、数字の入る要素について確かめる。 */
const truncatedNumbers = (page: Page) => page.evaluate(() =>
  [...document.querySelectorAll<HTMLElement>(".hm .num")].filter((el) => el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow !== "visible").map((el) => el.textContent?.slice(0, 20)));

/** 文字が切れていない（『…』・折り返しで隠れた行が無い）: ホームの中で overflow が隠す要素の中身が、入れ物より大きくない。
 *  テロップ（流れる文字）・粒（祝い）・読み上げ用の文字は除く。 */
const ellipsed = (page: Page) => page.evaluate(() => [...document.querySelectorAll<HTMLElement>(".hm .hm-card *")].filter((el) => {
  if (!el.textContent?.trim() || el.closest(".nw-ticker, .hm-burst, .sr-only") || el.classList.contains("sr-only")) return false;
  const cs = getComputedStyle(el);
  return (cs.overflowX !== "visible" && el.scrollWidth > el.clientWidth + 1) || (cs.overflowY !== "visible" && el.scrollHeight > el.clientHeight + 1);
}).slice(0, 6).map((el) => `${el.tagName}.${String(el.className).slice(0, 24)}「${el.textContent!.slice(0, 20)}」${el.scrollWidth}x${el.scrollHeight}>${el.clientWidth}x${el.clientHeight}`));

/** 要対応の行で、題・説明の文字がボタンの下にもぐっていない（ボタンと文字の矩形が重ならない）。 */
const underButtons = (page: Page) => page.evaluate(() => {
  const out: string[] = [];
  for (const row of document.querySelectorAll<HTMLElement>(".hm-att-row")) {
    const btns = [...row.querySelectorAll<HTMLElement>(".hm-act-btn, .hm-x-btn")].map((b) => b.getBoundingClientRect());
    for (const t of row.querySelectorAll<HTMLElement>(".hm-att-t > *, .hm-lv")) {
      const range = document.createRange(); range.selectNodeContents(t);
      for (const r of range.getClientRects()) for (const b of btns) {
        if (r.width > 0 && r.left < b.right - 1 && r.right > b.left + 1 && r.top < b.bottom - 1 && r.bottom > b.top + 1) out.push(`${t.textContent?.slice(0, 16)} がボタンに重なる`);
      }
    }
  }
  return out.slice(0, 4);
});

/** 窓へ戻った時の取り直し（TanStack Query は visibilitychange を見る。要約が 2 秒より古ければ取り直す）。 */
const refocus = async (page: Page) => { await page.waitForTimeout(2200); await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange"))); };
const SIZES = [[320, 700], [390, 844], [1280, 720], [1440, 900]] as const;
for (const [w, h] of SIZES) for (const scheme of ["light", "dark"] as const) {
  test(`ホームの計器 ${w}x${h} ${scheme} エキスパート入（動き: 控えめ）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, w, h, scheme, { expert: true, motion: "calm" });
    expect(await noOverflow(page)).toBe(true);
    for (const id of ["home-status", "home-board", "home-gpu", "home-system", "home-attention", "home-activity", "home-news", "home-next"]) await expect(page.getByTestId(id)).toBeVisible();
    await expect(page.getByTestId("home-launch")).toHaveCount(0);                      // 入口のカードは無い（2026-12-01 利用者「入口はいらない」）
    await expect(page.getByTestId("home-activity").getByTestId("home-addons")).toContainText("MediaForge");
    await expect(page.getByTestId("home-notice")).toBeVisible();
    await expect(page.getByTestId("home-notice-pos")).toHaveText("2");
    await expect(page.getByTestId("metrics-dual")).toBeVisible();
    await expect(page.getByTestId("capacity")).toContainText("52 / 128 GB");
    await expect(page.getByTestId("home-telop")).toBeVisible();
    await expect(page.getByTestId("home-digest")).toBeVisible();
    await expect(page.getByTestId("home-lead")).toBeVisible();
    await expect(page.getByTestId("home-rows")).toBeVisible();
    if (await serverIsMac(page)) await expect(page.getByTestId("home-month-cost")).toHaveCount(0);   // Mac は電力を読めないので、電気代を出さない（ほかの確認は同じ）
    else await expect(page.getByTestId("home-system").getByTestId("home-month-cost")).toContainText("1,120");   // 今月の電気代（2026-12-01 利用者「月の累計費用を出して」）
    await expect(page.getByTestId("home-system").getByTestId("home-net-speed")).toContainText("↓");   // 通信の速さ（2026-12-01 利用者「ダウンロードスピードとかも出して」）
    await expect(page.getByTestId("home-ai-month-cost")).toHaveCount(1);
    // GPU の補足はまとまりごとの行に分ける（2026-12-02 iPhone で「LLM 今日」だけが次の行へ落ちて崩れて見えた）
    const rows = await page.getByTestId("home-gpu-foot").locator(":scope > .hm-foot-row").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().top));
    expect(rows.length).toBeGreaterThanOrEqual(2);
    expect(rows[1], "エキスパートの行は温度・回転数の行の下に独立して出る").toBeGreaterThan(rows[0]);
    await expect(page.getByText("実行中のアプリ")).toHaveCount(0);                    // 実行中アプリの一覧はホームに出さない
    expect(await clipped(page)).toEqual([]);
    expect(await truncatedNumbers(page)).toEqual([]);
    expect(await ellipsed(page), "カードの文字が『…』で切れていない").toEqual([]);
    expect(await underButtons(page), "要対応の文字がボタンの下にもぐっていない").toEqual([]);
    // 縦の順: ひとこと → 要対応 → 盤 → 計器
    const tops = await Promise.all(["home-status", "home-attention", "home-board", "home-gpu"].map((id) => page.getByTestId(id).evaluate((el) => el.getBoundingClientRect().top)));
    expect([...tops].sort((a, b) => a - b)).toEqual(tops);
  });
}
for (const [w, h] of SIZES) {
  test(`ホームの計器 ${w}x${h} エキスパート切: 計器は出さず、見出しは切れない${w >= 1280 ? "・スクロールなし" : ""}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, w, h, "dark", { expert: false, motion: "calm" });
    expect(await noOverflow(page)).toBe(true);
    for (const id of ["home-gpu", "home-system", "home-attention", "home-activity", "home-next", "home-ai-month-cost", "home-month-cost"]) await expect(page.getByTestId(id)).toHaveCount(0);
    await expect(page.getByTestId("home-status-head")).toHaveText("2 件が待っています");
    // 見出しは切れず、画面の中に収まる
    const lead = await page.getByTestId("home-status").evaluate((el) => { const r = el.getBoundingClientRect(); const h2 = el.querySelector("h2")!; return { left: r.left, right: r.right, vw: window.innerWidth, h: r.height, cut: h2.scrollWidth - h2.clientWidth }; });
    expect(lead.left).toBeGreaterThanOrEqual(0); expect(lead.right).toBeLessThanOrEqual(lead.vw); expect(lead.cut).toBeLessThanOrEqual(1);
    expect(lead.h, `見出しの高さ ${lead.h}`).toBeLessThanOrEqual(w >= 1280 ? 64 : 120);
    if (w >= 1280) {
      const s = await page.getByTestId("home-grid").evaluate((el) => { const m = el.closest("[data-shell-main]")!; return [m.scrollHeight, m.clientHeight]; });
      expect(s[0], `スクロールなし（${s}）`).toBeLessThanOrEqual(s[1]);
      await expect(page.getByTestId("home-news-brief")).toBeVisible();
    } else await expect(page.getByTestId("home-telop")).toBeVisible();      // スマホは、ニュースのカード（テロップ）がそのまま下に出る
  });
}

test("新しいホーム: ニュースの見出しは、記事にすでに訳した題があればそれ（原題は title 属性）、無ければ原題", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1440, 900, "light", { motion: "calm", expert: true });
  const rows = page.getByTestId("home-rows");
  const translated = rows.getByText("オープンソースの推論エンジンが大型更新");
  await expect(translated).toBeVisible();                                                                 // 訳した題を出す
  await expect(translated).toHaveAttribute("title", "Open-source inference engine ships a major update with new scheduler");   // 原題は残す
  await expect(page.getByText("Open-source inference engine ships")).toHaveCount(0);
  await expect(page.getByTestId("home-news-brief").getByText("オープンソースの推論エンジンが大型更新")).toHaveAttribute("title", /Open-source/);   // 帯の見出しも同じ                    // 本文には原題を出さない
  await expect(page.getByTestId("home-lead").getByText("ローカル LLM の量子化、新しい手法で長文の精度が改善")).toBeVisible();   // 訳が無ければ原題のまま
  expect(await page.getByTestId("home-lead").locator("[title]").count()).toBe(0);
});

test("新しいホーム: 動きを出す設定（いつも動かす）でも 1280×720 でスクロールなし・切れなし", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1280, 720, "light", { motion: "full" }, { board: "busy" });
  expect(await clipped(page)).toEqual([]);
  const s = await page.getByTestId("home-grid").evaluate((el) => { const m = el.closest("[data-shell-main]")!; return [m.scrollHeight, m.clientHeight]; });
  expect(s[0]).toBeLessThanOrEqual(s[1]);
  await open(page, 1440, 900, "dark", { motion: "full" }, { board: "busy" });
  const t = await page.getByTestId("home-grid").evaluate((el) => { const m = el.closest("[data-shell-main]")!; return [m.scrollHeight, m.clientHeight]; });
  expect(t[0]).toBeLessThanOrEqual(t[1]);
});

test("新しいホーム: 旧い画面は無い。保存済みの newHome:false（前の版で切にした端末）も新しい画面で開き、設定に切り替えは無く祝いの切り替えだけある", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await page.setViewportSize({ width: 1280, height: 900 });
  await establishSession(page, context);
  await mockNewHome(page);
  await page.addInitScript(() => {
    try { localStorage.setItem("cd-ux-prefs-v1", JSON.stringify({ swipeNav: false, newHome: false, homeDefaultMigrated: true })); } catch { /* 無し */ }
  });
  await page.goto("/");
  await expect(page.getByTestId("new-home")).toBeVisible();
  await expect(page.getByRole("region", { name: "システムサマリー" })).toHaveCount(0);
  await page.goto("/settings/appearance");
  await expect(page.getByTestId("new-home-switch")).toHaveCount(0);
  await expect(page.getByTestId("home-celebrate-switch")).toBeChecked();      // 祝いは既定で入
});

test("新しいホーム: 要対応が 0 になると祝い（粒 12 個）。10 秒に 1 回まで・最初の表示では出ない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const mock = await open(page, 1280, 720, "light", { motion: "full" });
  // 粒が出た時刻を全部記録する（10 秒に 1 回までの決まりを、間隔で確かめる）
  await page.evaluate(() => { const w = window as unknown as { __b: number[] }; w.__b = [];
    new MutationObserver(() => { if (document.querySelectorAll(".hm-burst i").length === 12) w.__b.push(Date.now()); }).observe(document.querySelector(".hm-burst")!, { childList: true }); });
  expect(await page.getByTestId("home-burst").locator("i").count()).toBe(0);              // 最初の表示では出ない
  await expect(page.getByTestId("home-status-head")).toHaveText("2 件が待っています");
  mock.set({ attention: [] });
  await refocus(page);                    // 窓へ戻った時の取り直し
  await expect(page.getByTestId("home-status-head")).toHaveText(/進行中/, { timeout: 10_000 });
  await expect(page.getByTestId("home-burst")).toHaveAttribute("data-count", "12");
  expect(await page.getByTestId("home-burst").locator("i").count()).toBe(12);
  await expect(page.getByTestId("home-attention")).toHaveCount(0);
  // 10 秒以内にもう一度 > 0 → 0 でも出ない
  await page.waitForTimeout(1300);
  mock.set({ attention: attentionItems });
  await refocus(page);
  await expect(page.getByTestId("home-status-head")).toHaveText("2 件が待っています", { timeout: 10_000 });
  mock.set({ attention: [] });
  await refocus(page);
  await expect(page.getByTestId("home-status-head")).toHaveText(/進行中/, { timeout: 10_000 });
  await page.waitForTimeout(300);
  const times = await page.evaluate(() => (window as unknown as { __b: number[] }).__b);
  expect(times.length).toBeGreaterThanOrEqual(1);
  for (let i = 1; i < times.length; i++) expect(times[i] - times[i - 1], `粒の間隔 ${times}`).toBeGreaterThanOrEqual(10_000);
});

for (const [name, opt] of [["設定で祝いを切る", { celebrate: false, motion: "full" }], ["動きが控えめ", { celebrate: true, motion: "calm" }]] as const) {
  test(`新しいホーム: ${name}と祝いは出ない`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    const mock = await open(page, 1280, 720, "light", opt);
    mock.set({ attention: [] });
    await refocus(page);
    await expect(page.getByTestId("home-status-head")).toHaveText(/進行中/, { timeout: 10_000 });
    await page.waitForTimeout(400);
    expect(await page.getByTestId("home-burst").locator("i").count()).toBe(0);
  });
}

/** 繰り返し（無限）の動きで、いま動いているもの（1 回で終わる流れ・遷移は数えない）。 */
const running = (page: Page) => page.evaluate(() => document.getAnimations().filter((a) => a.playState === "running"
  && a.effect?.getTiming().iterations === Infinity
  && (a.effect as KeyframeEffect | null)?.target instanceof Element && ((a.effect as KeyframeEffect).target as Element).closest(".hm")).length);
const setHidden = (page: Page, hidden: boolean) => page.evaluate((h) => {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => h });
  document.dispatchEvent(new Event("visibilitychange"));
}, hidden);

test("新しいホーム: 画面が隠れたら動きが止まり、戻ると再開する／控えめでは繰り返しの動きが無い", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1280, 720, "light", { motion: "full", expert: true }, { board: "busy" });
  const before = await running(page);
  expect(before, "繰り返しの動き（脈・棒・光・ファン）が動いている").toBeGreaterThan(5);
  await setHidden(page, true);
  await expect(page.getByTestId("new-home")).toHaveAttribute("data-paused", "1");
  const left = await page.evaluate(() => document.getAnimations().filter((a) => a.playState === "running" && a.effect?.getTiming().iterations === Infinity
    && (a.effect as KeyframeEffect | null)?.target instanceof Element && ((a.effect as KeyframeEffect).target as Element).closest(".hm"))
    .map((a) => `${a.constructor.name}:${((a.effect as KeyframeEffect).target as Element).className.toString().slice(0, 40)}`));
  expect(left, "隠れている間に動いているもの").toEqual([]);
  await setHidden(page, false);
  await expect(page.getByTestId("new-home")).toHaveAttribute("data-paused", "0");
  expect(await running(page)).toBeGreaterThan(5);
  // 隠れている間は数字を数える rAF も使わない
  await setHidden(page, true);
  const frames = await page.evaluate(() => new Promise<number>((resolve) => { let n = 0; const orig = window.requestAnimationFrame; window.requestAnimationFrame = ((cb: FrameRequestCallback) => { n++; return orig(cb); }) as typeof orig; setTimeout(() => resolve(n), 2500); }));
  expect(frames, "隠れている間の rAF").toBeLessThanOrEqual(2);
  await setHidden(page, false);

});

test("新しいホーム: 見えていないカード（iPhone の画面の外）は繰り返しの動きを止める", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 390, 844, "light", { motion: "full", expert: true });
  await expect(page.getByTestId("home-activity")).toHaveAttribute("data-inview", "0");
  expect(await page.getByTestId("home-activity").evaluate((el) => el.getAnimations({ subtree: true }).filter((a) => a.playState === "running" && a.effect?.getTiming().iterations === Infinity).length)).toBe(0);
  await page.getByTestId("home-activity").scrollIntoViewIfNeeded();
  await expect(page.getByTestId("home-activity")).toHaveAttribute("data-inview", "1");
});

test("新しいホーム: 要対応は普段の表示でも × で閉じられる（承認待ちは除く）", async ({ page, context }) => {
  // 2026-12-26 利用者「要対応が出ており、消せない」。× はエキスパートのときしか出なかった
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const rows = [
    { key: "skill:sg-abc:1", level: "warning", title: "許可していない宛先への通信を止めた（使っていたスキル: 3D シーン制作・音楽制作・効果音制作 ほか 1 本）", message: "registry.npmjs.org（2 回）。外へは出ていません。診断の「スキル」で中身を確かめられます。× で既読にします", to: "/diagnostics#skills", at: 2 },
    { key: "approval:1", level: "attention", title: "承認待ち", message: "確かめてください", to: "/?approvals=1", at: 1 },
  ];
  const sent: unknown[] = [];
  await page.route("**/api/v1/home-notices/dismiss", (r) => { sent.push(r.request().postDataJSON()); return r.fulfill({ json: { ok: true } }); });
  for (const [w, h] of [[320, 700], [390, 844]] as const) {
    await open(page, w, h, "dark", { motion: "calm", expert: false }, { attention: rows });
    await expect(page.getByTestId("home-attention")).toHaveCount(0);      // ふだんは一覧を出さない。見出しから開く
    await page.getByTestId("home-status-btn").click();
    await expect(page.getByRole("button", { name: /を閉じる/ })).toHaveCount(1);
    expect(await clipped(page)).toEqual([]);
    expect(await underButtons(page)).toEqual([]);
  }
  // 指で押せる広さ（見た目の 28px の外、上 6px・右 8px を押しても閉じる）
  const x = (await page.getByRole("button", { name: /を閉じる/ }).boundingBox())!;
  await page.mouse.click(x.x + x.width + 8, x.y - 6);
  await expect.poll(() => sent).toEqual([{ key: "skill:sg-abc:1" }]);
});

test("新しいホーム: 要対応が多くても切れず（6 件まで並ぶ）・エキスパートで閉じるボタン", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const many = Array.from({ length: 6 }, (_, i) => ({ key: `alert:${i}`, level: "warning", title: `警報 ${i}`, message: "しきい値を超えました", to: "/settings", at: i }));
  await open(page, 1280, 720, "light", { motion: "calm", expert: true }, { attention: many });
  await expect(page.getByTestId("home-notice-pos")).toHaveText("6");
  await expect(page.locator(".hm-att-row")).toHaveCount(6);
  expect(await clipped(page)).toEqual([]);
  await expect(page.getByRole("button", { name: /を閉じる/ }).first()).toBeVisible();
});

test("新しいホーム: 動きが控えめなら繰り返しの動きが無い（テロップ・小さな明滅を除く）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1280, 720, "light", { motion: "calm", expert: true }, { board: "busy" });
  await expect(page.getByTestId("home-status")).toBeVisible();
  await page.waitForTimeout(900);
  expect(await page.evaluate(() => document.documentElement.dataset.motion)).toBe("reduce");
  const infinite = await page.evaluate(() => document.getAnimations().filter((a) => {
    const t = a.effect?.getTiming(); const el = (a.effect as KeyframeEffect | null)?.target as Element | null;
    return t?.iterations === Infinity && el?.closest(".hm") && !el.closest(".nw") && !el.closest(".cd-calm") && !el.classList.contains("cd-calm");
  }).map((a) => ((a.effect as KeyframeEffect).target as Element).className.toString()));
  expect(infinite, "控えめでは繰り返しの動きが無い（テロップ・小さな明滅を除く）").toEqual([]);
});
