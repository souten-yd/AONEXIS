/** RunPod の「お任せ」の要約と、手動の作成・削除（エキスパート）の画面の E2E。API はモック（実際の RunPod へは呼ばない）。
 *
 * 目的: (1) 普段は 1 枚の要約（動いている物・今日の使用額と上限・直近の自動操作・全部止める・お任せの切り替え）だけが見え、
 * 手動の作成・削除はエキスパートでだけ開く (2) エキスパートで GPU を選ぶと見込み額を確かめてから作れ、AONEXIS が作った物に印が付く
 * (3) 利用者が RunPod で作った物の削除は確認が出て force_foreign=true で送る (4) 非常停止は確認つき (5) 320px・1280px で横はみ出しが無い。
 */
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const KEY = "rpa_SECRET_KEY_000111";

const overview = {
  configured: true,
  settings: { key_set: true, daily_limit_usd: 5, idle_stop_min: 15, cold_start_wait_s: 300, max_pods: 1, delete_stopped_after_h: 24, auto_enabled: true },
  endpoints: [{ id: "epA", node_id: "runpod-epA", name: "cd-qwen3-8b", registered: true, state: "idle", models: ["Qwen/Qwen3-8B"], workers: {}, in_queue: 0, spend_today: 0.1, created: true }],
  pods: [
    { id: "podA", name: "cd-batch", status: "RUNNING", gpu: "RTX 4090", cost_per_hr: 0.69, started_at: "", managed: true, created: true, spend_today: 0.3 },
    { id: "podB", name: "my-own-pod", status: "EXITED", gpu: "A40", cost_per_hr: 0.4, started_at: "", managed: false, created: false, spend_today: 0 },
  ],
  warnings: [], balance_usd: 40, billing_mode: "PREPAID", spend_today: 0.4, remaining_usd: 4.6, blocked: false, block_reason: "",
  auto_log: [{ at: "2026-12-04T10:00:00+0900", what: "endpoint epA を作成（Qwen/Qwen3-8B）", why: "短い・たまの推論なので Serverless（worker 最小 0）。必要 VRAM 約 21 GB を満たす中でいちばん安い RTX 24", usd: 0.5 }],
};
const gpus = [
  { id: "G24", name: "RTX 24", vram_gb: 24, price_secure: 0.4, price_community: 0.3, price_serverless: 0.5, available: true },
  { id: "G80", name: "H 80", vram_gb: 80, price_secure: 2, price_community: 1.5, price_serverless: 2.5, available: true },
];

async function mock(page: Page, seen: { url: string; method: string }[]) {
  await page.route(/\/api\/v1\/runpod/, (route) => {
    const req = route.request();
    const u = new URL(req.url());
    const path = u.pathname.replace("/api/v1/runpod", "");
    seen.push({ url: path + u.search, method: req.method() });
    if (path === "/overview") return route.fulfill({ json: overview });
    if (path === "/gpus") return route.fulfill({ json: { gpus } });
    if (path === "/endpoints" && req.method() === "POST") {
      const dry = JSON.parse(req.postData() || "{}").dry_run;
      return route.fulfill({ json: { dry_run: dry, est_usd: 0.5, remaining_usd: 4.6, rate_per_hr: 0.5, name: "cd-x", ...(dry ? {} : { id: "epNew" }) } });
    }
    if (req.method() === "DELETE" || path === "/emergency-stop") return route.fulfill({ json: { deleted: true, stopped: ["podA"], scaled_down: ["epA"], errors: [] } });
    return route.fulfill({ json: { ...overview.settings, blocked: false, block_reason: "", spend_today: 0.4 } });
  });
}

async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
}

for (const [label, width, height] of [["320", 320, 900], ["1280", 1280, 900]] as const) {
  test(`RunPod お任せ ${label}px: 普段は要約だけ・全部止めるは確認つき`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await page.addInitScript(() => { try { localStorage.setItem("control-deck:commander-expert", "0"); } catch { /* 無視 */ } });
    const seen: { url: string; method: string }[] = [];
    await mock(page, seen);
    await page.goto("/settings/runpod");
    const summary = page.getByTestId("runpod-summary");
    await expect(summary).toBeVisible();
    await expect(summary.locator("[data-runpod-spend]")).toContainText("上限 5.00 ドル");
    await expect(summary.locator("[data-runpod-autolog]")).toContainText("必要 VRAM");
    await expect(page.getByTestId("runpod-manual")).toHaveCount(0);           // 手動の作成・削除はエキスパートの中
    await expect(page.locator("body")).not.toContainText(KEY);
    await noOverflow(page);
    await summary.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/runpod-lifecycle-summary-${label}.png` });
    await summary.screenshot({ path: `test-results/runpod-lifecycle-summary-card-${label}.png` });
    page.once("dialog", (d) => d.dismiss());
    await summary.locator("[data-runpod-emergency]").click();
    expect(seen.some((s) => s.url === "/emergency-stop")).toBe(false);        // 取り消せば送らない
    page.once("dialog", (d) => d.accept());
    await summary.locator("[data-runpod-emergency]").click();
    await expect.poll(() => seen.some((s) => s.url === "/emergency-stop" && s.method === "POST")).toBe(true);
  });

  test(`RunPod 手動 ${label}px: エキスパートで GPU を選び、見込み額を確かめて作り、他人の物の削除は確認つき`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await page.addInitScript(() => { try { localStorage.setItem("control-deck:commander-expert", "1"); } catch { /* 無視 */ } });
    const seen: { url: string; method: string }[] = [];
    await mock(page, seen);
    await page.goto("/settings/runpod");
    const manual = page.getByTestId("runpod-manual");
    await expect(manual).toBeVisible();
    await manual.getByLabel("名前").fill("qwen-test");
    await manual.getByLabel("GPU（時間単価）").selectOption("G24");
    await manual.getByLabel("モデル（Hugging Face）").fill("Qwen/Qwen3-8B");
    await expect(manual.locator("[data-runpod-create]")).toBeDisabled();       // 見込み額を確かめるまで作れない
    await manual.getByRole("button", { name: "見込み額を確かめる" }).click();
    await expect(manual.locator("[data-runpod-estimate]")).toContainText("見込み 0.50 ドル");
    await manual.locator("[data-runpod-create]").click();
    await expect.poll(() => seen.filter((s) => s.url === "/endpoints" && s.method === "POST").length).toBe(2);
    await expect(manual.locator('[data-runpod-mark="created"]')).toHaveCount(2);    // AONEXIS が作った物だけ印
    await noOverflow(page);
    await manual.screenshot({ path: `test-results/runpod-lifecycle-manual-${label}.png` });
    let message = "";
    page.once("dialog", (d) => { message = d.message(); void d.accept(); });
    await manual.locator("li", { hasText: "my-own-pod" }).locator("[data-runpod-delete]").click();
    await expect.poll(() => seen.some((s) => s.url === "/pods/podB?force_foreign=true" && s.method === "DELETE")).toBe(true);
    expect(message).toContain("AONEXIS が作った物ではありません");
    page.once("dialog", (d) => void d.accept());
    await manual.locator("li", { hasText: "cd-batch" }).locator("[data-runpod-delete]").click();
    await expect.poll(() => seen.some((s) => s.url === "/pods/podA?force_foreign=false" && s.method === "DELETE")).toBe(true);
  });
}
