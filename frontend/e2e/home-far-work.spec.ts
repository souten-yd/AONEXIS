// 目的: ほかの機械で開いた CLI・端末の行が、その機械が休んでもホームに残り、「いま」の様子と間違えないこと。
//   - 休ませた推論 PC の行は「休んでいます・38 分前の様子」。進行中・質問・入力待ちの数にも、見出しにも数えない。押すと、その機械の端末を開く。
//   - 開いたままの CLI（この機械）は「入力待ち」。「質問」とは言わない。
//   - 動いている途中で応答が無くなった機械の行は「止まったかもしれません」と言い、見出しで知らせる。見ていない間に終わった行は、完了とも失敗とも言わない。
//   - 320・390（スマホ）と 1440（PC）× 明るい・暗い: 横にはみ出さない。スマホの行は、ほかの行と同じく高さ 44px から。
// 対象: frontend/src/features/home/board/（model.ts・Board.tsx・Dense.tsx・Graph.tsx）。
// 根拠: 2027-01-02 利用者「基本 Mac 側で JOB を管理したい」、docs/design-remote-dev.md 4。要約は作り物（覚える側は backend/tests/test_desk_seen.py）。
//   写真: SHOTS_DIR（または frontend/.shots-dir に書いた置き場）を指定すると、far-<様子>-<幅>-<明暗>.png を撮る（コミットしない）。
import { existsSync, readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome } from "./support/new-home-mock";

const SHOTS = process.env.SHOTS_DIR || (existsSync(".shots-dir") ? readFileSync(".shots-dir", "utf8").trim() : "");

for (const state of ["rest", "lost"] as const) for (const [w, h] of [[1440, 900], [390, 844], [320, 568]] as const) for (const scheme of ["light", "dark"] as const) {
  test(`ほかの機械の作業: ${state} ${w}x${h} ${scheme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await page.setViewportSize({ width: w, height: h });
    await page.emulateMedia({ colorScheme: scheme });
    await presetNewHome(page, { theme: scheme, motion: "calm" });
    await mockNewHome(page, { attention: [], appsOk: true, board: state });
    await page.goto("/");
    await expect(page.getByTestId("home-board")).toBeVisible();
    await expect(page.getByTestId("home-status-head")).toHaveText(state === "rest" ? "1 件の作業が 1 台で進行中" : "推論 PC から応答がありません");
    if (w < 640) {
      const more = page.getByTestId("home-more");
      if (await more.count()) await more.click();           // 入りきらない行は「ほか n」に畳まれている
      await expect(page.getByTestId("home-work-counts")).toContainText("入力待ち 1");
      await expect(page.getByTestId("home-work-counts")).not.toContainText("質問");
      for (const box of await page.getByTestId("home-track").evaluateAll((rows) => rows.map((row) => row.getBoundingClientRect().height))) expect(box).toBeGreaterThanOrEqual(43.5);
    }
    const row = (text: string) => page.getByTestId("home-track").filter({ hasText: text });
    await expect(page.getByTestId("home-track")).toHaveCount(5);
    await expect(row("claude（notes）")).toContainText("入力待ち");
    await expect(row("codex（")).toContainText(state === "rest" ? "休んでいます・38 分前の様子" : "応答がありません・38 分前の様子");
    if (state === "lost") await expect(row("make（app）")).toContainText("止まったかもしれません・38 分前");
    else expect(await row("claude（app）").evaluate((el) => (el.closest("a") ?? el.querySelector("a"))!.getAttribute("href"))).toBe("/terminal?on=pc&session=bbbbbbbb");
    await expect(row("opencode（tools）")).toContainText("終わった");
    // いつの様子かが、途中で切れていない（長い題や枝が縮む）
    expect(await page.getByTestId("home-track").locator(".hb-meta > span:last-child").evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth + 1 || el.getBoundingClientRect().right > el.closest(".hb-tt")!.getBoundingClientRect().right + 1).map((el) => el.textContent)), "切れた時刻").toEqual([]);
    await expect(page.getByTestId("home-board")).not.toContainText("質問");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), "横のはみ出し").toBeLessThanOrEqual(0);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/far-${state}-${w}-${scheme}.png`, fullPage: w < 1024 });
  });
}

// 電源の確認: 入力を待っているだけの端末を「いま止めると困る物」と言わず、閉じる物として別に知らせる（2027-01-03 の点検）。
test("電源の確認: 開いたままの端末は「閉じる物」", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.setViewportSize({ width: 1440, height: 900 });
  await presetNewHome(page, { theme: "light", motion: "calm" });
  await mockNewHome(page, { attention: [], appsOk: true, board: "rest" });
  await page.route("**/api/v1/system/power/safety", (route) => route.fulfill({ json: {
    running_apps: 0, running_workflows: 0, connected_terminals: 0, connected_remote_desktops: 0, totp_required: false, totp_enabled: false, immediate: true,
    reasons: ["端末で動いている作業 1 件"], left_open: ["入力待ちで開いたままの端末 2 件"] } }));
  await page.goto("/");
  await expect(page.getByTestId("home-board")).toBeVisible();
  await page.getByRole("button", { name: "アカウントと操作" }).first().click();
  await page.getByText("Shut Down PC").click();
  await expect(page.getByTestId("power-in-use")).toHaveText("いま止めると困る物: 端末で動いている作業 1 件");
  await expect(page.getByTestId("power-left-open")).toHaveText("シャットダウンすると閉じる物: 入力待ちで開いたままの端末 2 件");
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/power-1440.png` });
});
