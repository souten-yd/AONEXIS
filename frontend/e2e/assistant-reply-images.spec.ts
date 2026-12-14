// 目的: OpenCode・ローカル LLM の返答画像が、同じ UI で表示、拡大、保存、再読込できる。
// 根拠: 2026-12-14 利用者は画面、Web、MediaForge の出力をアシスタント内で見たい。
// 対象: file:frontend/src/features/workflows/ReplyImages.tsx
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const convId = "9abc1234abcd1234";
const localId = "abcd1234abcd1234";
const openCodeId = "bcde1234abcd1234";
const generated = "a".repeat(64);
const screenshot = "b".repeat(64);
const web = "c".repeat(64);
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64");

for (const width of [320, 1280]) for (const theme of ["light", "dark"] as const) {
  test(`private reply images at ${width}px ${theme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    await presetExpert(page, width > 320);
    await page.addInitScript(({ theme, convId }) => {
      localStorage.setItem("cd-theme", theme);
      localStorage.setItem("cd-chat-conversation", convId);
    }, { theme, convId });
    await page.route(`**/api/v1/chat/conversations/${convId}/messages`, (route) => {
      const row = { role: "assistant", thinking: "", status: "completed", job_id: null,
        error: "", created_at: "2026-12-14T00:00:00Z", model: "test" };
      return route.fulfill({ json: { conversation: { id: convId, title: "画像の試験" }, messages: [
        { ...row, id: localId, content: "ローカル LLM の返答", meta: {
          mode: "chat", output_images: [{ id: generated, source: "mediaforge" }],
        } },
        { ...row, id: openCodeId, content: "OpenCode の返答", meta: {
          mode: "code", output_images: [{ id: screenshot, source: "capture" }, { id: web, source: "web", reference_id: "R1" }],
        } },
      ] } });
    });
    await page.route(`**/api/v1/chat/conversations/${convId}/messages/*/images/*`, (route) =>
      route.fulfill({ contentType: "image/png", body: PNG }));
    await page.goto("/assistant");
    const galleries = page.getByRole("region", { name: "返答の画像" });
    await expect(galleries).toHaveCount(2);
    await expect(galleries.nth(1)).toContainText("出典 [R1]");
    const thumbnail = galleries.first().getByRole("button", { name: "MediaForge の生成画像 1を拡大" });
    await thumbnail.click();
    const dialog = page.getByRole("dialog", { name: "MediaForge の生成画像" });
    await expect(dialog.getByRole("img")).toBeVisible();
    await expect(dialog.getByRole("link", { name: "保存" })).toHaveAttribute("download", "assistant-image.png");
    await expect(dialog.getByRole("link", { name: "保存" })).toHaveAttribute("href", new RegExp(`/${localId}/images/${generated}$`));
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await page.reload();
    await expect(galleries).toHaveCount(2);
    await expect(galleries.nth(1).getByRole("button", { name: "画面の記録 1を拡大" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}
