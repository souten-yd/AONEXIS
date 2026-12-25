import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Web から集める（サイトの巡回）: Knowledge › 入れる ›「Web から集める」。2026-12-26 の刷新で、折りたたみの奥から「入れる」の画面へ出した。
 *
 *  根拠: docs/PLAN-knowledge-patent-refresh.md §4（API の約束）、docs/design-knowledge-ux.md §7、AGENTS.md の UI ルール（不要な表示は隠しエキスパートで開く・
 *  破壊的な操作だけ確認）。通信を伴うので API は page.route で差し替える（検証用インスタンスから外のサイトへは出ない）。
 *  対象: feature:web-collector, api:GET /api/v1/web-collector/check, PUT /api/v1/web-collector/sites/{host}, POST /api/v1/web-collector/crawls ほか */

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
/** 終わった 3 回目の巡回（くり返し・前の回との違い・取れなかった理由・まだ入れていない物がある） */
const FINISHED = crawl({
  id: "f".repeat(32), root: "https://news.example.test/tech/", state: "finished", running: false, counts: { success: 31, queued: 0 }, total: 38, done: 38, saved: 31,
  scope: "path", repeat_hours: 168, next_run_at: NOW + 86_400, collection: "", mode: "default", run_no: 3,
  changes: { new: 4, changed: 2, same: 25, gone: 1 }, files: 3, imported: 25, to_import: 6, skipped: { noindex: 4, needs_js: 2, http_error: 1 },
});

type Mode = "default" | "allow" | "deny";
/** check・sites・crawls を差し替える。断っているのは closed.example.test だけ。sites の PUT で設定が変わり、check に効く。 */
async function mockCollector(page: Page, crawls: object[]) {
  const state = { started: [] as Record<string, unknown>[], puts: [] as { host: string; mode: Mode }[], modes: {} as Record<string, Mode>, checks: [] as string[],
    imports: [] as unknown[], patches: [] as unknown[], deletes: [] as string[], resumes: [] as string[], stops: [] as string[], deniedStart: false };
  await page.route("**/api/v1/web-collector/check?**", async (route) => {
    const raw = new URL(route.request().url()).searchParams.get("url") ?? "";
    state.checks.push(raw);
    const url = /^https?:/.test(raw) ? raw : `https://${raw}`;
    const host = new URL(url).host;
    const robots = host.startsWith("closed") ? "denied" : "allowed";
    const mode = state.modes[host] ?? "default";
    await route.fulfill({ json: { url, host, robots, mode, allowed: mode === "deny" ? false : robots === "allowed" || mode === "allow", reason: "", crawl_delay: robots === "allowed" ? 5 : null } });
  });
  await page.route("**/api/v1/web-collector/sites", (route) => route.fulfill({
    json: Object.entries(state.modes).filter(([, m]) => m !== "default").map(([host, mode]) => ({ host, mode, updated_at: NOW, by: "e2e-admin" })) }));
  await page.route("**/api/v1/web-collector/sites/*", async (route) => {
    const host = decodeURIComponent(route.request().url().split("/sites/")[1]);
    const mode = (route.request().postDataJSON() as { mode: Mode }).mode;
    state.puts.push({ host, mode }); state.modes[host] = mode;
    await route.fulfill({ json: { host, mode } });
  });
  await page.route("**/api/v1/web-collector/crawls", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: crawls });
    const body = route.request().postDataJSON() as Record<string, unknown>;
    state.started.push(body);
    if (state.deniedStart) return route.fulfill({ status: 409, json: { detail: { code: "robots_denied", host: new URL(String(body.url)).host, message: "robots.txt が断っています" } } });
    return route.fulfill({ status: 201, json: { crawl_id: "c".repeat(32), job_id: "j2" } });
  });
  await page.route("**/api/v1/web-collector/crawls/*", async (route) => {
    const id = route.request().url().split("/crawls/")[1];
    if (route.request().method() === "PATCH") { state.patches.push({ id, ...(route.request().postDataJSON() as object) }); return route.fulfill({ json: { ...FINISHED } }); }
    if (route.request().method() === "DELETE") { state.deletes.push(id); return route.fulfill({ json: { ok: true } }); }
    return route.fallback();
  });
  await page.route("**/api/v1/web-collector/crawls/*/pages", (route) => route.fulfill({ json: [
    { url: "https://docs.example.test/guide/", title: "ガイド", sha256: "0".repeat(64), http_status: 200, fetched_at: NOW, chars: 1200, kind: "page", change: "changed", knowledge_ref: "general:1", stale: true },
    { url: "https://docs.example.test/guide/spec.pdf", title: "仕様書", sha256: "1".repeat(64), http_status: 200, fetched_at: NOW, chars: 9000, kind: "pdf", change: "new" },
  ] }));
  await page.route("**/api/v1/web-collector/crawls/*/skipped", (route) => route.fulfill({ json: [
    { url: "https://news.example.test/tech/private", status: "noindex", http_status: 200 },
    { url: "https://news.example.test/tech/app", status: "needs_js", http_status: 200 },
    { url: "https://news.example.test/tech/old", status: "http_error", http_status: 404 },
  ] }));
  await page.route("**/api/v1/web-collector/crawls/*/stop", async (route) => { state.stops.push(route.request().url()); await route.fulfill({ json: { ok: true } }); });
  await page.route("**/api/v1/web-collector/crawls/*/resume", async (route) => { state.resumes.push(route.request().url().split("/crawls/")[1].split("/")[0]); await route.fulfill({ json: { ok: true } }); });
  await page.route("**/api/v1/web-collector/crawls/*/import", async (route) => { state.imports.push(route.request().postDataJSON()); await route.fulfill({ json: { job_id: "imp1" } }); });
  return state;
}
/** 置き場所を 1 つだけにする（実物を作らない）。 */
const mockPlace = (page: Page, name: string, label: string) => page.route("**/api/v1/knowledge/collections", (route) => route.request().method() === "GET"
  ? route.fulfill({ json: [{ collection: name, shard: "general", label, category: "general", fixed: false, updated: NOW, chunks: 0, documents: 0, strategy: "auto", search_mode: "hybrid", embed_model: "", description: "" }] })
  : route.fallback());
const openAdd = async (page: Page) => { await page.goto("/knowledge?tab=add"); await expect(page.getByTestId("web-collect")).toBeVisible(); };
const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const [width, scheme] of [[1280, "light"], [320, "dark"]] as const) {
  /** 目的: 「入れる」を開けば、折りたたみを開かずに URL と「始める」が見え、巡回の行（状態・止める・続きから）が並ぶ。上限の数値と使った量はエキスパートだけ。
   *  評価: 既定で crawl-usage・crawl-limits が 0 件、始めると POST に url・上限・範囲（path）・くり返し（0）が載る。320px・1280px で横にはみ出さない。
   *  根拠: 利用者の指摘「巡回が折りたたみの奥」・AGENTS.md の UI ルール。 対象: api:POST /api/v1/web-collector/crawls */
  test(`巡回: 始める・止める・続きから、既定とエキスパート（${width}px ${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await page.emulateMedia({ colorScheme: scheme });
    await establishSession(page, context);
    const state = await mockCollector(page, [crawl({}), BLOCKED]);
    await page.goto("/knowledge");
    await page.getByLabel("Knowledge の入口").getByRole("button", { name: "入れる", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Web から集める" })).toBeVisible();

    const rows = page.getByTestId("crawl-row");
    await expect(rows).toHaveCount(2);
    await expect(rows.first().getByTestId("crawl-state")).toHaveText("巡回中");
    await expect(rows.first().getByRole("button", { name: "止める" })).toBeVisible();
    await expect(rows.last().getByTestId("crawl-note")).toContainText("サイトに止められました");
    await expect(rows.last().getByRole("button", { name: "続きから" })).toBeVisible();
    await expect(page.getByTestId("crawl-usage")).toHaveCount(0);
    await expect(page.getByTestId("crawl-limits")).toHaveCount(0);

    await page.getByTestId("crawl-url").fill("https://docs.example.test/guide/");
    await expect(page.getByTestId("crawl-check")).toHaveAttribute("data-allowed", "yes");
    await expect(page.getByTestId("crawl-check")).toContainText("5 秒");
    await page.getByTestId("crawl-start").click();
    await expect.poll(() => state.started.length).toBe(1);
    expect(state.started[0]).toMatchObject({ url: "https://docs.example.test/guide/", max_pages: 50, max_depth: 2, interval: 2, scope: "path", repeat_hours: 0 });
    expect(state.started[0]).not.toHaveProperty("collection");

    await rows.first().getByRole("button", { name: "止める" }).click();
    await expect.poll(() => state.stops.length).toBe(1);
    await rows.last().getByRole("button", { name: "続きから" }).click();
    await expect.poll(() => state.resumes).toEqual(["b".repeat(32)]);

    await rows.first().getByRole("button", { name: /の取れたページ$/ }).click();
    await expect(page.getByTestId("crawl-pages")).toContainText("ガイド");
    await expect(page.getByTestId("crawl-pages")).toContainText("入れた後に変わった");
    await expect(page.getByTestId("crawl-pages")).toContainText("PDF");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/web-crawl-${width}-${scheme}-default.png`, fullPage: true });

    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.reload();
    await expect(page.getByTestId("crawl-limits")).toBeVisible();
    await expect(page.getByTestId("crawl-usage").first()).toContainText("要求 12 回");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/web-crawl-${width}-${scheme}-expert.png`, fullPage: true });
  });
}

/** 目的: bot を断っているサイトは既定では始められず、その場で理由とスイッチが出る。スイッチは確認を 1 回はさんでから設定を変える。
 *  評価: 断っている URL では「始める」が押せない → スイッチ → 確認（相手の意思に反する・利用規約・10 秒以上・ログインや CAPTCHA は回避しない）→
 *        キャンセルでは PUT しない → 「設定を変える」で PUT {mode:"allow"} が 1 回 → 始められる。変えたサイトは一覧に出て、元に戻せる・いつも取らないにできる。
 *  根拠: docs/PLAN-knowledge-patent-refresh.md §4（既定 OFF・確認 1 回）。 対象: api:GET /api/v1/web-collector/check, PUT /api/v1/web-collector/sites/{host} */
test("巡回: 断っているサイトは既定で始められず、確認してから設定を変える", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  const state = await mockCollector(page, []);
  await openAdd(page);
  await page.getByTestId("crawl-url").fill("https://closed.example.test/docs/");
  const check = page.getByTestId("crawl-check");
  await expect(check).toHaveAttribute("data-robots", "denied");
  await expect(check).toContainText("このサイトは bot の巡回を断っています（robots.txt）");
  await expect(page.getByTestId("crawl-start")).toBeDisabled();
  const sw = page.getByTestId("crawl-allow-switch");
  await expect(sw).toHaveAttribute("aria-checked", "false");

  await sw.click();
  const dialog = page.getByRole("alertdialog", { name: /断られていても取る設定にしますか/ });
  await expect(dialog).toContainText("その意思に反して取ります");
  for (const line of ["利用規約は自分で確かめてください", "アシスタントや調査", "10 秒以上", "回避しません"]) await expect(page.getByTestId("crawl-allow-terms")).toContainText(line);
  const [box, button] = [await dialog.boundingBox(), await dialog.getByRole("button", { name: "設定を変える" }).boundingBox()];
  expect(box!.y + box!.height - (button!.y + button!.height)).toBeGreaterThanOrEqual(16);        // ボタンが窓の下の縁に付かない（共通の確認の窓）
  await page.screenshot({ path: "test-results/web-crawl-allow-confirm-390.png" });
  await dialog.getByRole("button", { name: "キャンセル" }).click();
  expect(state.puts).toEqual([]);
  await expect(page.getByTestId("crawl-start")).toBeDisabled();

  await sw.click();
  await dialog.getByRole("button", { name: "設定を変える" }).click();
  await expect.poll(() => state.puts).toEqual([{ host: "closed.example.test", mode: "allow" }]);
  await expect(check).toHaveAttribute("data-mode", "allow");
  await expect(sw).toHaveAttribute("aria-checked", "true");
  await expect(page.getByTestId("crawl-start")).toBeEnabled();

  // 変えたサイトの一覧: 元に戻す・いつも取らない
  await page.getByTestId("fold-crawl-sites").locator("summary, button").first().click();
  const sites = page.getByTestId("crawl-sites");
  await expect(sites).toContainText("closed.example.test");
  await expect(sites).toContainText("断られていても取る");
  await sites.getByRole("button", { name: "いつも取らない" }).click();
  await expect.poll(() => state.puts.at(-1)).toEqual({ host: "closed.example.test", mode: "deny" });
  await expect(check).toContainText("いつも取らない");
  await expect(page.getByTestId("crawl-start")).toBeDisabled();
  await sites.getByRole("button", { name: "元に戻す" }).click();
  await expect.poll(() => state.puts.at(-1)).toEqual({ host: "closed.example.test", mode: "default" });
  await expect(check).toHaveAttribute("data-mode", "default");
  expect(await overflow(page)).toBeLessThanOrEqual(0);
});

/** 目的: 設定を管理できない人（settings.manage が無い）には、スイッチを出さず「変えられない」と示す。
 *  評価: 断っている URL で crawl-allow-switch が 0 件、crawl-allow-locked が見え、「始める」は押せないまま。
 *  根拠: PLAN §4（サイトの設定は settings.manage）。 対象: feature:web-collector */
test("巡回: 設定を管理できない人には、変えられないと示す", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  await page.route("**/api/v1/auth/me", async (route) => {
    const res = await route.fetch();
    const me = await res.json() as { permissions: string[] };
    await route.fulfill({ response: res, json: { ...me, permissions: me.permissions.filter((p) => p !== "settings.manage") } });
  });
  await mockCollector(page, []);
  await openAdd(page);
  await page.getByTestId("crawl-url").fill("https://closed.example.test/");
  await expect(page.getByTestId("crawl-check")).toHaveAttribute("data-robots", "denied");
  await expect(page.getByTestId("crawl-allow-locked")).toContainText("設定を管理できる人だけ");
  await expect(page.getByTestId("crawl-allow-switch")).toHaveCount(0);
  await expect(page.getByTestId("crawl-start")).toBeDisabled();
});

/** 目的: check が通っても始めるときに断られたら（409 robots_denied）、エラーの札ではなく同じ「断っています → 設定を変える」の道を出す。
 *        https:// を省いた URL も確かめられる。
 *  評価: 409 のあと crawl-check が denied になりスイッチが出る。`docs.example.test` と打つと check が呼ばれる。
 *  根拠: PLAN §4（409 の形）・司令塔の連絡（check は省いた形も受ける）。 対象: api:POST /api/v1/web-collector/crawls */
test("巡回: 始めるときに断られたら、その場で設定を変える道を出す", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  const state = await mockCollector(page, []);
  await openAdd(page);
  await page.getByTestId("crawl-url").fill("docs.example.test");
  await expect(page.getByTestId("crawl-check")).toHaveAttribute("data-allowed", "yes");
  expect(state.checks.at(-1)).toContain("docs.example.test");
  state.deniedStart = true;
  await page.getByTestId("crawl-start").click();
  await expect(page.getByTestId("crawl-check")).toHaveAttribute("data-robots", "denied");
  await expect(page.getByTestId("crawl-allow-switch")).toBeVisible();
  await expect(page.getByTestId("crawl-start")).toBeDisabled();
});

/** 目的: 巡回の行で、前の回との違い・取れなかった理由（日本語）・PDF の数・くり返しと次の予定が分かり、集めた物を置き場所を選んで Knowledge に入れられる。
 *  評価: 新しい 4・変わった 2・同じ 25・無くなった 1・PDF 3、取れなかった理由が日本語、「Knowledge に入れる（6）」→ 置き場所 → POST import {collection}（urls 無し＝未取り込みの全部）、
 *        くり返しを「毎日」にすると PATCH {repeat_hours:24}、終わった巡回のメニューは「もう一度集める」、記録を消すは確認してから DELETE。
 *        1 回目の巡回では「新しい・変わった」を出さない。入れる物が 0 件なら「入れる」ボタンを出さない。
 *  根拠: PLAN §4・司令塔の連絡（to_import・run_no・gone・skipped の語彙）。 対象: api:POST /api/v1/web-collector/crawls/{id}/import, PATCH・DELETE /api/v1/web-collector/crawls/{id} */
test("巡回: 行の違い・取れなかった理由・くり返し・Knowledge に入れる", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  const name = "e2e-place";
  await mockPlace(page, name, "巡回の置き場");
  {
    const first = crawl({ id: "1".repeat(32), root: "https://first.example.test/", state: "finished", running: false, counts: { queued: 0 }, run_no: 1, changes: { new: 8, changed: 0, same: 0 }, repeat_hours: 0, imported: 8, to_import: 0, saved: 8, skipped: {} });
    const state = await mockCollector(page, [FINISHED, first]);
    await openAdd(page);
    const row = page.getByTestId("crawl-row").first();
    await expect(row.getByTestId("crawl-changes")).toContainText("新しい 4");
    for (const t of ["変わった 2", "同じ 25", "無くなった 1", "PDF 3", "取れなかった 7"]) await expect(row.getByTestId("crawl-changes")).toContainText(t);
    await expect(row.getByTestId("crawl-next")).toContainText("次は");
    await row.getByTestId("crawl-skipped-open").click();
    for (const t of ["登録を断る印がある", "JavaScript が要る", "取れない（404）"]) await expect(row.getByTestId("crawl-skipped")).toContainText(t);

    // 1 回目・入れる物が無い行
    const one = page.getByTestId("crawl-row").nth(1);
    await expect(one.getByTestId("crawl-changes")).toHaveCount(0);
    await expect(one.getByTestId("crawl-import-open")).toHaveCount(0);
    await expect(one.getByTestId("crawl-imported")).toBeVisible();

    await row.getByTestId("crawl-repeat").selectOption("24");
    await expect.poll(() => state.patches).toEqual([{ id: "f".repeat(32), repeat_hours: 24 }]);

    await expect(row.getByTestId("crawl-import-open")).toHaveText("Knowledge に入れる（6）");
    await row.getByTestId("crawl-import-open").click();
    await page.getByTestId("crawl-import-collection").selectOption(name);
    await page.screenshot({ path: "test-results/web-crawl-import-390.png" });
    await page.getByTestId("crawl-import-start").click();
    await expect.poll(() => state.imports).toEqual([{ collection: name }]);

    await page.keyboard.press("Escape");
    await row.getByRole("button", { name: /の巡回の操作$/ }).click();
    await page.getByRole("menuitem", { name: "もう一度集める" }).click();
    await expect.poll(() => state.resumes).toEqual(["f".repeat(32)]);
    await row.getByRole("button", { name: /の巡回の操作$/ }).click();
    await page.getByRole("menuitem", { name: "記録を消す" }).click();
    expect(state.deletes).toEqual([]);
    await page.getByRole("alertdialog").getByRole("button", { name: "消す" }).click();
    await expect.poll(() => state.deletes).toEqual(["f".repeat(32)]);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  }
});

/** 目的: 「入れる」の口に URL を貼って 1 ページだけ入れるときも、断っているサイトなら巡回と同じ知らせを出し、設定を変える場所（Web から集める）へ案内する。
 *  評価: ingest-jobs が 409 robots_denied → robots-denied の知らせ → 「サイトの設定を変える」で crawl-url にその URL が入り、スイッチが出る。
 *  根拠: 司令塔の連絡（URL を 1 つ入れる口も同じ 409）。 対象: api:POST /api/v1/knowledge/collections/{name}/ingest-jobs */
test("入れる: URL を 1 つ入れるときも、断っているサイトは同じ道へ案内する", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  const name = "e2e-place";
  await mockPlace(page, name, "断りの確認");
  {
    await mockCollector(page, []);
    await page.route("**/api/v1/knowledge/collections/*/ingest-jobs", (route) => route.fulfill({ status: 409, json: { detail: { code: "robots_denied", host: "closed.example.test", message: "closed.example.test は、設定で「いつも取らない」にしたサイトです" } } }));
    await openAdd(page);
    await page.getByTestId("intake-text").fill("https://closed.example.test/page");
    await page.getByTestId("intake-collection").selectOption(name);
    await page.getByTestId("intake-go").click();
    await expect(page.getByTestId("robots-denied")).toContainText("closed.example.test は、設定で「いつも取らない」にしたサイトです");       // サーバーの言う理由をそのまま出す（断っているのがサイトか、自分の設定か）
    await page.getByTestId("robots-denied-open").click();
    await expect(page.getByTestId("crawl-url")).toHaveValue("https://closed.example.test/page");
    await expect(page.getByTestId("crawl-allow-switch")).toBeVisible();
  }
});
