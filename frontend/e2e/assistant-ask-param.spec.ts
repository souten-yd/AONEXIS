/**
 * 目的: AI アシスタントを /assistant?ask=<問い> で開くと、新しい会話の入力欄に問いが入って待つ。自動では送らない。
 *       読んだら URL から ask を消す（再読み込みで二重にならない）。HTML として解釈しない。長すぎる問いは上限で切る。
 * 根拠: 2026-12-13 利用者「Noesis の『たずねる』は ControlDeck の AI アシスタントへつなぐ」（二重に作らない）。
 *       問いを自動で送ると、利用者が確かめる前に外のモデル・道具へ出てしまう。
 * 対象: feature:assistant
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

for (const width of [1280, 320]) {
  test(`?ask= puts the question in the composer of a new conversation and does not send it (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const sends: string[] = [];
    page.on("request", (r) => { if (r.method() === "POST" && /\/api\/v1\/chat\//.test(r.url())) sends.push(r.url()); });
    // 前に開いていた会話があっても、問いは新しい会話へ入れる
    await page.route(/\/api\/v1\/chat\/conversations\/old1\/messages$/, (route) =>
      route.fulfill({ json: { conversation: { id: "old1", title: "前の会話" }, messages: [] } }));
    await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "old1"));
    const question = "R9700 & <b>速さ</b><img src=x onerror=window.__xss=1> は?";
    await page.goto(`/assistant?ask=${encodeURIComponent(question)}&keep=1`);
    const input = page.locator("[data-assistant-input]");
    await expect(input).toHaveValue(question);                      // 文字のまま（HTML にならない）
    await expect(input).toBeFocused();
    expect(await page.evaluate(() => (window as unknown as { __xss?: number }).__xss)).toBeUndefined();
    await expect(page.locator("[data-assistant-title]").first()).toContainText("新しいチャット");
    // URL から ask だけ消える（ほかの引数は残す）。再読み込みで二重に入らない
    await expect.poll(() => new URL(page.url()).searchParams.has("ask")).toBe(false);
    expect(new URL(page.url()).searchParams.get("keep")).toBe("1");
    await page.waitForTimeout(500);
    expect(sends).toEqual([]);                                      // 送られていない
    await page.reload();
    await expect(input).toHaveValue("");
    await page.screenshot({ path: `test-results/ask-param-${width}.png` });
  });
}

test("?ask= is cut at the length limit", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.goto(`/assistant?ask=${"あ".repeat(5000)}`);
  await expect(page.locator("[data-assistant-input]")).toHaveValue("あ".repeat(2000));
});
