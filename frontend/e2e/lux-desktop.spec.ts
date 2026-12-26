// 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の型が守られていること。
//   - 殻: 中身は 1 枚の舞台（角のある板）に載り、サイドバーのまとまりは畳めて（端末に覚える・いまいる所の行は残る）、畳んだ姿でも行き先の名前が読める。機械の脈が出る。
//   - Home（盤）: 主役は「機械の今」の 1 枚（GPU とシステムが横に並ぶ）。要対応が無ければ「次の一手」が出て、あれば要対応へ列を譲る。
//     1440×900・1920×1080・2560×1440 でスクロールなし・カードの中の切れなし・横にはみ出さない。携帯では包みが消えて前と同じ並び（次の一手・目盛りは出ない）。
//   - Knowledge（一覧＋詳細）: 幅 1360px〜 の「資料」は左に一覧・右に詳細。選んでいないときは右に「書庫の今」（空のままにしない）。
//     選ぶと一覧を残したまま右に資料が開き、行に印が付き、Esc で閉じる。「探す」は中央に探す列・脇に書庫の今。1280px では前のまま（1 列）。
//   - 携帯（390px）では色の土台が変わらない（zinc の染め直しは 768px〜 だけ）。
// 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。
//   API は Home だけ模擬（要約とメトリクス）。Knowledge は検証用インスタンスの見本データ。
//   画面写真: SHOTS_DIR を指定すると、そこへ撮る（コミットしない）。
// 対象: file:frontend/src/styles/lux.css, file:frontend/src/layouts/AppLayout.tsx, feature:home, feature:knowledge
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome } from "./support/new-home-mock";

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
  await mockNewHome(page, summary);
  await page.goto("/");
  await expect(page.getByTestId("home-status")).toBeVisible();
  await page.waitForTimeout(700);
};

for (const [w, h] of [[1440, 900], [1920, 1080], [2560, 1440]] as const) for (const theme of ["dark", "light"] as const) {
  test(`Home の盤 ${w}x${h} ${theme}: 機械の今が 1 枚・次の一手・スクロールなし`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openHome(page, w, h, theme, { attention: [] });
    const rect = (id: string) => page.getByTestId(id).evaluate((el) => { const r = el.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom }; });
    const [deck, gpu, sys] = [await rect("home-deck"), await rect("home-gpu"), await rect("home-system")];
    expect(Math.abs(gpu.t - sys.t), "GPU とシステムが横に並ぶ").toBeLessThanOrEqual(1);
    expect(gpu.l).toBeGreaterThanOrEqual(deck.l); expect(sys.r).toBeLessThanOrEqual(deck.r + 1); expect(sys.l).toBeGreaterThanOrEqual(gpu.r - 1);
    await expect(page.getByTestId("home-next")).toBeVisible();
    await expect(page.getByTestId("home-next").getByRole("link").first()).toBeVisible();
    await expect(page.getByTestId("home-attention")).toBeHidden();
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

test("Home の盤: 要対応があるときは、次の一手の列を要対応へ譲る（エキスパート入でも切れない）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await openHome(page, 1920, 1080, "dark", {}, true);
  await expect(page.getByTestId("home-attention")).toBeVisible();
  await expect(page.getByTestId("home-next")).toBeHidden();
  expect(await clipped(page)).toEqual([]);
  await shot(page, "home-1920-dark-attention-expert");
});

test("Home: 携帯では包みが消え、次の一手・目盛りは出ない。色の土台は前のまま", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await openHome(page, 390, 844, "dark", { attention: [] });
  await expect(page.getByTestId("home-next")).toBeHidden();
  expect(await page.getByTestId("home-deck").evaluate((el) => getComputedStyle(el).display)).toBe("contents");
  expect(await page.locator(".hm-tick").evaluate((el) => getComputedStyle(el).display)).toBe("none");
  // zinc の染め直しは 768px〜 だけ（携帯は Tailwind の値のまま）
  expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe(await page.evaluate(() => {
    const probe = document.createElement("div"); probe.style.backgroundColor = "oklch(0.141 0.005 285.823)"; document.body.append(probe);
    const value = getComputedStyle(probe).backgroundColor; probe.remove(); return value;
  }));
  await shot(page, "home-390-dark");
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
  await expect(page.getByTestId("knowledge-detail").getByRole("button", { name: /一覧|戻る/ }).first()).toBeVisible();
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
