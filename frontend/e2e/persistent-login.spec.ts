/**
 * 目的: ログインを保つ（persistent）設定の cookie が、ブラウザの復元後も有効で、期限と属性が正
 *       しい。
 * 評価: 復元した文脈でログイン画面にならず auth/me が通る。cookie は HttpOnly・Same
 *       Site=Lax で期限が約 30 日。
 * 対象: feature:auth-access, api:GET /api/v1/auth/me
 */
import { test, expect } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

for (const width of [1280, 320]) {
  test(`persistent login survives restored browser context (${width}px)`, async ({ page, context, browser }) => {
    test.skip(!hasSession(), "requires a test account or issued session");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    await page.goto("/");
    await expect(page).not.toHaveURL(/\/login/);
    expect((await context.request.get("/api/v1/auth/me")).status()).toBe(200);
    const cookie = (await context.cookies()).find((item) => item.name === "cd_session")!;
    expect(cookie.httpOnly).toBe(true);
    expect(cookie.sameSite).toBe("Lax");
    expect(cookie.expires - Date.now() / 1000).toBeGreaterThan(29 * 86400);
    expect(cookie.expires - Date.now() / 1000).toBeLessThanOrEqual(31 * 86400);

    // Restore only persistent browser state, without logging in again.
    const restored = await browser.newContext({
      storageState: await context.storageState(),
      viewport: { width, height: 800 },
    });
    try {
      const reopened = await restored.newPage();
      await reopened.goto(new URL("/", page.url()).href);
      await expect(reopened).not.toHaveURL(/\/login/);
      await reopened.reload();
      await expect(reopened).not.toHaveURL(/\/login/);
      const status = await reopened.evaluate(async () => (await fetch("/api/v1/auth/me")).status);
      expect(status).toBe(200);
      const overflow = await reopened.evaluate(() => document.documentElement.scrollWidth > innerWidth);
      expect(overflow).toBe(false);
    } finally {
      await restored.close();
    }
  });
}

// ほかの機械の「〈機械〉で開く」から来ると、まずログインになる。その後ホームへ落ちて、開きたかった画面が分からなくなっていた（2027-01-01）
test("signing in returns to the screen that was asked for", async ({ page, context }) => {
  test.skip(!process.env.CONTROL_DECK_E2E_TOKEN_FILE, "requires an issued session");
  await page.route("**/api/v1/auth/login", async (route) => {
    await establishSession(page, context);
    const me = await context.request.get("/api/v1/auth/me");
    await route.fulfill({ json: await me.json() });
  });
  for (const path of ["/settings/placement?from=other", "/"]) {
    await context.clearCookies();
    await page.goto(path);
    await expect(page).toHaveURL(/\/login$/);
    await page.getByLabel("ユーザー名").fill("someone");
    await page.getByLabel("パスワード", { exact: true }).fill("not-a-real-one");
    await page.getByRole("button", { name: "ログイン", exact: true }).click();
    await expect(page).toHaveURL(new URL(path, page.url()).href);
  }
});
