/** 目的: ほかの機械に許す物のうち、端末だけを別に選べる。前から許してある機械は、人が選ぶまで前のまま使え、続けるか外すかを 1 回で選べる。
 *       端末を許されていない側の画面は、聞く前に理由を出し、押しても動かないボタンを出さない。
 *  評価: 許しの口と 2 台を模擬し、送った中身・出る文・頼みが出ないことを見る。幅 320・390・1280・1440 の写真を残し、横にはみ出さない。
 *  対象: file:frontend/src/features/settings/AddonLendingSettings.tsx, file:frontend/src/pages/Terminal.tsx, file:frontend/src/features/workflows/RunCommandSheet.tsx, file:frontend/src/features/commander/FarConsoles.tsx
 *  根拠: 2027-01-02 の改修の段 S1。利用者は司令塔の画面から推論 PC の端末を毎日使っているので、更新だけで使えなくならないこと。約束は docs/one-desk.md。 */
import { expect, test, type Page } from "@playwright/test";
import { Desk, message } from "./support/desk";
import { establishSession, hasSession } from "./support/session";

const WHY = "推論PC の端末を使う許可がありません。推論PC の「設定 › まかせ方 › くわしく › 別の機械 › ほかの機械へ貸す」で、「端末と CLI」を許すと使えます";
const fits = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
const shot = async (page: Page, name: string, width: number) => { await page.screenshot({ path: `test-results/shell-${name}-${width}.png` }); await fits(page); };

test.beforeEach(async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
});

for (const width of [320, 390, 1280, 1440]) {
  const size = { width, height: width < 1000 ? 780 : 900 };

  test(`前からの許し（${width}px）: 続けるか外すかを選べ、外す前に何が止まるかを言う`, async ({ page }) => {
    await page.setViewportSize(size);
    const things = { addons: [], teams: true, work: true, desk: true, shell: true, power: true };
    const row = { id: "mac", name: "司令塔", ...things, approved_at: 1_790_000_000, approved_by: "admin", owner_ok: true, last_used_at: Date.now() / 1000, active_runs: 0, desk_open: { 端末: 2, プログラム: 1 }, shell_open: { 端末: 2 }, carried: true };
    const view = { pending: [], borrowers: [row], addons: [] }, sent: unknown[] = [];
    await page.route(/\/api\/v1\/addon-lending(\/mac)?$/, (route) => {
      if (route.request().method() === "PUT") { sent.push(route.request().postDataJSON()); Object.assign(row, route.request().postDataJSON(), { carried: false }); }
      return route.fulfill({ json: view });
    });
    await page.goto("/settings/nodes");
    const carried = page.getByTestId("lend-carried");
    await expect(carried).toContainText("司令塔 は、前からの許しで、この機械の端末と CLI も使えます。");
    await carried.scrollIntoViewIfNeeded();
    await shot(page, "carried", width);
    await carried.getByRole("button", { name: "端末を外す" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("まだ動いている物も止まります（端末 2 つ）。ファイル・プロジェクト・会話は、今までどおり使えます。");
    await shot(page, "drop", width);
    await dialog.getByRole("button", { name: "やめる" }).click();
    expect(sent).toEqual([]);
    await carried.getByRole("button", { name: "続ける" }).click();
    await expect(carried).toHaveCount(0);
    expect(sent).toEqual([things]);
    row.carried = true;
    await page.reload();
    await carried.getByRole("button", { name: "端末を外す" }).click();
    await dialog.getByRole("button", { name: "端末を外す" }).click();
    await expect(carried).toHaveCount(0);
    expect(sent[1]).toEqual({ ...things, shell: false });

    Object.assign(row, { shell: true });
    await page.reload();
    await page.getByRole("button", { name: "貸す物を変える" }).click();
    const mine = page.getByTestId("addon-borrower");
    const shell = mine.getByRole("checkbox", { name: "この機械の端末と CLI も、相手の画面から使わせる" });
    await shell.click();
    await expect(page.getByText("保存すると、司令塔 が始めて、まだ動いている物も止まります（端末 2 つ）。")).toBeVisible();
    await shell.scrollIntoViewIfNeeded();
    await shot(page, "edit", width);
    await shell.click();
    await mine.getByRole("checkbox", { name: "この機械のファイル・プロジェクト・会話を、そのまま使わせる" }).click();          // 端末だけは残せない
    await expect(shell).not.toBeChecked();
    await expect(shell).toBeDisabled();
  });

  test(`つなぐ（${width}px）: 端末は切で見せ、切だと何が出来ないかを言う`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.goto("/settings/nodes");
    const card = page.getByTestId("link-offer");
    await expect(card.getByRole("checkbox", { name: "この機械の端末と CLI も、相手の画面から使わせる" })).not.toBeChecked();
    await expect(card.getByText(/コンソールを開けません/)).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    await shot(page, "offer", width);
  });

  test(`端末を許されていない機械（${width}px）: 端末・実行・コンソールは、聞く前に理由を出す`, async ({ page }) => {
    await page.setViewportSize(size);
    const desk = new Desk();
    desk.set("ready", { shell_refusal: WHY });
    desk.pc.chats[0].messages.push(message("code", "assistant", "次を実行してください。\n\n```sh\necho 1\n```"));
    await desk.install(page);
    await page.goto("/terminal?on=pc");
    await expect(page.getByTestId("terminal-refusal")).toContainText(WHY);
    await expect(page.getByRole("button", { name: /セッション/ })).toHaveCount(0);
    await shot(page, "terminal", width);
    expect(desk.log.filter((call) => call.path.startsWith("/terminals") && (call.on === "" || call.method !== "GET"))).toEqual([]);          // 開く頼みは出ず、手元へも行かない
    await page.getByLabel("端末を開く機械").selectOption("");
    await expect(page.getByRole("button", { name: /セッションを開始/ }).first()).toBeVisible();          // 手元の端末は、そのまま

    await page.evaluate((id) => localStorage.setItem("cd-chat-conversation@pc", id), desk.pc.chats[0].id);
    await page.goto("/assistant?on=pc");
    await page.getByTestId("code-run").first().click();
    await expect(page.getByTestId("run-command-refusal")).toHaveText(WHY);
    await expect(page.getByTestId("run-command-confirm")).toBeDisabled();
    await shot(page, "run", width);

    await page.goto("/commander");
    await expect(page.getByTestId("far-console-refusal")).toHaveText(WHY);
    await page.getByTestId("far-console-refusal").scrollIntoViewIfNeeded();
    await shot(page, "consoles", width);
    expect(desk.log.filter((call) => call.on === "pc" && /terminals|commander/.test(call.path) && call.method !== "GET")).toEqual([]);
  });
}
