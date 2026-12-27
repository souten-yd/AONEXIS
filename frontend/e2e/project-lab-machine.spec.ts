/** 目的: Project Lab の「実行」で動かす機械を選べて、動かしている機械の名前が実行の記録に出ること。
 *        この機械でしか動かせない物は理由が読め、使える機械がこの機械だけなら、選択を出さず今までと同じ見た目のままであること。
 *  評価: API（/placement・/project-lab）を差し替えた状態を実画面で見て、送る本文を確かめる。1280px と 320px で横にはみ出さない。
 *  対象: file:frontend/src/features/projectlab/RunMachine.tsx, file:frontend/src/pages/ProjectLab.tsx
 *  根拠: 2026-12-28 の評価「Project Lab の『実行』に機械の選択が無い（この機械で走るだけ）」。docs/distributed-work.md「入口」。 */
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const machine = (id: string, name: string, awake = true) => ({ id, name, here: id === "local", os: "linux", arch: "x86_64", awake, wakeable: !awake, wake_s: null, cores: 8, load: 0.1,
  memory_free_gb: 8, memory_total_gb: 32, slots: null, tools: {}, allows: { work: true, teams: true, addons: [] }, hand: true, reason: "" });
const placement = (pc: string) => ({
  machines: [machine("local", "司令塔"), machine("pc", "推論 PC", false), machine("game", "ゲーム PC")],
  kinds: [{ kind: "run", modes: ["auto", "fixed"], label: "頼まれたコマンド", setting: { mode: "auto", machines: [], spread: "auto", wake: true }, now: { machines: ["local"], why: "" },
    choices: [{ machine: "local", ok: true, reason: "" }, { machine: "pc", ok: !pc, reason: pc }, { machine: "game", ok: false, reason: "許可がありません" }] }],
});
const profile = (id: string, label: string, type: string) => ({ id, label, type, command: ["python3", "a.py"], cwd: ".", environmentNames: [], secretRefs: [], artifacts: [] });
const summary = { id: "app", name: "app", description: "", createdBy: null, modifiedAt: "2026-12-28T06:00:00+00:00", technologies: ["Python"], git: { branch: "main", dirty: false }, diagnostics: [],
  capabilities: {}, artifactCount: 1, profileCount: 2 };
const detail = { ...summary, path: "/CodeDEV/app", manifest: { schemaVersion: 1, name: "app", description: "", profiles: [profile("test", "試験", "test"), profile("site", "画面", "web")] },
  artifacts: [{ path: "a.py", name: "a.py", kind: "code", mimeType: "text/x-python", size: 10, modifiedAt: "2026-12-28T06:00:00+00:00", previewText: "print(1)", runnable: true }],
  staysHere: { site: "画面や通信を待ち受けるサーバーなので、この機械で動かします" } };

async function open(page: Page, pc = "") {
  const started: Record<string, unknown>[] = [], runs: Record<string, unknown>[] = [];
  const start = (profileId: string) => (route: { request: () => { postDataJSON: () => unknown }; fulfill: (r: object) => Promise<void> }) => {
    started.push(route.request().postDataJSON() as Record<string, unknown>);
    runs.unshift({ id: started.length, projectId: "app", projectName: "app", profileId, profileType: "file", status: "RUNNING", command: ["python3", "./a.py"], environmentNames: [], machine: "推論 PC",
      timeoutSeconds: 300, result: "", exitCode: null, error: "", startedAt: "2026-12-28T06:00:00+00:00", finishedAt: null, elapsedMs: null, previewUrl: null, previewReady: false, artifacts: [] });
    return route.fulfill({ status: 201, json: runs[0] });
  };
  await page.route("**/api/v1/placement", (r) => r.fulfill({ json: placement(pc) }));
  await page.route(/\/api\/v1\/project-lab\/settings$/, (r) => r.fulfill({ json: { allow_external_preview: false, project_root: "/CodeDEV" } }));
  await page.route(/\/api\/v1\/project-lab\/projects$/, (r) => r.fulfill({ json: [summary] }));
  await page.route(/\/api\/v1\/project-lab\/projects\/app$/, (r) => r.fulfill({ json: detail }));
  await page.route(/\/api\/v1\/project-lab\/projects\/app\/previews\//, (r) => r.fulfill({ json: { path: "a.py", previewText: "print(1)", structuredPreview: null } }));
  await page.route(/\/api\/v1\/project-lab\/projects\/app\/file-runs$/, start("file:a.py"));
  await page.route(/\/api\/v1\/project-lab\/projects\/app\/runs$/, start("test"));
  await page.route(/\/api\/v1\/project-lab\/runs\?/, (r) => r.fulfill({ json: runs }));
  await page.route(/\/api\/v1\/project-lab\/runs\/\d+\/logs$/, (r) => r.fulfill({ json: { runId: 1, logs: "推論 PC: 起こしています" } }));
  await page.goto("/project-lab");
  await expect(page.getByRole("button", { name: "実行", exact: true })).toBeVisible();
  return started;
}
const fits = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

for (const [width, height] of [[1280, 900], [320, 700]] as const) {
  test(`実行する機械を選ぶ（${width}px）`, async ({ page, context }, info) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    const started = await open(page);
    const pick = page.getByLabel("動かす機械", { exact: true });
    await expect(pick).toHaveValue("");
    await expect(pick.locator("option")).toHaveText(["仕事の配り方のとおり", "この機械（司令塔）", "推論 PC（寝ています。起こしてから始めます）"]);      // 許可の無い機械は並べない
    await pick.selectOption("pc");
    await expect(page.getByText("作ったファイルは、このプロジェクトには入りません。")).toBeVisible();
    expect((await pick.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await fits(page);
    await page.screenshot({ path: info.outputPath("dock.png") });
    await page.getByRole("button", { name: "実行", exact: true }).click();
    expect(started).toEqual([{ path: "a.py", timeout_seconds: 300, on: "pc" }]);
    const sheet = page.getByRole("dialog", { name: "実行" });
    await expect(sheet.locator("[data-run-on]")).toHaveText("推論 PC");
    await expect(sheet.getByText("推論 PC: 起こしています")).toBeVisible();
    await fits(page);
    await page.screenshot({ path: info.outputPath("runs.png") });
  });

  test(`この機械でしか動かせない物は理由を出す（${width}px）`, async ({ page, context }, info) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    const started = await open(page);
    await page.getByLabel("動かす機械", { exact: true }).selectOption("pc");
    await page.getByRole("button", { name: "その他の操作" }).click();
    await page.getByRole("menuitem", { name: "プロジェクト情報" }).click();
    const sheet = page.getByRole("dialog", { name: "プロジェクト情報" });
    await expect(sheet.locator("[data-run-stays]")).toHaveText(["画面や通信を待ち受けるサーバーなので、この機械で動かします"]);
    await sheet.locator("[data-run-stays]").scrollIntoViewIfNeeded();
    await fits(page);
    await page.screenshot({ path: info.outputPath("info.png") });
    await sheet.getByRole("button", { name: "起動" }).click();
    await expect.poll(() => started).toEqual([{ profile_id: "site", timeout_seconds: 3600, on: "" }]);      // 選んだ機械へは送らない
  });

  test(`使える機械がこの機械だけなら、今までと同じ（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    const answered = page.waitForResponse("**/api/v1/placement");
    const started = await open(page, "応答しません");
    await answered;
    await expect(page.getByLabel("動かす機械", { exact: true })).toHaveCount(0);
    await expect(page.locator("[data-run-stays]")).toHaveCount(0);
    await page.getByRole("button", { name: "実行", exact: true }).click();
    await expect.poll(() => started).toEqual([{ path: "a.py", timeout_seconds: 300, on: "" }]);
  });
}
