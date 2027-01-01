// 目的: 覚えていた会話がもう無いとき（消した・本体のデータが入れ替わった）、入力できないまま止まらず、新しいチャットになること。
//       読めないだけ（500）のときは、鍵の会話かもしれないので、今までどおり送信を止めること。
// 根拠: 2027-01-01 利用者「なんか文字入力できない」。司令塔を別の機械へ移した後、前の会話の番号を覚えていた画面が 404 で止まっていた。
//       API は模擬する（LLM を動かさない）。
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

for (const width of [320, 1280]) {
  for (const status of [404, 500]) {
    test(`remembered conversation answers ${status} (${width}px)`, async ({ page, context }) => {
      test.skip(!hasSession(), "E2E credentials required");
      await page.setViewportSize({ width, height: 900 });
      await establishSession(page, context);
      await page.route(/\/api\/v1\/(chat|memory)\/conversations\/gone1\//, (route) => route.fulfill({ status, json: { detail: "会話が見つかりません" } }));
      await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "gone1"));
      await page.goto("/assistant");
      const shell = page.locator("[data-assistant-shell]");
      const input = shell.locator("[data-assistant-input-card] textarea");
      if (status === 404) {
        await expect(page.getByText("新しいチャットを開きました")).toBeVisible();
        await expect(input).toBeEnabled();
        await input.fill("こんにちは");
        await expect(shell.getByRole("button", { name: "送信", exact: true })).toBeEnabled();
        expect(await page.evaluate(() => localStorage.getItem("cd-chat-conversation"))).toBeNull();
      } else {
        await expect(shell.getByText("会話の設定を確認できないため送信できません", { exact: false })).toBeVisible();
      }
      await page.screenshot({ path: `test-results/assistant-missing-${status}-${width}.png` });
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    });
  }
}
