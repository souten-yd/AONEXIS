/**
 * 目的: ターミナルのセッション一覧の各カードが、前面のプログラム・ディレクトリ・生きた状態を示し、幅に収まる。
 * 評価: カードにディレクトリ（~）・オートメーション設定・セッション削除（確認ダイアログ）が出て、余計なメニュー
 *       が無い。
 * 対象: feature:terminal, route:ui-terminal-ws
 */
import { expect, test } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

test("Terminal overview identifies the foreground program, directory, and live state", async ({ page }) => {
  test.setTimeout(60_000);
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  await page.setViewportSize({ width: 320, height: 700 });
  await page.goto("/terminal");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page.getByLabel("ユーザー名")).toBeHidden();
  await page.goto("/terminal");
  await expect(page.getByRole("heading", { name: "Terminal" })).toBeVisible();
  await page.evaluate(() => localStorage.setItem("control-deck:terminal-geometry-debug", "1"));

  const sessionId = await page.evaluate(async () => {
    const response = await fetch("/api/v1/terminals", {
      method: "POST", credentials: "same-origin", headers: { "X-Requested-With": "ControlDeck" },
    });
    if (!response.ok) throw new Error(await response.text());
    return (await response.json() as { id: string }).id;
  });

  try {
    await page.reload();
    const initialCard = page.getByRole("listitem").filter({ hasText: `#${sessionId.slice(0, 6)}` });
    await expect(initialCard).toContainText("Shell ready");
    await expect(initialCard).toContainText("~");
    await expect(initialCard.getByRole("button", { name: /オートメーション設定$/ })).toContainText("🔧");
    await expect(initialCard.getByRole("button", { name: /セッションを削除$/ })).toContainText("🗑️");
    await expect(initialCard.getByRole("button", { name: /menu$/ })).toHaveCount(0);
    await initialCard.getByRole("button", { name: /セッションを削除$/ }).click();
    const deleteDialog = page.getByRole("alertdialog", { name: "セッションを終了しますか？" });
    await expect(deleteDialog).toBeVisible();
    await deleteDialog.getByRole("button", { name: "キャンセル" }).click();
    await initialCard.getByRole("button", { name: "Connect" }).click();
    await expect.poll(() => page.evaluate(() => Boolean((window as typeof window & { __controlDeckTerminalTest?: unknown }).__controlDeckTerminalTest))).toBe(true);
    await expect.poll(() => page.evaluate(() => {
      const target = window as typeof window & { __controlDeckTerminalTest?: { connectionState: () => { state?: unknown } } };
      return target.__controlDeckTerminalTest?.connectionState().state;
    }), { timeout: 10_000 }).toBe("LIVE");
    await page.evaluate(() => {
      const target = window as typeof window & { __controlDeckTerminalTest?: { sendInputForTest: (value: string) => void } };
      target.__controlDeckTerminalTest?.sendInputForTest("cd /tmp && sleep 30\r");
    });
    await expect.poll(() => page.evaluate(async (id) => {
      const response = await fetch("/api/v1/terminals", { credentials: "same-origin" });
      const sessions = (await response.json() as { sessions: Array<{ id: string; program: string; cwd: string; workload: string }> }).sessions;
      const current = sessions.find((item) => item.id === id);
      return current ? `${current.program}|${current.cwd}|${current.workload}` : "missing";
    }, sessionId)).toBe("sleep|/tmp|running");
    await expect(page.getByText("Foreground sleep", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "ターミナルを閉じる" }).click();
    const runningCard = page.getByRole("listitem").filter({ hasText: `#${sessionId.slice(0, 6)}` });
    await expect(runningCard).toContainText("sleep");
    await expect(runningCard).toContainText("/tmp");
    await expect(runningCard).toContainText("Foreground active");
    // 一覧は 30167f2 で詰めた形（「最終活動」「作成」の見出しは無い）。カードが Connect ごと幅に収まることを見る。
    const fits = await runningCard.evaluate((card) => {
      const box = card.getBoundingClientRect();
      const connect = card.querySelector<HTMLElement>("[data-terminal-connect]")!.getBoundingClientRect();
      return connect.right <= box.right && box.right <= document.documentElement.clientWidth;
    });
    expect(fits).toBe(true);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
  } finally {
    await page.evaluate(async (id) => {
      await fetch(`/api/v1/terminals/${id}`, {
        method: "DELETE", credentials: "same-origin", headers: { "X-Requested-With": "ControlDeck" },
      });
      localStorage.removeItem("control-deck:terminal-geometry-debug");
    }, sessionId);
  }
});

/** 評価: 一覧を読めない（503）とき「セッションはありません」と言わず、理由と「読み直す」を出す。一度読めた後の 503 では、出ている一覧を消さない。 */
test("一覧を読めないときは、端末が無いとも消えたとも言わない", async ({ page }) => {
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  let broken = true;
  let asked = 0;
  const row = { id: "01234567", name: "cd-01234567", created_at: 1, attached: false, persistent: true, program: "zsh", cwd: "/tmp/kept", pid: 1, activity_at: 1, alive: true, workload: "idle", engine: "v1" };
  await page.route("**/api/v1/terminals", (route) => {
    asked += 1;
    return broken ? route.fulfill({ status: 503, json: { detail: "ターミナルの一覧を読めませんでした" } }) : route.fulfill({ json: { tmux: true, sessions: [row] } });
  });
  await page.goto("/terminal");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page.getByLabel("ユーザー名")).toBeHidden();
  await page.goto("/terminal");
  await expect(page.getByText("ターミナルの一覧を読めませんでした")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(/セッションはありません/)).toHaveCount(0);
  broken = false;
  await page.getByRole("button", { name: "読み直す" }).click();
  await expect(page.getByText("/tmp/kept").first()).toBeVisible();
  broken = true;
  const before = asked;
  await expect.poll(() => asked, { timeout: 25_000 }).toBeGreaterThan(before);
  await page.waitForTimeout(500);
  await expect(page.getByText("/tmp/kept").first()).toBeVisible();
});
