// 目的: 機能と拡張の RustXNG の行で、検索の窓口と「検索サイトの結果の画面も読む」（既定は切）を変えられること。
//       未導入なら設定を出さず「導入」だけを出すこと。規約の注意と、切のときに見つからないことの説明が出ること。
//       固定している版が入っていれば「更新」を出さないこと。320px・1280px とも横にはみ出さない。
// 根拠: 2026-12-25 利用者「画面を読む機能を設定できるようにし、規定OfFとしておいて」。結果の画面の自動取得を規約で禁じているサイトがある（docs/research-rustxng.md）。
//       API は page.route で模擬する（GitHub から何も取得しない。本物の API は backend/tests/test_rustxng.py）。
// 対象: feature:features-registry, api:PUT /api/v1/features/rustxng/settings
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const feature = { id: "rustxng", name: "RustXNG（Web 検索エンジン）", kind: "managed-script", category: "search", route_gated: false, requires: "", requires_installed: true,
  available: true, preview: false, requested_enabled: true, installed: true, enabled: true, managed: true, health: "healthy", version: "1.4.1", pinned: "1.4.1", error: "", executable: "",
  summary: "SearXNG の代わりに選べる軽い検索エンジン。", rustxng: { window: "searxng", read_pages: false } };

async function mock(page: Page, state: typeof feature, reply?: { status: number; json: object }) {
  const sent: Record<string, unknown>[] = [];
  await page.route(/\/api\/v1\/features$/, (route) => route.fulfill({ json: [state] }));
  await page.route(/\/api\/v1\/features\/auto-update$/, (route) => route.fulfill({ json: { enabled: false, time: "04:00", last: {}, running: false } }));
  await page.route(/\/api\/v1\/features\/rustxng\/settings$/, (route) => {
    const patch = route.request().postDataJSON() as Record<string, unknown>;
    sent.push(patch);
    Object.assign(state.rustxng, patch);
    return route.fulfill(reply ?? { json: state.rustxng });
  });
  return sent;
}

for (const width of [320, 1280]) {
  test(`機能と拡張: RustXNG の窓口と、画面を読む設定（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const sent = await mock(page, structuredClone(feature));
    await page.goto("/settings/features?kind=search");
    const card = page.locator("#feature-rustxng");
    const panel = card.getByTestId("rustxng-settings");
    const pages = panel.getByLabel("検索サイトの結果の画面も読む");
    await expect(pages).not.toBeChecked();
    await expect(panel.getByRole("button", { name: "SearXNG（既定）" })).toHaveAttribute("aria-pressed", "true");
    await expect(panel).toContainText("日本語の問いで見つかるのは、ほぼ Wikipedia だけです");
    await expect(panel).toContainText("規約で禁じている、または許可の要るサイト");
    await expect(panel.getByRole("link", { name: "Yahoo! JAPAN" })).toHaveAttribute("href", /support\.yahoo-net\.jp/);
    await card.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/settings-rustxng-${width}.png` });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    expect(sent).toEqual([]);                       // 開いただけでは何も変えない
    await pages.click();
    await expect(pages).toBeChecked();
    await panel.getByRole("button", { name: "RustXNG", exact: true }).click();
    await expect(panel.getByRole("button", { name: "RustXNG", exact: true })).toHaveAttribute("aria-pressed", "true");
    expect(sent).toEqual([{ read_pages: true }, { window: "rustxng" }]);
    await card.getByText("詳細と操作").click();
    await expect(card).toContainText("版は 1.4.1 に固定し");
    await expect(card.getByRole("button", { name: "更新", exact: true })).toHaveCount(0);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.waitForTimeout(500);                 // 色の移り変わりが終わってから撮る
    await page.screenshot({ path: `test-results/settings-rustxng-${width}-on.png` });
  });
}

test("機能と拡張: 未導入の RustXNG は導入だけを出し、反映の失敗は理由を出す", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  const missing = { ...structuredClone(feature), installed: false, enabled: false, managed: false, version: "" };
  await mock(page, missing);
  await page.goto("/settings/features?kind=search");
  const card = page.locator("#feature-rustxng");
  await expect(card.getByRole("button", { name: "導入", exact: true })).toBeEnabled();
  await expect(card.getByTestId("rustxng-settings")).toHaveCount(0);

  await page.unrouteAll();
  await mock(page, structuredClone(feature), { status: 422, json: { detail: "設定は保存しましたが、RustXNG に反映できませんでした（停止に失敗）" } });
  await page.reload();
  await card.getByLabel("検索サイトの結果の画面も読む").click();
  await expect(page.getByText("RustXNG に反映できませんでした")).toBeVisible();
});
