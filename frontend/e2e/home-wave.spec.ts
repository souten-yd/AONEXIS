// 目的: ホームの CPU・RAM の線が、時間どおりに左へ進むこと。値が届くたびに山が伸び縮みしたり、横へ跳んだりしないこと。
// 根拠: 2026-12-26 利用者「ホームの波形のリソース波形がおかしい」。届いた点を頭から数えて 60 等分していたので、値が 1 つ届くたびに
//   全部の区切りがずれ、同じ山の高さが 46→32→59 と変わり、線は 1 点ぶん右へ戻っては流れていた（本当に進むのは約 1/7 点）。
// 対象: feature:system, file:frontend/src/features/home/useMetricSeries.ts, file:frontend/src/features/home/Spark.tsx
// 評価: 15 分の履歴（鋭い山が 5 つ）のあとへ 2 秒ごとに値を足し、線の点を届くたびに読む。
//   - 終わった区切りの高さは、横へずれても変わらない。
//   - 横へずれた量は、進んだ時間（÷ 15 分）と一致する。
//   - 本体を起動し直した直後（生の値が少ない）でも、1 分平均が左の側を埋める。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome, snapshot } from "./support/new-home-mock";

const MINUTE = 60_000, WINDOW = 15 * MINUTE;
const cpuAt = (t: number) => 8 + (Math.floor(t / 2000) % 97 < 6 ? 60 : 0) + (Math.floor(t / 2000) % 5);
const sample = (t: number) => ({ timestamp: new Date(t).toISOString(), cpu_percent: cpuAt(t), memory_percent: 60, gpu_percent: 0, vram_percent: 0, net_rx_bps: 0, net_tx_bps: 0 });

async function open(page: Page, samples: (now: number) => ReturnType<typeof sample>[], stepMs = 2000) {
  await page.setViewportSize({ width: 390, height: 844 });
  await presetNewHome(page, { motion: "calm", celebrate: false, expert: true });      // 線の計器は、エキスパート（か、この機械を開いた時）に出る
  let t = 0;      // 届くのは速く（250ms ごと）、値の時刻は 2 秒ずつ進める
  await mockNewHome(page, {}, { everyMs: 250, make: () => { t += stepMs; const s = snapshot(); s.timestamp = new Date(t).toISOString(); s.cpu.percent = cpuAt(t); s.memory.percent = 60; return s; } });
  await page.route("**/api/v1/system/metrics/history**", (route) => { const now = Math.floor(Date.now() / 2000) * 2000; t ||= now; return route.fulfill({ json: { resolution: "raw", samples: samples(now) } }); });
  t = Math.floor(Date.now() / 2000) * 2000;
  await page.goto("/");
  await expect(page.getByTestId("home-system")).toBeVisible();
}

/** 線が変わるたびの点の並び（同じ形は 1 回） */
const shapes = (page: Page, ms: number) => page.evaluate((dur) => new Promise<[number, number][][]>((resolve) => {
  const line = document.querySelector('[data-testid="home-tile-cpu"] .hm-spark .line')!;
  const out: [number, number][][] = [];
  const read = () => out.push([...(line.getAttribute("d") ?? "").matchAll(/[ML]([-\d.]+) ([-\d.]+)/g)].map((m) => [Number(m[1]), Number(m[2])]));
  read();
  const watch = new MutationObserver(read);
  watch.observe(line, { attributes: true, attributeFilter: ["d"] });
  setTimeout(() => { watch.disconnect(); resolve(out); }, dur);
}), ms);

test("ホームの線: 山は形を変えず、進んだ時間のぶんだけ左へ動く", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.setTimeout(60_000);
  await establishSession(page, context);
  await open(page, (now) => Array.from({ length: 450 }, (_, i) => sample(now - (450 - i) * 2000)));
  await page.waitForTimeout(2000);
  const all = await shapes(page, 6000);
  expect(all.length).toBeGreaterThan(12);
  let moved = 0;
  for (let i = 1; i < all.length; i++) {
    const [a, b] = [all[i - 1], all[i]];
    // 右の端は溜めている途中、その隣は終わったばかり。それより左の点を、右から数えて突き合わせる（区切りが 1 つ進んだら 1 つずらす）
    const grew = Math.abs(b[b.length - 2][0] - a[a.length - 2][0] + (2000 / WINDOW) * 100) > 0.05 ? 1 : 0;
    for (let k = 3; k <= 50; k++) {
      const [p, q] = [a[a.length - k], b[b.length - k - grew]];
      expect(q[1], `${i} 回目・右から ${k} 点目の高さ`).toBeCloseTo(p[1], 1);
      expect(p[0] - q[0], `${i} 回目・右から ${k} 点目のずれ`).toBeCloseTo((2000 / WINDOW) * 100, 1);
    }
    moved += all[i - 1][5][0] !== all[i][5][0] ? 1 : 0;
  }
  expect(moved).toBeGreaterThan(8);
  expect(Math.max(...all[0].map(([x]) => x))).toBe(100);
  expect(Math.min(...all[0].map(([x]) => x))).toBeLessThan(2);
  await page.getByTestId("home-tile-cpu").screenshot({ path: test.info().outputPath("home-wave.png") });
});

test("ホームの線: 起動し直した直後も、1 分平均が左の側を埋める", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, (now) => [
    ...Array.from({ length: 13 }, (_, i) => sample(now - (15 - i) * MINUTE)),
    ...Array.from({ length: 30 }, (_, i) => sample(now - (30 - i) * 2000)),
  ]);
  await page.waitForTimeout(1500);
  const last = (await shapes(page, 1000)).pop()!;
  expect(last[0][0]).toBeLessThan(8);
  const right = last.filter(([x]) => x > 93);
  expect(right.length).toBeGreaterThanOrEqual(4);      // 生の値がある最後の 1 分は、1 分ぶんの幅に収まる（全体へ引き伸ばさない）
  const middle = last.filter(([x]) => x > 10 && x < 90).length;
  expect(middle).toBeGreaterThan(8);
  expect(middle).toBeLessThan(16);      // 1 分ごとの点が 1 分の間隔で並ぶ（生の値に押されて詰まらない）
});

test("ホームの流れ: 開いた直後から、4 つの線が左の端まで埋まる", async ({ page, context }) => {
  // 根拠: 2026-12-26 の目視。横の位置を時刻で決めたら、開いてから 4 分のあいだ、線が右の端の数点だけになった
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await open(page, (now) => Array.from({ length: 150 }, (_, i) => ({ ...sample(now - (150 - i) * 2000), gpu_percent: 30, net_rx_bps: 1000, disk_bps: 500, power_watts: 90 })));
  await page.setViewportSize({ width: 1920, height: 1080 });
  const lines = page.getByTestId("home-flow").locator(".hm-spark .line");
  await expect(lines).toHaveCount(4);
  const xs = () => lines.evaluateAll((els) => els.map((el) => [...(el.getAttribute("d") ?? "").matchAll(/[ML]([-\d.]+) /g)].map((m) => Number(m[1]))));
  await expect.poll(async () => Math.max(...(await xs()).map((x) => x[0] ?? 100))).toBeLessThan(3);
  for (const x of await xs()) {
    expect(x[x.length - 1]).toBe(100);
    expect(x.length).toBeGreaterThan(80);
    expect(Math.max(...x.slice(1).map((v, i) => v - x[i])), "途中に穴が無い").toBeLessThan(5);
  }
});
