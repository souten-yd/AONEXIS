/**
 * 目的: 埋め込んだ Add-on v2 の画面が、ホストの権限とライフサイクル（有効化・無効化・無音・詳細へ遷移
 *       ）を保って動く。
 * 評価: Host Bridge が ready になり、WebSocket・locale・safe-area が
 *       渡る。作業場所の選択や詳細ページへの遷移が働き、無効化すると画面が失われる。
 * 対象: feature:addons, api:POST /api/v1/addons
 */
import { expect, test, type Page } from "@playwright/test";
import { resolve } from "node:path";
import { ensureProjectLabProject } from "./support/dataDir";
import { fakeAddonManifest, fakeAddonRunning } from "./support/fakeAddon";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

async function addonRequest(page: Page, path: string, method: string, body?: unknown) {
  return page.evaluate(async ({ path, method, body }) => {
    const response = await fetch(`/api/v1${path}`, {
      method,
      credentials: "same-origin",
      headers: {
        "X-Requested-With": "ControlDeck",
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: response.status, text: await response.text() };
  }, { path, method, body });
}

test.afterEach(async ({ page }) => {
  await addonRequest(page, "/addons/fake-addon", "DELETE").catch(() => undefined);
});

test("embedded Add-on Bridge preserves host authority and lifecycle UX", async ({ page, request }) => {
  test.setTimeout(120_000);
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  test.skip(!(await fakeAddonRunning(request)), "the fake add-on service must be running (CONTROL_DECK_E2E_FAKE_ADDON_URL, default port 9130)");

  const manifest = await fakeAddonManifest<Record<string, unknown>>();
  await login(page);
  await addonRequest(page, "/addons/fake-addon", "DELETE");
  expect((await addonRequest(page, "/addons", "POST", manifest)).status).toBe(201);
  expect((await addonRequest(page, "/addons/fake-addon/enable", "POST", {
    granted_capabilities: manifest.host_capabilities,
  })).status).toBe(200);

  await page.emulateMedia({ colorScheme: "light" });
  await page.evaluate(() => localStorage.setItem("cd-theme", "system"));
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/x/fake-addon/workspace");
  const embedded = page.frameLocator('iframe[title="Control Deck Fake Add-on — workspace"]');
  await expect(embedded.getByText("Host Bridge ready")).toBeVisible();
  await expect(embedded.getByText(/WebSocket: .*ready/)).toBeVisible();
  await expect(embedded.locator("html")).toHaveAttribute("data-locale", /^(en|ja)$/);
  await expect(embedded.locator("html")).toHaveAttribute("data-safe-area", '{"top":0,"right":0,"bottom":0,"left":0}');
  const firstLoad = await embedded.locator("html").getAttribute("data-load-id");
  expect(firstLoad).toBeTruthy();

  await page.emulateMedia({ colorScheme: "dark" });
  await expect(embedded.locator("html")).toHaveAttribute("data-scheme", "dark");
  expect(await embedded.locator("html").getAttribute("data-load-id")).toBe(firstLoad);

  await embedded.getByRole("button", { name: "Open details route" }).click();
  await expect(page).toHaveURL(/\/x\/fake-addon\/workspace\/details$/);
  await expect(embedded.locator("#route-state")).toHaveText("/details");
  expect(await embedded.locator("html").getAttribute("data-load-id")).toBe(firstLoad);
  await page.goBack();
  await expect(page).toHaveURL(/\/x\/fake-addon\/workspace$/);
  await expect(embedded.locator("#route-state")).toHaveText("/");
  await page.goForward();
  await expect(page).toHaveURL(/\/x\/fake-addon\/workspace\/details$/);
  expect(await embedded.locator("html").getAttribute("data-load-id")).toBe(firstLoad);

  await page.goto("/x/fake-addon/workspace/details");
  await expect(embedded.getByText("Host Bridge ready")).toBeVisible();
  await expect(embedded.locator("#route-state")).toHaveText("/details");
  const sharedUrlLoad = await embedded.locator("html").getAttribute("data-load-id");
  expect(sharedUrlLoad).not.toBe(firstLoad);
  await page.reload();
  await expect(embedded.locator("#route-state")).toHaveText("/details");

  await embedded.locator("body").press("Control+k");
  await expect(page.getByLabel("コマンド検索")).toBeVisible();
  await page.keyboard.press("Escape");
  await embedded.getByRole("button", { name: "Show notification" }).click();
  await expect(page.getByText("Fake Add-on: Bridge notification")).toBeVisible();
  await embedded.getByRole("button", { name: "Toggle unsaved" }).click();
  await expect(page.getByText("処理中", { exact: true })).toBeVisible();
  await embedded.getByRole("button", { name: "Toggle unsaved" }).click();
  await expect(page.getByText("処理中", { exact: true })).toHaveCount(0);

  await embedded.getByRole("button", { name: "Pick file" }).click();
  const fileDialog = page.getByText("Fake Add-onへ渡すファイル").locator("xpath=ancestor::div[contains(@class,'fixed')]");
  // 選べる根は設定による（本番は許可ルートに作業場所そのもの、検証用インスタンスは /data1tb などのマウント根だけ）。
  // この作業場所（リポジトリ直下の AGENTS.md）まで、見えている根から 1 段ずつ降りる。
  const repoRoot = resolve(process.cwd(), "..");
  const exactRoot = fileDialog.getByRole("button", { name: repoRoot, exact: true });
  // 一覧が出る前に「無い」と決めない（isVisible は待たない）
  await exactRoot.waitFor({ timeout: 4000 }).catch(() => undefined);
  if (await exactRoot.isVisible().catch(() => false)) {
    await exactRoot.click();
  } else {
    const mount = ["/data1tb", "/data2tb"].find((root) => repoRoot.startsWith(`${root}/`))!;
    await fileDialog.getByRole("button", { name: mount, exact: true }).click();
    for (const segment of repoRoot.slice(mount.length + 1).split("/")) {
      await fileDialog.getByRole("button", { name: new RegExp(`^${segment.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\s|$)`) }).click();
    }
  }
  await fileDialog.getByRole("button", { name: "AGENTS.md", exact: true }).click();
  await expect(embedded.locator("#picker-state")).toContainText("File grant:");
  await expect(embedded.locator("#picker-state")).not.toContainText("/data1tb/");

  const projects = await ensureProjectLabProject(page.request);
  expect(projects.length).toBeGreaterThan(0);
  await embedded.getByRole("button", { name: "Pick project" }).click();
  const projectDialog = page.getByRole("dialog", { name: "Fake Add-onへ渡すプロジェクト" });
  await projectDialog.locator("button").filter({ hasText: projects[0].name }).first().click();
  await expect(embedded.locator("#picker-state")).toContainText(`Project: ${projects[0].id}`);
  await embedded.getByRole("button", { name: "Pick project" }).focus();
  await embedded.getByRole("button", { name: "Pick project" }).press("Tab");
  await expect.poll(() => page.evaluate(() => document.activeElement?.tagName)).not.toBe("IFRAME");

  await page.setViewportSize({ width: 320, height: 700 });
  await page.goto("/x/fake-addon/workspace");
  await expect(page.getByRole("heading", { level: 1, name: "Control Deck Fake Add-on" })).toBeVisible();
  await expect(page.locator("iframe")).toHaveCount(0);

  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/x/fake-addon/silent");
  await expect(page.getByText("8秒以内に応答がありませんでした。serviceと設定を確認してください。")).toBeVisible({ timeout: 10_000 });

  await page.goto("/x/fake-addon/workspace");
  await expect(embedded.getByText("Host Bridge ready")).toBeVisible();
  await page.evaluate(() => {
    (window as typeof window & { addonDisable?: Promise<Response> }).addonDisable = fetch(
      "/api/v1/addons/fake-addon/disable",
      { method: "POST", credentials: "same-origin", headers: { "X-Requested-With": "ControlDeck" } },
    );
  });
  await expect(embedded.locator("html")).toHaveAttribute("data-disable-pending", "true", { timeout: 1_800 });
  await page.evaluate(async () => { await (window as typeof window & { addonDisable?: Promise<Response> }).addonDisable; });
  await expect(page.getByRole("heading", { name: "拡張機能を利用できません" })).toBeVisible();
});
