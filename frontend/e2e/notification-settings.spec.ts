// 目的:
// - 設定 → 通知 の「通知の種類」で、種類ごとのスイッチの保存（再読み込みしても残る）と、既定（調査の完了は有効・
//   ふつうの会話は無効）が出る。
// - 「通知のお休み」の開始・終了の時刻が「自動の予定」で保存され、通知の面に値と行き先が出る。今の状態（お休み中かどうか）が出る。
// - お休み中の判断に、いま使える AI（使えないときは理由）と、最後の判断に使ったモデルが、サーバーの答えどおりに出る。任せない設定なら出ない。
// - 320px と 1280px で横にあふれず、ライト・ダークで読める（撮影を test-results に残す）。
// 根拠: 2026-11-23 利用者の依頼（お休みモード＝今の「通知のお休み」・通知の種類の拡充）。2026-12-26 の組み替えで時刻は「自動の予定」へ。実の API（検証用インスタンス）で確かめる。
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

test("notification kinds and quiet hours are saved and shown", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.goto("/settings/notifications");
  const kinds = page.locator("[data-notification-kinds]");
  const quiet = page.locator("[data-quiet-hours]");
  await expect(kinds).toBeVisible();
  await expect(page.getByTestId("notify-quiet-summary")).toContainText("22:00〜07:00");

  // 既定
  await expect(kinds.locator("[data-kind-toggle='code_done']")).toHaveAttribute("aria-checked", "true");
  await expect(kinds.locator("[data-kind-toggle='chat_done']")).toHaveAttribute("aria-checked", "false");
  // 種類を切る・お休みの時刻を変える。再読み込みしても残る
  await kinds.locator("[data-kind-toggle='code_done']").click();
  await expect(kinds.locator("[data-kind-toggle='code_done']")).toHaveAttribute("aria-checked", "false");
  await page.getByTestId("notify-quiet-summary").click();
  await expect(page).toHaveURL(/\/settings\/schedule$/);
  await expect(quiet.locator("[data-quiet-start]")).toHaveValue("22:00");
  await expect(quiet.locator("[data-quiet-end]")).toHaveValue("07:00");
  const put = page.waitForResponse((r) => r.url().endsWith("/notification-settings") && r.request().method() === "PUT");
  await quiet.locator("[data-quiet-start]").fill("23:30");
  await put;
  await page.reload();
  await expect(page.locator("[data-quiet-start]")).toHaveValue("23:30");
  await expect(page.locator("[data-quiet-state]")).toBeVisible();
  await page.goto("/settings/notifications");
  await expect(page.locator("[data-kind-toggle='code_done']")).toHaveAttribute("aria-checked", "false");
  await expect(page.getByTestId("notify-quiet-summary")).toContainText("23:30〜07:00");
  await page.goto("/settings/schedule");

  // お休み中の緊急: 既定は AI が判断。選び直すと残る
  const urgent = page.locator("[data-quiet-urgent]");
  await expect(urgent).toHaveValue("judge");
  for (const choice of ["never", "always", "judge"]) {
    const saved = page.waitForResponse((r) => r.url().endsWith("/notification-settings") && r.request().method() === "PUT");
    await urgent.selectOption(choice);
    await saved;
    await expect(urgent).toHaveValue(choice);
    await expect(page.locator("[data-night-judge]")).toHaveCount(choice === "judge" ? 1 : 0);
  }
  // 判断に使う AI: まず本物の答え（検証用インスタンスは外への送信を許していない）
  const judge = page.locator("[data-night-judge]");
  await expect(judge.locator("[data-night-judge-row='outside']")).toContainText("使いません: 外部への送信を許可していません");
  await expect(judge.locator("[data-night-judge-row='last']")).toHaveCount(0);
  await expect(judge).toContainText("拡張機能の名前や文は渡しません");

  // 今の状態: 24 時間ぶんの範囲にして、お休み中の表示を確かめる
  await page.locator("[data-quiet-start]").fill("00:00");
  await page.locator("[data-quiet-end]").fill("23:59");
  await expect(page.locator("[data-quiet-state='active']")).toContainText("今はお休み中です（23:59 まで）");

  // 使えるときと、最後の判断に使ったモデル
  const answer = { outside: { ready: true, models: ["OpenRouter / vendor/fixture-large-model"], why: "" }, local: { ready: true, model: "main-local", why: "" },
    last: { at: 1798300000, wake: false, reason: "自然に戻りそうです", by: "outside", model: "OpenRouter / vendor/fixture-large-model", machine: "" } };
  await page.route("**/api/v1/notification-settings/judge", (route) => route.fulfill({ json: answer }));
  await page.reload();
  await expect(judge.locator("[data-night-judge-row='outside'] dd")).toHaveText("OpenRouter / vendor/fixture-large-model");
  await expect(judge.locator("[data-night-judge-row='local'] dd")).toHaveText("自動（いまは main-local）");
  await expect(judge.locator("[data-night-judge-row='last']")).toContainText("様子を見る（自然に戻りそうです）外の AI OpenRouter / vendor/fixture-large-model");

  for (const scheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await page.evaluate((s) => document.documentElement.classList.toggle("dark", s === "dark"), scheme);
    for (const width of [320, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
      await page.locator("[data-quiet-hours]").scrollIntoViewIfNeeded();
      await page.screenshot({ path: `test-results/notification-settings-${width}-${scheme}.png`, fullPage: true });
    }
  }

  // 後片付け（検証用インスタンスの既定へ戻す）
  await page.evaluate(async () => {
    const body = JSON.stringify({ kinds: { code_done: true }, quiet: { start: "22:00", end: "07:00" } });
    await fetch("/api/v1/notification-settings", { method: "PUT", body, headers: { "Content-Type": "application/json", "X-Requested-With": "ControlDeck" } });
  });
});
