// 目的: 使える機械があるときだけ、Files の行のメニューと Project Lab の情報の面に「推論 PC へ写す」、会話の＋に「推論 PC のファイル」が出ること。
//       入れ先・ファイルを相手の一覧から選べ、頼みがその機械・その道で送られ、進み・結果・写さなかった物・断りの文が読めて、中止できること。
//       寝ている機械は、理由と「起こして開く」が出て、勝手に起こさず、起きたら一覧が開くこと。320px と 1280px・明暗で、はみ出さないこと。
// 根拠: docs/one-desk.md「機械の間の写し」「機械が 1 台だけのときは、何も増やさない」。2026-12-28 利用者「推論PCのデータを読み出したり…シームレスで」。
// 対象: feature:one-desk, feature:files, route:/files, route:/project-lab, route:/assistant, api:POST /api/v1/at/transfers,
//   api:POST /api/v1/chat/conversations/{conv_id}/attachments/from-machine
// 評価: 相手の機械と Job は page.route で模擬する（写しと添付の本物は backend/tests/test_desk_copy.py）。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const LONG = "とても長い名前の研究データ_2026年度_実験の記録と集計_最終版の候補その3.csv";
const entry = (path: string, is_dir = false) => ({ name: path.split("/").pop()!, path, is_dir, is_symlink: false, size: is_dir ? 0 : 1200, mtime: 1_800_000_000, hidden: false });

class Desk {
  machines = [{ id: "pc", name: "推論 PC", state: "ready", can_wake: false, message: "" }];
  jobs: Record<string, unknown>[] = [];
  sent: unknown[] = [];
  asked: string[] = [];
  wakes = 0;

  async install(page: Page) {
    await page.route(/\/api\/v1\/at$/, (route) => route.fulfill({ json: this.machines }));
    await page.route(/\/api\/v1\/at\/(pc|game)\/files\//, (route) => {
      const url = new URL(route.request().url());
      const [, machine, what] = /\/at\/(\w+)\/files\/(\w+)/.exec(url.pathname)!;
      const path = url.searchParams.get("path") ?? "";
      if (what === "presets") return route.fulfill({ json: [{ id: "far", label: "far", path: "/far" }] });        // Files の置き場の選択に並ぶ
      this.asked.push(`${machine} ${what} ${path}`.trim());
      if (what === "roots") return route.fulfill({ json: ["/far"] });
      return route.fulfill({ json: { path, entries: path === "/far" ? [entry("/far/data", true), entry("/far/readme.md")] : [entry(`${path}/${LONG}`), entry(`${path}/図.png`)] } });
    });
    await page.route(/\/api\/v1\/at\/transfers$/, (route) => {
      this.sent.push(route.request().postDataJSON());
      this.jobs = [{ id: "j1", title: `${LONG} を推論 PCへ写す`, status: "running", error: "", finished_at: null, progress: { status: "送っています", completed: 50_000_000, total: 200_000_000 }, result: null }];
      return route.fulfill({ status: 202, json: this.jobs[0] });
    });
    await page.route(/\/api\/v1\/jobs\?kind=files\.machine_copy/, (route) => route.fulfill({ json: this.jobs }));
    await page.route(/\/api\/v1\/jobs\/j1\/cancel$/, (route) => { this.sent.push("cancel"); this.finish({ status: "canceled" }); return route.fulfill({ json: { ok: true } }); });
    await page.route(/\/api\/v1\/inference-nodes\/pc\/wake$/, (route) => { this.wakes += 1; return route.fulfill({ json: { id: "pc" } }); });
    await page.route(/\/api\/v1\/files\/presets$/, (route) => route.fulfill({ json: [{ id: "home", label: "Home", path: "/work" }] }));
    await page.route(/\/api\/v1\/files\/list/, (route) => route.fulfill({ json: { path: "/work", entries: [entry("/work/研究", true), entry(`/work/${LONG}`)] } }));
  }

  finish(more: Record<string, unknown>) { this.jobs = this.jobs.map((job) => ({ ...job, finished_at: Date.now() / 1000, ...more })); }
}

async function open(page: Page, context: Parameters<typeof establishSession>[1], width: number) {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width, height: 800 });
  await establishSession(page, context);
  await page.evaluate(() => localStorage.setItem("cd-theme", "system"));
  await page.emulateMedia({ colorScheme: width === 320 ? "dark" : "light" });
  const desk = new Desk();
  await desk.install(page);
  return desk;
}

/** 面の中の物が、画面の右へはみ出していないか。 */
const inside = (page: Page, name: RegExp) => page.getByRole("dialog", { name }).evaluate((el) => [...el.querySelectorAll("button, p, select, li")].filter((one) => one.getBoundingClientRect().right > innerWidth + 0.5).length);
const row = (page: Page, name: string) => page.getByRole("button", { name: new RegExp(`^${name}.*(メニュー|actions)$`) }).first();
const copies = (page: Page) => page.getByRole("list", { name: "機械の間の写し" });

for (const width of [320, 1280, 1440]) {         // 1360px からは、ファイル画面が左右に分かれた別の姿
  test(`Files の行から、ほかの機械のフォルダを選んで写す（${width}px）`, async ({ page, context }) => {
    const desk = await open(page, context, width);
    await page.goto("/files");
    await row(page, LONG).click();
    await page.getByRole("menuitem", { name: "推論 PC へ写す" }).click();
    const sheet = page.getByRole("dialog", { name: /推論 PC へ写す/ });
    await expect(sheet.getByLabel("機械")).toHaveCount(0);                       // 1 台なら、選ぶ物を出さない
    await sheet.getByRole("button", { name: "data" }).click();
    await expect(sheet.getByText("/far/data", { exact: true })).toBeVisible();
    await page.screenshot({ path: `test-results/desk-copy-pick-${width}.png` });
    expect(await inside(page, /推論 PC へ写す/)).toBe(0);
    await sheet.getByRole("button", { name: "このフォルダへ写す" }).click();
    await expect(sheet).toHaveCount(0);
    expect(desk.sent).toEqual([{ from: { machine: "local", path: `/work/${LONG}` }, to: { machine: "pc", path: "/far/data" } }]);
    await expect(copies(page).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "25");
    await page.screenshot({ path: `test-results/desk-copy-run-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);

    desk.finish({ status: "succeeded", result: { path: `/far/data/${LONG}`, skipped_count: 2, skipped: [{ path: "a/link", why: "リンク" }, { path: "b/鍵", why: "見せない場所" }] } });
    await expect(copies(page)).toContainText(`写しました: /far/data/${LONG}`);
    await copies(page).getByText("写さなかった物が 2 個あります").click();
    await expect(copies(page)).toContainText("a/link（リンク）");
    await page.screenshot({ path: `test-results/desk-copy-done-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await copies(page).getByRole("button", { name: "閉じる" }).click();
    await expect(copies(page)).toHaveCount(0);

    await row(page, "研究").click();                                             // 2 回目は、前に選んだフォルダから始まる
    await page.getByRole("menuitem", { name: "推論 PC へ写す" }).click();
    await expect(sheet.getByText("/far/data", { exact: true })).toBeVisible();
    await sheet.getByRole("button", { name: "このフォルダへ写す" }).click();
    await copies(page).getByRole("button", { name: "中止" }).click();
    await expect(copies(page)).toHaveCount(0);
    expect(desk.sent.slice(1)).toEqual([{ from: { machine: "local", path: "/work/研究" }, to: { machine: "pc", path: "/far/data" } }, "cancel"]);
  });
}

test("使える機械が無ければ、何も増やさない。断りは文で読める", async ({ page, context }) => {
  const desk = await open(page, context, 1280);
  desk.machines = [{ ...desk.machines[0], state: "not_allowed" }];
  await page.goto("/files");
  await row(page, "研究").click();
  await expect(page.getByRole("menuitem", { name: "Info" })).toBeVisible();
  await expect(page.getByRole("menuitem", { name: /写す/ })).toHaveCount(0);

  desk.machines = [{ ...desk.machines[0], state: "ready" }];
  await page.route(/\/api\/v1\/at\/transfers$/, (route) => route.fulfill({ status: 403, json: { detail: { code: "desk_not_allowed", message: "推論 PC の画面で、許可してください" } } }));
  desk.jobs = [{ id: "j0", title: "研究 を推論 PCへ写す", status: "failed", error: "TreeError: 空き容量が足りません", finished_at: Date.now() / 1000, progress: {}, result: null },
    { id: "cut", title: "続いた物 を推論 PCへ写す", status: "interrupted", error: "再起動のあと Job j9 で続きから再開しました", finished_at: Date.now() / 1000, progress: {}, result: null },
    { id: "old", title: "昔の物 を推論 PCへ写す", status: "succeeded", error: "", finished_at: Date.now() / 1000 - 3600, progress: {}, result: { path: "/x" } }];
  await page.reload();
  await expect(copies(page).getByRole("listitem")).toHaveCount(1);
  await expect(copies(page)).toContainText("空き容量が足りません");
  await expect(copies(page)).not.toContainText("TreeError");
  await row(page, "研究").click();
  await page.getByRole("menuitem", { name: "推論 PC へ写す" }).click();
  await page.getByRole("button", { name: "このフォルダへ写す" }).click();
  await expect(page.getByText("推論 PC の画面で、許可してください")).toBeVisible();
});

test("寝ている機械は、押したときだけ起こす。2 台あれば選べる", async ({ page, context }) => {
  const desk = await open(page, context, 320);
  desk.machines = [{ id: "pc", name: "推論 PC", state: "asleep", can_wake: true, message: "推論 PC は眠っています" }];
  await page.goto("/files");
  await row(page, "研究").click();
  await page.getByRole("menuitem", { name: "推論 PC へ写す" }).click();
  const sheet = page.getByRole("dialog", { name: /へ写す$/ });
  await expect(sheet).toContainText("推論 PC は眠っています");
  await page.screenshot({ path: "test-results/desk-copy-asleep-320.png" });
  expect([desk.wakes, desk.asked]).toEqual([0, []]);
  await sheet.getByRole("button", { name: "起こして開く" }).click();
  await expect(sheet).toContainText("起こしています");
  expect(desk.wakes).toBe(1);
  desk.machines = [{ id: "pc", name: "推論 PC", state: "ready", can_wake: false, message: "" }, { id: "game", name: "ゲーム用 PC", state: "ready", can_wake: false, message: "" }];
  await expect(sheet.getByRole("button", { name: "data" })).toBeVisible({ timeout: 10_000 });

  desk.asked = [];
  await sheet.getByLabel("機械").selectOption("game");
  await expect(sheet).toHaveAccessibleName("「研究」を ゲーム用 PC へ写す");
  await expect(sheet.getByRole("button", { name: "data" })).toBeVisible();
  expect(desk.asked).toEqual(["game roots", "game list /far"]);
  await page.screenshot({ path: "test-results/desk-copy-two-320.png" });
  await sheet.getByRole("button", { name: "このフォルダへ写す" }).click();
  await expect.poll(() => desk.sent).toEqual([{ from: { machine: "local", path: "/work/研究" }, to: { machine: "game", path: "/far" } }]);
});

test("開いている間に機械が寝ても起きても、写し先は開いたときの機械のまま", async ({ page, context }) => {
  const desk = await open(page, context, 1280);
  const pc = { id: "pc", name: "推論 PC", state: "ready", can_wake: false, message: "" }, game = { id: "game", name: "ゲーム用 PC", state: "ready", can_wake: false, message: "" };
  desk.machines = [{ ...pc, state: "asleep", can_wake: true, message: "推論 PC は眠っています" }, game];
  await page.clock.install();
  await page.goto("/files");
  await row(page, "研究").click();
  await page.getByRole("menuitem", { name: "ほかの機械へ写す" }).click();
  const sheet = page.getByRole("dialog", { name: /へ写す$/ });
  await expect(sheet).toHaveAccessibleName("「研究」を ゲーム用 PC へ写す");       // 使える機械から始める
  await expect(sheet.getByRole("button", { name: "data" })).toBeVisible();
  const again = async (machines: typeof desk.machines) => {                     // 機械の一覧の読み直しを待つ
    desk.machines = machines;
    const read = page.waitForResponse(/\/api\/v1\/at$/);
    await page.clock.fastForward(31_000);
    await read;
  };
  await again([pc, game]);                                                       // 一覧で先に並ぶ機械が起きた
  await expect(sheet.getByLabel("機械")).toHaveValue("game");
  await expect(sheet).toHaveAccessibleName("「研究」を ゲーム用 PC へ写す");
  await again([pc, { ...game, state: "asleep", can_wake: true, message: "ゲーム用 PC は眠っています" }]);    // 選んでいる機械が寝た: 理由を出し、別の機械へは移さない
  await expect(sheet).toContainText("ゲーム用 PC は眠っています");
  await expect(sheet).toHaveAccessibleName("「研究」を ゲーム用 PC へ写す");
  await again([pc, game]);
  await sheet.getByRole("button", { name: "このフォルダへ写す" }).click();
  await expect.poll(() => desk.sent).toEqual([{ from: { machine: "local", path: "/work/研究" }, to: { machine: "game", path: "/far" } }]);
  expect(desk.wakes).toBe(0);
});

for (const width of [320, 1280]) {
  test(`Project Lab の情報の面から、プロジェクトを写す（${width}px）`, async ({ page, context }) => {
    const desk = await open(page, context, width);
    const summary = { id: "app", name: "アプリ", description: "", createdBy: null, modifiedAt: "2026-12-27T06:00:00+00:00", technologies: [], git: null, diagnostics: [], capabilities: {}, artifactCount: 0, profileCount: 0 };
    await page.route(/\/api\/v1\/project-lab\/settings$/, (route) => route.fulfill({ json: { allow_external_preview: false, project_root: "/CodeDEV" } }));
    await page.route(/\/api\/v1\/project-lab\/projects$/, (route) => route.fulfill({ json: [summary] }));
    await page.route(/\/api\/v1\/project-lab\/runs/, (route) => route.fulfill({ json: [] }));
    await page.route(/\/api\/v1\/project-lab\/projects\/app$/, (route) => route.fulfill({ json: { ...summary, path: "/CodeDEV/app", manifest: null, artifacts: [] } }));
    await page.goto("/project-lab");
    await page.getByRole("button", { name: "プロジェクト情報" }).click();
    const info = page.getByRole("dialog", { name: "プロジェクト情報" });
    const sheet = page.getByRole("dialog", { name: /推論 PC へ写す/ }), all = sheet.getByRole("checkbox", { name: /作り直せる部品.*も写す/ });
    const start = info.getByRole("button", { name: "推論 PC へ写す" }), send = sheet.getByRole("button", { name: "このフォルダへ写す" });
    const ends = { from: { machine: "local", path: "/CodeDEV/app" }, to: { machine: "pc", path: "/far" } };
    await start.click();
    await expect(all).not.toBeChecked();                                          // 初めは、作り直せる部品を除く
    await expect(sheet.getByRole("button", { name: "data" })).toBeVisible();
    await page.screenshot({ path: `test-results/desk-copy-lab-pick-${width}.png` });
    expect(await inside(page, /推論 PC へ写す/)).toBe(0);
    await send.click();
    await expect.poll(() => desk.sent).toEqual([{ ...ends, skip_rebuilt: true }]);
    await start.click();
    await all.check();
    await send.click();
    await expect.poll(() => desk.sent.slice(1)).toEqual([ends]);
    await start.click();
    await expect(all).not.toBeChecked();                                          // 前の選び方は残さない
    await sheet.getByRole("button", { name: "閉じる" }).click();
    await expect(info).toBeVisible();
    desk.jobs = [{ ...desk.jobs[0], title: "app を推論 PCへ写す" }, { ...desk.jobs[0], id: "j2", title: "application を推論 PCへ写す" }];
    await expect(copies(page).getByRole("listitem")).toHaveCount(1);              // このプロジェクトの写しだけ
    desk.finish({ status: "succeeded", result: { path: "/far/app", skipped: [], skipped_count: 0, rebuilt: ["node_modules", ".venv"] } });
    await expect(copies(page)).toContainText("node_modules・.venv は入れていません。写した先で作り直せます");
    await expect(copies(page)).not.toContainText("写さなかった物");
    await page.screenshot({ path: `test-results/desk-copy-lab-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });

  test(`会話の＋から、ほかの機械のファイルを添える（${width}px）`, async ({ page, context }) => {
    const desk = await open(page, context, width);
    await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "p1"));
    await page.route(/\/api\/v1\/chat\/conversations\/p1\/messages$/, (route) => route.fulfill({ json: { conversation: { id: "p1", title: "t" }, messages: [] } }));
    await page.route(/\/api\/v1\/chat\/conversations\/p1\/queue$/, (route) => route.fulfill({ json: { items: [], generating_message_id: null, held: false } }));
    const asked: unknown[] = [];
    await page.route(/\/api\/v1\/chat\/conversations\/p1\/attachments\/from-machine$/, (route) => {
      const body = route.request().postDataJSON() as { path: string };
      asked.push(body);
      if (body.path.endsWith(".md")) return route.fulfill({ status: 403, json: { detail: { code: "path_refused", message: "大きすぎます（20 MB まで）" } } });
      return route.fulfill({ status: 201, json: body.path.endsWith(".png") ? { kind: "image", id: "0123456789abcdef.png", name: "図.png" } : { kind: "document", id: "0123456789abcdef.text", name: LONG, chunks: 2 } });
    });
    await page.route(/\/attachments\/0123456789abcdef\.png$/, (route) => route.fulfill({ contentType: "image/png", body: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64") }));
    await page.goto("/assistant");
    const pick = async (...names: string[]) => {
      await page.locator("[data-assistant-plus]").click();
      await page.getByRole("menuitem", { name: "推論 PC のファイル" }).click();
      for (const name of names) await page.getByRole("dialog", { name: "推論 PC のファイルを添付" }).getByRole("button", { name }).click();
    };
    await pick("data", LONG);
    await expect(page.getByRole("button", { name: `${LONG}を今回の添付から外す` })).toBeVisible();
    await pick("図.png");                                                         // 前に選んだフォルダから始まる
    await expect(page.getByRole("button", { name: "図.pngを取り消す" })).toBeVisible();
    await page.screenshot({ path: `test-results/desk-attach-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await pick("上のフォルダへ", "readme.md");
    await expect(page.getByText("大きすぎます（20 MB まで）")).toBeVisible();
    await expect(page.getByText("readme.md")).toHaveCount(0);
    expect(asked).toEqual([`/far/data/${LONG}`, "/far/data/図.png", "/far/readme.md"].map((path) => ({ machine: "pc", path })));
  });
}
