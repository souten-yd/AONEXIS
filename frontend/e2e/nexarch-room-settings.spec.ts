/** Nexarch の設定（歯車・全体の既定）と、チームごとの上書き（案 E の段 3）。API はモック（架空のデータ）。
 *
 * 目的: 設定を「全体の既定」（歯車）と「このチームだけ」（チームの設定タブ）に分け、どこが既定と違うかが見えること。
 * 既定を変えたときの届き方（進め方・通知はすぐ／守り・担い手・上限と並列は次に頼むときから）が画面に書いてあること。
 * 評価: ① 歯車で設定が開き、見出しごとに届き方の説明がある ② スイッチが PUT /settings/team-default-values を送った項目だけで呼ぶ
 * ③ 守りを外す向きは確かめる ④ チームの設定に「既定どおり／このチームだけ」が出て、「既定へ戻す」が reset を送る
 * ⑤ 次に頼むときから効く項目は、チームの行に予告が出る ⑥ エキスパート切は 上限と並列 を隠す ⑦ 390／1280px で横にはみ出さない。
 * 根拠: 2026-12-04 利用者の判断「全体の既定の届き方: 項目で分ける」。それまでは設定 16 個のうち全体の既定を持つのは 2 個だった。
 * 対象: feature:nexarch, file:frontend/src/features/commander/NexarchSettings.tsx, file:frontend/src/features/commander/TeamSettings.tsx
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
const setting = (page: Page, id: string) => page.locator(`[data-setting="${id}"]`);
const PUT = "PUT settings/team-default-values";

for (const [label, width, height] of [["390", 390, 900], ["1280", 1280, 1000]] as const) {
  test(`Nexarch の設定 ${label}px: 全体の既定を歯車で決める。届き方が書いてあり、守りを外す向きは確かめる`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    const world = makeWorld();
    await mockRoom(page, world);
    await page.goto("/commander?view=team");
    await page.locator("[data-nexarch-settings-open]").click();
    const settings = page.locator("[data-nexarch-settings]");
    await expect(settings).toBeVisible();
    await expect(page.locator("[data-nexarch-room]")).toHaveCount(0);
    // ① 見出しと届き方。エキスパート切では 上限と並列 を隠す
    await expect(settings.locator('[data-setting-group="way"]')).toContainText("動いているチームにもすぐ届きます");
    await expect(settings.locator('[data-setting-group="guard"]')).toContainText("次に頼むときから効きます");
    await expect(settings.locator('[data-setting-group="limits"]')).toHaveCount(0);
    await expect(settings.locator("[data-setting-expert-hint]")).toBeVisible();
    await noOverflow(page);
    await shot(page, "after", width, "11-global-settings");

    // ② 進め方: すぐ届く（上書きしていない 9 チーム全部）
    await settings.locator('[data-setting="autonomy"]').getByRole("switch").click();
    await expect(page.getByText("既定を変えました（9 チームへ届けました）")).toBeVisible();
    expect(world.calls).toContain(`${PUT} {"autonomy":"ask"}`);
    // Web の調査を切に: このチームだけ禁止にしていた 1 チームは数えない（もう切）。残り 8
    await settings.locator('[data-setting="web_research"]').getByRole("switch").click();
    await expect(page.getByText("既定を変えました（8 チームへ届けました）")).toBeVisible();
    // 守り: 入にするのはそのまま。次に頼むときから
    const closed = settings.locator('[data-setting="local_only"]').getByRole("switch");
    await closed.click();
    await expect(page.getByText("既定を変えました（次に頼むときから効きます）")).toBeVisible();
    expect(world.calls).toContain(`${PUT} {"local_only":true}`);
    await expect(closed).toHaveAttribute("aria-checked", "true");
    // ③ 外す向きは確かめる
    await closed.click();
    await expect(page.getByRole("alertdialog").or(page.getByRole("dialog")).filter({ hasText: "既定からやめますか" })).toBeVisible();
    expect(world.calls).not.toContain(`${PUT} {"local_only":false}`);
    await page.getByRole("button", { name: "キャンセル" }).click();
    // アカウントの入口
    await setting(page, "accounts").getByRole("button", { name: "開く" }).click();
    await expect(page.getByRole("dialog").filter({ hasText: "アカウント" }).first()).toBeVisible();
    await page.keyboard.press("Escape");

    // ⑤ 戻って、動いているチームの設定を見る: 守りは「次に頼むときから」の予告。進め方は届いている
    await settings.locator("[data-settings-back]").click();
    await page.goto(`/commander?view=team&team=${IDS.order}`);
    await page.getByRole("group", { name: "チームの表示" }).getByRole("button", { name: "設定" }).click();
    await expect(setting(page, "autonomy").getByRole("switch")).toHaveAttribute("aria-checked", "false");
    await expect(setting(page, "autonomy").locator("[data-setting-inherit]")).toHaveAttribute("data-setting-inherit", "default");
    await expect(setting(page, "local_only").getByRole("switch")).toHaveAttribute("aria-checked", "false");
    await expect(setting(page, "local_only").locator('[data-setting-inherit="pending"]')).toContainText("次に頼むときから、全体の既定の「入」になります");
    await noOverflow(page);
    await shot(page, "after", width, "12-team-settings-inherit");

    // ④ このチームだけ変えた項目には印と「既定へ戻す」
    await page.goto(`/commander?view=team&team=${IDS.pdf}`);
    await page.getByRole("group", { name: "チームの表示" }).getByRole("button", { name: "設定" }).click();
    const own = setting(page, "web_research").locator('[data-setting-inherit="own"]');
    await expect(own).toContainText("このチームだけ");
    await own.getByRole("button", { name: "既定へ戻す" }).click();
    await expect(page.getByText("全体の既定へ戻しました")).toBeVisible();
    expect(world.calls).toContain(`PUT teams/${IDS.pdf} {"reset":["web_research"]}`);
    await expect(setting(page, "web_research").locator('[data-setting-inherit="default"]')).toBeVisible();
    // このチームで変えると印が付く
    await setting(page, "auto_resume").getByRole("switch").click();
    await expect(setting(page, "auto_resume").locator('[data-setting-inherit="own"]')).toBeVisible();
  });
}

test("Nexarch の設定 1280px エキスパート入: 上限と並列・スウォームの上限を既定にできる。チームの設定にも上限が出る", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 1000 });
  await establishSession(page, context);
  await presetExpert(page, true);
  const world = makeWorld();
  await mockRoom(page, world);
  await page.goto("/commander?view=team&settings=1");
  const settings = page.locator("[data-nexarch-settings]");
  await expect(settings.locator('[data-setting-group="limits"]')).toBeVisible();
  await setting(page, "swarm_limits").getByRole("button", { name: "変える" }).click();
  await page.getByLabel("担い手の上限（1〜8）").fill("4");
  await page.getByRole("button", { name: "保存" }).click();
  await expect.poll(() => world.calls).toContain(`${PUT} {"swarm_max":4,"swarm_day_tokens":3000000,"swarm_task_tokens":600000}`);
  await expect(setting(page, "swarm_limits")).toContainText("担い手 4 まで");
  await setting(page, "parallel").getByRole("button", { name: "変える" }).click();
  await page.getByLabel("同時に走らせる仕事の数（1〜8）").fill("5");
  await page.getByRole("button", { name: "保存" }).click();
  await expect.poll(() => world.calls).toContain(`${PUT} {"max_parallel":5,"local_parallel":1}`);
  await noOverflow(page);
  await shot(page, "after", 1280, "13-global-settings-expert");

  // チームの設定: スウォームの上限が画面に出る（前は API だけ）。変えた欄だけ送る
  await page.goto(`/commander?view=team&team=${IDS.order}`);
  await page.getByRole("group", { name: "チームの表示" }).getByRole("button", { name: "設定" }).click();
  await expect(setting(page, "parallel").locator('[data-setting-inherit="pending"]')).toContainText("同時に 5・ローカル 1");
  await setting(page, "swarm_limits").getByRole("button", { name: "変える" }).click();
  await page.getByLabel("1 仕事のトークンの上限").fill("900000");
  await page.getByRole("button", { name: "保存" }).click();
  await expect.poll(() => world.calls).toContain(`PUT teams/${IDS.order} {"swarm_task_tokens":900000}`);
});

// 比較画像の「前」: 作り直す前の画面（切）。全体の設定は Nexarch の「…」、既定にできるのはチームリーダー・役割・保存先だけ
for (const [width, height] of [[390, 900], [1280, 1000]] as const) {
  test(`Nexarch の設定の比較画像（前）${width}px`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    test.skip(!SHOTS, "撮影のときだけ（NEXARCH_SHOTS）");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await presetNexarchRoom(page, false);
    await mockRoom(page, makeWorld());
    await page.goto("/commander?view=team");
    await page.getByRole("button", { name: "その他の操作" }).click();
    await shot(page, "before", width, "11-global-settings");          // 全体の設定は「…」
    await page.getByRole("menuitem", { name: "チームの既定（チームリーダー・保存先）" }).click();
    await shot(page, "before", width, "11b-team-defaults-sheet");     // 既定にできるのはチームリーダー・役割・保存先だけ
    await page.keyboard.press("Escape");
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.goto(`/commander?view=team&team=${IDS.pdf}`);
    await page.getByRole("button", { name: "チームの操作" }).click();
    await shot(page, "before", width, "12-team-settings-inherit");    // チームの設定は「…」。既定と違う所は見えない
  });
}

for (const [label, width, height] of [["320", 320, 800], ["1280", 1280, 1000]] as const) {
  test(`OpenCode の守り ${label}px: リーダーが OpenCode のチームは替えた理由が出る・関所はチームごとに入切できる`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await presetExpert(page, true);
    const world = makeWorld();
    const team = world.full.find((t) => t.id === IDS.order);
    Object.assign(team!, {
      leader: { kind: "headless", cli: "opencode", account: "default", model: "", effort: "" },
      leader_effective: { kind: "headless", cli: "codex", account: "default", model: "", effort: "" },
      leader_notice: "設定のチームリーダー（OpenCode）は使えないので Codex で動かします。OpenCode のチームリーダーは、箱の外で動くため、箱の中へ移せるまで使えません。",
      opencode_egress: "default",
    });
    await mockRoom(page, world);
    await page.goto(`/commander?view=team&team=${IDS.order}`);
    await page.getByRole("group", { name: "チームの表示" }).getByRole("button", { name: "設定" }).click();
    // 守り: 関所はチームごとに入・切（全体に従うが初期）。変えた欄だけ送る
    const select = page.getByLabel("OpenCode の外向きの関所");
    await expect(select).toHaveValue("default");
    await select.selectOption("on");
    await expect.poll(() => world.calls).toContain(`PUT teams/${IDS.order} {"opencode_egress":"on"}`);
    await noOverflow(page);
    await shot(page, "after", width, "21-opencode-egress");
    // リーダーを任命する画面: OpenCode が選択肢に無く、替えた理由が出る
    await page.locator("[data-setting='leader']").getByRole("button", { name: "任命" }).click();
    await expect(page.locator("[data-leader-notice]").first()).toContainText("OpenCode のチームリーダーは");
    await expect(page.locator("#leader-cli option[value='opencode']")).toHaveCount(0);
    await shot(page, "after", width, "22-leader-sheet");
    await noOverflow(page);
  });
}

for (const width of [320, 1280]) {
  // 目的: チームを動かす機械の既定を選べ、頼むときに 1 回だけ変えられること。ほかに任せられる機械が無ければ、欄を出さないこと。
  // 評価: ① 設定に欄が出て、選ぶと PUT が飛ぶ ② 管制室の「頼む」は既定の機械で頼み、1 回だけ変えられる ③ 登録が無ければどちらにも出ない ④ はみ出さない。
  // 対象: file:frontend/src/features/commander/TeamMachine.tsx, api:PUT /api/v1/commander/settings/team-machine。根拠: docs/remote-teams.md「動かす機械」。
  test(`チームを動かす機械の既定（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const world = makeWorld();
    await mockRoom(page, world);
    await page.goto("/commander?view=team");
    await expect(page.locator("[data-room-ask]")).toBeVisible();
    await expect(page.locator("[data-team-machine]")).toHaveCount(0);                 // ③ 今と同じ見た目
    world.machines = { default: "", here: { ready: true, reason: "", closed_reason: "" }, recommended: "", opencode: true,
      machines: [{ id: "pc", name: "推論 PC", ready: true, reason: "", closed_reason: "", asleep: true, busy: false }] };
    await page.reload();
    await page.locator("[data-nexarch-settings-open]").click();
    await setting(page, "machine").getByLabel("チームを動かす機械").selectOption("pc");
    await expect.poll(() => world.calls).toContain("PUT settings/team-machine pc");
    await noOverflow(page);
    await page.screenshot({ path: `test-results/team-machine-settings-${width}.png` });
    await page.locator("[data-settings-back]").click();
    const ask = page.locator("[data-room-ask]");
    await expect(ask.getByLabel("動かす機械")).toHaveValue("pc");
    await noOverflow(page);
    await page.screenshot({ path: `test-results/team-machine-ask-${width}.png` });
    await ask.getByLabel("チームリーダーに頼む").fill("入荷の検品の画面を作る");
    await ask.locator("[data-room-ask-submit]").click();
    await expect.poll(() => world.calls).toContain("任せた機械 pc");
  });
}
