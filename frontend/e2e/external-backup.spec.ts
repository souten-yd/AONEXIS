/**
 * 目的: 外付けへのバックアップは、合言葉を決めるまで切で、決めた合言葉は 1 回だけ画面に出て、閉じた後はどこにも出ない。
 * 評価: 初めは「いまは切です」。始めると合言葉と「忘れると開けません」が出る。控えた後と読み込み直した後は合言葉が出ない。
 *       外付けを選んでいなければ、その理由が出て、内蔵には作らない。やめると切に戻る。狭い幅でもはみ出さず、ブラウザのエラーが無い。
 * 対象: file:frontend/src/features/settings/ExternalBackup.tsx, file:backend/app/database/backup.py
 * 根拠: 2026-12-28 の決定「合言葉を利用者が決めるまで作らない。合言葉は 1 回だけ見せ、忘れたら写しは開けないと書く」。
 */
import { expect, test } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

test("the backup starts only after a phrase is set, and the phrase is shown once", async ({ page }) => {
  test.skip(!username || !password, "E2E credentials are required");
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize({ width: 360, height: 760 });
  await page.goto("/login");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/settings/system");
  const card = page.getByTestId("external-backup");
  await expect(card).toContainText("いまは切です");
  await expect(card).toContainText("外付けのディスクを選んでいません");
  await expect(page.getByTestId("backup-phrase")).toHaveCount(0);

  await card.getByRole("button", { name: "合言葉を決めて始める" }).click();
  const shown = page.getByTestId("backup-phrase");
  await expect(shown).toContainText("忘れると、写しは開けません");
  const phrase = (await shown.locator("p.font-mono").innerText()).trim();
  expect(phrase).toMatch(/^([A-Z2-9]{4}-){7}[A-Z2-9]{4}$/);
  const layout = await page.evaluate(() => ({ viewport: innerWidth, document: document.documentElement.scrollWidth }));
  expect(layout.document).toBeLessThanOrEqual(layout.viewport);
  await expect(page.getByTestId("backup-problem")).toContainText("内蔵へは作りません");
  await expect(page.getByTestId("backup-last")).toContainText("まだありません");

  await shown.getByRole("button", { name: "控えました" }).click();
  await expect(page.getByTestId("backup-phrase")).toHaveCount(0);
  await page.reload();
  await expect(page.getByTestId("external-backup")).toContainText("戻す練習");
  expect(await page.content()).not.toContain(phrase);
  const state = await page.evaluate(() => fetch("/api/v1/system/backups", { credentials: "same-origin" }).then((r) => r.text()));
  expect(state).not.toContain(phrase);
  expect(state).not.toMatch(/"(key|salt|phrase)"/);

  await page.getByTestId("external-backup").getByRole("button", { name: "やめる" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "やめる" }).click();
  await expect(page.getByTestId("external-backup")).toContainText("いまは切です");
  expect(errors).toEqual([]);
});
