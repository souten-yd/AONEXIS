/** Nexarch の RunPod のタイル（endpoint・Pod の状態・今日の使用額・起動/停止）と設定のシートの画面の E2E。API はモック（実際の RunPod へは呼ばない）。
 *
 * 目的: 鍵が設定済みなら「コンソールの並びと同じ見た目」の RunPod のタイルが並び、冷えた起動中は「起動中…」と出る。
 * 上限が未設定なら「上限を決めてください」が出て Pod を起動できない。鍵の値は画面のどこにも出ない。320px で横はみ出しが無い。
 */
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const KEY = "rpa_SECRET_KEY_000111";

function overview(limit: number | null) {
  return {
    configured: true,
    settings: { key_set: true, daily_limit_usd: limit, idle_stop_min: 15, cold_start_wait_s: 300 },
    endpoints: [
      { id: "ep1", node_id: "runpod-ep1", name: "vllm-qwen", registered: true, state: "warming", models: ["Qwen/Qwen3-30B-A3B"],
        workers: { running: 0, idle: 0, initializing: 1 }, in_queue: 1, spend_today: 0.42 },
      { id: "ep2", node_id: "runpod-ep2", name: "vllm-gemma", registered: true, state: "idle", models: ["google/gemma-3-27b-it"],
        workers: { running: 0, idle: 0, initializing: 0 }, in_queue: 0, spend_today: 0 },
    ],
    pods: [
      { id: "pod1", name: "batch-gpu", status: "RUNNING", gpu: "RTX 4090", cost_per_hr: 0.69, started_at: "", managed: true, spend_today: 1.1, auto_stop_at: Date.now() / 1000 + 600 },
      { id: "pod2", name: "old-pod", status: "EXITED", gpu: "A40", cost_per_hr: 0.4, started_at: "", managed: false, spend_today: 0 },
    ],
    warnings: [], balance_usd: 42.18, billing_mode: "PREPAID", spend_today: 1.52, remaining_usd: limit ? limit - 1.52 : null,
    blocked: limit === null, block_reason: limit === null ? "1 日の上限を決めてください（RunPod は上限が決まるまで使えません）" : "",
  };
}

async function mock(page: Page, limit: number | null) {
  await page.route(/\/api\/v1\/commander\//, (route) => {
    const path = new URL(route.request().url()).pathname.replace("/api/v1/commander/", "");
    if (path === "clis") return route.fulfill({ json: { clis: [] } });
    if (path === "consoles") return route.fulfill({ json: { consoles: [] } });
    if (path.startsWith("teams")) return route.fulfill({ json: { teams: [] } });
    return route.fulfill({ json: {} });
  });
  await page.route(/\/api\/v1\/runpod/, (route) => {
    const path = new URL(route.request().url()).pathname.replace("/api/v1/runpod", "");
    if (path === "/overview") return route.fulfill({ json: overview(limit) });
    return route.fulfill({ json: { key_set: true, daily_limit_usd: limit, idle_stop_min: 15, cold_start_wait_s: 300, blocked: limit === null,
      block_reason: limit === null ? "1 日の上限を決めてください（RunPod は上限が決まるまで使えません）" : "" } });
  });
}

async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
}

for (const [label, width, height] of [["320", 320, 900], ["1280", 1280, 900]] as const) {
  test(`RunPod ${label}px: タイルに状態・モデル・使用額が並び、起動中が見える`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await mock(page, 5);
    await page.goto("/commander");
    const section = page.locator("[data-runpod-section]");
    await expect(section).toBeVisible();
    await expect(section.locator('[data-runpod-tile="endpoint"]')).toHaveCount(2);
    await expect(section.locator('[data-runpod-tile="pod"]')).toHaveCount(2);
    await expect(section.locator('[data-runpod-state="warming"]')).toContainText("起動中…");
    await expect(section).toContainText("Qwen/Qwen3-30B-A3B");
    await expect(section).toContainText("上限 $5.00");
    await expect(section.getByRole("button", { name: "停止" })).toHaveCount(1);
    await expect(section.getByRole("button", { name: "起動" })).toBeEnabled();
    await expect(page.locator("body")).not.toContainText(KEY);
    await noOverflow(page);
    await page.screenshot({ path: `test-results/commander-runpod-${label}.png`, fullPage: true });
  });

  test(`RunPod ${label}px: 上限が未設定なら「上限を決めてください」で起動できない・設定のシート`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await mock(page, null);
    await page.goto("/commander");
    const section = page.locator("[data-runpod-section]");
    await expect(section.locator("[data-runpod-block]")).toContainText("上限を決めてください");
    await expect(section.getByRole("button", { name: "起動" })).toBeDisabled();
    await section.getByRole("button", { name: "上限を決める" }).click();
    await expect(page.getByLabel("1 日の上限（ドル）")).toBeVisible();
    const keyRow = page.locator('[data-key-row="gpu:runpod"]');              // 鍵を変える部品は「API キー」の面と同じ 1 つ
    await keyRow.getByRole("button", { name: /^(設定|変更)$/ }).click();
    await expect(keyRow.locator("input")).toHaveAttribute("type", "password");
    await expect(keyRow.locator("input")).toHaveValue("");              // 鍵の値は戻ってこない
    await expect(page.locator("body")).not.toContainText(KEY);
    await noOverflow(page);
    await page.screenshot({ path: `test-results/commander-runpod-settings-${label}.png`, fullPage: true });
  });
}

for (const [label, width, height] of [["320", 320, 900], ["1280", 1280, 900]] as const) {
  test(`Settings ${label}px:「外部の GPU（RunPod）」のページに鍵・上限がまとまり、推論の機械からリンクされる`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await mock(page, 5);
    await page.goto("/settings/runpod");
    await expect(page.getByTestId("runpod-settings")).toBeVisible();
    await expect(page.getByLabel("1 日の上限（ドル）")).toHaveValue("5");
    const keyRow = page.locator('[data-key-row="gpu:runpod"]');              // 鍵を変える部品は「API キー」の面と同じ 1 つ
    await keyRow.getByRole("button", { name: /^(設定|変更)$/ }).click();
    await expect(keyRow.locator("input")).toHaveAttribute("type", "password");
    await expect(page.locator("body")).not.toContainText(KEY);
    await noOverflow(page);
    await page.screenshot({ path: `test-results/settings-runpod-${label}.png`, fullPage: true });
    await page.goto("/settings/nodes");
    await page.locator("[data-runpod-link] a").click();
    await expect(page).toHaveURL(/\/settings\/runpod$/);
  });
}
