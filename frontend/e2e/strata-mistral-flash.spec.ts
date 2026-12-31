import { expect, test } from "@playwright/test";
import { openCardAndAct } from "./support/catalog";
import { establishSession, hasSession } from "./support/session";

// 目的: 実際の目録と登録設定で Mistral 5 Flash を Nano と区別し、初回ロードまで取得しない。
// 根拠: IQ2_XXS は自動で n-gram を使い、画像は選択時だけ有効。先読みはオフにもできる。
for (const width of [320, 1280]) {
  test(`Mistral 5 Flash の登録 (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const response = await context.request.get("/api/v1/models/strata/catalog");
    expect(response.ok()).toBeTruthy();
    const family = (await response.json()).families.find((f: { id: string }) => f.id === "nemochonk-flash");
    expect(family).toBeDefined();
    test.skip(!family.visible || family.quantizations[0]?.reason?.includes("AMD GPU"), "Linux の AMD GPU 用");
    expect(family.quantizations.map((q: { id: string }) => q.id)).toEqual(["iq2_xxs", "iq2_xs", "mxfp4"]);
    await page.route("**/api/v1/models/runtime-environment", async (route) => {
      const env = await (await route.fetch()).json();
      env.policy.selected_runtime = "strata";
      env.runtimes = [{ id: "strata", runtime: "strata", label: "Strata", installed: true, available: true }];
      await route.fulfill({ json: env });
    });
    await page.route("**/api/v1/models/catalog", async (route) => {
      const catalog = await (await route.fetch()).json();
      const strata = catalog.runtimes.find((r: { id: string }) => r.id === "strata");
      strata.installed = true;
      await route.fulfill({ json: catalog });
    });
    let saved: Record<string, unknown> = {};
    await page.route("**/api/v1/models/strata/instances", async (route) => {
      if (route.request().method() === "POST") {
        saved = route.request().postDataJSON();
        return route.fulfill({ status: 201, json: saved });
      }
      await route.fulfill({ json: { runtime: { installed: true }, instances: [] } });
    });
    await page.goto("/models");
    await page.getByRole("button", { name: "モデル登録", exact: true }).click();
    const sheet = page.getByRole("dialog", { name: "モデル登録" });
    await sheet.getByRole("button", { name: "Strata", exact: true }).click();
    const card = sheet.locator('[data-catalog-model="strata:nemochonk-flash"]');
    await expect(card).toContainText("Mistral 5 Flash");
    await openCardAndAct(card);
    await expect(sheet.getByLabel("画像の読み取り")).toHaveValue("off");
    await sheet.getByLabel("画像の読み取り").selectOption("gpu");
    const drafting = sheet.getByLabel("先読み", { exact: true });
    await expect(drafting).toHaveValue("auto");
    await expect(drafting.locator("option:checked")).toHaveText("自動");
    await expect(sheet.getByText("同時に処理する数", { exact: true })).toHaveCount(0);
    await drafting.selectOption("off");
    await drafting.selectOption("auto");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
    await sheet.getByLabel("画像の読み取り").scrollIntoViewIfNeeded();
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await page.screenshot({ path: `test-results/strata-flash-${width}-${colorScheme}.png` });
    }
    await sheet.getByTestId("runtime-settings-save").click();
    await expect.poll(() => saved.family).toBe("nemochonk-flash");
    expect(saved).toMatchObject({ model: "iq2_xxs", vision: "gpu", drafting: "auto", parallel: 1 });
  });
}
