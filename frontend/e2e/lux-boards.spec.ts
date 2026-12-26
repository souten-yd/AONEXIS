// 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の「盤」の型が、System・Diagnostics・Models で守られていること。
//   - System: 幅 1100px〜 は計器の盤（主役は「機械の今」の 1 枚に CPU・GPU・メモリの計器。下にディスク・ネットワーク・プロセス・自己診断）。
//     それより狭い幅は前と同じ縦の並び。横にはみ出さない。
//   - Diagnostics: 幅 1100px〜 は、自己診断の注意と異常を上に大きく出し、正常は数だけにして畳む（開けば全部読める）。
//     本体の再起動は時間の帯の印で見せる。記録の無い区画は 1 行に縮める（題は残す）。
// 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。
//   値は検証用インスタンスの実物。画面写真（SHOTS_DIR を指定したときだけ）ではホスト名を架空の名に差し替える。
// 対象: file:frontend/src/features/diagnostics/DiagnosticsBoard.tsx, file:frontend/src/pages/Diagnostics.tsx, file:frontend/src/features/system/SystemBoard.tsx, file:frontend/src/components/lux/Gauge.tsx, file:frontend/src/pages/System.tsx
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

/** 診断の要約に、注意・異常・再起動を足す（実物の要約を土台に、見た目を確かめる分だけ差し替える） */
const busyDiagnostics = (page: Page) => page.route(/\/api\/v1\/diagnostics\/summary/, async (route) => {
  try {
    const res = await route.fetch(); const body = await res.json(); const now = body.generated_at; const h = 3600;
    body.selftest.overall = "fail";
    body.selftest.checks = [
      { name: "ディスク", status: "fail", detail: "空き 3 GiB（1%）。モデルの取得と記録が止まります", seconds: 0.01 },
      { name: "常駐サービス", status: "warn", detail: "失敗: example-bridge.service", seconds: 0.02 },
      { name: "検索の速さ", status: "warn", detail: "並べ直しが時間切れ 4 回（直近 20 回）", seconds: 0.02 },
      ...body.selftest.checks.filter((c: { status: string }) => c.status === "ok"),
    ];
    body.journal.hours = 24;
    body.journal.restarts = [
      { ts: now - 22 * h, cause: "更新", details: [] }, { ts: now - 15.5 * h, cause: "手動・通常の再起動", details: [] },
      { ts: now - 9 * h, cause: "watchdog（応答なし）", details: [] }, { ts: now - 8.7 * h, cause: "更新", details: [] }, { ts: now - 2.2 * h, cause: "終了処理の詰まり", details: [] },
    ];
    body.journal.oom_kills = [{ ts: now - 9.1 * h, process: "example-worker", unit: "example.service", anon_rss_gb: 41.2, shmem_rss_gb: 0 }];
    body.loop_stalls = [{ where: "app/example/service.py:120 in refresh", count: 3, total_seconds: 7.4, max_seconds: 3.1 }];
    body.errors = [{ level: "ERROR", logger: "app.example", message: "example: 取り込みに失敗しました", count: 4, last: now - 1.5 * h, traceback: "" }];
    await route.fulfill({ response: res, json: body });
  } catch { /* 試験の終わりに届いた応答 */ }
});

test("Diagnostics の盤: 注意と異常が主役・正常は畳む・再起動は時間の帯・記録の無い区画は 1 行", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.setTimeout(120_000);
  await establishSession(page, context);
  await busyDiagnostics(page);
  await open(page, "/diagnostics", 1920, 1080, "dark");
  await expect(page.getByTestId("diagnostics-page")).toHaveAttribute("data-layout", "board");
  await expect(page.getByTestId("selftest-verdict")).toContainText("異常 1・注意 2", { timeout: 60_000 });
  // 注意と異常だけが並ぶ（異常が先）。正常は数だけで、開くと読める
  const loud = page.getByTestId("selftest-loud").getByRole("listitem");
  await expect(loud).toHaveCount(3);
  await expect(loud.first()).toContainText("ディスク");
  await expect(page.getByTestId("selftest-calm")).toHaveCount(0);
  const fold = page.getByRole("button", { name: /正常 \d+ 件/ });
  await expect(fold).toHaveAttribute("aria-expanded", "false");
  // 時間の帯: 再起動 5 回と OOM 1 回の印。異常は 2 回
  const band = page.getByTestId("restart-band");
  await expect(band.locator(".m")).toHaveCount(6);
  await expect(band.locator('.m[data-kind="bad"]')).toHaveCount(2);
  await expect(page.getByTestId("restart-summary")).toContainText("更新 2 回 · 手動など 1 回 · 異常 2 回（うち終了処理の詰まり 1 回）");
  // 記録の無い区画は 1 行（題は残る）。記録のある区画は区画として出る
  await expect(page.locator(".dg-quiet").getByRole("heading", { name: "失敗したジョブ" })).toBeVisible();
  await expect(page.locator(".lx-section").getByRole("heading", { name: "警告・エラー" })).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "diagnostics-1920-dark-busy");
  await fold.click();
  await expect(page.getByTestId("selftest-calm").getByRole("listitem").first()).toBeVisible();
});

for (const [w, h, theme] of [[1440, 900, "light"], [2560, 1440, "dark"]] as const) {
  test(`Diagnostics の盤 ${w}x${h} ${theme}: 実物の要約で開く・はみ出さない`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    test.setTimeout(120_000);
    await establishSession(page, context);
    await open(page, "/diagnostics", w, h, theme);
    await expect(page.getByRole("heading", { name: "自己診断" })).toBeVisible({ timeout: 60_000 });
    for (const title of ["本体の再起動", "OOM で強制終了", "テスト"]) await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
    await expect(page.getByTestId("restart-band")).toBeVisible();
    expect(await noOverflow(page)).toBe(true);
    await shot(page, `diagnostics-${w}-${theme}`);
  });
}
