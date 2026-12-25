// 目的: 設定 › AI › 調査に「機械での読み取りを断っているサイトも読む」（既定は切）があり、管理者だけが変えられること。設定の検索からも見つかること。
//       ファイル画面の「URL から保存」で、いま開いているフォルダへ保存でき、進み・中止・断られた理由が見えること。すぐ終わった保存でも一覧が読み直され、再起動で途切れた物は黙って消えないこと。320px・1280px とも横にはみ出さない。
// 根拠: 2026-12-26 利用者「Webを読み取る機能も導入し、pdfなどのダウンロード機能も。禁止されているところでは規定OFFとして設定を変えられるようにして。」
//       API は page.route で模擬する（外のサイトへは何も取りに行かない。本物の API は backend/tests/test_web_robots_setting.py・test_url_save.py）。
// 対象: feature:web-egress, feature:files, api:PUT /api/v1/web-collector/settings, api:POST /api/v1/files/url-saves
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const LABEL = "機械での読み取りを断っているサイトも読む";
const REFUSED = `example.org は、このページの機械での読み取りを断っています（robots.txt）。管理者が、設定の「${LABEL}」（AI › 機能ごとの AI › 調査）を入にすると読めます`;
const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

async function mockSetting(page: Page, on = false) {
  const state = { read_disallowed: on };
  const sent: unknown[] = [];
  await page.route(/\/api\/v1\/web-collector\/settings$/, (route) => {
    if (route.request().method() === "PUT") {
      sent.push(route.request().postDataJSON());
      Object.assign(state, route.request().postDataJSON());
    }
    return route.fulfill({ json: state });
  });
  return sent;
}

for (const width of [320, 1280]) {
  test(`設定: 断っているサイトも読むかを変えられる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const sent = await mockSetting(page);
    await page.goto("/settings/research");
    const card = page.getByTestId("web-reading");
    const toggle = card.getByLabel(LABEL);
    await expect(toggle).toBeEnabled();
    await expect(toggle).not.toBeChecked();
    await expect(card).toContainText("robots.txt");
    await expect(card).toContainText("ログインが要るページ・403 などで断られたページ・ロボット確認の画面は読みません");
    await expect(card).toContainText("利用規約を守るのは、使う人の責任");
    await expect(card).toContainText("サイトの巡回は、この設定では変わりません");         // 巡回とサイトごとの設定は別の場所（2 つの設定の関係）
    await expect(card.getByRole("link", { name: /Web から集める/ })).toHaveAttribute("href", "/knowledge?tab=add");
    await card.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/web-reading-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    expect(sent).toEqual([]);                       // 開いただけでは何も変えない
    await toggle.click();
    await expect(toggle).toBeChecked();
    expect(sent).toEqual([{ read_disallowed: true }]);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.waitForTimeout(500);                 // 色の移り変わりが終わってから撮る
    await page.screenshot({ path: `test-results/web-reading-${width}-on-dark.png` });
  });

  test(`ファイル: URL から保存（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const folder = "/srv/files/とても長い名前のフォルダ/2026年12月の資料";
    let saves: Record<string, unknown>[] = [];
    const posted: unknown[] = [];
    const cancelled: string[] = [];
    let listed = 0;
    let answer: { status: number; json: object } = { status: 201, json: { job_id: "j1" } };
    await page.route(/\/api\/v1\/files\/presets$/, (route) => route.fulfill({ json: [{ id: "p", label: "資料", path: "/srv/files" }] }));
    await page.route(/\/api\/v1\/files\/list\?/, (route) => { listed += 1; return route.fulfill({ json: { path: folder, entries: [] } }); });
    await page.route(/\/api\/v1\/files\/url-saves$/, (route) => {
      if (route.request().method() === "GET") return route.fulfill({ json: saves });
      posted.push(route.request().postDataJSON());
      return route.fulfill(answer);
    });
    await page.route(/\/api\/v1\/files\/url-saves\/([^/]+)\/cancel$/, (route) => {
      cancelled.push(route.request().url().split("/").at(-2) ?? "");
      saves = saves.filter((item) => item.id !== cancelled.at(-1));
      return route.fulfill({ json: { ok: true } });
    });
    await page.goto(`/files?path=${encodeURIComponent(folder)}`);
    await page.getByRole("button", { name: "File menu" }).click();
    await page.getByRole("menuitem", { name: "URL から保存" }).click();
    const dialog = page.getByRole("dialog", { name: "URL から保存" });
    await expect(dialog.getByRole("button", { name: "保存する" })).toBeDisabled();
    await expect(dialog).toContainText(`保存先: ${folder}`);
    await dialog.getByLabel("ファイルの URL").fill("https://example.org/very/long/path/that/does/not/fit/in/320px/資料.pdf");
    await page.screenshot({ path: `test-results/url-save-dialog-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);

    // 始められない理由は、開いたまま同じ所に出す
    answer = { status: 422, json: { detail: "ユーザー名・パスワードを含む URL は使えません" } };
    await dialog.getByRole("button", { name: "保存する" }).click();
    await expect(dialog.getByRole("alert")).toContainText("ユーザー名・パスワードを含む URL は使えません");
    answer = { status: 201, json: { job_id: "j1" } };
    const base = { source: "https://example.org/very/long/path/that/does/not/fit/in/320px/資料.pdf", completed: 0, total: 0, error: "", name: "", path: "" };
    saves = [{ ...base, id: "j1", status: "running", completed: 52_428_800, total: 209_715_200 }, { ...base, id: "j2", status: "running" },
      { ...base, id: "j3", status: "failed", error: REFUSED }];
    await dialog.getByRole("button", { name: "保存する" }).click();
    await expect(dialog).toHaveCount(0);
    expect(posted.at(-1)).toEqual({ url: base.source, directory: folder });
    const list = page.getByRole("list", { name: "URL からの保存" });
    await expect(list.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "25");
    await expect(page.getByText("画面を閉じても続きます")).toBeVisible();
    await expect(list.locator("[data-status=running]").first()).toContainText("資料.pdf");      // 狭い画面でも、どのファイルか分かる
    await expect(list.locator("[data-status=failed]")).toContainText(REFUSED);
    await page.screenshot({ path: `test-results/url-save-progress-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page.emulateMedia({ colorScheme: "dark" });
    await page.waitForTimeout(500);
    await page.screenshot({ path: `test-results/url-save-progress-${width}-dark.png` });

    // 終わったら一覧を読み直す。中止は、押した物だけ
    const before = listed;
    saves = [{ ...saves[0], status: "succeeded", name: "資料.pdf", path: `${folder}/資料.pdf` }, saves[1], saves[2]];
    await expect(list.locator("[data-status=succeeded]")).toContainText("保存しました");
    await expect.poll(() => listed).toBeGreaterThan(before);
    await list.locator("[data-status=running]").getByRole("button", { name: "中止" }).click();
    await expect(list.locator("[data-status=running]")).toHaveCount(0);
    expect(cancelled).toEqual(["j2"]);
    await list.locator("[data-status=failed]").getByRole("button", { name: "閉じる" }).click();
    await expect(list.locator("[data-status=failed]")).toHaveCount(0);
  });
}

test("設定: 管理できない人には見えるだけで、変えられない。設定の検索から開ける", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  const sent = await mockSetting(page, true);
  await page.goto("/settings");
  await page.getByRole("searchbox", { name: "設定を検索" }).fill("robots.txt");
  await page.getByTestId("settings-search-results").locator("[data-search-hit]", { hasText: LABEL }).click();
  await expect(page).toHaveURL(/\/settings\/research$/);
  await expect(page.getByTestId("web-reading")).toBeInViewport();
  await expect(page.getByTestId("web-reading").getByLabel(LABEL)).toBeChecked();

  await page.route(/\/api\/v1\/auth\/me$/, async (route) => {
    const response = await route.fetch();
    const me = await response.json() as { permissions?: string[] };
    return route.fulfill({ json: { ...me, permissions: (me.permissions ?? []).filter((name) => name !== "settings.manage") } });
  });
  await page.goto("/settings/research");
  const card = page.getByTestId("web-reading");
  await expect(card.getByLabel(LABEL)).toBeDisabled();
  await expect(card).toContainText("変えられるのは、管理者（設定を管理できる人）だけです");
  expect(sent).toEqual([]);

  // いまの設定を見る権限も無い人（403）。失敗ではないので、赤い文にしない
  await page.unroute(/\/api\/v1\/web-collector\/settings$/);
  await page.route(/\/api\/v1\/web-collector\/settings$/, (route) => route.fulfill({ status: 403, json: { detail: "権限がありません" } }));
  await page.setViewportSize({ width: 320, height: 900 });
  await page.goto("/settings/research");
  await expect(card).toContainText("いまの入・切は、この権限では見られません", { timeout: 15_000 });
  await expect(card.getByRole("alert")).toHaveCount(0);
  await expect(card.getByLabel(LABEL)).toBeDisabled();
  await card.scrollIntoViewIfNeeded();
  await page.screenshot({ path: "test-results/web-reading-403.png" });
});

for (const width of [320, 1280]) {
  test(`ファイル: すぐ終わった保存・順番待ち・途切れた保存（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const folder = "/srv/files";
    const base = { completed: 0, total: 0, error: "", name: "", path: "" };
    let saves: Record<string, unknown>[] = [];
    const cancelled: string[] = [];
    let listed = 0;
    await page.route(/\/api\/v1\/files\/presets$/, (route) => route.fulfill({ json: [{ id: "p", label: "資料", path: folder }] }));
    await page.route(/\/api\/v1\/files\/list\?/, (route) => {
      listed += 1;
      const entries = saves.length ? [{ name: "small.pdf", path: `${folder}/small.pdf`, is_dir: false, is_symlink: false, size: 10, mtime: 1, hidden: false }] : [];
      return route.fulfill({ json: { path: folder, entries } });
    });
    await page.route(/\/api\/v1\/files\/url-saves$/, (route) => {
      if (route.request().method() === "GET") return route.fulfill({ json: saves });
      saves = [{ ...base, id: "s1", source: "https://example.org/small.pdf", status: "succeeded", name: "small.pdf", path: `${folder}/small.pdf` }];
      return route.fulfill({ status: 201, json: { job_id: "s1" } });
    });
    await page.route(/\/api\/v1\/files\/url-saves\/([^/]+)\/cancel$/, (route) => {
      cancelled.push(route.request().url().split("/").at(-2) ?? "");
      return route.fulfill({ json: { ok: true } });
    });
    await page.goto(`/files?path=${encodeURIComponent(folder)}`);
    await page.getByRole("button", { name: "File menu" }).click();
    await page.getByRole("menuitem", { name: "URL から保存" }).click();
    const dialog = page.getByRole("dialog", { name: "URL から保存" });
    await dialog.getByLabel("ファイルの URL").fill("https://example.org/small.pdf");
    const before = listed;
    await dialog.getByRole("button", { name: "保存する" }).click();
    const list = page.getByRole("list", { name: "URL からの保存" });
    await expect(list.locator("[data-status=succeeded]")).toContainText("保存しました");
    await expect.poll(() => listed).toBe(before + 1);             // 動いている所を一度も見ていなくても、1 回だけ読み直す
    await expect(page.getByText("small.pdf", { exact: true })).toHaveCount(2);      // 保存の札と、一覧の行
    await page.waitForTimeout(1500);
    expect(listed).toBe(before + 1);

    saves = [...saves, { ...base, id: "q1", source: "https://example.org/wait.pdf", status: "queued" },
      { ...base, id: "i1", source: "https://example.org/cut.pdf", status: "interrupted", error: "中断しました。もう一度始めてください" }];
    await page.reload();
    await expect(list.locator("[data-status=queued]")).toContainText("順番を待っています");
    const cut = list.locator("[data-status=interrupted]");
    await expect(cut).toContainText("中断しました。もう一度始めてください");
    await page.screenshot({ path: `test-results/url-save-interrupted-${width}.png` });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await cut.getByRole("button", { name: "閉じる" }).click();
    await expect(cut).toHaveCount(0);
    await expect.poll(() => cancelled).toEqual(["i1"]);           // 開き直しても、もう出ないように
  });
}
