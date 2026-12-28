// 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の型が、Apps・Files・GitHub・Logs・Remote・Workflows・News でも守られていること。
//   - 一覧＋詳細（Apps・GitHub・Files・Logs・Remote・Workflows）: 幅 1360px〜 は左に一覧・右に詳細。選んでいないときも右は空でない（まとめ・下見）。
//     選んだ物は URL に持ち、行に印（aria-current）、Esc で閉じる。空の姿は「次の一手」と「できること」。1280px では前のまま（1 列）。
//   - News: 紙面（トップの見出しが大きい・脇に文脈）。読む画面は本文の読む幅を守り、脇に出どころと同じ話題。News の色のテーマは壊さない。
//   - どの画面も 1440・1920・2560 で横にはみ出さない。
// 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。
//   API は模擬（support/lux-b-mock.ts）。本物の GitHub・リモート接続にはつながない。画面写真: SHOTS_DIR を指定すると、そこへ撮る（コミットしない）。
// 対象: file:frontend/src/features/lux/kit.tsx, feature:apps, feature:files, feature:github, feature:logs, feature:remote, feature:workflows, feature:news
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { demoLogLines, mockApps, mockFiles, mockGitHub, mockNewsSources, mockReader, mockRemote, mockRunner, mockWorkflows } from "./support/lux-b-mock";
import { mockNews } from "./support/news-mock";
import { mockNoesis } from "./support/news-noesis-mock";

const SHOTS = process.env.SHOTS_DIR;
const shot = async (page: Page, name: string) => { if (SHOTS) { await page.waitForTimeout(450); await page.screenshot({ path: `${SHOTS}/${name}.jpg`, type: "jpeg", quality: 84 }); } };
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
const SIZES = [[1440, 900], [1920, 1080], [2560, 1440]] as const;
const pc = async (page: Page, w = 1920, h = 1080, theme: "dark" | "light" = "dark") => {
  await page.setViewportSize({ width: w, height: h });
  await page.emulateMedia({ colorScheme: theme });
  await page.addInitScript((t) => { try { localStorage.setItem("cd-theme", t); } catch { /* 無視 */ } }, theme);
};
/** 右の列（詳細）が、幅の 55% 以上を中身で使っていること（中央に細く寄せて両脇を空けない）。 */
const fills = (page: Page, testid: string) => page.getByTestId(testid).evaluate((el) => {
  const box = el.getBoundingClientRect(); let l = Infinity; let r = -Infinity;
  for (const child of el.querySelectorAll<HTMLElement>("*")) { const b = child.getBoundingClientRect(); if (b.width && b.height) { l = Math.min(l, b.left); r = Math.max(r, b.right); } }
  return (r - l) / box.width;
});

test.beforeEach(async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
});

test("Apps: 1360px〜 は一覧＋詳細（選ばないときはアプリの今・選ぶと右に開く・Esc で閉じる）。1280px は前のまま", async ({ page }) => {
  await mockApps(page);
  for (const [w, h] of SIZES) {
    await pc(page, w, h);
    await page.goto("/apps");
    await expect(page.getByTestId("apps-page")).toHaveAttribute("data-layout", "split");
    const overview = page.getByTestId("apps-detail").getByTestId("apps-overview");
    await expect(overview).toContainText("3/ 6 件が稼働中");
    await expect(page.getByTestId("apps-care")).toContainText("通知の中継");      // 要対応の印は常に出す
    expect(await noOverflow(page)).toBe(true);
    expect(await fills(page, "apps-detail"), `${w}: 右の列を使い切る`).toBeGreaterThan(0.55);
    await shot(page, `apps-${w}-overview`);
  }
  const list = page.getByTestId("apps-list");
  await list.locator("[data-app-card]").first().click();
  await expect(page).toHaveURL(/app=1/);
  await expect(list.locator("[data-app-card]").first()).toHaveAttribute("aria-current", "true");
  const pane = page.getByTestId("app-pane");
  await expect(pane.getByRole("heading", { name: "見本の Web サーバー" })).toBeVisible();
  await expect(pane.getByRole("button", { name: "見本の Web サーバー を停止" })).toBeVisible();   // 主操作は 1 個
  await expect(pane.getByRole("log", { name: "ログの末尾" })).toContainText("server started");
  await shot(page, "apps-2560-detail");
  await page.setViewportSize({ width: 1440, height: 900 });
  await shot(page, "apps-1440-detail");
  await pane.getByRole("button", { name: "見本の Web サーバー のメニュー" }).click();
  await expect(page.getByRole("menuitem", { name: "削除" })).toBeVisible();          // 破壊的な操作はメニューの中（確認は前のまま）
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/app=/);
  await expect(page.getByTestId("apps-overview")).toBeVisible();
  // 1280px は前のまま（1 列のカード。押すと詳細のシート）
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByTestId("apps-page")).toHaveAttribute("data-layout", "column");
  await expect(page.getByTestId("apps-overview")).toHaveCount(0);
  await expect(page.locator("[data-app-card]")).toHaveCount(6);
});

test("Apps: 空の姿は、次の一手とできること（破線の箱ではない）", async ({ page }) => {
  await mockApps(page, []);
  await pc(page, 1920, 1080, "light");
  await page.goto("/apps");
  const empty = page.getByTestId("apps-empty");
  await expect(empty.getByText("登録されたアプリはありません")).toBeVisible();
  await expect(empty.getByRole("button", { name: "最初のアプリを追加" })).toBeVisible();
  await expect(empty.getByRole("listitem")).toHaveCount(3);
  expect(await fills(page, "apps-empty")).toBeGreaterThan(0.55);
  await shot(page, "apps-1920-light-empty");
  // 見本の一覧の字が、隣の列へはみ出さない（狭い見本では一覧だけにする）
  for (const width of [1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    const list = page.locator(".lb-ghost-list");
    await expect(list).toBeVisible();
    expect(await list.evaluate((e) => e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(0);
    expect(await page.locator(".lb-ghost-detail").isVisible()).toBe(width === 1920);
  }
});

test("GitHub: 一覧＋詳細（選ばないときはリポジトリの今・選ぶと記録の流れ・主操作は更新だけ）。空の姿", async ({ page }) => {
  await mockGitHub(page);
  for (const [w, h] of SIZES) {
    await pc(page, w, h, w === 1440 ? "light" : "dark");
    await page.goto("/github");
    await expect(page.getByTestId("github-page")).toHaveAttribute("data-layout", "split");
    const overview = page.getByTestId("github-detail").getByTestId("github-overview");
    await expect(overview).toContainText("example-user でログイン中");
    await expect(page.getByTestId("github-care")).toContainText("notes");
    expect(await noOverflow(page)).toBe(true);
    expect(await fills(page, "github-detail")).toBeGreaterThan(0.55);
    await shot(page, `github-${w}-overview`);
  }
  await page.getByTestId("github-list").getByRole("button", { name: /sample-app/ }).click();
  await expect(page).toHaveURL(/repo=1/);
  await expect(page.getByTestId("github-list").getByRole("button", { name: /sample-app/ })).toHaveAttribute("aria-current", "true");
  const pane = page.getByTestId("repo-pane");
  await expect(pane.getByTestId("repo-log").getByRole("listitem")).toHaveCount(6);
  await expect(pane.getByRole("button", { name: "更新" })).toBeVisible();
  await expect(pane.getByRole("button", { name: /削除/ })).toHaveCount(0);       // 破壊的な操作は常時は出さない（メニューの中）
  await shot(page, "github-2560-detail");
  await pane.getByRole("button", { name: "sample-app のメニュー" }).click();
  await page.getByRole("menuitem", { name: "削除" }).click();
  await expect(page.getByText("フォルダごと削除する（取り消せません）")).toBeVisible();   // 確認は前のシートのまま
  await page.keyboard.press("Escape");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByTestId("github-page")).toHaveAttribute("data-layout", "column");
  await expect(page.getByRole("button", { name: "⏪ リバート" }).first()).toBeVisible();
  // 空の姿
  await page.unrouteAll(); await mockGitHub(page, []);
  await pc(page, 1920, 1080);
  await page.goto("/github");
  await expect(page.getByTestId("github-empty").getByRole("button", { name: "最初のリポジトリを追加" })).toBeVisible();
  await shot(page, "github-1920-empty");
});

test("Remote: 一覧＋詳細（選ばないときはリモートの今・要対応の知らせは残る・削除はメニューの中）。空の姿", async ({ page }) => {
  await mockRemote(page, undefined, { self_connection_available: false, recovery_hint: "sudo systemctl start xrdp" });
  for (const [w, h] of SIZES) {
    await pc(page, w, h, w === 2560 ? "light" : "dark");
    await page.goto("/remote");
    test.skip(await page.locator("[data-remote-disabled]").count() > 0, "リモートデスクトップが切ってある環境");
    await expect(page.getByTestId("remote-page")).toHaveAttribute("data-layout", "split");
    const overview = page.getByTestId("remote-detail").getByTestId("remote-overview");
    await expect(overview.getByText("ServerPCのRDPサービスが停止しています")).toBeVisible();     // 要対応の知らせは PC でも出す
    await expect(overview.getByText("sudo systemctl start xrdp")).toBeVisible();
    await expect(overview.getByRole("button", { name: "ServerPC へ接続" })).toBeEnabled();
    expect(await noOverflow(page)).toBe(true);
    expect(await fills(page, "remote-detail")).toBeGreaterThan(0.55);
    await shot(page, `remote-${w}-overview`);
  }
  await pc(page, 1920, 1080);
  await page.getByTestId("remote-list").getByRole("button", { name: /作業用の Windows/ }).click();
  await expect(page).toHaveURL(/c=2/);
  const pane = page.getByTestId("remote-pane");
  await expect(pane.getByRole("button", { name: "接続", exact: true })).toBeEnabled();
  await expect(pane.getByText("預かっています（表示しません）")).toBeVisible();          // パスワードの値は出さない
  await shot(page, "remote-1920-detail");
  await pane.getByRole("button", { name: "作業用の Windows のメニュー" }).click();
  await page.getByRole("menuitem", { name: "削除" }).click();
  await expect(page.getByText("「作業用の Windows」を削除しますか？")).toBeVisible();
  await page.getByRole("button", { name: "キャンセル" }).click();
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/c=/);
  await page.unrouteAll(); await mockRemote(page, []);
  await page.goto("/remote");
  await expect(page.getByTestId("remote-empty").getByRole("button", { name: "接続を追加" })).toBeVisible();
  await shot(page, "remote-1920-empty");
});

test("Logs: 左にアプリ・右にログ（選ばないときはログの今・重さで絞れる・ログソースは残る）。1280px は前のまま", async ({ page }) => {
  await mockApps(page);
  await page.routeWebSocket(/\/apps\/\d+\/logs\/stream/, (ws) => { ws.send(JSON.stringify({ type: "initial", lines: demoLogLines() })); });
  await pc(page, 1920, 1080);
  await page.goto("/logs");
  await expect(page.getByTestId("logs-page")).toHaveAttribute("data-layout", "split");
  await expect(page.getByTestId("logs-overview")).toContainText("3件のアプリが、いま書いています");
  await expect(page.getByTestId("logs-apps").getByRole("button")).toHaveCount(5);      // リンクだけのアプリは出さない
  expect(await fills(page, "logs-detail")).toBeGreaterThan(0.55);
  await shot(page, "logs-1920-overview");
  await page.getByTestId("logs-apps").getByRole("button", { name: /見本の Web サーバー/ }).click();
  await expect(page).toHaveURL(/app=1/);
  const log = page.getByRole("log", { name: "アプリログ" });
  await expect(log).toContainText("server started");
  await expect(page.getByLabel("ログソース")).toHaveValue("stdout");
  for (const [w, h] of SIZES) { await page.setViewportSize({ width: w, height: h }); expect(await noOverflow(page)).toBe(true); await shot(page, `logs-${w}-stream`); }
  await page.getByRole("button", { name: /^エラー/ }).click();
  await expect(log).toContainText("upstream timeout");
  await expect(log).not.toContainText("server started");
  await expect(page.getByTestId("logs-detail")).toContainText("40 行");
  await shot(page, "logs-2560-errors");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByLabel("アプリを選択")).toHaveValue("1");
  await expect(page.getByTestId("logs-page")).toHaveCount(0);
});

test("Files: 一覧＋下見（選ばないときはこのフォルダ・選ぶと右に下見・並べ替え・フォルダは 1 回で入る）。空のフォルダ。1280px は前のまま", async ({ page }) => {
  await mockFiles(page);
  await pc(page, 1920, 1080);
  await page.goto("/files?path=/mock");
  await expect(page.getByTestId("files-page")).toHaveAttribute("data-layout", "split");
  const list = page.getByTestId("files-list");
  await expect(list.locator("[data-file-row]")).toHaveCount(14);
  await expect(page.getByTestId("files-overview")).toContainText("フォルダ 3 · ファイル 11");
  await expect(page.getByRole("button", { name: "ファイルをアップロード", exact: true })).toBeVisible();
  expect(await fills(page, "files-detail")).toBeGreaterThan(0.55);
  await shot(page, "files-1920-overview");
  // 並べ替え: フォルダは常に先、サイズの大きい順
  await page.getByRole("button", { name: "サイズで並べ替え" }).click();
  await expect(list.locator("[data-file-row]").nth(3)).toContainText("clip.mp4");
  await page.getByRole("button", { name: "名前で並べ替え" }).click();
  // テキスト: 右に中身。主操作は編集
  await list.getByText("README.md", { exact: true }).click();
  await expect(page).toHaveURL(/sel=README\.md/);
  const pane = page.getByTestId("file-pane");
  await expect(pane.getByLabel("README.md の中身")).toContainText("見本のプロジェクト");
  await expect(pane.getByRole("button", { name: "編集" })).toBeVisible();
  await shot(page, "files-1920-text");
  // 画像: 幅が広いほど下見が大きい
  await list.getByText("diagram.svg", { exact: true }).click();
  const img = pane.getByRole("img", { name: "diagram.svg" });
  await expect(img).toBeVisible();
  const widths: number[] = [];
  for (const [w, h] of SIZES) { await page.setViewportSize({ width: w, height: h }); await page.waitForTimeout(200); widths.push((await img.boundingBox())!.width); expect(await noOverflow(page)).toBe(true); await shot(page, `files-${w}-image`); }
  expect(widths[2], "2560 では下見が大きくなる").toBeGreaterThan(widths[0] * 1.4);
  await pane.getByRole("button", { name: "diagram.svg の操作" }).click();
  await expect(page.getByRole("menuitem", { name: "Move to Trash" })).toBeVisible();     // 消すのはメニューの中
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/sel=/);
  // フォルダは 1 回で入る。空のフォルダは次の一手
  await pc(page, 1440, 900, "light");
  await list.getByText("project", { exact: true }).click();
  await expect(page).toHaveURL(/path=%2Fmock%2Fproject/);
  await expect(page.getByTestId("files-overview").getByText("「project」はまだ空です")).toBeVisible();
  await expect(page.getByText("空のフォルダです")).toBeVisible();
  await page.reload();
  await shot(page, "files-1440-light-empty");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByTestId("files-page")).toHaveCount(0);
  await expect(page.getByText("空のフォルダです")).toBeVisible();
});

test("Workflows: 一覧＋詳細（選ばないときはワークフローの今・選ぶと流れ図・主操作は編集だけ・削除はメニューの中）。空の姿", async ({ page }) => {
  await mockWorkflows(page);
  for (const [w, h] of SIZES) {
    await pc(page, w, h, w === 1440 ? "light" : "dark");
    await page.goto("/workflows");
    await expect(page.getByTestId("workflows-page")).toHaveAttribute("data-layout", "split");
    await expect(page.getByTestId("workflows-overview")).toContainText("公開 3 · スケジュール 2");
    await expect(page.getByTestId("workflows-care")).toContainText("受け取った資料の整理");
    expect(await noOverflow(page)).toBe(true);
    expect(await fills(page, "workflows-detail")).toBeGreaterThan(0.55);
    await shot(page, `workflows-${w}-overview`);
    await page.getByTestId("workflows-list").getByRole("button", { name: /朝のまとめ/ }).click();
    await expect(page).toHaveURL(/wf=1/);
    const pane = page.getByTestId("workflow-pane");
    await expect(pane.getByRole("img", { name: "ノード 5 個の流れ図" })).toBeVisible();
    await expect(pane.getByRole("button", { name: "編集", exact: true })).toBeVisible();
    await expect(pane.getByRole("button", { name: /Delete|削除/ })).toHaveCount(0);
    expect(await fills(page, "workflows-detail")).toBeGreaterThan(0.55);
    await shot(page, `workflows-${w}-detail`);
  }
  await page.getByRole("button", { name: "朝のまとめ のメニュー" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await expect(page.getByText("「朝のまとめ」を削除しますか？")).toBeVisible();
  await page.getByRole("button", { name: "キャンセル" }).click();
  await page.keyboard.press("Escape");
  await expect(page).not.toHaveURL(/wf=/);
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByTestId("workflows-page")).toHaveAttribute("data-layout", "column");
  await expect(page.getByRole("button", { name: "朝のまとめ menu" })).toBeVisible();
  await page.unrouteAll(); await mockWorkflows(page, []);
  await pc(page, 1920, 1080);
  await page.goto("/workflows");
  await expect(page.getByTestId("workflows-empty").getByRole("button", { name: "最初のワークフローを作成" })).toBeVisible();
  await expect(page.getByTestId("workflows-empty").getByRole("button", { name: "サンプルから始める" })).toBeVisible();
  await shot(page, "workflows-1920-empty");
});

test("WorkflowRunner: 広い画面は 入力・実行と出力・契約 の 3 列（実行前も真ん中は空でない）。1440 は 2 列", async ({ page }) => {
  await mockRunner(page);
  await pc(page, 2560, 1440);
  await page.goto("/runner?workflow=1");
  await expect(page.getByRole("heading", { name: "朝のまとめ" })).toBeVisible();
  await expect(page.getByTestId("runner-desk")).toHaveAttribute("data-cols", "3");
  await expect(page.getByTestId("runner-result")).toContainText("まとめ（text）");
  const box = (await page.getByTestId("runner-desk").boundingBox())!;
  expect(box.width, "2560 でも中央に細く寄せない").toBeGreaterThan(1500);
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "runner-2560");
  await page.setViewportSize({ width: 1920, height: 1080 }); await shot(page, "runner-1920");
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.getByTestId("runner-result")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /実行/ }).first()).toBeVisible();
  await shot(page, "runner-1440");
});

test("News: 1360px〜 の今日は紙面＋脇の列（見出しが上・脇にまとめ）。デザインを変えても崩れない。1280px は前のまま", async ({ page }) => {
  await mockNews(page, { design: "broadcast" });
  await mockNoesis(page, "ok");
  for (const [w, h] of SIZES) {
    await pc(page, w, h);
    await page.goto("/news");
    await expect(page.getByTestId("news-shell")).toHaveAttribute("data-layout", "desk");
    const desk = page.getByTestId("news-today-desk");
    await expect(desk.getByTestId("news-root")).toBeVisible();
    const side = page.getByTestId("news-today-side");
    await expect(side.getByTestId("noesis-pulse")).toBeVisible();      // 変化の 1 行（要対応の印）は脇に常に出る
    await expect(side.getByTestId("noesis-fields")).toBeVisible();
    // 紙面の見出しが、最初の画面の上半分に入っている（まとめに押し下げられない）
    const top = await desk.getByTestId("news-root").locator("h2, h3, .nw-head").first().evaluate((el) => el.getBoundingClientRect().top);
    expect(top, `${w}: 見出しの位置`).toBeLessThan(h / 2);
    // 紙面と脇で幅を使い切る（中央に細く寄せない）
    const used = await desk.evaluate((el) => el.getBoundingClientRect().width / window.innerWidth);
    expect(used, `${w}: 幅`).toBeGreaterThan(0.6);
    expect(await noOverflow(page)).toBe(true);
    await shot(page, `news-${w}-today`);
  }
  await page.goto("/news?tab=latest");
  await expect(page.locator(".nw-grid")).toBeVisible();
  const cols = await page.locator(".nw-grid").evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(" ").length);
  expect(cols, "2560: 新着は列が増える").toBeGreaterThanOrEqual(4);
  await shot(page, "news-2560-latest");
  await page.goto("/news?tab=topics");
  await expect(page.getByTestId("news-shell")).toHaveAttribute("data-tab", "topics");
  expect(await noOverflow(page)).toBe(true);
  await shot(page, "news-2560-topics");

  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/news");
  await expect(page.getByTestId("news-shell")).toHaveAttribute("data-layout", "stack");
  await expect(page.getByTestId("news-today-desk")).toHaveCount(0);
  await expect(page.getByTestId("noesis-pulse")).toBeVisible();
});

for (const design of ["newspaper", "magazine", "finance", "text"]) test(`News: デザイン ${design} でも 1920px の紙面＋脇が崩れない`, async ({ page }) => {
  await mockNews(page, { design });
  await mockNoesis(page, "ok");
  await pc(page, 1920, 1080, design === "magazine" ? "light" : "dark");
  await page.goto("/news");
  await expect(page.getByTestId("news-root")).toHaveAttribute("data-design", design);      // 選んだデザインはそのまま
  await expect(page.getByTestId("news-today-side").getByTestId("noesis-pulse")).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shot(page, `news-1920-${design}`);
});

test("News の読む画面: 1360px〜 は本文の読む幅を守り、脇に出どころと近い記事。1700px〜 は左に目次", async ({ page }) => {
  await mockNews(page, {});
  await mockReader(page);
  for (const [w, h] of SIZES) {
    await pc(page, w, h, w === 1440 ? "light" : "dark");
    await page.goto("/news/read/1");
    await expect(page.getByTestId("reader-desk")).toBeVisible();
    await expect(page.getByTestId("reader-title")).toContainText("Qwen");
    const width = await page.getByTestId("reader").evaluate((el) => el.getBoundingClientRect().width / parseFloat(getComputedStyle(el).fontSize));
    expect(width, `${w}: 読む幅`).toBeLessThanOrEqual(47);
    const side = page.getByTestId("reader-side");
    await expect(side.getByTestId("reader-source")).toContainText("ITmedia NEWS");
    await expect(side.getByTestId("reader-source")).toContainText("example.com");
    await expect(side.locator("a.nrd-link").first()).toBeVisible();      // 近い記事（同じ話題・同じ出どころ・ほかの新着のどれか）
    if (w >= 1700) await expect(page.getByTestId("reader-toc")).toContainText("手元で動かす"); else await expect(page.getByTestId("reader-toc")).toBeHidden();
    await expect(page.getByTestId("reader-open-original")).toHaveCount(1);
    expect(await noOverflow(page)).toBe(true);
    await shot(page, `news-${w}-read`);
  }
  await page.getByTestId("reader-toc").getByRole("button", { name: "測った値" }).click();
  await expect(page.locator("#nr-h-7")).toBeInViewport();
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByTestId("reader-desk")).toHaveCount(0);
  await expect(page.getByTestId("reader")).toBeVisible();
});

test("News の取得先の管理: 1360px〜 は幅を使い、状態の数字を押して絞れる", async ({ page }) => {
  await mockNewsSources(page);
  for (const [w, h] of SIZES) {
    await pc(page, w, h);
    await page.goto("/news/sources");
    await expect(page.getByTestId("news-sources-page")).toHaveAttribute("data-layout", "wide");
    await expect(page.getByTestId("news-src-row")).toHaveCount(14);
    expect(await noOverflow(page)).toBe(true);
    await shot(page, `news-${w}-sources`);
  }
  const stats = page.getByTestId("news-sources-stats");
  await stats.getByRole("button", { name: /失敗中/ }).click();
  await expect(page.getByTestId("news-src-row")).toHaveCount(1);
  await expect(page.getByTestId("news-src-status")).toHaveValue("failing");      // 前からの絞り込み（select）と同じ状態を動かす
  await stats.getByRole("button", { name: /すべて/ }).click();
  await expect(page.getByTestId("news-src-row")).toHaveCount(14);
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByTestId("news-sources-stats")).toHaveCount(0);
  await expect(page.getByTestId("news-sources-summary")).toContainText("全 14 件");
});
