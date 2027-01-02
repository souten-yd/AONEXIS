/** 目的: 新しいプロジェクトを作る機械を選べて、そのまま同じ画面で始まる。どの機械の AI が考えるかが、入力欄のすぐ上で分かって選べる。
 *       前に選んだ場所と、そのプロジェクトで使った AI が、次の初めの値になる。寝ている機械は、押したときだけ起こす。使えない物は選べない。
 *  評価: 2 台を模擬し（support/desk.ts）、作る・送る・写す頼みがどちらの機械へ何で届いたかと、画面の文を見る。手元だけのときは何も増えない。
 *  対象: feature:one-desk, feature:opencode, file:frontend/src/features/machines/MakePlace.tsx, file:frontend/src/features/workflows/ModelPicker.tsx,
 *   file:frontend/src/features/workflows/AssistantChat.tsx, file:frontend/src/features/opencode/OpenCodePage.tsx, route:/assistant, route:/opencode-v2
 *  根拠: 2026-12-28 利用者「プロジェクトの保存（=作成先）PC と、そこに誰でもシームレスにアクセスできるようにしたい。例えば、推論 PC で PJ を作成したら、
 *   Mac の推論パワーを推論 PC の開発に当てたい」「連携の一連の流れに無理無駄がないか」。約束は docs/one-desk.md。 */
import { expect, test, type Page } from "@playwright/test";
import { Desk } from "./support/desk";
import { establishSession, hasSession } from "./support/session";

const MAC = { id: "mac-coder", name: "mac-coder", machine: "Mac", hint: "Mac・外へ出ません・無料" };
const PC = { id: "pc-main", name: "pc-main", machine: "", hint: "ローカル・外へ出ません・無料" };
const fits = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
const where = (page: Page) => page.getByLabel("作る場所");
const ai = (page: Page) => page.getByLabel("使う AI");
const project = (page: Page) => page.getByLabel("作業フォルダ（OpenCode のプロジェクト）");
const box = (page: Page) => page.locator("[data-assistant-input]");
const send = (page: Page) => page.getByRole("button", { name: "送信", exact: true }).click();
const sends = (desk: Desk) => desk.log.filter((call) => call.path.endsWith("/send"));
async function chooseCode(page: Page) {
  await page.locator("[data-assistant-plus]").click();
  await page.getByRole("menu", { name: "添付・機能・権限" }).locator('[data-mode-option="code"]').click();
}
async function open(page: Page, to: string, width = 390, desk = new Desk()) {
  desk.pc.models = [PC, MAC];
  await page.setViewportSize({ width, height: 780 });
  await desk.install(page);
  await page.goto(to);
  return desk;
}
/** OpenCode のページ。試験の本体では OpenCode が切で、画面の道ごと 404 になるので、開いてある画面の中で移る。 */
async function openCodePage(page: Page) {
  await page.goto("/files");
  await page.evaluate(() => { history.pushState({}, "", "/opencode-v2"); dispatchEvent(new PopStateEvent("popstate")); });
}
test.beforeEach(async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
});

for (const width of [320, 1440]) {
  test(`作る場所と AI を選んで頼むと、その機械に作られ、次は同じ場所・同じ AI から始まる（${width}px）`, async ({ page }) => {
    const desk = await open(page, "/assistant", width);
    await chooseCode(page);
    await expect(where(page).locator("option")).toHaveText(["この機械", "推論PC"]);
    await expect(where(page)).toHaveValue("");
    await page.getByLabel("新しいプロジェクトの名前").fill("cross");
    await box(page).fill("足し算を直して");
    await where(page).selectOption("pc");
    await expect(page).toHaveURL(/on=pc/);
    await expect(where(page)).toHaveValue("pc");                                    // 同じ所に、選んだ場所のまま
    await expect(page.getByLabel("新しいプロジェクトの名前")).toHaveValue("cross");
    await expect(box(page)).toHaveValue("足し算を直して");
    await expect(ai(page).locator("optgroup")).toHaveCount(2);
    expect(await ai(page).locator("optgroup").evaluateAll((all) => all.map((one) => one.getAttribute("label")))).toEqual(["推論PC の AI", "Mac の AI"]);
    await expect(ai(page).locator("option")).toHaveText(["自動（推論PC）", "推論PC・pc-main — 外へ出ません・無料", "Mac・mac-coder — 外へ出ません・無料"]);
    await ai(page).selectOption("mac-coder");
    if (width === 1440) await expect(page.getByText("Mac のモデルで答えます")).toBeVisible();
    await fits(page);
    for (const one of [where(page), ai(page)]) expect((await one.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `test-results/one-desk-make-${width}.png` });
    await send(page);
    await expect.poll(() => sends(desk).length).toBe(1);
    expect(sends(desk)[0]).toMatchObject({ on: "pc", body: { content: "足し算を直して", mode: "code", code_project: "cross", model: "mac-coder", code_model: "mac-coder", model_explicit: true } });
    await expect.poll(() => desk.pc.streams.size).toBe(1);
    const changes = [{ file: "calc.py", additions: 1, deletions: 1, status: "modified" }];
    desk.say("pc", { type: "changes", changes });
    desk.finish("pc", "直しました", { changes });
    await expect(where(page)).toHaveCount(0);                                       // 始まった会話では、場所を変えられない
    await expect(project(page)).toHaveValue("cross");
    await expect(page.getByRole("link", { name: "動かす" })).toHaveAttribute("href", /\/project-lab\?project=cross&on=pc/);
    expect(desk.writes("")).toEqual([]);

    // 次の会話: 手元で OpenCode を選ぶだけで、前の場所に移る。前のプロジェクトを選ぶと、前の AI が入っている
    await page.goto("/assistant");
    await chooseCode(page);
    await expect(page).toHaveURL(/on=pc/);
    await expect(where(page)).toHaveValue("pc");
    await expect(ai(page)).toHaveValue("mac-coder");                                // 新しいプロジェクトは、この機械で最後に使った AI から
    await ai(page).selectOption("pc-main");
    await box(page).fill("別の物");
    await send(page);
    await expect.poll(() => sends(desk).length).toBe(2);
    await expect.poll(() => desk.pc.streams.size).toBe(1);
    desk.finish("pc", "作りました");
    await page.goto("/assistant");
    await chooseCode(page);
    await expect(where(page)).toHaveValue("pc");
    await expect(ai(page)).toHaveValue("pc-main");
    await project(page).selectOption("cross");
    await expect(ai(page)).toHaveValue("mac-coder");
    await box(page).fill("続き");
    await send(page);
    await expect.poll(() => sends(desk).length).toBe(3);
    expect(sends(desk)[2]).toMatchObject({ on: "pc", body: { code_project: "cross", code_model: "mac-coder", model_explicit: true } });
    await expect.poll(() => desk.pc.streams.size).toBe(1);
    desk.finish("pc", "直しました");
    await expect(ai(page)).toHaveValue("mac-coder");                                // 2 回目も同じ AI のまま
    expect(desk.refused).toEqual([]);
  });
}

test("出ている AI が、そのまま使われる。前の AI が動かなくなっていたら「自動」にする", async ({ page }) => {
  await page.evaluate(() => localStorage.setItem("control-deck:make-place", "pc"));
  const desk = await open(page, "/assistant?project=&on=pc");
  const shown = async (model: string, start: Record<string, unknown>) => {
    await page.goto("/assistant?project=&on=pc");
    await expect(ai(page)).toHaveValue(model);
    await box(page).fill("作って");
    const before = sends(desk).length;
    await send(page);
    await expect.poll(() => sends(desk).length).toBe(before + 1);
    expect(sends(desk)[before]).toMatchObject({ on: "pc", body: { code_model: model, ...start } });
    await expect.poll(() => desk.pc.streams.size).toBe(1);
    desk.finish("pc", "作りました");
    await expect(project(page)).toHaveValue("chat-auto");
    await expect(ai(page)).toHaveValue(model);                                        // 続きも同じ AI
  };
  await shown("auto", { model_explicit: false });
  await ai(page).selectOption("pc-main");
  await shown("pc-main", { model_explicit: true });                                 // 選び直していなくても、出ている物で動く
  desk.pc.models = [{ ...PC, off: true }, MAC];
  await shown("auto", { model_explicit: false });
  desk.pc.models = [MAC];
  await shown("auto", { model_explicit: false });
});

test("名前を付けずに頼むと、サーバーが付けた名前のプロジェクトで続く", async ({ page }) => {
  const desk = await open(page, "/assistant?project=");
  await box(page).fill("時計を作って");
  await send(page);
  await expect.poll(() => sends(desk).length).toBe(1);
  await expect(project(page)).toHaveValue("chat-auto");
});

test("寝ている機械: 押すまで起こさず、起きたら書いた文と名前を持って移る", async ({ page }) => {
  const desk = new Desk();
  desk.set("asleep");
  await open(page, "/assistant", 320, desk);
  await chooseCode(page);
  await expect(where(page).locator("option")).toHaveText(["この機械", "推論PC（応答がありません）"]);
  await page.getByLabel("新しいプロジェクトの名前").fill("cross");
  await box(page).fill("直して");
  await where(page).selectOption("pc");
  await send(page);
  await expect(page.getByText("推論PC は、まだ起きていません。「起こして作る」を押してください")).toBeVisible();
  await fits(page);
  await page.screenshot({ path: "test-results/one-desk-make-asleep-320.png" });
  expect([desk.wakes, sends(desk).length]).toEqual([0, 0]);
  await page.getByRole("button", { name: "起こして作る", exact: true }).click();
  await expect(page.getByRole("button", { name: "起こしています…" })).toBeDisabled();
  expect(desk.wakes).toBe(1);
  desk.set("ready");
  await expect(page).toHaveURL(/on=pc/, { timeout: 10_000 });
  await expect(page.getByLabel("新しいプロジェクトの名前")).toHaveValue("cross");
  await expect(box(page)).toHaveValue("直して");
});

test("作れない機械は、理由を添えて選べなくする。前に選んだ場所が使えなければ、手元から始める", async ({ page }) => {
  const desk = new Desk();
  desk.pc.code = false;
  await page.evaluate(() => localStorage.setItem("control-deck:make-place", "pc"));
  await open(page, "/assistant", 390, desk);
  await chooseCode(page);
  await expect(where(page).locator("option")).toHaveText(["この機械", "推論PC（OpenCode を使えません）"]);
  await expect(where(page).locator("option").nth(1)).toHaveAttribute("disabled");
  await expect(where(page)).toHaveValue("");
  await expect(page).not.toHaveURL(/on=pc/);
});

test("手元で作れないときは、OpenCode を選ぶだけで、作れる機械に移る", async ({ page }) => {
  const desk = new Desk();
  desk.here.code = false;
  await open(page, "/assistant", 390, desk);
  await chooseCode(page);
  await expect(page).toHaveURL(/on=pc/);
  await expect(where(page)).toHaveValue("pc");
  await expect(where(page).locator("option").first()).toHaveText("この機械（OpenCode を使えません）");
});

test("手元の AI の一覧も、機械ごとに分かれる。動かない物は、理由を添えて選べない", async ({ page }) => {
  const desk = new Desk();
  desk.here.models = [{ ...PC, id: "mac-main", name: "mac-main" }, { id: "pc-main", name: "pc-main", machine: "推論PC", hint: "推論PC・眠っています。自動で起こす設定が切です", off: true }];
  await open(page, "/assistant?project=", 390, desk);
  await expect(ai(page).locator("optgroup")).toHaveCount(2);
  expect(await ai(page).locator("optgroup").evaluateAll((all) => all.map((one) => one.getAttribute("label")))).toEqual(["この機械 の AI", "推論PC の AI"]);
  await expect(ai(page).locator('[data-model-option="pc-main"]')).toHaveAttribute("disabled");
  await expect(ai(page).locator('[data-model-option="pc-main"]')).toHaveText("推論PC・pc-main — 眠っています。自動で起こす設定が切です");
});

test("今のプロジェクトを、作業フォルダの選択から相手へ写し、写した物を相手で開ける", async ({ page }) => {
  const start = new Desk();
  start.pc.roots.push("/CodeDEV");
  const desk = await open(page, "/assistant?project=only-here", 320, start);
  await expect(project(page)).toHaveValue("only-here");
  await project(page).selectOption({ label: "📤 only-here を推論PC へ写す" });
  await expect(project(page)).toHaveValue("only-here");
  await page.getByRole("dialog", { name: "「only-here」を 推論PC へ写す" }).getByRole("button", { name: "このフォルダへ写す" }).click();
  await expect.poll(() => desk.copies).toEqual([{ from: { machine: "local", path: "/CodeDEV/only-here" }, to: { machine: "pc", path: "/CodeDEV" }, skip_rebuilt: true }]);          // 相手のプロジェクトの置き場から始まる
  desk.jobs = [{ id: "c1", title: "only-here を推論PCへ写す", status: "succeeded", error: "", finished_at: Date.now() / 1000, progress: {}, result: { path: "/CodeDEV/only-here", machine: "pc" } }];
  // 届いたら、その場から相手の Project Lab で開ける。両方の一覧をもう読んであっても、先頭のプロジェクトに替わらない
  desk.pc.projects.push({ id: "only-here", name: "写した物" });
  await page.reload();
  await page.locator("[data-assistant-plus]").waitFor();
  const inApp = (to: string) => page.evaluate((at) => { history.pushState({}, "", at); dispatchEvent(new PopStateEvent("popstate")); }, to);
  await inApp("/project-lab");
  await page.getByRole("button", { name: "app", exact: false }).first().click();
  await expect(page.getByRole("dialog", { name: "プロジェクト" }).getByText("only-pc")).toBeVisible();        // 相手の一覧も読めた
  await page.keyboard.press("Escape");
  await inApp("/files");
  await inApp("/project-lab?project=only-here");
  await expect(page.locator("header button").filter({ hasText: "only-here" })).toBeVisible();
  await page.getByRole("button", { name: "プロジェクト情報" }).first().click();
  await page.getByRole("dialog", { name: "プロジェクト情報" }).getByRole("link", { name: "開く", exact: true }).click();
  await expect(page).toHaveURL(/\/project-lab\?project=only-here&on=pc/);
  await expect(page.locator("header button").filter({ hasText: "写した物" })).toBeVisible();
});

test("OpenCode のページ: 作る場所に相手を選ぶと、相手に作り、そのまま相手の会話が開く", async ({ page }) => {
  const desk = await open(page, "/files", 320);
  await openCodePage(page);
  await page.getByPlaceholder(/プロジェクト名/).fill("cross");
  await where(page).selectOption("pc");
  await page.getByLabel(/最初の指示/).fill("足し算を直して");
  await fits(page);
  await page.screenshot({ path: "test-results/one-desk-make-opencode-320.png" });
  await page.getByRole("button", { name: "推論PC に作る" }).click();
  await expect(page).toHaveURL(/\/assistant\?.*on=pc/);
  await expect(project(page)).toHaveValue("cross");
  await expect(box(page)).toHaveValue("足し算を直して");
  expect(desk.writes("pc")).toEqual(["POST /opencode/projects"]);
  expect(desk.writes("")).toEqual([]);

  // 相手の既存のプロジェクトも、同じ一覧から選んで、そのまま会話が始まる（消すのは手元の物だけ）
  await openCodePage(page);
  await page.getByRole("button", { name: /既存のプロジェクト/ }).click();
  await page.locator('select:has(option[value="pc:only-pc"])').selectOption("pc:only-pc");
  await expect(page.getByRole("button", { name: "選択中のプロジェクトを削除" })).toBeDisabled();
  await page.getByRole("button", { name: "会話を始める" }).click();
  await expect(page).toHaveURL(/\/assistant\?.*on=pc/);
  await expect(project(page)).toHaveValue("only-pc");

  desk.set("asleep");
  await openCodePage(page);
  await expect(where(page)).toHaveValue("pc");                                      // 前に選んだ場所から
  await page.getByPlaceholder(/プロジェクト名/).fill("second");
  expect(desk.wakes).toBe(0);
  await page.getByRole("button", { name: "起こして作る" }).click();
  await expect(page.getByRole("button", { name: /推論PC を起こしています/ })).toBeDisabled();
  desk.set("ready");
  await expect(page).toHaveURL(/\/assistant\?.*on=pc/, { timeout: 10_000 });
  await expect(project(page)).toHaveValue("second");
  expect(desk.wakes).toBe(1);
});

test("使える機械が手元だけのときは、作る場所も AI の選択も出ない", async ({ page }) => {
  const desk = new Desk();
  desk.machines = [];
  await open(page, "/assistant?project=", 390, desk);
  await expect(project(page)).toBeVisible();
  await expect(where(page)).toHaveCount(0);
  await expect(ai(page)).toHaveCount(0);
  await expect(project(page).locator("option", { hasText: "写す" })).toHaveCount(0);
  await openCodePage(page);
  await expect(page.getByPlaceholder(/プロジェクト名/)).toBeVisible();
  await expect(where(page)).toHaveCount(0);
});
