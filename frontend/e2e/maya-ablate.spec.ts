/** 目的: Maya の「拒否の除去」を、Models の個別設定（モデルごとの既定の入／切）と AI チャットの設定（会話ごとの入／切）で
 *        切り替えられること。方向のファイルが無いモデルでも ON で取得・失敗時は切のまま再試行できること、系列が対応しないモデルでは何も出ないこと。
 *        入にしたモデルは一覧に「拒否除去」の印が付くこと。会話の切り替えは、押したときだけ送る値（ablate）に載ること。
 *        320px と PC 幅で横にはみ出さないこと。
 *  根拠: 2026-12-19 利用者「Maya の拒否の削除を入れる案を進めて。また、ON/OFF を切り替えられるようにして」。
 *        API は page.route で模擬する（実機のモデルを動かさない・本番の Maya の設定を書き換えない）。 */
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const GLM = "maya-glm-m";
const DS = "maya-deepseek-xs";

async function mockModels(page: Page, state: { put?: Record<string, unknown>; on: boolean; dsOn?: boolean; dsFail?: boolean }) {
  await page.route("**/api/v1/models/runtime-environment", async (route) => {
    const response = await route.fetch();
    const env = await response.json();
    env.policy = { ...env.policy, selected_runtime: "maya-s" };
    await route.fulfill({ response, json: env });
  });
  await page.route(/\/api\/v1\/models\/providers\/(llama\.cpp|strata|radiance|sly-radiance)\/models$/, (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/models/providers/maya-s/models", (route) => route.fulfill({ json: [
    { id: GLM, name: "Maya · GLM-5.3-Flash · Maya-M", size_bytes: 116e9, loaded: false,
      details: { runtime: "maya-s", display_name: "GLM-5.3-Flash · Maya-M", quantization: "Maya-M", port: 8104,
        ablate: { available: true, supported: true, default: state.on, why: "" } } },
    { id: DS, name: "Maya · DeepSeek-V4.1-Flash · UD-IQ1_S", size_bytes: 288.9e9, loaded: false,
      details: { runtime: "maya-s", display_name: "DeepSeek-V4.1-Flash · UD-IQ1_S", quantization: "UD-IQ1_S", port: 8106,
        ablate: { available: !!state.dsOn, supported: true, default: !!state.dsOn, can_fetch: !state.dsOn, why: "方向のファイルがありません。入にすると公式のファイルを自動取得します" } } },
  ] }));
  const settings = (family: string) => ({ family, context: 262144, parallel: 1, gpu_index: 0, reasoning_effort: "high", thinking_budget: 32768,
    temperature: 1, top_p: 1, vram_reserve_mib: 3072, on_demand_start: true, idle_exclude: false, auto_start: false, running: false });
  await page.route(`**/api/v1/features/maya-s/models/${GLM}/settings`, (route) => route.fulfill({ json: settings("glm") }));
  await page.route(`**/api/v1/features/maya-s/models/${DS}/settings`, (route) => route.fulfill({ json: { ...settings("deepseek"),
    dspark: "on", cpu_threads: 0, vram_experts: 0, mmap_experts: "auto", ssd_cache: "off", prefill_chunk: 0, vision_available: false, vision: "off" } }));
  await page.route(`**/api/v1/features/maya-s/models/${GLM}/ablate`, async (route) => {
    if (route.request().method() === "PUT") {
      state.put = route.request().postDataJSON();
      state.on = state.put?.on === true;
    }
    return route.fulfill({ json: { alias: GLM, available: true, supported: true, default: state.on, why: "" } });
  });
  await page.route(`**/api/v1/features/maya-s/models/${DS}/ablate`, async (route) => {
    if (route.request().method() === "PUT") {
      state.put = route.request().postDataJSON();
      if (state.dsFail) return route.fulfill({ status: 422, json: { detail: "方向ファイルの取得に失敗しました" } });
      state.dsOn = state.put?.on === true;
    }
    return route.fulfill({ json: { alias: DS, available: !!state.dsOn, supported: true, default: !!state.dsOn,
      can_fetch: !state.dsOn, running: false, why: "方向のファイルがありません。入にすると公式のファイルを自動取得します" } });
  });
}

for (const width of [320, 1280]) {
  test(`Models: the refusal-ablation default switch and its badge at ${width}px`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const state: { put?: Record<string, unknown>; on: boolean; dsOn?: boolean; dsFail?: boolean } = { on: false };
    await mockModels(page, state);
    await page.goto("/models");
    const glm = page.getByRole("listitem").filter({ hasText: "GLM-5.3-Flash · Maya-M" });
    await expect(glm.locator("[data-ablate-badge]")).toHaveCount(0);            // 既定は切: 印なし
    await glm.getByText("GLM-5.3-Flash · Maya-M").click();
    const toggle = page.locator(`[data-maya-ablate="${GLM}"] input[type=checkbox]`);
    await expect(toggle).toBeEnabled();
    await expect(toggle).not.toBeChecked();
    await toggle.click();
    await expect.poll(() => state.put).toEqual({ on: true });
    await expect(toggle).toBeChecked();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/maya-ablate-models-${width}.png` });
    await page.keyboard.press("Escape");
    await expect(page.getByRole("listitem").filter({ hasText: "GLM-5.3-Flash · Maya-M" }).locator("[data-ablate-badge]")).toHaveCount(1);
    // 未取得でもONで取得し、失敗時はOFFのまま再試行できる
    await page.getByRole("listitem").filter({ hasText: "DeepSeek-V4.1-Flash · UD-IQ1_S" }).getByText("DeepSeek-V4.1-Flash · UD-IQ1_S").click();
    const ds = page.locator(`[data-maya-ablate="${DS}"] input[type=checkbox]`);
    await expect(ds).toBeEnabled();
    await expect(page.getByText("方向のファイルがありません", { exact: false })).toBeVisible();
    state.dsFail = true;
    await ds.click();
    await expect(page.getByText("方向ファイルの取得に失敗しました", { exact: false })).toBeVisible();
    await expect(ds).not.toBeChecked();
    await expect(ds).toBeEnabled();
    state.dsFail = false;
    await ds.click();
    await expect(ds).toBeChecked();
    await page.screenshot({ path: `test-results/maya-ablate-models-unavailable-${width}.png` });
  });
}

const CHOICES = {
  base_url: "http://127.0.0.1:8765/api/v1/llm/v1", default_model: "", secret: false,
  ablate: { [GLM]: { default: false } },
  groups: [{ id: "local", label: "ローカル", models: [
    { id: GLM, name: "GLM-5.3-Flash", hint: "ローカル・外へ出ません・無料", external: false, chat: true, code: true, detail: GLM },
    { id: "qwen", name: "Qwen3", hint: "ローカル・外へ出ません・無料", external: false, chat: true, code: true, detail: "qwen" }] }],
};

for (const width of [320, 1280]) {
}
