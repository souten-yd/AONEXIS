// 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の「盤」の型が、System・Diagnostics・Models で守られていること。
//   - System: 幅 1100px〜 は計器の盤（主役は「機械の今」の 1 枚に CPU・GPU・メモリの計器。下にディスク・ネットワーク・プロセス・自己診断）。
//     それより狭い幅は前と同じ縦の並び。横にはみ出さない。
// 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。
//   値は検証用インスタンスの実物。画面写真（SHOTS_DIR を指定したときだけ）ではホスト名を架空の名に差し替える。
// 対象: file:frontend/src/features/system/SystemBoard.tsx, file:frontend/src/components/lux/Gauge.tsx, file:frontend/src/pages/System.tsx
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const SHOTS = process.env.SHOTS_DIR;
const shot = async (page: Page, name: string, fullPage = false) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.jpg`, type: "jpeg", quality: 84, fullPage }); };
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
/** 写真に機械の名前・アドレスを残さない: ホスト名と IP を架空の値（文書用のアドレス）に差し替える */
const maskHost = async (page: Page) => {
  const patch = (pattern: RegExp, fix: (body: any) => void) => page.route(pattern, async (route) => {
    try { const res = await route.fetch(); const body = await res.json(); fix(body); await route.fulfill({ response: res, json: body }); }
    catch { /* 試験の終わりに届いた応答（頁はもう閉じている） */ }
  });
  await patch(/\/api\/v1\/system\/overview/, (body) => { if (body?.host) body.host.hostname = "aonexis-box"; });
  await patch(/\/api\/v1\/system\/network/, (body) => { if (Array.isArray(body)) body.forEach((n, i) => { n.ips = n.ips?.length ? [`192.0.2.${10 + i}`] : []; }); });
};
const open = async (page: Page, path: string, w: number, h: number, theme: "light" | "dark") => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: theme });
  await page.addInitScript((t) => { try { localStorage.setItem("cd-theme", t); } catch { /* 無視 */ } }, theme);
  await page.goto(path);
};

for (const [w, h, theme] of [[1440, 900, "dark"], [1920, 1080, "light"], [2560, 1440, "dark"]] as const) {
  test(`System の盤 ${w}x${h} ${theme}: 機械の今に計器が並ぶ・はみ出さない`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await maskHost(page);
    await open(page, "/system", w, h, theme);
    const board = page.getByTestId("system-board");
    await expect(board).toBeVisible();
    await expect(page.getByTestId("system-hostname")).toHaveText("aonexis-box");
    const hero = board.getByRole("region", { name: "機械の今" });
    await expect(hero.getByRole("img", { name: /^CPU \d+%/ })).toBeVisible();
    await expect(hero.getByRole("img", { name: /^RAM \d+%/ })).toBeVisible();
    for (const title of ["ディスク", "ネットワーク", "上位プロセス（CPU）", "AONEXIS 自己診断"]) await expect(board.getByRole("heading", { name: title })).toBeVisible();
    await expect(board.locator(".sy-disks li").first()).toBeVisible();
    expect(await noOverflow(page)).toBe(true);
    if (SHOTS) await page.waitForTimeout(9000);   // 写真のときだけ: 線が育つまで待つ
    await shot(page, `system-${w}-${theme}`);
  });
}

test("System: 1100px より狭い幅は前と同じ縦の並び（盤は出ない）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await maskHost(page);
  await open(page, "/system", 390, 844, "dark");
  await expect(page.getByRole("heading", { name: "ホスト" })).toBeVisible();
  await expect(page.getByTestId("system-board")).toHaveCount(0);
  expect(await noOverflow(page)).toBe(true);
});
