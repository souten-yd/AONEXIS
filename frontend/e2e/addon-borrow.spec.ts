import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** 目的: 「仕事の配り方」から開く「ほかの機械を使う」で、機械を選ぶ → 番号を見くらべる → 許可されたら選んで使う、までを迷わず進めること。
 *        相手のどの画面で許可するかが番号と一緒に出て、取り消された・期限が切れたときは、理由と頼み直すボタンが同じ面に出ること。
 *        借り物には機械の名前と様子が出て、動かす機械を変える所（仕事の配り方）へ行けること。この機械に無い物は、使うのをやめられること。借り物の画面を開くと、起こす・その機械で開くの案内が出ること。
 *  評価: API を page.route で差し替えた状態を実画面で見る（本物の機械へは何も送らない）。1280px と 320px で横にはみ出さない。
 *  対象: route:/settings/extensions, route:/settings/placement, file:frontend/src/features/addons/BorrowedAddons.tsx, file:frontend/src/pages/AddonHost.tsx
 *  根拠: 2026-12-27 利用者「推論 PC の Add-on を司令塔から使いたい」。約束は docs/addon-lending.md */
const machine = { id: "pc", name: "推論 PC", status: "up", busy_reason: "", can_wake: true, hand: true, permission: "none", code: "", expires_at: null as number | null, lender: {} };
const addon = { api_version: "2", id: "media-forge", name: "Media Forge", version: "1.0.0", publisher: "Example", installed: true, enabled: true, machine: "pc", state: "healthy",
  host_capabilities: [], granted_capabilities: [], warnings: [], health: { status: "healthy", contract_version: "2.0", message: "推論 PC で動いています", contributions: {}, setup: [] }, health_checked_at: 1 };

async function fake(page: Page) {
  const state = { machine: { ...machine } as typeof machine & { why?: string; allows?: { teams?: boolean; work?: boolean } }, placed: "", asked: 0, checks: 0, wakes: 0, puts: [] as unknown[], screen: "", here: true };
  // 許可されたかは、一覧の読み直しのときにサーバーが相手へ聞く（ここでは、番号を出してから 3 回目で許可される）
  await page.route("**/api/v1/addon-borrow", (r) => {
    if (state.machine.permission === "pending" && ++state.checks >= 3) state.machine = { ...state.machine, permission: "approved", code: "", expires_at: null, allows: { teams: true, work: false } };
    return r.fulfill({ json: { machines: [state.machine], borrowed: state.placed ? [{ id: "media-forge", machine: "pc", installed_here: state.here }] : [] } });
  });
  await page.route("**/api/v1/addon-borrow/machines/pc/request", (r) => {
    state.asked += 1;
    state.checks = 0;
    state.machine = { ...state.machine, permission: "pending", why: "許可を待っています", code: "123456", expires_at: Date.now() / 1000 + 600 };
    return r.fulfill({ json: state.machine });
  });
  await page.route("**/api/v1/addon-borrow/machines/pc", (r) => r.fulfill({ json: { ...state.machine,
    offered: state.machine.permission === "approved" ? [{ id: "media-forge", name: "Media Forge", version: "1.0.0", state: "healthy" }] : [] } }));
  await page.route("**/api/v1/addon-borrow/addons/media-forge", (r) => {
    if (r.request().method() === "GET") return r.fulfill({ json: { machine: "pc", name: "推論 PC", status: state.machine.status, can_wake: true, screen_url: state.screen } });
    const body = r.request().postDataJSON() as { machine: string };
    state.puts.push(body);
    state.placed = body.machine;
    return r.fulfill({ json: addon });
  });
  await page.route("**/api/v1/placement", (r) => r.fulfill({ json: { machines: [], kinds: [] } }));
  await page.route("**/api/v1/inference-nodes/pc/wake", (r) => { state.wakes += 1; state.machine = { ...state.machine, status: "waking" }; return r.fulfill({ status: 202, json: {} }); });
  await page.route("**/api/v1/addons", (r) => (r.request().method() === "GET" ? r.fulfill({ json: state.placed ? [addon] : [] }) : r.fallback()));
  await page.route("**/api/v1/addons/effective", (r) => r.fulfill({ json: { revision: 1, etag: "x", addons: [addon],
    contributions: { embedded_views: [{ addon_id: "media-forge", id: "workspace", label: "Media", permission: "", availability: "available", path: "/" }] } } }));
  return state;
}

const noOverflow = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

for (const width of [1280, 320]) {
  test.describe(`ほかの機械の Add-on を使う（${width}px）`, () => {
    test.beforeEach(async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
      await establishSession(page, context);
    });

    test("頼む → 番号 → 許可 → 使う → 機械を変える・やめる", async ({ page }, info) => {
      const state = await fake(page);
      await page.goto("/settings/extensions");
      await page.getByRole("link", { name: "ほかの機械の Add-on を使う・動かす機械を変える" }).click();
      await expect(page).toHaveURL(/\/settings\/placement$/);
      await page.getByRole("button", { name: "ほかの機械の Add-on を使う" }).click();
      const sheet = page.getByRole("dialog", { name: "ほかの機械を使う" });
      await sheet.getByRole("button", { name: /推論 PC/ }).click();
      await sheet.getByRole("button", { name: "許可を頼む" }).click();
      await expect(sheet.getByText("123456")).toBeVisible();
      await expect(sheet.getByText(/同じ番号が出ているか見くらべて/)).toBeVisible();
      await expect(sheet.getByTestId("borrow-where")).toContainText("推論 PC で開く所: Home の「要対応」、または「設定 › AI を動かす場所 › 別の機械」のいちばん上");
      await page.screenshot({ path: info.outputPath("code.png") });
      await noOverflow(page);
      await sheet.getByRole("button", { name: "使う", exact: true }).click({ timeout: 20_000 });      // 許可は、聞き続けて自分で気づく
      await expect(sheet.getByRole("list", { name: "任せられること" })).toContainText("Nexarch の AI チーム任せられます");
      await expect(sheet.getByRole("list", { name: "任せられること" })).toContainText("試験・確認と、頼まれたコマンド許可されていません");
      await page.screenshot({ path: info.outputPath("approved.png") });
      await noOverflow(page);
      await expect(sheet.getByText("使っています")).toBeVisible();
      expect(state.puts).toEqual([{ machine: "pc" }]);
      expect(state.asked).toBe(1);
      await sheet.getByRole("button", { name: "閉じる" }).click();

      await page.goto("/settings/extensions");
      const row = page.getByTestId("borrowed-machine");
      await expect(row).toContainText("推論 PC で動きます");
      await expect(row).toContainText("起きている");
      state.machine = { ...state.machine, permission: "revoked" };
      await page.reload();
      await expect(row).toContainText("取り消された");
      await page.screenshot({ path: info.outputPath("row.png") });
      await noOverflow(page);
      await expect(page.getByRole("button", { name: "削除" })).toHaveCount(0);                       // 借り物は消さない
      await page.getByRole("link", { name: "動かす機械を変える", exact: true }).click();              // この機械にもあれば、選ぶ所は 1 か所
      await expect(page).toHaveURL(/\/settings\/placement$/);
      state.here = false;
      await page.goto("/settings/extensions");
      await page.getByRole("button", { name: "使うのをやめる" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "やめる", exact: true }).click();
      await expect.poll(() => state.puts.length).toBe(2);
      expect(state.puts[1]).toEqual({ machine: "" });
      await expect(row).toHaveCount(0);
    });

    test("取り消された・期限が切れたときは、理由と頼み直すボタンが同じ面にあり、頼み直すと番号が出る", async ({ page }, info) => {
      const state = await fake(page);
      state.machine = { ...state.machine, permission: "revoked", why: "許可が取り消されています" };
      await page.goto("/settings/placement");
      await page.getByRole("button", { name: "ほかの機械の Add-on を使う" }).click();
      const sheet = page.getByRole("dialog", { name: "ほかの機械を使う" });
      await sheet.getByRole("button", { name: /推論 PC/ }).click();
      await expect(sheet).toContainText("許可が取り消されています。使うには、推論 PC の画面で許可が要ります");
      await page.screenshot({ path: info.outputPath("revoked.png") });
      state.machine = { ...state.machine, permission: "lapsed", why: "番号の期限が切れました" };
      await expect(sheet).toContainText("番号の期限が切れました。使うには", { timeout: 10_000 });      // 開いたままでも変わる
      await sheet.getByRole("button", { name: "もう一度頼む" }).click();
      await expect(sheet.getByText("123456")).toBeVisible();
      expect(state.asked).toBe(1);
      await noOverflow(page);
    });

    test("借り物の画面は案内になり、起こす・その機械で開くができる", async ({ page }, info) => {
      const state = await fake(page);
      state.machine = { ...state.machine, status: "asleep", permission: "approved" };
      await page.goto("/x/media-forge/workspace");
      const guide = page.getByTestId("borrowed-guide");
      await expect(guide).toContainText("推論 PC の画面で開きます");
      await expect(guide).toContainText("寝ている");
      await expect(guide.getByRole("link")).toHaveCount(0);                                          // 住所が分からなければ出さない
      await expect(page.locator("iframe")).toHaveCount(0);
      await guide.getByRole("button", { name: "起こす" }).click();
      await expect(guide).toContainText("起こしています");
      expect(state.wakes).toBe(1);
      state.screen = "https://192.168.1.20:8443/x/media-forge";
      await expect(guide.getByRole("link", { name: "推論 PC で開く" })).toHaveAttribute("href", "https://192.168.1.20:8443/x/media-forge/workspace", { timeout: 10_000 });
      await page.screenshot({ path: info.outputPath("guide.png") });
      await noOverflow(page);
    });
  });
}
