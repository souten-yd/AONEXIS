/** 目的: Mac の Splash が、ほかのランタイムと同じ形で使えること。手元のモデルを「登録」1 回で登録し、無いモデルは目録から取得 → 設定 → 登録まで進め、一覧からロード・個別設定・削除ができ、
 *        本体やモデルが見つからないときは、次にすることが読めること。
 *  評価: 320px と 390px・エキスパートの切と入で、登録と保存の本文・欄の出方・横のあふれを見る。API はすべてモック
 *        （設定の形は fixtures/model-catalog-mac-20261223.json。backend の runtime_settings が作った物）。
 *  対象: features/models/SplashPanel.tsx・ProcessModelSheet.tsx・pages/Models.tsx。
 *  根拠: 2027-01-01 利用者「MAC で Splash を登録して欲しい。他の LLM ランタイムと同様にして」。前は「別の機械」の登録で、消すと Models からも消えた。 */
import { readFileSync } from "node:fs";
import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import { openCardAndAct } from "./support/catalog";
import { establishSession, hasSession } from "./support/session";

const fixture = JSON.parse(readFileSync(new URL("./fixtures/model-catalog-mac-20261223.json", import.meta.url), "utf8"));
const MODEL = "maker/Some-Model-35B-GGUF:UD-Q4_K_XL";
const ALIAS = "some-model-35b";
const row = { model: MODEL, name: "Some-Model-35B", quantization: "UD-Q4_K_XL", size_bytes: 22_000_000_000, vision: false, lora: "plain-words",
  registered: "", alias: ALIAS, port: 8101, max_memory: "12G" };
const instance = { alias: ALIAS, model: MODEL, lora: "plain-words", port: 8101, max_num_seqs: 2, max_memory: "16G", idle_release: "10m", max_cache_disk: "16G",
  max_cache_disk_writes: "50G", ple_memory: "auto", language_only: true, on_demand_start: true, idle_exclude: false, auto_start: false, ctx_size: 0 };

interface Mac { installed: boolean; found: Array<typeof row>; registered: boolean; loaded: boolean; calls: Array<{ at: string; body: Record<string, unknown> }> }

async function openMac(page: Page, context: BrowserContext, { expert = false, ...patch }: Partial<Mac> & { expert?: boolean } = {}): Promise<Mac> {
  test.skip(!hasSession(), "E2E 資格情報がありません");
  const mac: Mac = { installed: true, found: [row], registered: false, loaded: false, calls: [], ...patch };
  await page.addInitScript((on) => { try { localStorage.setItem("control-deck:commander-expert", on ? "1" : "0"); } catch { /* 無視 */ } }, expert);
  await establishSession(page, context);
  await page.route("**/api/v1/models/runtime-environment", (r) => r.fulfill({ json: {
    platform: "macos", gpu: "e2e", runtimes: ["llama.cpp", "splash"].map((id) => ({ id, runtime: id, label: id, installed: true, available: true })),
    policy: { selected_runtime: "mlx", selected_backend: "", coexistence: "exclusive",
      idle_unload_enabled: false, idle_unload_minutes: 30, max_loaded_models: 1, assistant_name: "Assistant" } } }));
  await page.route("**/api/v1/models/providers/*/models", (r) => r.fulfill({ json: mac.registered && r.request().url().includes("/splash/") ? [{
    id: ALIAS, name: "Splash · Some-Model-35B", size_bytes: 22_000_000_000, loaded: mac.loaded,
    details: { runtime: "splash", port: 8101, display_name: "Some-Model-35B", quantization: "UD-Q4_K_XL", vision_enabled: false } }] : [] }));
  await page.route("**/api/v1/models/llama/status", (r) => r.fulfill({ json: { installed: true, instances: [] } }));
  await page.route("**/api/v1/models/instances", (r) => r.fulfill({ json: { instances: [] } }));
  await page.route("**/api/v1/models/catalog", (r) => r.fulfill({ json: fixture.catalog }));
  await page.route("**/api/v1/models/settings/capabilities", (r) => r.fulfill({ json: fixture.capabilities }));
  await page.route("**/api/v1/models/splash/instances**", (r) => r.fulfill({ json: {
    runtime: { installed: mac.installed, version: mac.installed ? "1.9.0" : "", warning: "" }, instances: mac.registered ? [{ ...instance, loaded: mac.loaded }] : [],
    found: { models: mac.found.map((item) => ({ ...item, registered: mac.registered ? ALIAS : "" })), loras: ["plain-words"] } } }));
  await page.route(/\/api\/v1\/models\/splash\/instances(\/.*)?$/, (r) => {
    const request = r.request(), at = `${request.method()} ${new URL(request.url()).pathname.replace(/^.*\/splash\/instances/, "")}`;
    if (request.method() === "GET") return at.endsWith("/log") ? r.fulfill({ json: { log: "ready" } }) : r.fallback();
    mac.calls.push({ at, body: request.postDataJSON() ?? {} });
    if (at === "POST ") { mac.registered = true; return r.fulfill({ status: 201, json: instance }); }
    if (at.endsWith("/delete")) mac.registered = false;
    return r.fulfill({ status: at.endsWith("/start-jobs") ? 201 : 200, json: { ok: true, job_id: "job-1" } });
  });
  await page.goto("/models");
  return mac;
}

async function openRegister(page: Page) {
  await page.getByRole("button", { name: "モデル登録", exact: true }).click();
  const sheet = page.getByRole("dialog", { name: "モデル登録" });
  await sheet.getByRole("button", { name: "Splash", exact: true }).click();
  return sheet;
}

const noOverflow = (page: Page) => expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

for (const width of [320, 390]) {
  test(`手元のモデルを 1 回押して登録し、ロードして消す（${width}px）`, async ({ page, context }, testInfo) => {
    await page.setViewportSize({ width, height: 844 });
    const mac = await openMac(page, context);
    const sheet = await openRegister(page);
    await expect(sheet.locator("[data-splash-found]")).toContainText("Some-Model-35B");
    await expect(sheet.locator("[data-splash-found]")).toContainText("LoRA plain-words");
    await noOverflow(page);
    await page.screenshot({ path: testInfo.outputPath("splash-register.png") });
    await sheet.getByRole("button", { name: "Some-Model-35B を登録" }).click();
    await expect(sheet).toHaveCount(0);
    expect(mac.calls).toEqual([{ at: "POST ", body: { alias: ALIAS, model: MODEL, lora: "plain-words", port: 8101, max_memory: "12G" } }]);

    await page.getByRole("button", { name: "ロード", exact: true }).click();
    await expect.poll(() => mac.calls.at(-1)?.at).toBe(`POST /${ALIAS}/start-jobs`);
    await noOverflow(page);
    await page.screenshot({ path: testInfo.outputPath("splash-row.png") });
    await expect((await openRegister(page)).locator("[data-splash-found]")).toContainText("登録済み");
    await page.keyboard.press("Escape");

    await page.getByRole("button", { name: "Splash · Some-Model-35Bの操作" }).click();
    await page.getByRole("menuitem", { name: "削除" }).click();
    const confirm = page.getByRole("alertdialog", { name: /を削除しますか/ });
    await expect(confirm).toContainText("モデルのファイルは消さない");
    await expect(confirm.getByRole("checkbox")).toHaveCount(0);
    await confirm.getByRole("button", { name: "削除する" }).click();
    await expect.poll(() => mac.calls.at(-1)?.at).toBe(`POST /${ALIAS}/delete`);
  });

  for (const expert of [false, true]) {
    test(`個別設定で起動の値を変える（${width}px・エキスパート${expert ? "入" : "切"}）`, async ({ page, context }, testInfo) => {
      await page.setViewportSize({ width, height: 844 });
      const mac = await openMac(page, context, { registered: true, expert });
      await page.getByRole("button", { name: `${ALIAS}の個別設定を開く` }).click();
      const sheet = page.getByRole("dialog", { name: /個別設定/ });
      await expect(sheet).toContainText("Splash 1.9.0");
      await expect(sheet.getByLabel("使うメモリーの上限")).toHaveValue("16G");
      await expect(sheet.getByLabel("使うメモリーの上限").locator("option")).toHaveText([/^8 GB/, /^12 GB/, "16 GB（空き 20 GB が必要）", /^18 GB/, /^20 GB/]);
      await expect(sheet).toContainText("この Mac で選べるのは 20 GB まで");
      await expect(sheet.getByLabel("追加の学習（LoRA）")).toHaveValue("plain-words");
      for (const label of ["会話の記憶を SSD に置く量", "使わないとき重みを降ろすまで"]) await expect(sheet.getByLabel(label)).toHaveCount(expert ? 1 : 0);
      await sheet.getByRole("button", { name: "ログ", exact: true }).click();
      await expect(sheet).toContainText("ready");
      await noOverflow(page);
      await page.screenshot({ path: testInfo.outputPath("splash-settings.png") });
      await sheet.getByLabel("使うメモリーの上限").selectOption("12G");
      await sheet.getByLabel("追加の学習（LoRA）").selectOption({ label: "使わない" });
      await sheet.getByTestId("runtime-settings-save").click();
      await expect.poll(() => mac.calls.at(-1)).toMatchObject({ at: `PUT /${ALIAS}`,
        body: { alias: ALIAS, model: MODEL, max_memory: "12G", lora: "", max_cache_disk: "16G", idle_release: "10m", port: 8101 } });
    });
  }

  test(`見つからないときは、次にすることを出す（${width}px）`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 844 });
    const mac = await openMac(page, context, { found: [] });
    const sheet = await openRegister(page);
    await expect(sheet.locator('[data-runtime-catalog="splash"] [data-catalog-model]').first()).toBeVisible();      // 手元に無ければ、目録から
    await expect(sheet.locator("[data-splash-found]")).toHaveCount(0);
    mac.installed = false;
    await expect(sheet.locator("[data-splash-empty]")).toContainText("runtimes フォルダ", { timeout: 10_000 });
    await noOverflow(page);
  });

  for (const expert of [false, true]) {
    test(`目録から取得して登録する（${width}px・エキスパート${expert ? "入" : "切"}）`, async ({ page, context }, testInfo) => {
      await page.setViewportSize({ width, height: 844 });
      const mac = await openMac(page, context, { expert });
      const entry = "splash-qwen4-35b-a3b-ud-q4-k-m", got = `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M@${"a".repeat(40)}`;
      const model = fixture.catalog.runtimes.find((item: { id: string }) => item.id === "splash").models
        .find((item: { id: string }) => item.id === "splash:qwen4");
      let acquired: Record<string, unknown> | null = null;
      await page.route("**/api/v1/models/catalog/splash/details*", (r) => r.fulfill({ json: { model_id: "splash:qwen4", libraries: [], hardware: fixture.catalog.hardware,
        variants: model.variants.map((item: Record<string, unknown>) => ({ ...item, state: "available", local_path: "", download_gib: 23.7 })) } }));
      await page.route("**/api/v1/models/acquire-jobs", (r) => { acquired = r.request().postDataJSON(); return r.fulfill({ status: 201, json: { job_id: "job-9" } }); });
      await page.route("**/api/v1/jobs/job-9", (r) => {
        mac.found = [row, { ...row, model: got, name: "Qwen4-35B-A3B", quantization: "UD-Q4_K_M", lora: "", alias: "splash-qwen4", port: 8102 }];
        return r.fulfill({ json: { id: "job-9", kind: "model.hf_download", title: "x", status: "succeeded", progress: { status: "完了", completed: 1, total: 1 },
          error: "", can_resume: false, result: { files: [got] } } });
      });
      const sheet = await openRegister(page);
      const catalog = sheet.locator('[data-runtime-catalog="splash"]'), card = catalog.locator('[data-catalog-model="splash:qwen4"]');
      await expect(sheet.locator("[data-splash-found]")).toContainText("Some-Model-35B");
      await expect(catalog.locator("[data-catalog-notice]")).toContainText("実機で速さを測ったのは");
      await expect(card).toContainText("この PC のおすすめ");
      await expect(catalog.locator('[data-catalog-model="splash:muse"]')).toHaveCount(0);                 // 載らない物は隠す
      const old = catalog.locator('[data-catalog-model="splash:nemochonk"]');
      await old.locator("> button").click();
      await expect(old).toContainText("Splash 1.9.3 以降が要ります");
      await expect(old.getByTestId("catalog-primary")).toBeDisabled();
      await card.locator("> button").click();
      await expect(card.getByRole("radio").first()).toContainText("空きが 16 GB 要る。載らない分は SSD から読み");
      await expect(card.getByTestId("catalog-primary")).toHaveText("取得する（約 24 GB）");               // 手元にもうある分は数えない
      await expect(card.getByLabel("取得の保存先")).toHaveCount(0);
      await noOverflow(page);
      await card.scrollIntoViewIfNeeded();
      await page.screenshot({ path: testInfo.outputPath("splash-catalog.png") });
      await openCardAndAct(card);
      await expect.poll(() => acquired).toMatchObject({ runtime: "splash", entry_id: entry, library_id: "" });
      await expect(sheet.locator('[data-runtime-settings="splash"]')).toBeVisible();
      await expect(sheet.getByLabel("モデル名", { exact: true })).toHaveValue("splash-qwen4");
      await expect(sheet.getByLabel("使うメモリーの上限")).toHaveValue("12G");
      await noOverflow(page);
      await page.screenshot({ path: testInfo.outputPath("splash-acquired.png") });
      await sheet.getByTestId("runtime-settings-save").click();
      await expect.poll(() => mac.calls.at(-1)).toMatchObject({ at: "POST ", body: { alias: "splash-qwen4", model: got, port: 8102, max_memory: "12G" } });
    });
  }
}
