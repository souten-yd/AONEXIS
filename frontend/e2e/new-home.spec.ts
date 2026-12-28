// 目的: 新しいホーム（ホームの作り直し 段 3 で作り、段 4 で既定にした）が、見本どおりに 1 画面へ収まり、動きの決まりを守ること。
//   - 320・390・1280×720・1440×900 × ライト・ダーク × エキスパート切・入 × 動き「控えめ」: 横にはみ出さない・PC はスクロールなし・
//     カードの中の切れが無い・主要な testid（home-status・home-notice・home-notice-pos・metrics-dual・capacity・home-telop・home-digest・home-lead・home-rows）が見える。
//   - 既定は新しい画面。切にすると旧い画面（1 リリースだけ）・切が保存されている端末は一度だけ入に読み替える。文字が「…」で切れていない。ニュースの訳した題。エキスパートで足す項目（今月の電気代など）が出る・切では隠れる。
//   - 祝い: 要対応が 0 になった時に粒 12 個。10 秒に 1 回まで・最初の表示・設定を切った時・控えめでは出ない。
//   - 画面が隠れたら動く CSS アニメーションがゼロになる（data-paused）。控えめでは繰り返しの動きが無い。
// 根拠: docs/design-home-redesign.md 2・3・4・5.3・6・7 章（利用者の決定 2026-12-01）。API は要約とメトリクスを模擬（実体と開いて 1 分の間の呼び出しは home-summary-calls.spec.ts（新旧どちらの画面も））。
//   画面写真: SHOTS_DIR を指定すると、見本 docs/ui-mock-home/shots と同じ組をそこへ撮る（コミットしない）。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession, serverIsMac } from "./support/session";
import { attentionItems, mockNewHome, presetNewHome } from "./support/new-home-mock";

const SHOTS = process.env.SHOTS_DIR;
const open = async (page: Page, w: number, h: number, scheme: "light" | "dark", o: Parameters<typeof presetNewHome>[1] = {}, summary = {}) => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: scheme });
  await presetNewHome(page, { theme: scheme, ...o });
  const mock = await mockNewHome(page, summary);
  await page.goto("/");
  await expect(page.getByTestId("home-status")).toBeVisible();
  await expect(page.getByTestId("home-grid")).toBeVisible();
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
const ellipsed = (page: Page) => page.evaluate(() => [...document.querySelectorAll<HTMLElement>(".hm *")].filter((el) => {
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
for (const [w, h] of SIZES) for (const scheme of ["light", "dark"] as const) for (const expert of [false, true]) {
  test(`新しいホーム ${w}x${h} ${scheme} エキスパート${expert ? "入" : "切"}（動き: 控えめ）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, w, h, scheme, { expert, motion: "calm" });
    expect(await noOverflow(page)).toBe(true);
    for (const id of ["home-status", "home-gpu", "home-system", "home-attention", "home-activity", "home-news"]) await expect(page.getByTestId(id)).toBeVisible();
    await expect(page.getByTestId("home-launch")).toHaveCount(0);                      // 入口のカードは無い（2026-12-01 利用者「入口はいらない」）
    await expect(page.getByTestId("home-activity").getByTestId("home-addons")).toContainText("MediaForge");   // Add-on の点は「動いているもの」の下の行へ移した
    await expect(page.getByTestId("home-notice")).toBeVisible();
    await expect(page.getByTestId("home-notice-pos")).toHaveText("2");
    await expect(page.getByTestId("metrics-dual")).toBeVisible();
    await expect(page.getByTestId("capacity")).toContainText("52 / 128 GB");
    await expect(page.getByTestId("home-telop")).toBeVisible();
    await expect(page.getByTestId("home-digest")).toBeVisible();
    await expect(page.getByTestId("home-lead")).toBeVisible();
    await expect(page.getByTestId("home-rows")).toBeVisible();
    if (await serverIsMac(page)) await expect(page.getByTestId("home-month-cost")).toHaveCount(0);   // Mac は電力を読めないので、電気代を出さない（ほかの確認は同じ）
    else await expect(page.getByTestId("home-system").getByTestId("home-month-cost")).toContainText("1,120");   // 今月の電気代は既定で出す（2026-12-01 利用者「月の累計費用を出して」）
    await expect(page.getByTestId("home-system").getByTestId("home-net-speed")).toContainText("↓");   // 通信の速さは既定で出す（2026-12-01 利用者「ダウンロードスピードとかも出して」）
    await expect(page.getByTestId("home-ai-month-cost")).toHaveCount(expert ? 1 : 0);   // 外部 AI の今月の費用はエキスパートだけ
    if (expert) {   // GPU の補足はまとまりごとの行に分ける（2026-12-02 iPhone で「LLM 今日」だけが次の行へ落ちて崩れて見えた）
      const foot = page.getByTestId("home-gpu-foot");
      const rows = await foot.locator(":scope > .hm-foot-row").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().top));
      expect(rows.length).toBeGreaterThanOrEqual(2);
      expect(rows[1], "エキスパートの行は温度・回転数の行の下に独立して出る").toBeGreaterThan(rows[0]);
    }
    await expect(page.getByText("実行中のアプリ")).toHaveCount(0);                    // 実行中アプリの一覧はホームに出さない
    if (w >= 1280) {
      const s = await page.getByTestId("home-grid").evaluate((el) => { const m = el.closest("[data-shell-main]")!; return [m.scrollHeight, m.clientHeight]; });
      expect(s[0], `スクロールなし（${s}）`).toBeLessThanOrEqual(s[1]);
      expect(await page.getByTestId("home-grid").evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(" ").length)).toBe(12);
    }
    expect(await clipped(page)).toEqual([]);
    expect(await truncatedNumbers(page)).toEqual([]);
    expect(await ellipsed(page), "文字が『…』で切れていない（入口・要対応の題・まとめ・見出し）").toEqual([]);
    expect(await underButtons(page), "要対応の文字がボタンの下にもぐっていない").toEqual([]);
    if (w === 390) {
      // 縦の順: 状態 → 要対応 → GPU → システム → ニュース → 動いているもの
      const tops = await Promise.all(["home-status", "home-attention", "home-gpu", "home-system", "home-news", "home-activity"].map((id) => page.getByTestId(id).evaluate((el) => el.getBoundingClientRect().top)));
      expect([...tops].sort((a, b) => a - b)).toEqual(tops);
      expect(await page.getByTestId("home-gpu").evaluate((el) => el.getBoundingClientRect().bottom)).toBeLessThan(h);
    }
    if (SHOTS && motionShot(w, scheme, expert)) await page.screenshot({ path: `${SHOTS}/${motionShot(w, scheme, expert)}.png` });
  });
}
function motionShot(w: number, scheme: string, expert: boolean): string | null {
  if (w === 1440) return expert ? (scheme === "dark" ? "pc-1440-dark-expert" : null) : `pc-1440-${scheme}`;
  if (expert) return null;
  return w === 1280 ? (scheme === "light" ? "pc-1280x720-light" : "pc-1280x720-dark") : w === 390 ? `iphone-390-${scheme}` : `iphone-320-${scheme}`;
}

test("新しいホーム: 要対応が無い時の写真（1440 ライト・iPhone 390 ダーク）", async ({ page, context }) => {
  test.skip(!hasSession() || !SHOTS, "E2E credentials / SHOTS_DIR required");
  await establishSession(page, context);
  await open(page, 1440, 900, "light", { motion: "calm" }, { attention: [] });
  await expect(page.getByTestId("home-attention")).toBeHidden();      // 要対応が無ければ PC でも場所を取らない（2026-12-01）
  await page.screenshot({ path: `${SHOTS}/pc-1440-light-ok.png` });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.evaluate(() => { localStorage.setItem("cd-theme", "dark"); });
  await page.reload();
  await expect(page.getByTestId("home-status")).toBeVisible();
  await page.waitForTimeout(900);
  await expect(page.getByTestId("home-attention")).toBeHidden();      // 要対応が無ければ iPhone では場所を取らない
  await page.screenshot({ path: `${SHOTS}/iphone-390-dark-ok.png` });
});

test("新しいホーム: ニュースの見出しは、記事にすでに訳した題があればそれ（原題は title 属性）、無ければ原題", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1440, 900, "light", { motion: "calm" });
  const rows = page.getByTestId("home-rows");
  const translated = rows.getByText("オープンソースの推論エンジンが大型更新");
  await expect(translated).toBeVisible();                                                                 // 訳した題を出す
  await expect(translated).toHaveAttribute("title", "Open-source inference engine ships a major update with new scheduler");   // 原題は残す
  await expect(page.getByText("Open-source inference engine ships")).toHaveCount(0);                    // 本文には原題を出さない
  await expect(page.getByTestId("home-lead").getByText("ローカル LLM の量子化、新しい手法で長文の精度が改善")).toBeVisible();   // 訳が無ければ原題のまま
  expect(await page.getByTestId("home-lead").locator("[title]").count()).toBe(0);
});

test("新しいホーム: 縦長の写真（iPhone 390・全体。ニュースが動いているものより上・今月の費用・入口なし）", async ({ page, context }) => {
  test.skip(!hasSession() || !SHOTS, "E2E credentials / SHOTS_DIR required");
  await establishSession(page, context);
  // 縦長の窓（殻の中のスクロールを写すため、高さを足して 1 枚に全部入れる）
  await open(page, 390, 2300, "light", { motion: "calm" });
  await page.screenshot({ path: `${SHOTS}/iphone-390-light-full.png` });
  await open(page, 390, 2300, "dark", { motion: "calm", expert: true });
  await page.screenshot({ path: `${SHOTS}/iphone-390-dark-expert-full.png` });
});

test("新しいホーム: 動きを出す設定（いつも動かす）でも 1280×720 でスクロールなし・切れなし", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1280, 720, "light", { motion: "full" });
  expect(await clipped(page)).toEqual([]);
  const s = await page.getByTestId("home-grid").evaluate((el) => { const m = el.closest("[data-shell-main]")!; return [m.scrollHeight, m.clientHeight]; });
  expect(s[0]).toBeLessThanOrEqual(s[1]);
  await open(page, 1440, 900, "dark", { motion: "full" });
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
  await expect(page.getByTestId("home-status-head")).toHaveText("要対応 2");
  mock.set({ attention: [] });
  await refocus(page);                    // 窓へ戻った時の取り直し
  await expect(page.getByTestId("home-status-head")).toHaveText("順調", { timeout: 10_000 });
  await expect(page.getByTestId("home-burst")).toHaveAttribute("data-count", "12");
  expect(await page.getByTestId("home-burst").locator("i").count()).toBe(12);
  await expect(page.getByTestId("home-attention")).toBeHidden();
  // 10 秒以内にもう一度 > 0 → 0 でも出ない
  await page.waitForTimeout(1300);
  mock.set({ attention: attentionItems });
  await refocus(page);
  await expect(page.getByTestId("home-status-head")).toHaveText("要対応 2", { timeout: 10_000 });
  mock.set({ attention: [] });
  await refocus(page);
  await expect(page.getByTestId("home-status-head")).toHaveText("順調", { timeout: 10_000 });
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
    await expect(page.getByTestId("home-status-head")).toHaveText("順調", { timeout: 10_000 });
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
  await open(page, 1280, 720, "light", { motion: "full" });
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
  await open(page, 390, 844, "light", { motion: "full" });
  await expect(page.getByTestId("home-activity")).toHaveAttribute("data-inview", "0");
  await expect(page.getByTestId("home-gpu")).toHaveAttribute("data-inview", "1");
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
    await expect(page.getByRole("button", { name: /を閉じる/ })).toHaveCount(1);
    expect(await clipped(page)).toEqual([]);
    expect(await underButtons(page)).toEqual([]);
  }
  // 指で押せる広さ（見た目の 28px の外、上 6px・右 8px を押しても閉じる）
  const x = (await page.getByRole("button", { name: /を閉じる/ }).boundingBox())!;
  await page.mouse.click(x.x + x.width + 8, x.y - 6);
  await expect.poll(() => sent).toEqual([{ key: "skill:sg-abc:1" }]);
});

test("新しいホーム: 要対応が溢れたら「ほか n 件」・エキスパートで閉じるボタン", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const many = Array.from({ length: 6 }, (_, i) => ({ key: `alert:${i}`, level: "warning", title: `警報 ${i}`, message: "しきい値を超えました", to: "/settings", at: i }));
  await open(page, 1280, 720, "light", { motion: "calm", expert: true }, { attention: many });
  await expect(page.getByTestId("home-notice-pos")).toHaveText("6");
  await expect(page.getByTestId("home-attention-more")).toContainText("ほか");
  expect(await clipped(page)).toEqual([]);
  await expect(page.getByRole("button", { name: /を閉じる/ }).first()).toBeVisible();
});

test("新しいホーム: 動きが控えめなら繰り返しの動きが無い（テロップ・小さな明滅を除く）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 1280, 720, "light", { motion: "calm" });
  await expect(page.getByTestId("home-status")).toBeVisible();
  await page.waitForTimeout(900);
  expect(await page.evaluate(() => document.documentElement.dataset.motion)).toBe("reduce");
  const infinite = await page.evaluate(() => document.getAnimations().filter((a) => {
    const t = a.effect?.getTiming(); const el = (a.effect as KeyframeEffect | null)?.target as Element | null;
    return t?.iterations === Infinity && el?.closest(".hm") && !el.closest(".nw") && !el.closest(".cd-calm") && !el.classList.contains("cd-calm");
  }).map((a) => ((a.effect as KeyframeEffect).target as Element).className.toString()));
  expect(infinite, "控えめでは繰り返しの動きが無い（テロップ・小さな明滅を除く）").toEqual([]);
});

// 目的: 状態の帯が 1 行の細い帯（高さ ≤ 56px）で、はみ出し・文字の切れが無く、要対応を押すと要対応のカードへ移り、狭い幅では優先の低いチップから省かれること。
// 根拠: 利用者の要望（2026-12-01「要対応と生成中を 1 行に・高さ方向に細く」）。優先 LLM > ジョブ > アプリ > 電力 > 電気代 > 稼働。省いた物は下のカードに同じ値がある。
for (const [w, h] of SIZES) for (const scheme of ["light", "dark"] as const) {
  test(`状態の帯: ${w}x${h} ${scheme} は 1 行で細く、切れ・はみ出しが無い`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await open(page, w, h, scheme, { motion: "calm" });
    const band = page.getByTestId("home-status");
    const m = await band.evaluate((el) => {
      const r = el.getBoundingClientRect();
      const chips = [...el.querySelectorAll<HTMLElement>(".hm-chip")];
      const track = el.querySelector<HTMLElement>(".hm-chips")!;
      const btn = el.querySelector<HTMLElement>(".hm-hero-btn")!;
      const shown = chips.filter((c) => !c.hidden);
      const tops = [...btn.children, ...shown].map((c) => Math.round(c.getBoundingClientRect().top + c.getBoundingClientRect().height / 2));
      return { h: r.height, left: r.left, right: r.right, vw: window.innerWidth, trackOver: track.scrollWidth - track.clientWidth, bandOver: el.scrollWidth - el.clientWidth,
        rowSpread: Math.max(...tops) - Math.min(...tops), shown: shown.length, total: chips.length,
        hiddenFromBack: chips.map((c) => (c.hidden ? "T" : "F")).join("") };
    });
    expect(m.h, `高さ ${m.h}`).toBeLessThanOrEqual(56);
    expect(m.left).toBeGreaterThanOrEqual(0); expect(m.right).toBeLessThanOrEqual(m.vw);
    expect(m.trackOver, "チップが切れていない").toBeLessThanOrEqual(1);
    expect(m.bandOver).toBeLessThanOrEqual(1);
    expect(m.rowSpread, "全部が 1 行").toBeLessThanOrEqual(6);
    expect(m.shown).toBeGreaterThanOrEqual(1);
    // 省くのは後ろから（隠れた物の後ろに見える物が無い）
    expect(m.hiddenFromBack).toMatch(/^F+(T*)$/);
    if (w >= 1280) expect(m.shown, "PC は全部出る").toBe(m.total);
    if (w === 320) expect(m.shown, "320 は一部が省かれる").toBeLessThan(m.total);
    if (w >= 1280) {
      const s = await page.getByTestId("home-grid").evaluate((el) => { const x = el.closest("[data-shell-main]")!; return [x.scrollHeight, x.clientHeight]; });
      expect(s[0], `スクロールなし（${s}）`).toBeLessThanOrEqual(s[1]);
    }
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/band-${w}x${h}-${scheme}.png` });
  });
}

test("状態の帯: 要対応を押すと要対応のカードへ移る・チップの優先（LLM が最後まで残る）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, 320, 700, "light", { motion: "calm" });
  await expect(page.getByTestId("home-status-head")).toHaveText("要対応 2");
  const order = await page.getByTestId("home-status").locator(".hm-chip").evaluateAll((els) => els.map((e) => (e as HTMLElement).textContent));
  expect(order[0]).toMatch(/待機中|生成中|未ロード/);          // 先頭（最優先）は LLM の状態
  expect(await page.getByTestId("home-status").locator(".hm-chip").first().isVisible()).toBe(true);
  await page.getByTestId("home-status-btn").click();
  await page.waitForTimeout(900);
  const r = await page.getByTestId("home-attention").evaluate((el) => { const b = el.getBoundingClientRect(); return b.top < window.innerHeight && b.bottom > 0; });
  expect(r, "要対応のカードが画面に入る").toBe(true);
});
