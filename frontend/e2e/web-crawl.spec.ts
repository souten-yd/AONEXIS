import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Web 収集 W3（サイトの巡回）: Knowledge › 資料 の「サイトを巡回して集める」。
 *
 *  目的:
 *  - 既定（エキスパート切）は URL と「始める」、一覧の状態・件数・止める/再開/取り消しだけ。上限の数値・要求数は出さない。
 *  - 巡回を始めると POST /web-collector/crawls が呼ばれ、動いている巡回には「止める」、止まった（サイトに止められた）巡回には理由と「再開」が出る。
 *  - エキスパートを入れると上限（ページ数・深さ・間隔）の入力と、使った要求数・容量・時間が出る。
 *  - 320px・1280px で横に崩れない。ライト・ダークで撮る。
 *  根拠: docs/PLAN-web-collector.md W3、AGENTS.md の UI ルール（不要な表示は隠しエキスパートで開く）。
 *  通信を伴うので API は page.route で差し替える（検証用インスタンスから外のサイトへは出ない）。 */

const NOW = 1_764_000_000;
const crawl = (over: object) => ({
  id: "a".repeat(32), root: "https://docs.example.test/guide/", state: "active", running: true, note: "", job_id: "j1",
  created_at: NOW, updated_at: NOW, blocked_until: 0, limits: { max_pages: 50, max_depth: 2, interval: 2 },
  usage: { requests: 12, bytes: 204800, elapsed: 31.5 }, counts: { success: 8, queued: 4, running: 1, robots_denied: 1 },
  total: 14, done: 9, saved: 8, ...over,
});
const BLOCKED = crawl({
  id: "b".repeat(32), root: "https://blog.example.test/", state: "paused", running: false,
  note: "サイトに止められました（blocked）。時間をおいて再開してください", counts: { success: 3, queued: 5 }, total: 8, done: 3, saved: 3,
});

for (const [width, scheme] of [[1280, "light"], [320, "dark"]] as const) {
  test(`巡回: 始める・止める・再開、既定とエキスパート（${width}px ${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await page.emulateMedia({ colorScheme: scheme });
    await establishSession(page, context);
    const started: unknown[] = [];
    await page.route("**/api/v1/web-collector/crawls", async (route) => {
      if (route.request().method() === "POST") {
        started.push(route.request().postDataJSON());
        await route.fulfill({ status: 201, json: { crawl_id: "c".repeat(32), job_id: "j2" } });
        return;
      }
      await route.fulfill({ json: [crawl({}), BLOCKED] });
    });
    await page.route("**/api/v1/web-collector/crawls/*/pages", (route) => route.fulfill({
      json: [{ url: "https://docs.example.test/guide/", title: "ガイド", sha256: "0".repeat(64), http_status: 200, fetched_at: NOW, chars: 1200 }] }));
    const stops: string[] = [];
    await page.route("**/api/v1/web-collector/crawls/*/stop", async (route) => { stops.push(route.request().url()); await route.fulfill({ json: { ok: true, status: "interrupted" } }); });

    await page.goto("/knowledge");
    await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
    await page.getByRole("button", { name: "入れる", exact: true }).click();
    await page.getByText("サイトを巡回して集める").click();

    // 既定: 状態・件数・操作・要対応の理由だけ（上限・要求数はエキスパート）
    const rows = page.getByTestId("crawl-row");
    await expect(rows).toHaveCount(2);
    await expect(rows.first().getByTestId("crawl-state")).toHaveText("巡回中");
    await expect(rows.first().getByRole("button", { name: "止める" })).toBeVisible();
    await expect(rows.last().getByTestId("crawl-note")).toContainText("サイトに止められました");
    await expect(rows.last().getByRole("button", { name: "再開" })).toBeVisible();
    await expect(page.getByTestId("crawl-usage")).toHaveCount(0);
    await expect(page.getByTestId("crawl-limits")).toHaveCount(0);

    await page.getByTestId("crawl-url").fill("https://docs.example.test/guide/");
    await page.getByTestId("crawl-start").click();
    await expect.poll(() => started.length).toBe(1);
    expect(started[0]).toMatchObject({ url: "https://docs.example.test/guide/", max_pages: 50, max_depth: 2, interval: 2 });

    await rows.first().getByRole("button", { name: "止める" }).click();
    await expect.poll(() => stops.length).toBe(1);

    await rows.first().getByRole("button").first().click();
    await expect(page.getByTestId("crawl-pages")).toContainText("ガイド");
    await page.screenshot({ path: `test-results/web-crawl-${width}-${scheme}-default.png`, fullPage: true });

    // エキスパート: 上限の入力と使った量
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.reload();
    await page.getByLabel("Knowledge の入口").getByRole("button", { name: "資料", exact: true }).click();
    await page.getByRole("button", { name: "入れる", exact: true }).click();
    await expect(page.getByTestId("crawl-limits")).toBeVisible();
    await expect(page.getByTestId("crawl-usage").first()).toContainText("要求 12 回");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/web-crawl-${width}-${scheme}-expert.png`, fullPage: true });
  });
}
