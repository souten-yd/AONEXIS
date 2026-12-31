/** 目的: Mac の「モデル登録」が、backend の目録の並び（Splash・Strata・MLX・llama.cpp・Maya）で出て、使えない物は押せず理由が読め、
 *        MLX のモデルを目録から取得 → 設定 → 登録まで進めること。未導入なら導入の場所へ案内すること。
 *  評価: 320px と 1280px・明暗・エキスパートの入切で、並び・理由・おすすめ・取得と登録の本文・横のあふれを見る。API はすべてモック
 *        （fixtures/model-catalog-mac-20261223.json は、32GB の Mac の backend の api_payload）。
 *  対象: pages/Models.tsx の ModelRegisterSheet・features/models/MlxPanel.tsx・RuntimeCatalog.tsx。
 *  根拠: 利用者「MACで使えるLLMも探して…ランタイムとし、Linuxの方は使える状態として、MACでは変えること」。 */
import { readFileSync } from "node:fs";
import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import { openCardAndAct } from "./support/catalog";
import { establishSession, hasSession } from "./support/session";

const fixture = JSON.parse(readFileSync(new URL("./fixtures/model-catalog-mac-20261223.json", import.meta.url), "utf8"));
const FOLDER = "/Users/me/models/mlx-community--Qwen3.5-4B-MLX-4bit";
const instance = { alias: "qwen3.5-4b", model_path: FOLDER, port: 8100, context: 32768, max_num_seqs: 1,
  on_demand_start: true, idle_exclude: false, auto_start: false, loaded: false };

async function openModels(page: Page, context: BrowserContext, { installed = ["splash", "mlx"], expert = false, registered = false, hold }: {
  installed?: string[]; expert?: boolean; registered?: boolean; hold?: Promise<void> } = {}) {
  test.skip(!hasSession(), "E2E 資格情報がありません");
  await page.addInitScript((on) => { try { localStorage.setItem("control-deck:commander-expert", on ? "1" : "0"); } catch { /* 無視 */ } }, expert);
  await establishSession(page, context);
  await page.route("**/api/v1/models/runtime-environment", (r) => r.fulfill({ json: {
    platform: "macos", gpu: "e2e", runtimes: ["llama.cpp", "mlx"].map((id) => ({ id, runtime: id, label: id, installed: true, available: true })),
    policy: { selected_runtime: "llama.cpp", selected_backend: "", coexistence: "exclusive",
      idle_unload_enabled: false, idle_unload_minutes: 30, max_loaded_models: 1, assistant_name: "Assistant" } } }));
  await page.route("**/api/v1/models/providers/*/models", (r) => r.fulfill({ json: registered && r.request().url().includes("/mlx/") ? [{
    id: instance.alias, name: "MLX · Qwen3.5-4B", size_bytes: 3_034_300_695, loaded: false,
    details: { runtime: "mlx", port: 8100, display_name: "Qwen3.5-4B", quantization: "4bit", vision_enabled: true } }] : [] }));
  await page.route("**/api/v1/models/llama/status", (r) => r.fulfill({ json: { installed: true, instances: [] } }));
  await page.route("**/api/v1/models/instances", (r) => r.fulfill({ json: { instances: [] } }));
  // 導入済みの物は試験ごとに変える。Splash の無い Mac では、backend が Splash の行を出さない
  const runtimes = fixture.catalog.runtimes.filter((block: { id: string }) => block.id !== "splash" || installed.includes("splash"))
    .map((block: { id: string }) => ({ ...block, installed: installed.includes(block.id) }));
  await page.route("**/api/v1/models/catalog", async (r) => { await hold; await r.fulfill({ json: { ...fixture.catalog, runtimes } }); });
  await page.route("**/api/v1/models/catalog/*/details*", (r) => r.fulfill({ json: { model_id: "", variants: [], hardware: fixture.catalog.hardware, libraries: [] } }));
  await page.route("**/api/v1/models/settings/capabilities", (r) => r.fulfill({ json: fixture.capabilities }));
  await page.route("**/api/v1/models/mlx/instances", (r) => r.request().method() === "POST" ? r.fallback() : r.fulfill({ json: {
    runtime: { installed: installed.includes("mlx"), version: installed.includes("mlx") ? "0.8.6" : "", warning: "" }, instances: registered ? [instance] : [] } }));
  await page.route("**/api/v1/models/splash/instances", (r) => r.fulfill({ json: {
    runtime: { installed: true, version: "1.9.0", warning: "" }, instances: [], found: { models: [], loras: [] } } }));
  await page.goto("/models");
}

async function openSheet(page: Page) {
  await page.getByRole("button", { name: "モデル登録", exact: true }).click();
  const sheet = page.getByRole("dialog", { name: "モデル登録" });
  await expect(sheet).toBeVisible();
  return sheet;
}

const noOverflow = (page: Page) => expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

for (const width of [320, 1280]) {
  for (const colorScheme of ["light", "dark"] as const) {
    test(`Mac のランタイムの並び・理由・MLX の目録（${width}px・${colorScheme}）`, async ({ page, context }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme });
      await openModels(page, context, { expert: colorScheme === "dark" });
      const sheet = await openSheet(page);
      const buttons = sheet.getByRole("group", { name: "ランタイム" }).getByRole("button");
      await expect(buttons).toHaveText(["Splash", "Strata", "MLX", "llama.cpp", "Maya"]);
      await expect(sheet.getByRole("button", { name: "MLX", exact: true })).toHaveAttribute("aria-pressed", "true");
      await expect(sheet.getByRole("button", { name: "Maya", exact: true })).toBeDisabled();
      await expect(sheet.locator("[data-runtime-guide]")).toContainText("128GB 以上のメモリー");
      const catalog = sheet.locator('[data-runtime-catalog="mlx"]');
      await expect(catalog.locator("[data-catalog-room]")).toContainText("約 9.4 GB（この Mac の上限 23 GB）");
      await expect(catalog.locator("[data-catalog-model]").first()).toContainText("Qwen3.5-9B");
      await expect(catalog.locator("[data-catalog-model]").first()).toContainText("この PC のおすすめ");
      await expect(catalog.locator('[data-catalog-model="mlx:qwen4-35b-a3b"]')).toHaveCount(0);      // 載らない物は隠す
      const card = catalog.locator('[data-catalog-model="mlx:muse-glimmer-1.5-30b"]');
      await card.locator("> button").click();
      await expect(card.getByRole("radio")).toContainText("メモリ");      // GPU と本体が同じメモリーなので、必要な量を普段から出す
      await expect(card.locator("[data-catalog-expert]")).toHaveCount(colorScheme === "dark" ? 1 : 0);
      await noOverflow(page);
      await page.screenshot({ path: testInfo.outputPath("mlx-catalog.png") });
      await sheet.getByRole("button", { name: "Splash", exact: true }).click();
      await expect(sheet.locator("[data-splash-empty]")).toContainText("取得済みのモデルが見つかりません");      // 登録は splash-runtime.spec.ts
      await noOverflow(page);
    });
  }

  test(`MLX のモデルを取得して登録する（${width}px）`, async ({ page, context }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await openModels(page, context);
    let acquired: Record<string, unknown> | null = null;
    let saved: Record<string, unknown> | null = null;
    await page.route("**/api/v1/models/acquire-jobs", (r) => { acquired = r.request().postDataJSON(); return r.fulfill({ status: 201, json: { job_id: "job-1" } }); });
    await page.route("**/api/v1/jobs/job-1", (r) => r.fulfill({ json: { id: "job-1", kind: "model.hf_download", title: "x", status: "succeeded",
      progress: { status: "完了", completed: 1, total: 1 }, error: "", can_resume: false,
      result: { files: [`${FOLDER}/config.json`, `${FOLDER}/model.safetensors`] } } }));
    await page.route("**/api/v1/models/mlx/instances", (r) => {
      if (r.request().method() !== "POST") return r.fallback();
      saved = r.request().postDataJSON();
      return r.fulfill({ status: 201, json: saved });
    });
    const sheet = await openSheet(page);
    await openCardAndAct(sheet.locator('[data-catalog-model="mlx:qwen3.5-4b"]'));
    await expect.poll(() => acquired).toMatchObject({ runtime: "mlx", entry_id: "mlx-qwen3.5-4b" });
    await expect(sheet.locator('[data-runtime-settings="mlx"]')).toBeVisible();
    await expect(sheet.getByLabel("モデル名", { exact: true })).toHaveValue("qwen3.5-4b");
    await noOverflow(page);
    await page.screenshot({ path: testInfo.outputPath("mlx-settings.png") });
    await sheet.getByTestId("runtime-settings-save").click();
    await expect.poll(() => saved).toMatchObject({ alias: "qwen3.5-4b", model_path: FOLDER, port: 8100, context: 32768, max_num_seqs: 1 });
  });
}

test("何も入っていない Mac は MLX を開き、未導入の案内を 1 つだけ出す。Splash は出さない（320px）", async ({ page, context }, testInfo) => {
  await page.setViewportSize({ width: 320, height: 900 });
  await openModels(page, context, { installed: [] });
  const sheet = await openSheet(page);
  await expect(sheet.getByRole("group", { name: "ランタイム" }).getByRole("button")).toHaveText(["Strata", "MLX", "llama.cpp", "Maya"]);
  await expect(sheet.getByRole("button", { name: "MLX", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(sheet.getByRole("link", { name: "機能と拡張で導入する" })).toHaveAttribute("href", "/settings/features");
  await expect(sheet.locator("[data-catalog-model]").first()).toBeVisible();
  await expect(sheet.getByText(/まだ(入って|導入されて)いません/)).toHaveCount(1);
  await noOverflow(page);
  await page.screenshot({ path: testInfo.outputPath("mlx-not-installed.png") });
});

test("導入済みのランタイムから開き、目録が届くまで別の並びを見せない", async ({ page, context }) => {
  let release = () => {};
  const hold = new Promise<void>((resolve) => { release = resolve; });
  // Mac かどうかは meta が決める（目録はまだ届いていないので、目録からは分からない）
  await page.route(/\/api\/v1\/meta$/, async (route) => { const response = await route.fetch(); await route.fulfill({ response, json: { ...await response.json(), os: "macos" } }); });
  await openModels(page, context, { installed: ["llama"], hold });
  const sheet = await openSheet(page);
  await expect(sheet.getByRole("group", { name: "ランタイム" })).toHaveCount(0);
  release();
  await expect(sheet.getByRole("button", { name: "llama.cpp", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(sheet.getByRole("button", { name: "Radiance", exact: true })).toHaveCount(0);
});

test("MLX のモデルの行から個別設定とログを開く（320px）", async ({ page, context }, testInfo) => {
  await page.setViewportSize({ width: 320, height: 900 });
  await openModels(page, context, { registered: true });
  await page.route("**/api/v1/models/mlx/instances/*/log", (r) => r.fulfill({ json: { log: "ready" } }));
  await page.getByRole("button", { name: /の個別設定を開く$/ }).click();      // 行が出る前に「LLM 共通設定」を押してしまわない
  const sheet = page.getByRole("dialog", { name: /個別設定/ });
  await expect(sheet).toContainText("mlx-vlm 0.8.6");
  await sheet.getByRole("button", { name: "ログ", exact: true }).click();
  await expect(sheet).toContainText("ready");
  await noOverflow(page);
  await page.screenshot({ path: testInfo.outputPath("mlx-detail.png") });
});
