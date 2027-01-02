/** 目的: ほかの機械（相手）のファイル・プロジェクト・会話・端末を、手元の画面でそのまま使える。
 *       別の機械へ切り替えた直後の削除・保存・送信は、必ずその機械へ行き、もう一方には 1 つも届かない。
 *  評価: 2 台とも同じ道・同じ名前の中身で模擬し（support/desk.ts）、変える頼みがどちらへ届いたかを全部数える。混ざれば落ちる。
 *  対象: file:frontend/src/api/machine.ts, file:frontend/src/features/machines/machines.ts, file:frontend/src/pages/Files.tsx, file:frontend/src/pages/ProjectLab.tsx, file:frontend/src/features/workflows/AssistantChat.tsx, file:frontend/src/pages/Terminal.tsx
 *  根拠: 2026-12-28 利用者「推論 PC で開発し、1 台のように見えるように」。約束は docs/one-desk.md。 */
import { readdirSync, readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { Desk, message } from "./support/desk";
import { establishSession, hasSession } from "./support/session";

const fits = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

test.beforeEach(async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
});
async function open(page: Page, to: string, desk = new Desk(), width = 390, height = 780) {
  await page.setViewportSize({ width, height });
  await desk.install(page);
  await page.goto(to);
  return desk;
}
const place = (page: Page) => page.getByLabel("置き場を選択");
const fileMenu = async (page: Page, name: string, item: string) => {
  await page.getByRole("button", { name: `${name} のメニュー` }).click();
  await page.getByRole("menuitem", { name: item }).click();
};

test("Files: 切り替えた直後の保存と削除は、その機械だけへ行く", async ({ page }) => {
  const desk = await open(page, "/files");
  await expect(place(page)).toHaveValue(" /data/work");
  await expect(place(page).locator("option")).toHaveText(["この機械 › 作業", "推論PC › 作業"]);
  await expect(page.getByText("notes.md")).toBeVisible();

  const release = desk.hold(/^pc GET \/files\/list/);
  await place(page).selectOption({ label: "推論PC › 作業" });
  await expect(page.getByText("notes.md")).toHaveCount(0);             // 相手の一覧が届くまで、手元の行を残さない（押し間違えない）
  release();
  await fileMenu(page, "notes.md", "Move to Trash");                  // 一覧が届いたら、すぐ消す
  await expect(page.getByText("推論PC のごみ箱に移動しました")).toBeVisible();
  expect(desk.writes("pc")).toEqual(["DELETE /files"]);
  expect(desk.writes("")).toEqual([]);
  expect(desk.here.files.has("/data/work/notes.md")).toBe(true);      // 同じ道の手元のファイルは残る
  await expect(page).toHaveURL(/on=pc/);

  await place(page).selectOption({ label: "この機械 › 作業" });       // 戻すと手元の一覧（控えが混ざらない）
  await expect(page.getByText("notes.md")).toBeVisible();
  await fileMenu(page, "notes.md", "Move to Trash");
  await expect.poll(() => desk.writes("")).toEqual(["DELETE /files"]);
  expect(desk.writes("pc")).toEqual(["DELETE /files"]);
  await fits(page);
  expect(desk.refused).toEqual([]);
});

for (const width of [390, 1440]) {
  test(`Files（${width}px）: 置き場が 1 つも無い機械を開いても画面は落ちず、案内が出て、手元へ戻れる`, async ({ page }) => {
    const desk = new Desk();
    desk.pc.bare = true;
    const broken: string[] = [];
    page.on("pageerror", (error) => broken.push(error.message));
    await open(page, "/files?on=pc", desk, width, 800);              // 読み込みの途中（置き場がまだ分からない）から、0 件と分かる
    await expect(page.getByText("推論PC のファイルアクセスが設定されていません。")).toBeVisible();
    await place(page).selectOption({ label: "この機械 › 作業" });     // 0 件の案内から、置き場のある機械へ
    await expect(page.getByText("notes.md").first()).toBeVisible();
    await expect(page).not.toHaveURL(/on=pc/);
    await page.goBack();                                             // 一覧から、0 件の機械へ
    await expect(page.getByText("推論PC のファイルアクセスが設定されていません。")).toBeVisible();
    expect(broken).toEqual([]);
    expect(desk.writes("pc").concat(desk.writes(""))).toEqual([]);
    await fits(page);
  });
}

test("Files（PC の幅）: 消す先は、今開いている機械", async ({ page }) => {
  const desk = await open(page, "/files", undefined, 1440, 900);
  await expect(page.getByText("notes.md").first()).toBeVisible();
  await place(page).selectOption({ label: "推論PC › 作業" });
  await expect(place(page)).toHaveValue(/^pc /);
  await fileMenu(page, "notes.md", "Move to Trash");
  await expect.poll(() => desk.writes("pc")).toEqual(["DELETE /files"]);
  expect(desk.writes("")).toEqual([]);
  await fits(page);
});

test("Files: 名前の変更を開いたまま「戻る」で機械が替わったら、入力の面は閉じる", async ({ page }) => {
  const desk = await open(page, "/files");
  await expect(page.getByText("notes.md")).toBeVisible();
  await place(page).selectOption({ label: "推論PC › 作業" });
  await expect(page).toHaveURL(/on=pc/);
  await fileMenu(page, "notes.md", "Rename");
  await expect(page.getByRole("dialog").getByRole("textbox")).toBeVisible();
  await page.goBack();
  await expect(page).not.toHaveURL(/on=pc/);
  await expect(page.getByRole("dialog").getByRole("textbox")).toHaveCount(0);
  expect([...desk.writes("pc"), ...desk.writes("")]).toEqual([]);
});

test("Files: 文を直して保存する先と、画像の URL は、開いた機械", async ({ page }) => {
  const desk = await open(page, "/files?on=pc&path=/data/work/data");
  await fileMenu(page, "readme.txt", "Edit");
  const editor = page.locator(".monaco-editor").first();
  await expect(editor).toContainText("pc");
  await editor.click();
  await page.keyboard.type("直した ");
  await page.getByRole("button", { name: /保存/ }).first().click();
  await expect.poll(() => desk.writes("pc")).toEqual(["PUT /files/text"]);
  expect(desk.writes("")).toEqual([]);
  expect(desk.here.files.get("/data/work/data/readme.txt")).toBe("here");
  desk.pc.files.set("/data/work/pic.png", "x");
  await page.goto("/files?on=pc&path=/data/work");
  await page.getByText("pic.png").click();
  await expect(page.locator("img[src*='/files/']").first()).toHaveAttribute("src", /^\/api\/v1\/at\/pc\/files\//);
  await expect(page.getByRole("link", { name: "pic.png をダウンロード" })).toHaveAttribute("href", /^\/api\/v1\/at\/pc\/files\/download/);
});

test("Files: 送っている途中で切り替えても、残りの部分は始めた機械へ行く", async ({ page }) => {
  const desk = await open(page, "/files?on=pc&path=/data/work");
  await expect(page.getByText("notes.md")).toBeVisible();
  const release = desk.hold(/^pc PUT \/files\/uploads\/.*chunk/);
  await page.locator('input[type="file"][multiple]').setInputFiles({ name: "big.bin", mimeType: "application/octet-stream", buffer: Buffer.alloc(9 * 1024 * 1024, 7) });
  await expect.poll(() => desk.log.some((call) => call.on === "pc" && call.path.endsWith("/chunk"))).toBe(true);
  await place(page).selectOption({ label: "この機械 › 作業" });
  await expect(page).not.toHaveURL(/on=pc/);
  release();
  await expect.poll(() => desk.pc.files.has("/data/work/big.bin")).toBe(true);
  expect(desk.pc.files.get("/data/work/big.bin")!.length).toBe(9 * 1024 * 1024);
  expect(desk.writes("")).toEqual([]);
  expect(desk.here.files.has("/data/work/big.bin")).toBe(false);
  await expect(page).not.toHaveURL(/on=pc/);                          // 終わっても、画面を相手へ戻さない
});

test("Project Lab: 相手のプロジェクトの名前の変更と削除は、相手へ行く", async ({ page }) => {
  const desk = await open(page, "/project-lab");
  await page.locator(".pl-root header button[aria-haspopup=dialog]").first().click();
  const there = page.getByRole("region", { name: "推論PC のプロジェクト" });
  await expect(page.getByRole("region", { name: "この機械 のプロジェクト" }).getByText("only-here")).toBeVisible();
  await expect(there.getByText("only-pc")).toBeVisible();
  await there.getByRole("button", { name: /^A?\s*app/i }).click();    // 同じ名前のプロジェクトが手元にもある
  await expect(page).toHaveURL(/on=pc/);
  await expect(page.getByTestId("machine-tag").first()).toHaveText("推論PC");

  await page.getByRole("button", { name: "プロジェクト情報" }).click();
  const info = page.getByRole("dialog", { name: "プロジェクト情報" });
  await info.getByRole("button", { name: "名前を変える" }).click();
  await info.getByLabel("プロジェクトの表示名").fill("相手のアプリ");
  await info.getByRole("button", { name: "保存" }).click();
  await expect(info.getByTestId("project-name")).toHaveText("相手のアプリ");
  expect(desk.writes("pc")).toEqual(["PUT /project-lab/projects/app/name"]);
  await info.getByRole("button", { name: /削除/ }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: /削除/ }).click();
  await expect.poll(() => desk.writes("pc")).toEqual(["PUT /project-lab/projects/app/name", "DELETE /project-lab/projects/app"]);
  expect(desk.writes("")).toEqual([]);
  expect(desk.here.projects.map((p) => p.id)).toEqual(["app", "only-here"]);
  expect(desk.refused).toEqual([]);
  await fits(page);
});

test("Project Lab（PC の幅）: 実行・ログ・停止・下見・続きを作るが、開いたプロジェクトの機械で動く", async ({ page }) => {
  const desk = await open(page, "/project-lab?project=app", undefined, 1440, 900);
  await expect(page.getByText('print("here")').first()).toBeVisible();
  const there = page.getByRole("region", { name: "推論PC のプロジェクト" });
  const release = desk.hold(/^pc GET \/project-lab\/projects\/app$/);
  await there.getByRole("button", { name: /app/ }).click();
  await expect(page).toHaveURL(/on=pc/);
  await expect(page.getByText('print("here")')).toHaveCount(0);        // 同じ id の、手元の中身を出したままにしない
  release();
  await expect(page.getByText('print("pc")').first()).toBeVisible();
  await expect(page.locator('a[href*="/artifacts/"]').first()).toHaveAttribute("href", /^\/api\/v1\/at\/pc\/project-lab\//);
  await page.getByRole("button", { name: "実行", exact: true }).first().click();
  await expect.poll(() => desk.writes("pc").filter((call) => /runs$/.test(call)).length).toBe(1);
  await expect.poll(() => desk.log.some((call) => call.on === "pc" && call.path.endsWith("/logs"))).toBe(true);
  // 動いている Web の画面も、答えの道のまま、この画面の中で開く
  await page.route(/\/project-view\//, (route) => route.fulfill({ contentType: "text/html; charset=utf-8", body: "<p>相手で動いています</p>" }));
  Object.assign(desk.pc.runs[0], { profileType: "web", previewReady: true, previewUrl: "/project-view/r/1/key/" });
  await expect(page.frameLocator('iframe[title="Web preview"]').getByText("相手で動いています")).toBeVisible();
  await page.getByRole("button", { name: /停止/ }).first().click();
  await expect.poll(() => desk.writes("pc").some((call) => /runs\/\d+\/cancel$/.test(call))).toBe(true);
  expect(desk.writes("")).toEqual([]);
  await fits(page);
  await page.keyboard.press("Escape");
  await page.getByRole("link", { name: /AI アシスタントで続きを作る/ }).click();
  await expect(page).toHaveURL(/\/assistant\?.*on=pc/);
  await expect(page.getByLabel("作業フォルダ（OpenCode のプロジェクト）")).toHaveValue("app");
  await page.locator("[data-assistant-input]").fill("続きを作って");
  await page.keyboard.press("Enter");
  await expect.poll(() => desk.log.find((call) => call.path.endsWith("/send"))).toMatchObject({ on: "pc", body: { code_project: "app" } });
  expect(desk.writes("")).toEqual([]);
  expect(desk.refused).toEqual([]);
});

test("AI アシスタント: 相手のプロジェクトを選ぶと、文を持ったまま相手で始まり、返事・許可・変更・停止も相手とやり取りする", async ({ page }) => {
  const desk = await open(page, "/assistant?project=");
  await page.getByLabel("作業フォルダ（OpenCode のプロジェクト）").waitFor();
  await page.locator("[data-assistant-input]").fill("機能を足して");
  await page.getByLabel("作業フォルダ（OpenCode のプロジェクト）").selectOption({ label: "📚 only-pc（推論PC）" });
  await expect(page).toHaveURL(/on=pc/);
  await expect(page.locator("[data-assistant-input]")).toHaveValue("機能を足して");
  await expect(page.getByLabel("作業フォルダ（OpenCode のプロジェクト）")).toHaveValue("only-pc");
  await expect(page.getByTestId("machine-tag").first()).toHaveText("推論PC");
  await page.getByRole("button", { name: "送信", exact: true }).click();

  await expect.poll(() => desk.pc.streams.size).toBe(1);
  const sent = desk.log.find((call) => call.path.endsWith("/send"))!;
  expect(sent.on).toBe("pc");
  expect(sent.body).toMatchObject({ content: "機能を足して", mode: "code", code_project: "only-pc" });
  expect(sent.body).not.toHaveProperty("base_url");                    // 手元の接続先を送らない（相手が自分の物を使う）
  const [reply] = [...desk.pc.streams.keys()];
  desk.say("pc", { type: "delta", content: "作っています" });
  desk.say("pc", { type: "permission", permission: { id: "p1", action: "bash", resources: ["npm test"], status: "pending" } });
  await expect(page.getByText("作っています")).toBeVisible();
  await page.getByText("はい（今回だけ）").click();
  await expect.poll(() => desk.writes("pc").some((call) => call.endsWith("/opencode/permission"))).toBe(true);
  await page.getByRole("button", { name: "止める" }).click();
  await expect.poll(() => desk.writes("pc")).toContain(`POST /jobs/job-${reply}/cancel`);
  const changes = [{ file: "main.py", additions: 1, deletions: 0, status: "modified" }];
  desk.say("pc", { type: "changes", changes });
  desk.finish("pc", "作っています", { changes });
  await page.locator("[data-code-changes] button").first().click();
  await expect.poll(() => desk.log.some((call) => call.on === "pc" && call.path.endsWith("/opencode/changes"))).toBe(true);
  await page.locator("[data-code-revert]").click();
  await page.getByRole("alertdialog").getByRole("button", { name: "取り消す" }).click();
  await expect.poll(() => desk.writes("pc").some((call) => call.endsWith("/opencode/revert"))).toBe(true);
  expect(desk.writes("")).toEqual([]);
  expect(desk.log.filter((call) => call.method === "WS").map((call) => call.on)).toEqual(["pc"]);
  await expect(page).toHaveURL(/conversation=/);                       // 開き直しても、相手の同じ会話
  await page.reload();
  await expect(page.locator("[data-assistant-messages]").getByText("機能を足して")).toBeVisible();
  expect(desk.writes("")).toEqual([]);
  expect(desk.refused).toEqual([]);
});

test("AI アシスタント: 会話の一覧に両方が並び、行の操作はその会話の機械へ行く", async ({ page }) => {
  const desk = await open(page, "/assistant", undefined, 1280, 800);
  const list = page.locator("[data-assistant-history-sidebar]");
  await expect(list.locator("[data-history-row]")).toHaveCount(3);
  await expect(list.locator("[data-machine=pc]").getByTestId("machine-tag").first()).toHaveText("推論PC");
  await expect(list.locator('[data-history-row="aaaaaaaaaaaaaaaa"]:not([data-machine])').getByTestId("machine-tag")).toHaveCount(0);

  // 同じ id の会話が両方にある。相手の行を消しても、手元は残る
  await list.locator('[data-machine=pc][data-history-row="aaaaaaaaaaaaaaaa"]').getByRole("button", { name: /の操作/ }).click();
  await page.getByRole("menuitem", { name: "削除" }).click();
  const deleteLabel = await page.evaluate(() => navigator.language.toLowerCase().startsWith("ja") ? "削除する" : "Delete");
  await page.getByRole("alertdialog").getByRole("button", { name: deleteLabel, exact: true }).click();
  await expect(list.locator("[data-history-row]")).toHaveCount(2);
  expect(desk.writes("pc")).toEqual(["DELETE /chat/conversations/aaaaaaaaaaaaaaaa"]);
  expect(desk.writes("")).toEqual([]);
  await list.locator("[data-machine=pc]").getByRole("button", { name: /の操作/ }).click();
  await page.getByRole("menuitem", { name: "名前を変更" }).click();
  await page.keyboard.type("直した題名");
  await page.keyboard.press("Enter");
  await expect(list.getByText("直した題名")).toBeVisible();
  expect(desk.writes("pc")).toEqual(["DELETE /chat/conversations/aaaaaaaaaaaaaaaa", "PATCH /chat/conversations/bbbbbbbbbbbbbbbb"]);

  await list.getByText("直した題名").click();
  await expect(page).toHaveURL(/on=pc/);
  await expect(page.locator("[data-assistant-messages]").getByText("相手の頼み")).toBeVisible();
  // 切り替えてすぐ送る
  await page.locator("[data-assistant-input]").fill("続けて");
  await page.keyboard.press("Enter");
  await expect.poll(() => desk.writes("pc").filter((call) => call.endsWith("/send"))).toEqual(["POST /chat/conversations/bbbbbbbbbbbbbbbb/send"]);
  await expect.poll(() => desk.pc.streams.size).toBe(1);
  desk.finish("pc", "続けました");
  await list.getByText("here の会話").click();
  await expect(page).not.toHaveURL(/on=pc/);
  await expect(page.locator("[data-assistant-messages]").getByText("here の答え")).toBeVisible();
  await page.locator("[data-assistant-input]").fill("手元で続けて");
  await page.keyboard.press("Enter");
  await expect.poll(() => desk.writes("")).toEqual(["POST /chat/conversations/aaaaaaaaaaaaaaaa/send"]);
  expect(desk.refused).toEqual([]);
});

test("AI アシスタント: 送った直後に切り替えても、返事の流れと添付は始めた機械のまま", async ({ page }) => {
  const desk = await open(page, "/assistant?on=pc&conversation=bbbbbbbbbbbbbbbb", undefined, 1280, 800);
  await expect(page.locator("[data-assistant-messages]").getByText("相手の頼み")).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles({ name: "絵.png", mimeType: "image/png", buffer: Buffer.from("x") });
  await expect.poll(() => desk.writes("pc")).toEqual(["POST /chat/conversations/bbbbbbbbbbbbbbbb/attachments"]);
  const release = desk.hold(/^pc POST .*\/send$/);
  await page.locator("[data-assistant-input]").fill("絵を見て");
  await page.keyboard.press("Enter");
  await expect.poll(() => desk.writes("pc").some((call) => call.endsWith("/send"))).toBe(true);
  await page.getByRole("button", { name: "この機械で新しいチャット" }).click();
  await page.locator("[data-assistant-history-sidebar]").getByText("here の会話").click();
  await expect(page.locator("[data-assistant-messages]").getByText("here の答え")).toBeVisible();
  release();
  await page.waitForTimeout(700);
  await expect(page.locator("[data-assistant-messages]").getByText("絵を見て")).toHaveCount(0);     // 相手の返事が手元の会話へ混ざらない
  expect(desk.writes("")).toEqual([]);
  expect(desk.log.filter((call) => call.method === "WS" && call.on === "")).toEqual([]);
  expect(await page.evaluate(() => localStorage.getItem("cd-chat-conversation"))).toBe("aaaaaaaaaaaaaaaa");
});

test("端末: 開く機械を選べて、開く・閉じるはその機械へ行く", async ({ page }) => {
  const desk = await open(page, "/terminal");
  await page.getByLabel("端末を開く機械").selectOption("pc");
  await expect(page).toHaveURL(/on=pc/);
  await page.getByRole("button", { name: /新しい端末|New|新規|端末を開く/ }).first().click();
  await expect.poll(() => desk.writes("pc")).toEqual(["POST /terminals"]);
  await expect.poll(() => desk.log.filter((call) => call.method === "WS").map((call) => call.on)).toContain("pc");
  expect(desk.log.filter((call) => call.method === "WS" && call.on === "")).toEqual([]);
  expect(desk.writes("")).toEqual([]);
  await fits(page);
});

test("端末: つなぎ直しても同じ断りは、理由を出して止まる。届かないだけなら、つなぎ直す", async ({ page }) => {
  const desk = await open(page, "/terminal?on=pc");
  const lines = () => desk.log.filter((call) => call.method === "WS").length;
  await page.getByRole("button", { name: /セッションを開始/ }).click();
  await expect.poll(lines).toBe(1);
  await desk.shells[0].close({ code: 4503, reason: "machine_unreachable" });
  await expect.poll(lines, { timeout: 8000 }).toBe(2);
  await desk.shells[1].close({ code: 4403, reason: "lend_not_allowed" });
  await expect(page.getByText("Exited")).toBeVisible();
  await page.waitForTimeout(2500);
  expect(lines()).toBe(2);
  expect(desk.wakes).toBe(0);
});

test("端末: 相手へ 1 回で送れない画像は、送る前に断る", async ({ page }) => {
  const desk = await open(page, "/terminal?on=pc");
  await page.getByRole("button", { name: /セッションを開始/ }).click();
  await page.locator('input[type="file"]').first().setInputFiles({ name: "大きい.png", mimeType: "image/png", buffer: Buffer.alloc(8 * 1024 * 1024) });
  await expect(page.getByText("8 MiB まで")).toBeVisible();
  expect(desk.writes("pc")).toEqual(["POST /terminals"]);
});

test("寝ている機械の会話: 覚えた題名を薄く並べ、押すまで起こさない", async ({ page }) => {
  const desk = await open(page, "/assistant", undefined, 1280, 800);
  const list = page.locator("[data-assistant-history-sidebar]");
  await expect(list.getByText("相手だけの会話")).toBeVisible();
  desk.set("asleep");
  await page.reload();
  await expect(list.locator("[data-history-away]").getByText("相手だけの会話")).toBeVisible();
  await expect(list.locator("[data-history-row]")).toHaveCount(1);
  expect(desk.wakes).toBe(0);
  await list.locator("[data-history-away]").getByRole("button", { name: "起こして開く" }).click();
  await expect.poll(() => desk.wakes).toBe(1);
});

test("寝ている機械: 起こすのは押したときだけ。最後に見た一覧を薄く出し、起きたらそのまま開く", async ({ page }) => {
  const desk = await open(page, "/files?on=pc&path=/data/work");
  await expect(page.getByText("notes.md")).toBeVisible();
  desk.set("asleep");
  await page.reload();
  const notice = page.getByTestId("machine-notice");
  await expect(notice.getByRole("heading", { name: "推論PC から応答がありません" })).toBeVisible();
  await expect(notice.getByText("notes.md")).toBeVisible();
  await fits(page);
  expect(desk.wakes).toBe(0);
  await page.goto("/assistant?on=pc");
  await expect(page.getByTestId("machine-notice")).toBeVisible();
  expect(desk.wakes).toBe(0);
  await page.goto("/files?on=pc&path=/data/work");
  await notice.getByRole("button", { name: "起こして開く" }).click();
  await expect(page.getByRole("button", { name: "起こしています…" })).toBeDisabled();
  expect(desk.wakes).toBe(1);
  desk.set("ready");
  await expect(notice).toHaveCount(0, { timeout: 10_000 });
  await expect(page.getByText("notes.md")).toBeVisible();
});

for (const [state, said] of [["not_allowed", "を使う許可がありません"], ["old_version", "は更新を待っています"], ["unreachable", "から応答がありません"]] as const) {
  test(`使えない機械（${state}）: 理由が出て、変える操作は出ない`, async ({ page }) => {
    const desk = new Desk();
    desk.set(state);
    await open(page, "/files?on=pc&path=/data/work", desk, 320, 640);
    await expect(page.getByTestId("machine-notice").getByRole("heading")).toHaveText(`推論PC ${said}`);
    await expect(page.getByRole("button", { name: "ファイルをアップロード" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "起こして開く" })).toHaveCount(0);
    await fits(page);
    for (const to of ["/project-lab?on=pc", "/assistant?on=pc", "/terminal?on=pc"]) {
      await page.goto(to);
      await expect(page.getByTestId("machine-notice").first()).toBeVisible();
      await fits(page);
    }
    expect(desk.writes("pc")).toEqual([]);
    expect(desk.wakes).toBe(0);
  });
}

test("機械が手元だけのとき、何も増えない", async ({ page }) => {
  const desk = new Desk();
  desk.machines = [];
  await open(page, "/files", desk);
  await expect(page.getByText("notes.md")).toBeVisible();
  for (const to of ["/files", "/project-lab", "/assistant?project=", "/terminal"]) {
    await page.goto(to);
    await page.waitForTimeout(400);
    await expect(page.getByTestId("machine-tag")).toHaveCount(0);
    await expect(page.getByText("この機械 ›")).toHaveCount(0);
    await expect(page.getByLabel("端末を開く機械")).toHaveCount(0);
    await expect(page.locator("[data-machine], [data-history-away]")).toHaveCount(0);
  }
  await page.goto("/assistant?project=");
  await expect(page.getByLabel("作業フォルダ（OpenCode のプロジェクト）").locator("optgroup")).toHaveCount(2);
  expect(desk.log.filter((call) => call.on === "pc")).toEqual([]);
});

test("使えない機械の指定は、手元へ頼みを出さずに断る", async ({ page }) => {
  const desk = await open(page, "/files?on=../files");
  await expect(page.getByRole("alert")).toHaveText("機械の指定が正しくありません。");
  expect(desk.log.filter((call) => call.path.startsWith("/files"))).toEqual([]);
});

test("画面の部品は、対象の道の宛先を api/machine.ts だけで決める", () => {
  const files = (at: string): string[] => readdirSync(at, { withFileTypes: true }).flatMap((one) => (one.isDirectory() ? files(`${at}/${one.name}`) : /\.tsx?$/.test(one.name) ? [`${at}/${one.name}`] : []));
  const direct = files("src").filter((file) => file !== "src/api/machine.ts" && /["'`]\/api\/v1\/(files|project-lab|chat|opencode|terminals|jobs)\b/.test(readFileSync(file, "utf8")));
  expect(direct).toEqual([]);
  // 相手の物を出す画面は、手元だけの api() を読み込まない（手元だけの物は名前で分かるように hereApi とする）
  const shared = [...files("src/features/files"), ...files("src/features/projectlab"), ...files("src/features/terminal"), "src/features/workflows/AssistantChat.tsx",
    ...["Files", "ProjectLab", "Terminal", "Assistant"].map((name) => `src/pages/${name}.tsx`)].filter((file) => !/\/Inbox/.test(file));
  expect(shared.filter((file) => /import \{[^}]*\bapi\b(?! as hereApi)[^}]*\} from "[./]+api\/client"/.test(readFileSync(file, "utf8")))).toEqual([]);
});

test("相手が返した id に \\ やタブが入っていても、手元の別の口への頼みにならない", async ({ page }) => {
  // 道に埋める id（実行・会話・仕事・ごみ箱の行）は相手の答え。ブラウザは \ を / と読み、タブと改行を捨てるので、
  // `x\..\..\users\3` や `.<タブ>.` が `/api/v1/users/3` への頼みに化ける。api/machine.ts が、送る前に断る。
  for (const id of ["1\\..\\..\\..\\..\\..\\..\\users\\3", "1/.\t./.\t./.\t./.\t./.\t./.\n./users/3"]) {
    const desk = new Desk();
    desk.pc.runs = [{ id, projectId: "app", projectName: "app", profileId: "main", profileType: "python", status: "RUNNING", command: ["python", "main.py"], environmentNames: [], timeoutSeconds: 600, result: "", exitCode: null, error: "",
      startedAt: "2026-12-28T06:00:00+00:00", finishedAt: null, elapsedMs: 10, previewUrl: "", previewReady: false, artifacts: [] }];
    const asked: string[] = [];
    page.on("request", (request) => { const { pathname } = new URL(request.url()); if (pathname.startsWith("/api/v1/")) asked.push(`${request.method()} ${pathname}`); });
    await page.setViewportSize({ width: 1440, height: 900 });
    await desk.install(page);
    await page.goto("/project-lab?project=app&on=pc");
    await page.getByRole("button", { name: "実行ログ" }).first().click();
    await expect(page.getByText("python main.py", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: /停止/ }).first().click();
    await expect(page.getByText("この操作は、ほかの機械では使えません").first()).toBeVisible();
    expect(asked.filter((one) => /users|\/api\/v1\/(?!at\/pc\/)[^ ]*\/(cancel|logs)$/.test(one))).toEqual([]);
    expect(desk.writes("")).toEqual([]);
    page.removeAllListeners("request");
  }
});

test("相手が javascript: や // の住所を返しても、押せる物にも、読み込む物にもならない", async ({ page, context }) => {
  // 相手の答えの住所は、手元の下見の道（/project-view/…）か http(s) だけを使う（api/machine.ts の viewUrl・webUrl）。2026-12-28 独立レビューの指摘
  const run = "javascript:window.top.__hit=1;parent.__hit=1;window.__hit=1//";
  const bad = [run, "//evil.example/x", "/\\evil.example/x", "https://evil.example/frame", "/api/v1/files/download?path=/etc/hosts", "/project-view/r/../../api/v1/auth/me/", "data:text/html,<script>parent.__hit=1</script>"];
  const asked: string[] = [];
  await context.route(/evil\.example/, (route) => { asked.push(route.request().url()); return route.fulfill({ contentType: "text/html", body: "届いた" }); });
  let pages = 0;
  context.on("page", () => { pages += 1; });
  const desk = new Desk();
  // 住所の付いた会話（出典・本文の中のリンク）
  const sources = [...bad.slice(0, 3), "https://good.example/a"].map((url, i) => ({ title: `出典${i + 1}`, url, source: "web", reference_id: `R${i + 1}` }));
  desk.pc.chats[0].messages[1] = message("a-pc", "assistant", `答え [R1][R2] [字1](${"javascript:window.__hit=1"}) [字2](//evil.example/x) [字3](https://good.example/b)`, { meta: { sources } });
  await page.setViewportSize({ width: 1440, height: 900 });
  await desk.install(page);
  /** 画面のどこにも、使ってはいけない住所が無いこと。 */
  const clean = async () => {
    const used = await page.evaluate(() => [...document.querySelectorAll("a[href],[src],form[action],object[data]")].flatMap((one) => ["href", "src", "action", "data"].map((name) => one.getAttribute(name) ?? "")).filter(Boolean));
    expect(used.filter((one) => /^\s*(javascript|data:text)/i.test(one) || /^[/\\]{2}/.test(one) || /evil\.example|\/etc\/hosts|\.\./.test(one))).toEqual([]);
    expect(await page.evaluate(() => (window as unknown as { __hit?: number }).__hit ?? 0)).toBe(0);
    expect([asked, pages]).toEqual([[], 0]);
  };
  await page.goto("/assistant?conversation=aaaaaaaaaaaaaaaa&on=pc");
  await expect(page.getByText("字1")).toBeVisible();
  await expect(page.getByRole("link", { name: "字3" })).toHaveAttribute("href", "https://good.example/b");
  for (const word of ["字1", "字2"]) await page.getByText(word, { exact: true }).click();
  await page.getByRole("button", { name: "出典 R1", exact: true }).click();                 // 本文の印の小窓
  await expect(page.getByTestId("cite-card").getByText("出典1")).toBeVisible();
  await expect(page.getByTestId("cite-card").getByRole("button", { name: /開く/ })).toHaveCount(0);
  await clean();
  await page.keyboard.press("Escape");
  await page.getByText(/参照文献/).click();                                                  // 返事の下の一覧と、脇の列
  await expect(page.getByRole("link", { name: /出典4/ })).toHaveCount(2);
  for (const name of ["出典1", "出典2", "出典3"]) {
    await expect(page.getByText(name, { exact: true })).toHaveCount(2);
    for (const one of await page.getByText(name, { exact: true }).all()) await one.click();
  }
  await clean();

  // 動かしている Web アプリの下見と、公開した先
  const project = { projectId: "app", directory: ".", candidates: [{ directory: ".", hasIndex: true }], hasIndex: true, fileCount: 1, totalBytes: 10, excluded: [], excludedTruncated: false, github: { available: true, loggedIn: true, account: "me" } };
  let published = "";
  await page.route(/\/at\/pc\/project-lab\/projects\/app\/publish-plan/, (route) => route.fulfill({ json: { ...project, current: { repository: "me/app", visibility: "public", branch: "gh-pages", directory: ".", url: published, fileCount: 1, excludedCount: 0 } } }));
  for (const address of bad) {
    published = address;
    desk.pc.runs = [{ id: 1, projectId: "app", projectName: "app", profileId: "main", profileType: "web", status: "RUNNING", command: ["npm", "run", "dev"], environmentNames: [], timeoutSeconds: 600, result: "", exitCode: null, error: "",
      startedAt: "2026-12-28T06:00:00+00:00", finishedAt: null, elapsedMs: 10, previewUrl: address, previewReady: true, artifacts: [] }];
    await page.goto("/project-lab?project=app&on=pc");
    await page.getByRole("button", { name: "実行ログ" }).first().click();
    await expect(page.getByText("npm run dev", { exact: true })).toBeVisible();
    await expect(page.locator('iframe[title="Web preview"]')).toHaveCount(0);
    await clean();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "プロジェクト情報" }).first().click();
    await page.getByRole("button", { name: "公開の設定" }).click();
    await expect(page.getByText(address, { exact: true })).toBeVisible();                          // 住所の字は、そのまま読める
    const open = page.getByRole("link", { name: "開く", exact: true });
    if (address.startsWith("https://")) await expect(open).toHaveAttribute("rel", /noopener/);      // http(s) は、別の画面として開く物だけ
    else { await expect(open).toHaveCount(0); await clean(); }
  }
});
