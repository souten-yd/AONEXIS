// 目的: AI アシスタントの上部の設定に「中断した作業に再開の確認を表示する」のスイッチがあり、切り替えがサーバーへ保存されること。
//       再起動で中断して自動で再開した回に「更新のため中断 → 自動で再開しました」の印が出ること。副作用の途中で止めた回は
//       「止まりました。再開しますか」と確認を待ち、押すと再開の API を呼ぶこと。320px と PC 幅ではみ出さないこと。
// 根拠: 2026-12-19 利用者「更新後、事前に動いていた AI アシスタントの作業が止まる。自動で再開し、上部の設定で選べるように」。
//       API・WebSocket は模擬する（LLM を動かさない）。
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const msg = (id: string, role: "user" | "assistant", content: string, status = "completed", meta: object = {}) => ({
  id, role, content, thinking: "", status, job_id: null, model: "", error: "", meta, created_at: "2026-12-19T00:00:00Z",
});

for (const width of [320, 1280]) {
  test(`auto resume setting, marker and confirm card (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const calls: string[] = [];
    const resumeBodies: unknown[] = [];
    let enabled = true;
    await page.route(/\/api\/v1\/chat\/auto-resume$/, (route) => {
      const req = route.request();
      if (req.method() === "GET") calls.push("GET");
      if (req.method() === "PUT") {
        enabled = (req.postDataJSON() as { enabled: boolean }).enabled;
        calls.push(`PUT ${enabled}`);
      }
      return route.fulfill({ json: { enabled } });
    });
    await page.route(/\/api\/v1\/chat\/conversations\/r1\/messages$/, (route) =>
      route.fulfill({ json: { conversation: { id: "r1", title: "再開" }, messages: [
        msg("u1", "user", "調べて"),
        msg("a1", "assistant", "調べた答え", "completed", { auto_resume: { state: "resumed", attempts: 1, how: "rerun" } }),
        msg("u2", "user", "ファイルを直して"),
        msg("a2", "assistant", "途中", "interrupted", { mode: "code", auto_resume: { state: "needs_confirm", reason: "操作（bash）の途中で止まりました。済んだか確かめてから続けてください" } }),
      ] } }));
    await page.route(/\/api\/v1\/chat\/conversations\/r1\/resume-turn$/, (route) => {
      calls.push("POST resume-turn");
      expect(route.request().method()).toBe("POST");
      resumeBodies.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: { assistant_message_id: "a3", job_id: "j3", status: "generating" } });
    });
    await page.routeWebSocket(/\/chat\/messages\/[^/]+\/stream/, (ws) => {
      ws.send(JSON.stringify({ type: "snapshot", content: "", thinking: "" }));
    });
    await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "r1"));
    const firstRead = page.waitForResponse(/\/api\/v1\/chat\/auto-resume$/);
    await page.goto("/assistant");
    const shell = page.locator("[data-assistant-shell]");
    await expect(shell.locator('[data-auto-resume="resumed"]')).toContainText("更新のため中断 → 自動で再開しました");
    const card = shell.locator('[data-auto-resume="needs_confirm"]');
    await expect(card).toContainText("止まりました。再開しますか");
    await page.screenshot({ path: `test-results/assistant-auto-resume-${width}-chat.png` });

    await shell.getByRole("button", { name: "AI設定を開く" }).click();
    const setting = shell.locator("[data-auto-resume-setting]");
    const box = setting.getByRole("checkbox");
    await firstRead;      // 最初の読み込みが済んでから操作する（途中の返事で切り替えが戻らないように）
    await expect(box).toBeChecked();
    await expect(box).toHaveAccessibleName(/中断した作業に再開の確認を表示する/);
    await expect(setting).toContainText("自動では再開しません");
    await box.click();
    await expect(box).not.toBeChecked();
    await expect.poll(() => calls).toContain("PUT false");
    await box.click();
    await expect(box).toBeChecked();
    await expect.poll(() => calls).toContain("PUT true");
    await page.screenshot({ path: `test-results/assistant-auto-resume-${width}-setting.png` });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

    await shell.getByRole("button", { name: "AI設定を閉じる" }).click();
    expect(calls).not.toContain("POST resume-turn");
    await card.getByRole("button", { name: "再開する" }).click();
    await expect.poll(() => resumeBodies).toEqual([{ message_id: "a2" }]);
  });
}
