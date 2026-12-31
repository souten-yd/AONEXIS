// 目的: ほかの機械（推論 PC・ゲーム PC）で動くコンソール（Claude Code・Codex・OpenCode）の様子が、手元の Nexarch のコンソールの画面に、機械の名前と状態つきで並ぶこと。
//       読むのは起きている機械だけで、寝ている機械へは聞かない（起こさない）。使える機械が無い・相手にコンソールが無いときは、画面に何も足さない。320px でもはみ出さないこと。
// 根拠: docs/design-board-and-cli.md 3.1。2026-12-28 利用者「CLI はそれぞれの別のコンピューターで起動して、情報を Mac mini に集約する」。
// 対象: feature:nexarch, feature:one-desk, route:/commander, api:GET /api/v1/at
// 評価: 相手の機械は page.route で模擬する（相手の口が本当に通すことは backend/tests/test_desk.py、2 台での確かめは別に行う）。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const far = (id: string, cli: string, state: string, more: Record<string, unknown> = {}) => ({
  id, name: id, created_at: 1, attached: false, persistent: true, engine: "v1", program: cli, cwd: "/data/projects/とても長い名前のプロジェクト_2026_最終版", pid: 1, activity_at: 1, alive: true,
  workload: "idle", commander_cli: cli, commander_account: "default", commander_state: state, commander_last_line: "テストを 12 件直しました。次は画面の確認に進みます。", ...more,
});

async function install(page: Page, machines: unknown[], consoles: Record<string, unknown[]>, asked: string[]) {
  await page.route(/\/api\/v1\/at$/, (route) => route.fulfill({ json: machines }));
  await page.route(/\/api\/v1\/at\/(\w+)\/commander\/consoles$/, (route) => {
    const machine = /\/at\/(\w+)\//.exec(new URL(route.request().url()).pathname)![1];
    asked.push(machine);
    return route.fulfill({ json: { consoles: consoles[machine] ?? [] } });
  });
}

test.describe("ほかの機械のコンソール", () => {
  test.beforeEach(async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await establishSession(page, context);
  });

  test("起きている機械のコンソールが、機械の名前と状態つきで並ぶ。寝ている機械へは聞かない", async ({ page }) => {
    const asked: string[] = [];
    await install(page, [
      { id: "pc", name: "推論 PC", state: "ready", can_wake: false, message: "" },
      { id: "game", name: "ゲーム PC", state: "asleep", can_wake: true, message: "眠っています" },
    ], { pc: [far("cdterm-a", "codex", "waiting"), far("cdterm-b", "claude", "limited", { commander_workdir_name: "画面の直し" })], game: [far("cdterm-c", "codex", "working")] }, asked);
    await page.goto("/commander");
    const rows = page.getByTestId("far-console");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText("推論 PC");
    await expect(rows.nth(0)).toContainText("入力待ち");
    await expect(rows.nth(1)).toContainText("上限で停止");
    await expect(rows.nth(1)).toContainText("画面の直し");
    await expect(page.getByTestId("far-consoles")).not.toContainText("ゲーム PC");
    expect(asked).not.toContain("game");
    await page.setViewportSize({ width: 320, height: 700 });
    await expect(rows).toHaveCount(2);
    expect(await overflow(page)).toBeLessThanOrEqual(1);
  });

  test("使える機械が無い・相手にコンソールが無いときは、何も足さない", async ({ page }) => {
    const asked: string[] = [];
    await install(page, [], {}, asked);
    await page.goto("/commander");
    await expect(page.getByRole("heading", { name: "Nexarch" }).or(page.getByText("コンソール").first())).toBeVisible();
    await expect(page.getByTestId("far-consoles")).toHaveCount(0);
    await install(page, [{ id: "pc", name: "推論 PC", state: "ready", can_wake: false, message: "" }], { pc: [] }, asked);
    await page.reload();
    await expect.poll(() => asked).toContain("pc");
    await expect(page.getByTestId("far-consoles")).toHaveCount(0);
  });
});
