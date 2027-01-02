// 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の型が守られていること。
//   - 殻: 中身は 1 枚の舞台（角のある板）に載り、サイドバーのまとまりは畳めて（端末に覚える・いまいる所の行は残る）、畳んだ姿でも行き先の名前が読める。機械の脈が出る。
//   - Home（盤・docs/design-home-three-machines.md）: 主役は機械と作業の枝の 1 枚。その上にひとこと、下に帯（AI・常駐・ニュース、1600px〜 は線も）。
//     1440×900・1920×1080・2560×1440 でスクロールなし・横にはみ出さない。エキスパートでは計器が盤の下に並び、カードの中は切れない。携帯では次の一手を出さない。
//   - Knowledge（一覧＋詳細）: 幅 1360px〜 の「資料」は左に一覧・右に詳細。選んでいないときは右に「書庫の今」（空のままにしない）。
//     選ぶと一覧を残したまま右に資料が開き、行に印が付き、Esc で閉じる。「探す」は中央に探す列・脇に書庫の今。1280px では前のまま（1 列）。
//   - 携帯（390px）では色の土台が変わらない（zinc の染め直しは 768px〜 だけ）。
// 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。
//   API は Home だけ模擬（要約とメトリクス）。Knowledge は検証用インスタンスの見本データ。
//   画面写真: SHOTS_DIR を指定すると、そこへ撮る（コミットしない）。
// 対象: file:frontend/src/styles/lux.css, file:frontend/src/layouts/AppLayout.tsx, feature:home, feature:knowledge
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome, snapshot } from "./support/new-home-mock";

const SHOTS = process.env.SHOTS_DIR;
const shot = async (page: Page, name: string) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.jpg`, type: "jpeg", quality: 84 }); };
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
const clipped = (page: Page) => page.evaluate(() => {
  const out: string[] = [];
  for (const card of document.querySelectorAll<HTMLElement>(".hm-card")) {
    const box = card.getBoundingClientRect();
    if (box.width === 0) continue;
    if (card.scrollHeight > card.clientHeight + 1 || card.scrollWidth > card.clientWidth + 1) out.push(`${card.dataset.testid}: scroll ${card.scrollWidth}x${card.scrollHeight} > ${card.clientWidth}x${card.clientHeight}`);
  }
  return out;
});
const openHome = async (page: Page, w: number, h: number, theme: "light" | "dark", summary = {}, expert = false) => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: theme });
  await presetNewHome(page, { theme, motion: "calm", expert });
  // 計器が動いて見えるよう、点ごとに少しずつ違う値を送る（乱数は使わない。同じ絵になる）
  const wave = (i: number, a: number, b: number) => (Math.sin(i * a) + Math.sin(i * b + 1)) / 2;
  await mockNewHome(page, summary, { everyMs: 50, make: (i) => { const s = snapshot();
    s.gpu.utilization_percent = Math.round(62 + 26 * wave(i, 0.31, 0.11)); s.power.output_power_w = Math.round(300 + 60 * wave(i, 0.27, 0.09));
    s.io.net_rx_bps = 1.2e6 * (1.2 + wave(i, 0.4, 0.17)); s.io.disk_write_bps = 8e6 * Math.max(0, wave(i, 0.22, 0.6)); s.io.disk_read_bps = 3e6 * Math.max(0, wave(i, 0.5, 0.13));
    s.cpu.per_cpu = Array.from({ length: 16 }, (_, c) => Math.round(30 + 28 * wave(i + c * 7, 0.33, 0.21))); return s; } });
  await page.goto("/");
  await expect(page.getByTestId("home-status")).toBeVisible();
  await page.waitForTimeout(1600);
};

for (const [w, h] of [[1440, 900], [1920, 1080], [2560, 1440]] as const) for (const theme of ["dark", "light"] as const) {
  test(`Home の盤 ${w}x${h} ${theme}: ひとこと・盤・帯が 1 枚に収まり、スクロールなし`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openHome(page, w, h, theme, { attention: [], board: "busy" });
    const rect = (id: string) => page.getByTestId(id).evaluate((el) => { const r = el.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom }; });
    const [lead, board, strip] = [await rect("home-status"), await rect("home-board"), await rect("home-strip")];
    expect(lead.b, "ひとこと → 盤 → 帯の順").toBeLessThanOrEqual(board.t + 1); expect(board.b).toBeLessThanOrEqual(strip.t + 1);
    expect(strip.b, "帯まで画面に入る").toBeLessThanOrEqual(h);
    expect(board.b - board.t, "盤が主役（高さの半分より大きい）").toBeGreaterThan(h * 0.5);
    expect(Math.abs(board.l - lead.l)).toBeLessThanOrEqual(1); expect(Math.abs(board.r - strip.r)).toBeLessThanOrEqual(1);
    if (w >= 1600) await expect(page.getByTestId("home-lines")).toBeVisible(); else await expect(page.getByTestId("home-lines")).toBeHidden();      // 広い画面は、帯にこの機械の通信・ディスク・電力も出る
    await expect(page.getByTestId("home-attention")).toHaveCount(0);
    const s = await page.getByTestId("home-grid").evaluate((el) => { const m = el.closest("[data-shell-main]")!; return [m.scrollHeight, m.clientHeight]; });
    expect(s[0], `スクロールなし（${s}）`).toBeLessThanOrEqual(s[1]);
    expect(await clipped(page)).toEqual([]);
    expect(await noOverflow(page)).toBe(true);
    // 舞台: 中身は角のある 1 枚の板（殻より内側）
    const stage = await page.locator(".lx-stage").evaluate((el) => ({ r: getComputedStyle(el).borderTopLeftRadius, right: innerWidth - el.getBoundingClientRect().right }));
    expect(stage.r).toBe("14px"); expect(stage.right).toBe(8);
    await shot(page, `home-${w}-${theme}`);
  });
}

test("Home の盤: エキスパートでは、要対応の一覧が盤の上・計器が盤の下に出る（GPU とシステムが横に並び、切れない）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await openHome(page, 1920, 1080, "dark", { board: "busy" }, true);
  await expect(page.getByTestId("home-attention")).toBeVisible();
  const top = (id: string) => page.getByTestId(id).evaluate((el) => el.getBoundingClientRect().top);
  expect(await top("home-attention")).toBeLessThan(await top("home-board"));
  expect(await top("home-gpu")).toBeGreaterThan(await top("home-board"));
  expect(Math.abs(await top("home-gpu") - await top("home-system")), "GPU とシステムが横に並ぶ").toBeLessThanOrEqual(1);
  await expect(page.getByTestId("home-next").getByRole("link").first()).toBeVisible();
  expect(await clipped(page)).toEqual([]);
  await shot(page, "home-1920-dark-attention-expert");
});

test("Home: 携帯では次の一手・目盛りは出ない。色の土台は前のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await openHome(page, 390, 844, "dark", { attention: [] });
  await expect(page.getByTestId("home-next")).toHaveCount(0);
  await page.getByTestId("home-machine-local").click();                  // この機械を開くと、輪の計器が出る（目盛りは出さない）
  await expect(page.getByTestId("home-gpu")).toBeVisible();
  expect(await page.locator(".hm-tick").evaluateAll((els) => els.filter((el) => getComputedStyle(el).display !== "none").length)).toBe(0);
  // zinc の染め直しは 768px〜 だけ（携帯は Tailwind の値のまま）
  expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe(await page.evaluate(() => {
    const probe = document.createElement("div"); probe.style.backgroundColor = "oklch(0.141 0.005 285.823)"; document.body.append(probe);
    const value = getComputedStyle(probe).backgroundColor; probe.remove(); return value;
  }));
  await shot(page, "home-390-dark");
});

test("Home の流れ: 電力を読めない機械では「メモリ」、読める機械では「電力」（1 回読めないだけでは替えない）", async ({ page, context }) => {
  // 2026-12-26: Mac では電力を読めず、「電力 — W」と平らな線が残っていた
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  const flow = page.getByTestId("home-flow");
  const without = () => { const s = snapshot(); return { ...s, power: { ...s.power, available: false, output_power_w: null, total_watts_estimated: null } } as unknown as ReturnType<typeof snapshot>; };
  for (const [name, make, shown, hidden] of [["読めない", without, "メモリ", "電力"], ["途中で 1 回だけ読めない", (i: number) => (i === 2 ? without() : snapshot()), "電力", "メモリ"]] as const) {
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.setViewportSize({ width: 1920, height: 1080 });
    await presetNewHome(page, { theme: "dark", motion: "calm", celebrate: false, expert: true });      // 流れの区画はエキスパートで出る
    await mockNewHome(page, { attention: [] }, { everyMs: 500, make });
    // 開く前の分も同じ機械の物にする（試験を流す PC の実測を混ぜない）
    await page.route("**/api/v1/system/metrics/history**", (route) => route.fulfill({ json: { resolution: "raw", samples: Array.from({ length: 60 }, (_, i) => ({ timestamp: new Date(Date.now() - (62 - i) * 2000).toISOString(), cpu_percent: 5, memory_percent: 40, gpu_percent: 3, vram_percent: 0, net_rx_bps: 0, net_tx_bps: 0, disk_bps: 0, power_watts: shown === "電力" ? 90 : null })) } }));
    await page.goto("/");
    await page.waitForTimeout(3000);
    await expect(flow.locator("svg.hm-spark"), name).toHaveCount(4);
    await expect(flow.getByText(shown, { exact: true }), name).toBeVisible();
    await expect(flow.getByText(hidden, { exact: true }), name).toHaveCount(0);
    if (shown === "メモリ") await expect(flow).toContainText("52 / 128 GB");
    expect(await noOverflow(page)).toBe(true);
  }
});

test("Ctrl+K: 選んだ行の印が行から行へ動き、Esc で閉じる（PC）。広い Home には流れの区画が出る", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await openHome(page, 1920, 1080, "dark", { attention: [] }, true);
  // 流れ（エキスパート）: 4 本の線（GPU・電力・通信・ディスク）。新しい取得は無く、メトリクスの点から描く
  await expect(page.getByTestId("home-flow").getByRole("img")).toHaveCount(4);
  await page.keyboard.press("Control+k");
  const input = page.getByRole("textbox", { name: "コマンド検索" });
  await expect(input).toBeFocused();
  const glide = page.locator(".lx-pal-glide");
  await expect(glide).toBeVisible();
  const top = async () => (await glide.boundingBox())!.y;
  const first = await top();
  await page.keyboard.press("ArrowDown");
  await expect.poll(top).toBeGreaterThan(first + 30);
  await expect(page.getByRole("option").nth(1)).toHaveAttribute("aria-selected", "true");
  const row = (await page.getByRole("option").nth(1).boundingBox())!;
  await expect.poll(async () => Math.abs((await top()) - row.y)).toBeLessThanOrEqual(1);   // 印は選んだ行にぴったり重なる
  await shot(page, "palette-1920-dark");
  await page.keyboard.press("Escape");
  await expect(input).toBeHidden();
});

test("殻: まとまりを畳める（端末に覚える・いまいる所は残る）・畳んだ姿でも名前が読める・機械の脈", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/logs");
  const rail = page.locator("[data-shell-sidebar]");
  await expect(rail.getByRole("link", { name: "Settings" })).toBeVisible();
  await expect(rail.locator("[data-rail-pulse]")).toHaveAttribute("aria-label", /機械の今/);
  const group = rail.getByRole("group", { name: "管理" });
  await group.getByRole("button", { name: "管理" }).click();
  await expect(group.getByRole("link", { name: "Settings" })).toHaveCount(0);
  await expect(group.getByRole("link", { name: "Logs" }), "いまいる所の行は残る").toBeVisible();
  await page.reload();
  await expect(rail.getByRole("group", { name: "管理" }).getByRole("button", { name: "管理" })).toHaveAttribute("aria-expanded", "false");
  await rail.getByRole("group", { name: "管理" }).getByRole("button", { name: "管理" }).click();
  await expect(rail.getByRole("link", { name: "Settings" })).toBeVisible();
  await shot(page, "shell-1440-open");
  // 畳んだ姿
  await rail.getByRole("button", { name: "サイドバーを閉じる" }).click();
  await expect(rail).toHaveAttribute("data-collapsed", "true");
  await expect.poll(() => rail.evaluate((el) => Math.round(el.getBoundingClientRect().width))).toBe(64);
  await expect(rail.getByRole("link", { name: "Settings" })).toBeVisible();
  await expect(rail.getByRole("link", { name: "Logs" })).toHaveAttribute("aria-current", "page");
  await shot(page, "shell-1440-collapsed");
  await rail.getByRole("button", { name: "サイドバーを開く" }).click();
});

test("Knowledge: 1360px〜 は一覧＋詳細（選ばないときは書庫の今・選ぶと右に開く・Esc で閉じる）。探すは脇に書庫の今", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto("/knowledge?tab=collections");
  await expect(page.getByTestId("knowledge-page")).toHaveAttribute("data-layout", "split");
  const list = page.getByTestId("library-list");
  await expect(list.getByRole("button").first()).toBeVisible();
  const overview = page.getByTestId("knowledge-detail").getByTestId("knowledge-overview");
  await expect(overview).toBeVisible();
  await expect(overview.getByText("守る資料")).toBeVisible();       // 守りの決まりは、まとめにも出す
  await shot(page, "knowledge-1920-split-overview");
  await list.getByRole("button").first().click();
  await expect(page).toHaveURL(/doc=/);
  await expect(list.getByRole("button").first(), "一覧は残り、選んだ行に印").toHaveAttribute("aria-current", "true");
  await expect(overview).toHaveCount(0);
  await expect(page.getByTestId("knowledge-detail").getByRole("button", { name: "閉じる", exact: true })).toBeVisible();   // 2 列のときは「一覧へ」でなく「閉じる」
  expect(await noOverflow(page)).toBe(true);
  await page.waitForTimeout(600);
  await shot(page, "knowledge-1920-split-doc");
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/doc=/);
  await expect(overview).toBeVisible();
  // 探す: 中央に探す列・脇に書庫の今（件数の入口は脇へ移る）
  await page.goto("/knowledge");
  await expect(page.getByTestId("knowledge-page")).toHaveAttribute("data-layout", "desk");
  await expect(page.getByRole("complementary", { name: "書庫の今" }).getByTestId("knowledge-overview")).toBeVisible();
  await expect(page.getByRole("searchbox", { name: "資料・ニュースを探す" })).toBeVisible();
  await shot(page, "knowledge-1920-find");
  // 1280px は前のまま（1 列。選ぶと一覧が詳細に替わる）
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/knowledge?tab=collections");
  await expect(page.getByTestId("knowledge-page")).toHaveAttribute("data-layout", "column");
  await expect(page.getByTestId("knowledge-overview")).toHaveCount(0);
});
