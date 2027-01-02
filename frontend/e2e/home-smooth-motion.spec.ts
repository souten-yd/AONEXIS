// 目的: ホームの数字・輪の弧・線グラフが、値の届く間隔（約 2 秒）をかけて滑らかに動き、「動く→止まる」を繰り返さないこと。
//   2 秒ごとに大きく変わる模擬の値を流し、requestAnimationFrame ごとに 3 つの値を読む:
//   - CPU の数字（画面の文字）・GPU の輪の弧（stroke-dashoffset の実測値）・CPU の線グラフ（グループの translateX の実測値）。
//   - 止まっている時間: 同じ値が 250ms より長く続いた時間の合計 ÷ 全体 が 2 割以下。
//   - 最大の 1 コマの変化 ÷ 全体の変化の合計 が 1/10 以下（跳ばない）。
//   動き「控えめ」では数えずにその場へ置き換える（動かない）ことも確かめる。
// 根拠: 2026-12-02 利用者「画面動いてるけど、1 秒ごとにカクカクって感じ」。原因は 600ms で終わる動きが 2 秒ごとに止まること（flow.ts）。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome, snapshot } from "./support/new-home-mock";

/** 2 秒ごとに CPU・GPU が 20 と 80 を行き来する（1 回に 60 動く＝動きが止まれば誰にでも分かる）。 */
const swing = (i: number) => {
  const s = snapshot(); const hi = i % 2 === 1;
  s.cpu.percent = hi ? 80 : 20; s.gpu.utilization_percent = hi ? 80 : 20; s.memory.percent = hi ? 70 : 30;
  return s;
};

type Series = { t: number; v: number }[];
async function sample(page: Page, ms: number): Promise<{ count: Series; arc: Series; spark: Series }> {
  return page.evaluate((dur) => new Promise((resolve) => {
    const count: Series = [], arc: Series = [], spark: Series = [];
    const cnt = document.querySelector('[data-testid="home-tile-cpu"] .hm-tile-h b')!;
    const a = document.querySelector(".hm-a-gpu")!;
    const g = document.querySelector('[data-testid="home-tile-cpu"] .hm-spark g')!;
    const t0 = performance.now();
    const tick = (now: number) => {
      const t = now - t0;
      count.push({ t, v: parseFloat(cnt.textContent ?? "0") });
      arc.push({ t, v: parseFloat(getComputedStyle(a).strokeDashoffset.replace("calc(", "")) });      // 移り終わりの 1 コマだけ「calc(80px)」の形で返ることがある
      spark.push({ t, v: new DOMMatrixReadOnly(getComputedStyle(g).transform).m41 });
      if (t < dur) requestAnimationFrame(tick); else resolve({ count, arc, spark });
    };
    requestAnimationFrame(tick);
  }), ms) as Promise<{ count: Series; arc: Series; spark: Series }>;
}

/** 止まっている割合（同じ値が 250ms より長く続いた時間 ÷ 全体）と、最大の 1 コマの変化 ÷ 全体の変化。 */
function judge(s: Series, eps: number) {
  let stalled = 0, runStart = 0, total = 0, max = 0;
  for (let i = 1; i < s.length; i++) {
    const d = Math.abs(s[i].v - s[i - 1].v);
    total += d; max = Math.max(max, d);
    if (d > eps) { if (s[i - 1].t - runStart > 250) stalled += s[i - 1].t - runStart; runStart = s[i].t; }
  }
  if (s[s.length - 1].t - runStart > 250) stalled += s[s.length - 1].t - runStart;
  return { stalledRatio: stalled / (s[s.length - 1].t - s[0].t), maxStep: total ? max / total : 0, total };
}

const open = async (page: Page, motion: "full" | "calm") => {
  await page.setViewportSize({ width: 390, height: 844 });
  await presetNewHome(page, { motion, celebrate: false, expert: true });      // 計器のカードは、エキスパート（か、この機械を開いた時）に出る
  await mockNewHome(page, {}, { everyMs: 2000, make: swing });
  await page.goto("/");
  await expect(page.getByTestId("home-system")).toBeVisible();
  await page.getByTestId("home-tile-cpu").scrollIntoViewIfNeeded();      // 計器は盤の下。見えていないカードは動きを止めるので、画面に入れてから測る
  await page.getByTestId("home-gpu").evaluate((el) => el.scrollIntoView({ block: "nearest" }));
  await page.waitForTimeout(7000);          // 入り切る・間隔の測りが落ち着く（届いた回数 3 回以上）
};

test("ホームの動き: 数字・輪の弧・線グラフが止まらず跳ばない（2 秒ごとの値）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.setTimeout(60_000);
  await establishSession(page, context);
  await open(page, "full");
  const r = await sample(page, 12_000);
  // 線グラフは新しい値が来るたびに、進んだ時間のぶん（15 分の線なら 2 秒 = 横の 0.22%）だけ translateX が戻る。同時に線の形も同じだけ左へ寄るので見た目は連続。
  // 見た目の位置は「戻り（増えた分）を除いた、左へ動いた量の累計」で測る。
  let pos = 0;
  r.spark = r.spark.map((x, i) => { if (i) pos += Math.max(0, r.spark[i - 1].v - x.v); return { t: x.t, v: pos }; });
  const out = { count: judge(r.count, 0.5), arc: judge(r.arc, 0.05), spark: judge(r.spark, 0.0005) };
  console.log("SMOOTH", JSON.stringify(out));
  for (const k of ["count", "arc", "spark"] as const) {
    expect(out[k].total, `${k} が動いている`).toBeGreaterThan(0);
    expect(out[k].stalledRatio, `${k} の止まっている割合`).toBeLessThanOrEqual(0.2);
    expect(out[k].maxStep, `${k} の最大の 1 コマの変化 ÷ 全体`).toBeLessThanOrEqual(0.1);
  }
});

test("ホームの動き: 控えめでは数えず流さず、その場へ置く", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.setTimeout(60_000);
  await establishSession(page, context);
  await open(page, "calm");
  const r = await sample(page, 6000);
  // 数字は 1 コマで 60 動く（途中の値が出ない）。流れる線は動かない。
  const counts = new Set(r.count.map((x) => x.v));
  expect([...counts].every((v) => v === 20 || v === 80 || v === 23)).toBe(true);
  expect(Math.max(...r.spark.map((x) => Math.abs(x.v)))).toBe(0);
});
