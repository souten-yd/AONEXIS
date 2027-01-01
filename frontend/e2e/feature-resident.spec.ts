// 目的: 止まっては困る常駐（非公開の目録の印 keep_running）を持つ拡張機能の「無効化」が、1 回押しただけでは止めず、
//       確かめの窓（「無効にすると、この常駐も止まります」）を出すこと。「機能」の面・「拡張機能」の面・Add-on 自身の画面の
//       どこから押しても同じ窓が出ること。印の無い物は、今までどおりすぐ無効になること。
//       「切なのに動いている」「起動を繰り返している」が、畳まない所に要対応として出て、その場から止められること。
//       「止まっている」は「起動を繰り返している」と言わず「起動して復旧」と「無効化」が出ること、「ログイン時の起動に無い」にも
//       「起動して復旧」が出ること（案内の文と、出ているボタンが一致する）。登録の状態を読めないときは「有効か無効かを読めません」、
//       無効のまま入れた版は「まだ動かして確かめていません」と出ること。
// 根拠: 2027-01-01 別の組と使う側の開発者の評価。無効化 1 回で常駐まで止まる・起動に失敗し続ける物を画面から止められない
//       （「無効化」が利用中のときだけ出ていた）・無効なのに動いたままの物が黙って残る、の 3 点。
// 評価: API は模擬する（本物の常駐は動かさない）。窓の言葉・取り消しでは何も送らないこと・確かめた後にだけ送ることを見る。
//       320px と 1280px、明・暗の写しを残し、横にはみ出さないことも見る。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const base = {
  summary: "見本の常駐", kind: "release-bundle", category: "addon", route_gated: true, parent: "", requires: "", preview: false,
  requires_installed: true, available: true, installed: true, managed: true, enabled: true, requested_enabled: true, version: "1.2.3",
  health: "healthy", error: "", executable: "", pinned: "",
};
const service = { running: true, autostart: true, alert: "", running_version: "", selected_version: "1.2.3" };
const kept = { ...base, id: "sample-resident", name: "Sample Resident", keep_running: true, addon_id: "sample-resident-addon", service };
const plain = { ...base, id: "sample-plain", name: "Sample Plain" };

async function posts(page: Page, pattern: RegExp): Promise<string[]> {
  const seen: string[] = [];
  await page.route(pattern, (route) => {
    seen.push(new URL(route.request().url()).pathname);
    return route.fulfill({ json: {} });
  });
  return seen;
}

for (const width of [320, 1280]) {
  test(`turning off a resident asks first, a plain one does not (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    await page.route(/\/api\/v1\/features$/, (route) => route.fulfill({ json: [kept, plain] }));
    const sent = await posts(page, /\/api\/v1\/features\/[^/]+\/disable$/);
    await page.goto("/settings/features");
    const row = page.locator("#feature-sample-resident");
    await row.getByText("詳細と操作").click();
    await row.getByRole("button", { name: "無効化" }).click();
    const dialog = page.getByRole("alertdialog").or(page.getByRole("dialog")).filter({ hasText: "この常駐も止まります" });
    await expect(dialog).toContainText("Sample Resident を無効にしますか？");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await page.screenshot({ path: `test-results/feature-resident-confirm-${width}-${colorScheme}.png` });
    }
    await dialog.getByRole("button", { name: "キャンセル" }).click();
    await expect(dialog).toHaveCount(0);
    expect(sent).toEqual([]);
    await row.getByRole("button", { name: "無効化" }).click();
    await dialog.getByRole("button", { name: "無効にして止める" }).click();
    await expect.poll(() => sent).toEqual(["/api/v1/features/sample-resident/disable"]);
    const other = page.locator("#feature-sample-plain");
    await other.getByText("詳細と操作").click();
    await other.getByRole("button", { name: "無効化" }).click();
    await expect.poll(() => sent).toEqual(["/api/v1/features/sample-resident/disable", "/api/v1/features/sample-plain/disable"]);
    await expect(dialog).toHaveCount(0);
  });

  test(`a resident that runs while off, or keeps restarting, is flagged and can be stopped (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    await page.route(/\/api\/v1\/features$/, (route) => route.fulfill({ json: [
      { ...kept, enabled: false, requested_enabled: false, health: "healthy", service: { ...service, alert: "running_while_disabled" } },
      { ...kept, id: "sample-looping", name: "Sample Looping", addon_id: "sample-looping-addon", enabled: false, health: "error",
        error: "service does not answer", service: { ...service, alert: "restarting" } },
      { ...kept, id: "sample-stopped", name: "Sample Stopped", addon_id: "sample-stopped-addon", enabled: false, health: "error",
        error: "service is stopped", service: { ...service, running: false, autostart: false, alert: "stopped" } },
      { ...kept, id: "sample-unregistered", name: "Sample Unregistered", addon_id: "sample-unregistered-addon",
        service: { ...service, autostart: false, alert: "not_registered" } },
      { ...kept, id: "sample-unknown", name: "Sample Unknown", addon_id: "sample-unknown-addon", enabled: false, requested_enabled: false,
        service: { ...service, alert: "state_unreadable" } },
      { ...kept, id: "sample-fresh", name: "Sample Fresh", addon_id: "sample-fresh-addon", enabled: false, requested_enabled: false,
        health: "error", service: { ...service, running: false, autostart: false, unverified: true } },
      { ...kept, id: "sample-weak", name: "Sample Weak", addon_id: "sample-weak-addon", health: "healthy",
        service: { ...service, autostart: false, pending_strong: true } },
      plain,
    ] }));
    const sent = await posts(page, /\/api\/v1\/features\/[^/]+\/disable$/);
    const started = await posts(page, /\/api\/v1\/features\/[^/]+\/enable$/);
    await page.goto("/settings/features");
    const off = page.locator("#feature-sample-resident");
    // 畳んだ中を開かなくても、要対応の印・理由・止めるボタンが見える
    await expect(off.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "attention");
    await expect(off).toContainText("切なのに、常駐が動いています");
    const looping = page.locator("#feature-sample-looping");
    await expect(looping.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "attention");
    await expect(looping).toContainText("常駐が起動を繰り返しています");
    await expect(page.locator("#feature-sample-plain [data-feature-state]")).toHaveAttribute("data-feature-state", "on");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await off.scrollIntoViewIfNeeded();
      await page.screenshot({ path: `test-results/feature-resident-alert-${width}-${colorScheme}.png` });
    }
    // 止まっている物は「起動を繰り返している」と言わず、「起動して復旧」と「無効化」の両方が出る（文とボタンが一致する）
    const stopped = page.locator("#feature-sample-stopped");
    await expect(stopped).toContainText("有効なのに、常駐が止まっています");
    await expect(stopped).not.toContainText("起動を繰り返しています");
    await expect(stopped.locator("[data-feature-start]")).toHaveText("起動して復旧");
    await expect(stopped.locator("[data-feature-stop]")).toHaveText("無効化");
    await expect(looping.locator("[data-feature-start]")).toHaveCount(0);
    const unregistered = page.locator("#feature-sample-unregistered");
    await expect(unregistered).toContainText("ログイン時の起動に入っていません — 「起動して復旧」で入れ直せます");
    await expect(unregistered.locator("[data-feature-start]")).toBeVisible();
    await expect(unregistered.locator("[data-feature-stop]")).toHaveCount(0);
    // 登録の状態を読めない: 止めも起こしもしていないと伝え、止めるボタンだけを出す
    const unknown = page.locator("#feature-sample-unknown");
    await expect(unknown.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "attention");
    await expect(unknown).toContainText("有効か無効かを読めません");
    await expect(unknown.locator("[data-feature-stop]")).toBeVisible();
    await expect(unknown.locator("[data-feature-start]")).toHaveCount(0);
    // 無効のまま導入・更新した版: 要対応ではなく、まだ確かめていないと 1 行で伝える
    const fresh = page.locator("#feature-sample-fresh");
    await expect(fresh.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "off");
    await expect(fresh).toContainText("この版は、まだ動かして確かめていません。有効にすると確かめます");
    await expect(fresh.getByRole("button", { name: "有効化" })).toBeVisible();
    // 印があるのに今までの形で動いている物: 要対応ではなく 1 行。「起動して復旧」は出さない
    const weak = page.locator("#feature-sample-weak");
    await expect(weak.locator("[data-feature-state]")).toHaveAttribute("data-feature-state", "on");
    await expect(weak).toContainText("強い形は、次に有効にし直したときに効きます");
    await expect(weak.locator("[data-feature-start]")).toHaveCount(0);
    await stopped.locator("[data-feature-start]").click();
    await expect.poll(() => started).toEqual(["/api/v1/features/sample-stopped/enable"]);
    await unregistered.locator("[data-feature-start]").click();
    await expect.poll(() => started).toEqual(["/api/v1/features/sample-stopped/enable", "/api/v1/features/sample-unregistered/enable"]);
    await looping.locator("[data-feature-stop]").click();
    const dialog = page.getByRole("alertdialog").or(page.getByRole("dialog")).filter({ hasText: "この常駐も止まります" });
    await dialog.getByRole("button", { name: "無効にして止める" }).click();
    await expect.poll(() => sent).toEqual(["/api/v1/features/sample-looping/disable"]);
    await off.locator("[data-feature-stop]").click();
    await dialog.getByRole("button", { name: "無効にして止める" }).click();
    await expect.poll(() => sent).toEqual(["/api/v1/features/sample-looping/disable", "/api/v1/features/sample-resident/disable"]);
  });
}

const extension = {
  api_version: "2", id: "sample-resident-addon", name: "Sample Resident", version: "1.2.3", publisher: "Example", installed: true, enabled: true,
  state: "degraded", requested_capabilities: [], host_capabilities: [], granted_capabilities: [], delegations: [], approved_delegations: [],
  warnings: [],
};

test("the extension side and the add-on's own page ask the same question", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.route(/\/api\/v1\/features$/, (route) => route.fulfill({ json: [kept, plain] }));
  await page.route(/\/api\/v1\/addons$/, (route) => route.fulfill({ json: [
    extension, { ...extension, id: "sample-plain-addon", name: "Sample Plain" },
  ] }));
  await page.route(/\/api\/v1\/plugins$/, (route) => route.fulfill({ json: [] }));
  const sent = await posts(page, /\/api\/v1\/addons\/[^/]+\/disable$/);
  await page.goto("/settings/extensions");
  const section = page.getByRole("heading", { name: "拡張機能", exact: true }).locator("xpath=ancestor::section[1]");
  const row = (name: string) => section.locator("div.rounded-xl.border").filter({ hasText: name }).first();
  await row("Sample Resident").getByRole("button", { name: "無効化" }).click();
  const dialog = page.getByRole("alertdialog").or(page.getByRole("dialog")).filter({ hasText: "この常駐も止まります" });
  await expect(dialog).toContainText("Sample Resident を無効にしますか？");
  await dialog.getByRole("button", { name: "キャンセル" }).click();
  expect(sent).toEqual([]);
  await row("Sample Resident").getByRole("button", { name: "無効化" }).click();
  await dialog.getByRole("button", { name: "無効にして止める" }).click();
  await expect.poll(() => sent).toEqual(["/api/v1/addons/sample-resident-addon/disable"]);
  await row("Sample Plain").getByRole("button", { name: "無効化" }).click();      // 印の無い物は、今までどおりすぐ
  await expect.poll(() => sent).toEqual(["/api/v1/addons/sample-resident-addon/disable", "/api/v1/addons/sample-plain-addon/disable"]);
  // 返事が有効のまま（同時の有効化で取り消された）なら、無効にしたとは出さない
  await page.route(/\/api\/v1\/addons\/sample-plain-addon\/disable$/, (route) => route.fulfill({ json: { id: "sample-plain-addon", enabled: true } }));
  await row("Sample Plain").getByRole("button", { name: "無効化" }).click();
  await expect(page.getByText("無効にできませんでした（まだ有効のままです）")).toBeVisible();

  // Add-on 自身の画面（状態のページ）の「対応する」= 無効化 でも、同じ窓
  await page.route(/\/api\/v1\/addons\/effective$/, (route) => route.fulfill({ json: {
    revision: 1, etag: "sample", contributions: {},
    addons: [{ id: "sample-resident-addon", name: "Sample Resident", state: "degraded",
      health: { status: "degraded", contract_version: "2.0", message: "応答がありません", action: { kind: "disable" }, contributions: {}, setup: [] } }],
  } }));
  sent.length = 0;
  await page.goto("/x/sample-resident-addon/status");
  await page.getByTestId("addon-status").getByRole("button", { name: "対応する" }).click();
  await expect(dialog).toContainText("Sample Resident を無効にしますか？");
  expect(sent).toEqual([]);
  await dialog.getByRole("button", { name: "無効にして止める" }).click();
  await expect.poll(() => sent).toEqual(["/api/v1/addons/sample-resident-addon/disable"]);
});
