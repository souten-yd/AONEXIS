/** Nexarch の管制室の中のチームの詳細（案 E の段 2）: 進み具合・やり取り・成果・設定の 4 つのタブ。API はモック（架空のデータ）。
 *
 * 目的: 作り直す前はチームの「…」に 18 項目（入り切り・シート・画面の移動・作る・消す）が 1 列に並び、押すとすぐ変わった。
 * 設定を「設定」タブへ移して見出し・説明・スイッチ（今の値が見える）にし、危ない操作（止める・取り込む・片付ける・削除・
 * 閉じたチームをやめる）は確かめてから実行すること。要対応はどのタブでも上に出ること。名前を変える・片付けるが画面からできること。
 * 評価: ① タブの切り替えと中身 ② 「…」は 3 項目まで ③ スイッチが今の値を示し、押すと送った欄だけ PUT する ④ 危ない操作は確認の後に
 * API を呼ぶ ⑤ エキスパート切は 進め方・守り・通知 だけ、入で 担い手・上限と並列・板 ⑥ 320／390／1280px で横にはみ出さない。
 * 根拠: 2026-12-04 利用者「機能が増えてきて、意味が分からなくなった。全部をチームの三点リーダーにまとめるのではなく」。
 * 対象: feature:nexarch, file:frontend/src/features/commander/TeamDetail.tsx, file:frontend/src/features/commander/TeamSettings.tsx
 *
 * 撮影: NEXARCH_SHOTS=<フォルダ> で、前（作り直す前の画面）と後を <フォルダ>/{before,after}/<幅>-<場面>.png に残す。 */
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert, presetNexarchRoom } from "./support/expert";
import { IDS, makeWorld, mockRoom } from "./support/nexarchRoomMock";

const SHOTS = process.env.NEXARCH_SHOTS ?? "";
async function shot(page: Page, side: "before" | "after", width: number, name: string) {
  if (!SHOTS) return;
  mkdirSync(join(SHOTS, side), { recursive: true });
  await page.waitForTimeout(400);
  await page.screenshot({ path: join(SHOTS, side, `${width}-${name}.png`), fullPage: true });
}
const noOverflow = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
const tabButton = (page: Page, name: string | RegExp) => page.getByRole("group", { name: "チームの表示" }).getByRole("button", { name });
const setting = (page: Page, id: string) => page.locator(`[data-setting="${id}"]`);
const confirmDialog = (page: Page, text: string) => page.getByRole("alertdialog").or(page.getByRole("dialog")).filter({ hasText: text });

// 目的: 休んでいる機械のチームを止めた後、Nexarch の画面でも「起きたら止める」と分かり、「再開」で取りやめられること。
// 評価: 止める → 確かめる → 返事の文が出て、帯が待ちに変わり、「止める」が「再開」になる。横にはみ出さない。
// 対象: file:frontend/src/features/commander/LeaderTimeline.tsx, file:frontend/src/features/commander/TeamMachine.tsx, api:POST /api/v1/commander/teams/{team_id}/leader/stop。根拠: docs/remote-teams.md の 7。
test("休んでいる機械のチームを止める（詳細・320px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 320, height: 900 });
  await establishSession(page, context);
  const world = makeWorld();
  const team = world.full.find((row) => row.id === IDS.csv)!;
  const remote = { machine: "pc", name: "推論 PC", step: "running", uncommitted: false, left_out: [], problem: "", seen: Date.now() / 1000 - 300, closed: false, lost: "応答がありません" };
  Object.assign(team, { machine: "pc", remote });
  await mockRoom(page, world);
  await page.route(/\/leader\/stop$/, (route) => {
    team.remote = { ...remote, stopping: true };
    return route.fulfill({ json: { stopped: false, note: "推論 PC は休んでいるか、つながりません。起こさずに、次に起きた時に止めます" } });
  });
  await page.goto(`/commander?view=team&team=${IDS.csv}`);
  const detail = page.locator("[data-team-detail]");
  await detail.locator("[data-team-stop]").click();
  await confirmDialog(page, "止めますか").getByRole("button", { name: "止める", exact: true }).click();
  await expect(page.getByText("起こさずに、次に起きた時に止めます")).toBeVisible();
  await expect(detail.locator("[data-team-leader-run]")).toContainText("相手の機械が起きたら止めます");
  await expect(detail.locator("[data-team-remote]")).toContainText("推論 PC が次に起きた時に止めます");
  await expect(detail.locator("[data-team-stop]")).toHaveCount(0);
  await noOverflow(page);
  await page.screenshot({ path: "test-results/nexarch-remote-stopping-320.png" });
  await detail.locator("[data-team-resume]").first().click();
  await expect.poll(() => world.calls).toContain(`POST teams/${IDS.csv}/leader/resume`);
});

for (const [label, width, height] of [["320", 320, 900], ["390", 390, 900], ["1280", 1280, 1000]] as const) {
  test(`詳細のタブ ${label}px: 進み具合・やり取り・成果を分け、要対応は常に上。止める・取り込むは確かめる`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    const world = makeWorld();
    await mockRoom(page, world);
    await page.goto(`/commander?view=team&team=${IDS.csv}`);
    const detail = page.locator("[data-team-detail]");
    // 既定は進み具合。質問（要対応）はタブの上
    await expect(detail).toHaveAttribute("data-team-detail", "progress");
    await expect(detail.locator("[data-team-attention] [data-team-question]")).toBeVisible();
    await expect(detail.locator("[data-team-mission]")).toBeVisible();
    const attentionY = (await detail.locator("[data-team-attention]").boundingBox())!.y;
    expect(attentionY).toBeLessThan((await tabButton(page, "進み具合").boundingBox())!.y);
    // ② 「…」は 3 項目まで（会話を開く・Project Lab で開く・名前を変える）。設定は入っていない
    await detail.getByRole("button", { name: "チームの操作" }).click();
    await expect(page.getByRole("menuitem")).toHaveCount(2);
    await expect(page.getByRole("menuitem", { name: "名前を変える" })).toBeVisible();
    await shot(page, "after", width, "06-team-menu");
    await page.keyboard.press("Escape");
    await noOverflow(page);
    await shot(page, "after", width, "05-tab-progress");

    // 止めるは確かめてから
    await detail.locator("[data-team-stop]").click();
    await expect(confirmDialog(page, "止めますか")).toBeVisible();
    expect(world.calls).not.toContain(`POST teams/${IDS.csv}/leader/stop`);
    await confirmDialog(page, "止めますか").getByRole("button", { name: "やめる" }).or(confirmDialog(page, "止めますか").getByRole("button", { name: "キャンセル" })).click();
    expect(world.calls).not.toContain(`POST teams/${IDS.csv}/leader/stop`);

    // やり取り: 依頼・計画・出来事・伝える。質問はここでも上に出たまま
    await tabButton(page, "やり取り").click();
    await expect(detail.locator("[data-team-request]")).toContainText("棚卸しの結果を CSV で");
    await expect(detail.locator("[data-team-plan]")).toContainText("計画（4 件）");
    await expect(detail.locator('[data-team-timeline-row="ask"]')).toBeVisible();
    await expect(detail.locator("[data-team-note-open]")).toBeVisible();        // 走っている間は「伝える」
    await expect(detail.locator('[data-team-ask="add"]')).toHaveCount(0);
    await expect(detail.locator("[data-team-attention] [data-team-question]")).toBeVisible();
    await expect(detail.locator("[data-team-mission]")).toHaveCount(0);
    await noOverflow(page);
    await shot(page, "after", width, "07-tab-talk");

    // 成果: まだ無ければその旨。作業場所はここ
    await tabButton(page, /成果/).click();
    await expect(detail.locator("[data-team-result-empty]")).toBeVisible();
    await expect(detail.locator("[data-team-workdir]")).toContainText("在庫管理アプリ");

    // 完了したチーム: 成果のタブに印。取り込むは確かめてから
    await page.goto(`/commander?view=team&team=${IDS.login}`);
    await expect(tabButton(page, /成果/)).toContainText("●");
    await tabButton(page, /成果/).click();
    await expect(detail.locator("[data-team-result-checks]")).toHaveText("合格");
    await noOverflow(page);
    await shot(page, "after", width, "08-tab-result");
    await detail.locator("[data-team-land]").click();
    await expect(confirmDialog(page, "取り込みますか")).toBeVisible();
    expect(world.calls).not.toContain(`POST teams/${IDS.login}/leader/land`);
    await confirmDialog(page, "取り込みますか").getByRole("button", { name: "取り込む" }).click();
    await expect(page.getByText("元のブランチへ取り込みました")).toBeVisible();
    expect(world.calls).toContain(`POST teams/${IDS.login}/leader/land`);
    // 止まっているチームのやり取りには「頼み足す」
    await tabButton(page, "やり取り").click();
    await expect(detail.locator('[data-team-ask="add"]')).toBeVisible();
  });

  test(`詳細の設定 ${label}px: 見出しごとのスイッチ。危ない操作は確かめる。名前を変える・片付ける`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    const world = makeWorld();
    await mockRoom(page, world);
    await page.goto(`/commander?view=team&team=${IDS.order}`);
    const detail = page.locator("[data-team-detail]");
    await tabButton(page, "設定").click();
    // ⑤ エキスパート切: 進め方・守り・通知・危ない操作 だけ
    await expect(detail.locator("[data-setting-group]")).toHaveCount(4);
    for (const id of ["way", "guard", "notify", "danger"]) await expect(detail.locator(`[data-setting-group="${id}"]`)).toBeVisible();
    await expect(detail.locator("[data-setting-expert-hint]")).toBeVisible();
    // ③ スイッチは今の値を示す。押すと送った欄だけ変える
    const closed = setting(page, "local_only").getByRole("switch");
    await expect(closed).toHaveAttribute("aria-checked", "false");
    await expect(setting(page, "autonomy").getByRole("switch")).toHaveAttribute("aria-checked", "true");
    for (const sw of await detail.getByRole("switch").all()) expect((await sw.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await noOverflow(page);
    await shot(page, "after", width, "09-tab-settings");
    await closed.click();
    await expect(page.getByText("閉じたチームにしました")).toBeVisible();
    expect(world.calls).toContain(`PUT teams/${IDS.order} {"local_only":true}`);
    await expect(closed).toHaveAttribute("aria-checked", "true");
    await expect(setting(page, "web_research").getByRole("switch")).toBeDisabled();   // 閉じたチームは Web を使わない
    // ④ 守りを外す向き（閉じたチームをやめる）は確かめる
    await closed.click();
    await expect(confirmDialog(page, "閉じたチームをやめますか")).toBeVisible();
    expect(world.calls).not.toContain(`PUT teams/${IDS.order} {"local_only":false}`);
    await confirmDialog(page, "閉じたチームをやめますか").getByRole("button", { name: "やめる", exact: true }).click();
    await expect.poll(() => world.calls).toContain(`PUT teams/${IDS.order} {"local_only":false}`);
    // 通知
    await setting(page, "notify").getByRole("switch").click();
    await expect.poll(() => world.calls).toContain(`PUT teams/${IDS.order}/notify {"notify":false}`);

    // 名前を変える（「…」）
    await detail.getByRole("button", { name: "チームの操作" }).click();
    await page.getByRole("menuitem", { name: "名前を変える" }).click();
    await page.getByLabel("チームの名前（40 文字まで）").fill("発注の一覧の速度改善");
    await page.getByRole("button", { name: "保存" }).click();
    await expect.poll(() => world.calls).toContain(`PUT teams/${IDS.order} {"name":"発注の一覧の速度改善"}`);
    await expect(detail.locator("[data-team-name]")).toHaveText("発注の一覧の速度改善");

    // 片付ける: 確かめてから。終わったら「終わった」へ移る
    await detail.locator("[data-team-close]").click();
    await expect(confirmDialog(page, "片付けますか")).toBeVisible();
    expect(world.calls).not.toContain(`POST teams/${IDS.order}/close`);
    await confirmDialog(page, "片付けますか").getByRole("button", { name: "片付ける" }).click();
    await expect(page.getByText("片付けました")).toBeVisible();
    expect(world.calls).toContain(`POST teams/${IDS.order}/close`);
    // 削除も確かめる
    await tabButton(page, "設定").click();
    await detail.locator("[data-team-delete]").click();
    await expect(confirmDialog(page, "削除しますか")).toBeVisible();
  });
}

test("詳細 1280px エキスパート入: 担い手・上限と並列の設定と、進み具合の板が開く", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 1000 });
  await establishSession(page, context);
  await presetExpert(page, true);
  const world = makeWorld();
  await mockRoom(page, world);
  await page.goto(`/commander?view=team&team=${IDS.order}`);
  const detail = page.locator("[data-team-detail]");
  await expect(detail.locator('[data-team-column="doing"]')).toBeVisible();      // 板
  await tabButton(page, "設定").click();
  await expect(detail.locator("[data-setting-group]")).toHaveCount(6);
  await expect(detail.locator("[data-setting-expert-hint]")).toHaveCount(0);
  await expect(setting(page, "on_limit").getByRole("switch")).toHaveAttribute("aria-checked", "true");
  await setting(page, "on_limit").getByRole("switch").click();
  await expect.poll(() => world.calls).toContain(`PUT teams/${IDS.order} {"on_limit":"wait"}`);
  await setting(page, "parallel").getByRole("button", { name: "変える" }).click();
  await expect(page.getByRole("dialog").filter({ hasText: "同時並列の設定" })).toBeVisible();
  await page.keyboard.press("Escape");
  await noOverflow(page);
  await shot(page, "after", 1280, "10-settings-expert");
});

// 比較画像の「前」: 作り直す前の画面（切）。撮影のときだけ流す
for (const [width, height] of [[390, 900], [1280, 1000]] as const) {
  test(`詳細の比較画像（前）${width}px`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    test.skip(!SHOTS, "撮影のときだけ（NEXARCH_SHOTS）");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await presetNexarchRoom(page, false);
    await mockRoom(page, makeWorld());
    await page.goto(`/commander?view=team&team=${IDS.csv}`);
    await expect(page.locator("[data-team-mission]")).toBeVisible();
    await shot(page, "before", width, "05-tab-progress");     // 1 本の長い縦の流れ（質問は計画の下）
    await page.getByRole("button", { name: "チームの操作" }).click();
    await shot(page, "before", width, "06-team-menu");        // エキスパート切の「…」
    await page.keyboard.press("Escape");
    await page.goto(`/commander?view=team&team=${IDS.login}`);
    await expect(page.locator("[data-team-land]")).toBeVisible();
    await shot(page, "before", width, "08-tab-result");       // 結果は一番下・取り込むは確認なし
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.goto(`/commander?view=team&team=${IDS.order}`);
    await page.getByRole("button", { name: "チームの操作" }).click();
    await expect(page.getByRole("menuitem")).toHaveCount(18);
    await shot(page, "before", width, "09-tab-settings");     // 設定は「…」に 18 項目
  });
}
