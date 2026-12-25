import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Knowledge › 入れる の口は 1 つ（2026-12-26 の刷新）: 貼った物の種類の見当を付けて、合う入れ方を勧める。決めるのは利用者。
 *
 *  目的: 前は「どれで入れるか」（ファイル・本・規格・特許・コレクションの中の取り込み）を先に選ばせていた。口を 1 つにして、
 *        URL・規格の番号・公報の番号・文章を貼ると、その場で合う入れ方（このページを入れる／このサイトから集める／規格として登録／公報として取得／文章として入れる）を出す。
 *  評価: 貼る物ごとに intake-guess の data-kind と勧めるボタンが変わる。規格・公報は番号が入った専用のシートが開く（判定つきの入口はそのまま）。
 *        文章は置き場所を選んで POST ingest-jobs に text が載る。URL の「このサイトから集める」は下の「Web から集める」へ URL を渡す。
 *        何も貼っていないときは勧めを出さない（空の箱を並べない）。320px・1280px で横にはみ出さない。
 *  根拠: 利用者の指摘（入れる口が多く、どれを使うか迷う）・docs/design-knowledge-ux.md §7。API は差し替える（外へ出ない・実物を作らない）。
 *  対象: feature:knowledge, file:frontend/src/features/knowledge/add/AddHome.tsx, api:POST /api/v1/knowledge/collections/{name}/ingest-jobs */

const place = (collection: string, label: string) => ({ collection, shard: "general", label, category: "general", fixed: false, updated: 1_764_000_000, chunks: 0, documents: 0, strategy: "auto", search_mode: "hybrid", embed_model: "", description: "" });
async function mockAdd(page: Page) {
  const sent: { url: string; body: Record<string, unknown> }[] = [];
  await page.route("**/api/v1/knowledge/collections", (route) => route.request().method() === "GET" ? route.fulfill({ json: [place("notes", "メモ"), place("papers", "論文の置き場")] }) : route.fallback());
  await page.route("**/api/v1/knowledge/collections/*/ingest-jobs", async (route) => { sent.push({ url: route.request().url(), body: route.request().postDataJSON() }); await route.fulfill({ status: 201, json: { job_id: "ing1" } }); });
  await page.route("**/api/v1/jobs/ing1**", (route) => route.fulfill({ json: { id: "ing1", kind: "knowledge.ingest", title: "x", status: "succeeded", progress: {}, error: "", result: { added_chunks: 1, embedded: true } } }));
  await page.route("**/api/v1/web-collector/crawls", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/web-collector/sites", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/web-collector/check?**", (route) => route.fulfill({ json: { url: "https://docs.example.test/guide/", host: "docs.example.test", allowed: true, robots: "allowed", reason: "", crawl_delay: null, mode: "default" } }));
  return sent;
}

for (const width of [1280, 320]) {
  test(`入れる: 口は 1 つ。貼った物に合う入れ方を勧める（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    const sent = await mockAdd(page);
    await page.goto("/knowledge?tab=add");
    const add = page.getByTestId("knowledge-add");
    const box = add.getByTestId("intake-text");
    await expect(box).toBeVisible();
    await expect(add.getByTestId("intake-guess")).toHaveCount(0);            // 何も貼っていないときは勧めを出さない
    await expect(add.getByTestId("add-kinds")).toBeVisible();                // 種類から入れる道（本・規格・特許）は残る
    await expect(add.getByRole("button", { name: /ファイルを選ぶ/ })).toBeVisible();

    // 規格の番号 → 判定つきの登録のシートに番号が入る
    await box.fill("JIS C 61000-4-2:2012");
    await expect(add.getByTestId("intake-guess")).toHaveAttribute("data-kind", "standard");
    await add.getByTestId("intake-go").click();
    const std = page.getByRole("dialog", { name: "規格を登録" });
    await expect(std.getByPlaceholder(/^規格番号/)).toHaveValue("JIS C 61000-4-2:2012");
    await page.keyboard.press("Escape");

    // 公報の番号 → 公開データから取得のシートに番号が入る
    await box.fill("特開2026-116114");
    await expect(add.getByTestId("intake-guess")).toHaveAttribute("data-kind", "patent");
    await add.getByTestId("intake-go").click();
    await expect(page.getByRole("dialog").getByRole("textbox", { name: "検索語" })).toHaveValue("特開2026-116114");
    await page.keyboard.press("Escape");

    // 文章 → 置き場所を選んで入れる
    await box.fill("インバータの損失は、切り替えの速さと素子の温度で決まる。\\n架空のメモ。");
    await expect(add.getByTestId("intake-guess")).toHaveAttribute("data-kind", "text");
    await add.getByTestId("intake-collection").selectOption("papers");
    await add.getByTestId("intake-go").click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].url).toContain("/collections/papers/ingest-jobs");
    expect(sent[0].body).toMatchObject({ text: "インバータの損失は、切り替えの速さと素子の温度で決まる。\\n架空のメモ。", url: "" });
    await expect(page.getByText("「論文の置き場」に入れました")).toBeVisible();
    await expect(box).toHaveValue("");

    // URL → 1 ページだけ入れるか、サイトから集めるか
    await box.fill("https://docs.example.test/guide/");
    await expect(add.getByTestId("intake-guess")).toHaveAttribute("data-kind", "url");
    await expect(add.getByTestId("intake-go")).toHaveText("このページを入れる");
    await page.screenshot({ path: `test-results/knowledge-intake-url-${width}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await add.getByTestId("intake-collect").click();
    await expect(page.getByTestId("crawl-url")).toHaveValue("https://docs.example.test/guide/");
    await expect(page.getByTestId("crawl-check")).toHaveAttribute("data-allowed", "yes");
    await expect(box).toHaveValue("");
  });
}
