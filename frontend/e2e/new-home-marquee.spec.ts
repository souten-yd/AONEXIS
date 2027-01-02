// 目的: 新しいホームのニュース欄の上のテロップ（共通の Marquee・home-telop）が次を守ること。
//   ① 長い見出しは流れる（WAAPI の animation が動く）  ② メトリクスの WebSocket・要約の更新があっても流れが最初に戻らない（animation を付け直さず、巻き戻らない）
//   ③ 「動きを減らす」（控えめ）では流さず省略表示（data-marquee=fit・text-overflow: ellipsis）  ④ 320px でも横にはみ出さず崩れない。
// 根拠: 旧いホーム撤去（2026-12-02）で消えた home-marquee-smooth / flags / motion-reduced の、新しいホームに当てはまる確かめ方をここへ移した。
//   API は要約とメトリクスを模擬（mockNewHome）。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome } from "./support/new-home-mock";

const TELOP = "[data-testid=home-telop]";

async function openHome(page: Page, context: Parameters<typeof establishSession>[1], width: number, motion: "calm" | "full") {
  await page.setViewportSize({ width, height: 844 });
  await establishSession(page, context);
  await page.addInitScript(() => {
    const w = window as unknown as { __anim: number };
    w.__anim = 0;
    const orig = Element.prototype.animate;
    Element.prototype.animate = function (this: Element, ...a: Parameters<Element["animate"]>) {
      if (this.hasAttribute("data-inner")) w.__anim++;
      return orig.apply(this, a);
    };
  });
  await presetNewHome(page, { motion });
  await mockNewHome(page, { longTelop: true });
  await page.goto("/");
  await expect(page.getByTestId("home-status")).toBeVisible();
  await page.mouse.move(1, 1);       // 触れている間は止める、を避ける
}

test("新しいホームのテロップ: 流れる・更新があっても最初に戻らない・巻き戻らない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.setTimeout(60_000);
  await openHome(page, context, 390, "full");
  const inner = page.locator(`${TELOP} [data-inner]`).first();
  await expect(inner).toBeVisible();
  await expect(page.locator(`${TELOP} [data-marquee=run]`).first()).toBeVisible();
  await page.waitForTimeout(1500);          // 最初の止まりが過ぎてから測る
  const animBefore = await page.evaluate(() => (window as unknown as { __anim: number }).__anim);
  // 8 秒（メトリクスは 0.7 秒ごと、要約は待機 15 秒ごと）の間、X を毎フレーム集める
  const xs = await page.evaluate(() => new Promise<number[]>((resolve) => {
    const el = document.querySelector<HTMLElement>("[data-testid=home-telop] [data-inner]")!;
    const out: number[] = [];
    const t0 = performance.now();
    const loop = (t: number) => { out.push(new DOMMatrix(getComputedStyle(el).transform).m41); if (t - t0 < 8000) requestAnimationFrame(loop); else resolve(out); };
    requestAnimationFrame(loop);
  }));
  const animAfter = await page.evaluate(() => (window as unknown as { __anim: number }).__anim);
  let moved = 0, rewinds = 0;
  for (let i = 1; i < xs.length; i++) { if (xs[i] < xs[i - 1] - 1e-6) moved++; else if (xs[i] > xs[i - 1] + 1e-6) rewinds++; }
  expect(moved, "実際に左へ流れていた").toBeGreaterThan(50);
  expect(rewinds, `走りの途中で最初へ戻った（次の項目・ループの切れ目は 1 回だけ許す）`).toBeLessThanOrEqual(1);
  expect(animAfter - animBefore, "更新のたびに animation を付け直さない").toBeLessThanOrEqual(1);
});

test("新しいホームのテロップ: 動きを減らす（控えめ）では流さず省略表示", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await openHome(page, context, 390, "calm");
  const telop = page.locator(`${TELOP} [data-testid=marquee]`);
  await expect(telop).toHaveAttribute("data-reduced", "true");
  const slide = telop.locator("[data-marquee]").first();
  await expect(slide).toHaveAttribute("data-marquee", "fit");
  expect(await slide.evaluate((el) => getComputedStyle(el).textOverflow)).toBe("ellipsis");
  await expect(page.locator(`${TELOP} [data-marquee=run]`), "流す状態にならない").toHaveCount(0);
});

test("新しいホームのテロップ: 320px で文字が切れて崩れず、横にはみ出さない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await openHome(page, context, 320, "full");
  const box = page.locator(TELOP);
  await expect(box).toBeVisible();
  const r = await page.evaluate((sel) => {
    const el = document.querySelector<HTMLElement>(sel)!;
    const card = el.closest<HTMLElement>(".hm-card, .hd-news")!;      // スマホの 1 画面では、下の行のニュースの枠
    const b = el.getBoundingClientRect(), c = card.getBoundingClientRect();
    return { inside: b.left >= c.left - 1 && b.right <= c.right + 1, h: b.height, page: document.documentElement.scrollWidth <= window.innerWidth };
  }, TELOP);
  expect(r.inside, "テロップが入れ物の幅に収まる").toBe(true);
  expect(r.h, "1 行の高さ（折り返して崩れない）").toBeLessThan(48);
  expect(r.page).toBe(true);
});
