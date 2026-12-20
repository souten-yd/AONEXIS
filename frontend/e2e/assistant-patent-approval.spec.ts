/**
 * 目的: AI アシスタントの特許検索の承認カード（配線の統廃合 S2・2026-12-20）の表示と操作を守る（PC 1280・モバイル 320）。
 * 承認はモデルの引数でなく、このカードを利用者が押したときだけ付く。検索語が見える・横にはみ出さない・
 * ボタンが押しやすい（高さ 44px 以上）・押すとサーバーへ承認が送られ、カードが承認済みの 1 行に変わる。
 * 根拠: 2026-12-20 利用者が承認した「配線の統廃合」第 1 段 S2。カードの作りは OpenCode の許可カードに合わせる。
 * 回答の保存と承認の判定はサーバーの試験（backend/tests/test_guard_research_patent_approval.py）。ここは画面だけを模擬の応答で確かめる。
 * 撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。
 */
import { expect, test } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;
const QUERY = "無線給電 コイル 位置合わせ ".repeat(3).trim();

for (const [label, width, height] of [["pc-1280", 1280, 800], ["mobile-320", 320, 700]] as const) {
  test(`patent approval card (${label})`, async ({ page }, testInfo) => {
    test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
    const shot = async (name: string) => {
      const dir = process.env.E2E_SHOT_DIR || testInfo.outputDir;
      await page.screenshot({ path: `${dir}/patent-approval-${label}-${name}.png` });
    };
    await page.setViewportSize({ width, height });
    await page.goto("/assistant");
    await page.getByLabel("ユーザー名").fill(username!);
    await page.getByLabel("パスワード").fill(password!);
    await page.getByRole("button", { name: "ログイン", exact: true }).click();
    await expect(page.getByLabel("ユーザー名")).toBeHidden();
    const id = await page.evaluate(async () => {
      const response = await fetch("/api/v1/chat/conversations", {
        method: "POST", credentials: "same-origin", body: JSON.stringify({}),
        headers: { "X-Requested-With": "ControlDeck", "Content-Type": "application/json" },
      });
      return (await response.json()).id as string;
    });
    // 回答の保存の形（meta.patent_approvals）を模擬する。承認の POST は送られた中身を控えて成功を返す
    const posted: unknown[] = [];
    await page.route(`**/api/v1/chat/conversations/${id}/messages`, async (route) => {
      await route.fulfill({
        json: {
          conversation: { id, title: "特許", confidential: false },
          messages: [
            { id: "u1", role: "user", content: "無線給電の特許を探して", thinking: "", status: "completed", job_id: null, model: "", error: "", meta: {}, created_at: "2026-12-20T00:00:00+00:00" },
            { id: "a1", role: "assistant", content: "検索の承認をお願いします。", thinking: "", status: "completed", job_id: null, model: "m", error: "",
              meta: { patent_approvals: [{ id: "ap1", query: QUERY, status: "pending", at: Date.now() / 1000 }] }, created_at: "2026-12-20T00:00:01+00:00" },
          ],
        },
      });
    });
    await page.route(`**/api/v1/chat/conversations/${id}/patent-approval`, async (route) => {
      posted.push(route.request().postDataJSON());
      await route.fulfill({ json: { status: "approved" } });
    });
    await page.route(`**/api/v1/chat/conversations/${id}/send`, (route) => route.abort());   // 承認後の続きの送信は、この試験では送らない
    await page.evaluate((v) => localStorage.setItem("cd-chat-conversation", v), id);
    await page.goto("/assistant");

    const card = page.getByTestId("patent-approval");
    await expect(card).toBeVisible();
    await expect(card).toContainText("無線給電");
    const noOverflow = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
    expect(await noOverflow()).toBe(true);
    for (const button of await card.getByRole("button").all()) {
      expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(43);
    }
    await shot("1-pending");

    await card.getByRole("button", { name: /はい/ }).click();
    await expect(card).toHaveCount(0);
    await expect(page.getByText("承認しました（次の検索で使います）")).toBeVisible();
    expect(posted).toEqual([{ message_id: "a1", approval_id: "ap1", decision: "approve" }]);
    expect(await noOverflow()).toBe(true);
    await shot("2-approved");
  });
}
