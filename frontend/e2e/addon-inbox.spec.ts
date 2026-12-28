// 目的: ほかの機械で作った成果物が、ファイル画面の一覧の上から見つかり、画像と音をその場で見られ、残す・Project Lab へ移す・消すができること。
//       外付けが見えないときに理由が出て、見えない物は開けないと分かること。置き場の設定が、設定の検索から直接開けて変えられること。何も無いときは場所を取らないこと。
//       320px・1280px・1440px とも横にはみ出さず、押す所が切れないこと。
// 根拠: 2026-12-27 利用者「AONEXIS には、MAC 側に成果物が渡るようにして。推論 PC で生成した場合は一時フォルダに移動するとか Project Lab フォルダに移動するとか」
//       「書き換えが多いルートは外部接続の SSD を使うこと」。
// 対象: feature:addons, feature:files, route:/files, api:GET /api/v1/addon-inbox, api:PUT /api/v1/addon-inbox/settings, api:POST /api/v1/addon-inbox/{item_id}/project, api:DELETE /api/v1/addon-inbox/{item_id}
// 評価: 物は page.route で模擬する（受け取りと置き場の本物は backend/tests/test_addon_inbox.py）。何も無い時と設定の読み取りは、試験用サーバーの本物で見る。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const LONG = "とても長い名前の成果物_夜の街を歩く人たち_最終版の候補その3.png";
const NOTICE = "外付けが見えないので内蔵に置いています（SSD）";

async function mockInbox(page: Page) {
  const now = Date.now() / 1000;
  const base = { addon_id: "media-forge", size: 3_400_000, created_at: now - 3600, keep: false, local_only: false, project_id: "", where: "internal", available: true, viewable: true };
  let items = [
    { ...base, id: "a", name: LONG, content_type: "image/png" },
    { ...base, id: "b", name: "朗読.wav", addon_id: "sonic-forge", content_type: "audio/wav", where: "external", available: false },
    { ...base, id: "c", name: "設計.html", content_type: "text/html", viewable: false, local_only: true },
    { ...base, id: "d", name: "表紙.png", content_type: "image/png", where: "project", project_id: "demo" },
  ];
  let settings = { place: "auto", project_id: "", external: "/Volumes/SSD", keep_days: 14, max_gb: 20, drives: [{ path: "/Volumes/T7", name: "T7", free: 9e11 }],
    drive_note: "初めて使うときは、この Mac の画面に macOS の許可の確認が出ます。", notice: NOTICE };
  const sent: string[] = [];
  await page.route(/\/api\/v1\/project-lab\/projects$/, (route) => route.fulfill({ json: [{ id: "demo", name: "デモ" }] }));
  await page.route(/\/api\/v1\/addon-inbox(\/.*)?$/, (route) => {
    const request = route.request(), [id, act] = new URL(request.url()).pathname.split("/addon-inbox")[1].split("/").slice(1), method = request.method();
    if (method !== "GET") sent.push(`${method} ${id} ${act ?? ""} ${request.postData() ?? ""}`.trim());
    if (id === "settings") {
      if (method === "PUT") settings = { ...settings, ...request.postDataJSON() };
      if (settings.external !== "/Volumes/SSD") settings.notice = "";
      return route.fulfill({ json: settings });
    }
    if (act === "content") return route.fulfill({ contentType: "image/png", body: PNG });
    if (act === "keep") items = items.map((item) => (item.id === id ? { ...item, ...request.postDataJSON() } : item));
    if (act === "project") items = items.map((item) => (item.id === id ? { ...item, where: "project", project_id: request.postDataJSON().project_id } : item));
    if (method === "DELETE") items = items.filter((item) => item.id !== id);
    if (id) return route.fulfill({ json: { ok: true } });
    return route.fulfill({ json: { items, count: items.length, temp_bytes: 10_200_000, keep_days: 14, max_gb: 20, notice: settings.notice } });
  });
  return sent;
}

for (const width of [320, 1280, 1440]) {         // 1360px からは、ファイル画面が左右に分かれた別の姿
  test(`ファイル: 受け取った物を見る・残す・移す・消す（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 860 });
    await establishSession(page, context);
    const sent = await mockInbox(page);
    await page.goto("/files");
    const bar = page.getByTestId("inbox-bar");
    await expect(bar).toContainText("受け取った物 4 件");
    await expect(bar).toContainText(NOTICE);
    await page.screenshot({ path: `test-results/addon-inbox-bar-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);

    await bar.getByRole("button").click();
    const sheet = page.getByRole("dialog", { name: "受け取った物" });
    const row = (name: string) => sheet.getByTestId("inbox-item").filter({ hasText: name });
    const choose = async (name: string, item: string) => { await row(name).getByRole("button", { name: `${name} の操作` }).click(); await page.getByRole("menuitem", { name: item }).click(); };
    await expect(row(LONG)).toContainText("あと 14 日で消えます");
    await expect(row("朗読.wav")).toContainText("つなぐと開けます");
    await expect(row("設計.html")).toContainText("守る資料");
    await expect(row("設計.html").getByRole("button")).toHaveCount(1);          // 画面の中では開けない（操作だけ）
    await row(LONG).getByRole("button", { name: `${LONG} を見る` }).click();
    await expect(sheet.getByRole("img", { name: LONG })).toBeVisible();
    await page.screenshot({ path: `test-results/addon-inbox-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    expect(await sheet.evaluate((el) => [...el.querySelectorAll("li, button, p")].filter((one) => one.getBoundingClientRect().right > innerWidth + 0.5).length)).toBe(0);

    await choose(LONG, "残す（自動で消さない）");
    await expect(row(LONG)).toContainText("· 残す");
    await choose("設計.html", "Project Lab へ移す");
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("守る資料から作った物です");
    await expect(dialog.getByRole("button", { name: "移す" })).toBeDisabled();
    await dialog.getByLabel("プロジェクト").selectOption("demo");
    await page.screenshot({ path: `test-results/addon-inbox-move-${width}.png` });
    await dialog.getByRole("button", { name: "移す" }).click();
    await expect(row("設計.html")).toContainText("Project Lab: demo");
    await choose(LONG, "消す");
    await expect(dialog).toContainText("元に戻せません");
    await dialog.getByRole("button", { name: "消す" }).click();
    await expect(row(LONG)).toHaveCount(0);
    expect(sent).toEqual(['PUT a keep {"keep":true}', 'POST c project {"project_id":"demo"}', "DELETE a"]);
  });

  test(`ファイル: 受け取った物の置き場の設定（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 860 });
    await establishSession(page, context);
    const sent = await mockInbox(page);
    await page.goto("/files?inbox=settings");               // 設定の検索の行き先
    const form = page.getByTestId("inbox-settings");
    await expect(form).toContainText(NOTICE);
    await expect(form.getByLabel("一時フォルダの場所")).toHaveValue("/Volumes/SSD");
    await page.screenshot({ path: `test-results/addon-inbox-settings-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await form.getByLabel("一時フォルダの場所").selectOption("/Volumes/T7");
    await expect(form).not.toContainText(NOTICE);
    await form.getByRole("button", { name: "Project Lab" }).click();
    expect(sent).toHaveLength(1);                            // プロジェクトを選ぶまでは変えない
    await form.getByLabel("プロジェクト").selectOption("demo");
    await expect(form.getByRole("button", { name: "Project Lab" })).toHaveAttribute("aria-pressed", "true");
    await form.getByLabel("一時フォルダに置く日数").fill("30");
    await form.getByLabel("一時フォルダに置く日数").press("Enter");
    await expect.poll(() => sent.map((line) => line.replace("PUT settings  ", ""))).toEqual(
      ['{"external":"/Volumes/T7"}', '{"place":"project","project_id":"demo"}', '{"keep_days":30}']);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.waitForTimeout(400);
    await page.screenshot({ path: `test-results/addon-inbox-settings-${width}-dark.png` });
  });
}

test("ファイル: 何も受け取っていなければ、場所を取らず、メニューからは開ける", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  const listed = page.waitForResponse(/\/api\/v1\/addon-inbox$/);
  await page.goto("/files");
  expect((await listed).status()).toBe(200);
  await expect(page.getByTestId("inbox-bar")).toHaveCount(0);
  await page.getByRole("button", { name: "File menu" }).click();
  await page.getByRole("menuitem", { name: "受け取った物" }).click();
  const sheet = page.getByRole("dialog", { name: "受け取った物" });
  await expect(sheet).toContainText("まだありません");
  await sheet.getByRole("button", { name: "置き場の設定" }).click();
  await expect(sheet.getByRole("button", { name: "頼んだ場所に合わせる" })).toHaveAttribute("aria-pressed", "true");
  await expect(sheet.getByLabel("一時フォルダの大きさの上限")).toHaveValue("20");
});
