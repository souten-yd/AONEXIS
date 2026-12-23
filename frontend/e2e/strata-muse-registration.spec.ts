import { expect, test } from "@playwright/test";
import { openCardAndAct, withModels } from "./support/catalog";
import { establishSession, hasSession } from "./support/session";

/** 目的: 目録から Muse Glimmer を登録する画面で、(1) KV がその系列の既定（auto）になり int8 で保存しないこと、
 *  (2) 画像の部品（約 2.1GB）を取りに行くことと、「使わない」で減ることが読めること。
 *  Splash の行に「次に使うと起動します」が出ること。320px と 1280px で横にはみ出さないこと。
 *  根拠: 2026-12-23 の評価。KV が int8 と出る・画像の部品の取得が画面から分からない・止めた Splash が要求で起動することが分からない。
 *  設定の形（capabilities）は本物の backend から読み、目録と保存先だけを模擬する。取得も起動もしない。 */
for (const width of [320, 1280]) {
  test(`Muse の登録と Splash の行 (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    await page.route("**/api/v1/models/runtime-environment", async (route) => {
      const env = await (await route.fetch()).json();
      env.policy.selected_runtime = "strata";
      env.runtimes = ["llama", "strata", "splash"].map((id) => ({ id, runtime: id, label: id, installed: true, available: true }));
      await route.fulfill({ json: env });
    });
    await page.route("**/api/v1/models/providers/*/models", (route) => route.fulfill({ json: route.request().url().includes("/splash/")
      ? [{ id: "maker/Some-GGUF:Q4", name: "Some", size_bytes: 0, loaded: true, details: { runtime: "splash", controllable: true } }] : [] }));
    await page.route("**/api/v1/models/catalog", (route) => route.fulfill({ json: withModels({ runtimes: [{
      id: "strata", name: "Strata", installed: true, formats: [], acquire: "runtime", catalog_ref: "",
      entries: [{ id: "glimmer/gsq-rco-iq3_xxs", name: "Muse Glimmer 1.5", kind: "model", format: "gguf", repo: "", family: "glimmer",
        quantization: "GSQ-RCO-IQ3_XXS", size_gib: 16.3, memory_gib: 16.3, supported: true, acquire: "runtime", fit: "fits" }],
    }] }) }));
    let saved: Record<string, unknown> = {};
    await page.route("**/api/v1/models/strata/instances", async (route) => {
      if (route.request().method() === "POST") { saved = route.request().postDataJSON(); return route.fulfill({ status: 201, json: saved }); }
      return route.fulfill({ json: { runtime: { installed: true }, instances: [] } });
    });

    await page.goto("/models");
    await expect(page.getByText("止めても、次に使うと起動します")).toBeVisible();
    await page.getByRole("button", { name: "モデル登録", exact: true }).click();
    const sheet = page.getByRole("dialog", { name: "モデル登録" });
    await sheet.getByRole("button", { name: "Strata", exact: true }).click();
    await openCardAndAct(sheet.locator("[data-catalog-model]").first());
    await expect(sheet.getByLabel("KV キャッシュの形式")).toHaveValue("auto");
    await expect(sheet.getByText("約 2.1GB").first()).toBeVisible();
    await sheet.getByLabel("画像の読み取り").selectOption({ label: "使わない" });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
    await page.screenshot({ path: `test-results/strata-muse-registration-${width}.png`, fullPage: true });
    if (!(await sheet.getByLabel("モデル名", { exact: true }).inputValue())) await sheet.getByLabel("モデル名", { exact: true }).fill("muse");
    await sheet.getByTestId("runtime-settings-save").click();
    await expect.poll(() => saved.family).toBe("glimmer");
    expect([saved.model, saved.kv, saved.vision, saved.drafting]).toEqual(["gsq-rco-iq3_xxs", "auto", "off", "auto"]);
  });
}
