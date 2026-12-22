import { expect, test } from "@playwright/test";
import { presetExpert } from "./support/expert";
import { establishSession, hasSession } from "./support/session";

// 目的: 設定 → 機能ごとの AI → 開発（OpenCode）（前の名前: 開発（作業場））に、役割の編集欄・隔離・ディスクの下限が出て、編集が既存の API（workflow・settings）へ届くこと。
// 根拠: 開発の設定が OpenCode 画面・AI アシスタントに散らばっていたので 1 か所に集めた（ROADMAP U10）。新しい設定値は持たない。
for (const width of [320, 1280]) {
  test(`dev workspace settings at ${width}px`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 900 });
    await presetExpert(page, false);
    await establishSession(page, context);
    const workflow = { models: [{ alias: "strata-plan" }, { alias: "qwen-build" }], auto_review: true, isolation: "box", isolation_effective: "box", roles: { plan: "strata-plan", build: "qwen-build" } };
    let workflowPut: any;
    let settingsPut: any;
    await page.route("**/api/v1/opencode/workflow", async (route) => {
      if (route.request().method() === "PUT") { workflowPut = route.request().postDataJSON(); Object.assign(workflow, workflowPut); }
      await route.fulfill({ json: workflow });
    });
    await page.route("**/api/v1/opencode/status**", (route) => route.fulfill({ json: {
      feature: {}, runtimes: {}, active_runtime: "v2",
      settings: { base_url: "http://127.0.0.1:8000/v1", model: "default-model", project_path: "", runtime: "v2", workspace_min_free_gib: 15 },
    } }));
    await page.route("**/api/v1/opencode/settings", async (route) => {
      settingsPut = route.request().postDataJSON();
      await route.fulfill({ json: settingsPut });
    });
    await page.route("**/api/v1/chat/opencode/permission-mode", (route) => route.fulfill({ json: { mode: "auto" } }));

    await page.route("**/api/v1/opencode/roles/check", (route) => route.fulfill({ json: { error: "", notes: [], effective: {} } }));
    await page.goto("/settings");
    await page.getByRole("searchbox", { name: "設定を検索" }).fill("OpenCode 役割");
    await page.getByTestId("settings-search-results").getByText("役割とモデル・子エージェント").click();
    await expect(page).toHaveURL(/settings\/dev$/);
    const section = page.locator("#dev-workspace");
    await expect(page.getByRole("heading", { level: 2, name: "機能ごとの AI" })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "機能ごとの AI" }).getByRole("link", { name: "開発（OpenCode）" })).toHaveAttribute("aria-current", "page");
    await expect(section.getByRole("heading", { name: "作業場（AI が開発する場所）" })).toBeVisible();
    const build = page.getByLabel("② 作る 開発のモデル");
    await expect(build).toHaveValue("qwen-build");
    await build.selectOption("strata-plan");
    await page.getByRole("navigation", { name: "OpenCode の設定" }).getByRole("button", { name: "作業場" }).click();
    await expect(section.getByRole("heading", { name: "作業場（AI が開発する場所）" })).toBeInViewport();
    await expect(section.getByLabel("接続先（LLM endpoint）")).toHaveCount(0);
    await section.getByRole("button", { name: "エキスパートで開く" }).click();
    await section.getByLabel("接続先（LLM endpoint）").fill("http://127.0.0.1:9000/v1");
    await expect(section.getByText("GitHub の PR（main への取り込み）", { exact: false })).toBeVisible();

    await section.getByLabel("ディスクの空きの下限").fill("30");
    await section.getByRole("button", { name: "保存", exact: true }).click();
    await expect.poll(() => settingsPut?.workspace_min_free_gib).toBe(30);
    expect(settingsPut.model).toBe("default-model");

    expect(settingsPut.base_url).toBe("http://127.0.0.1:9000/v1");
    await expect(page.getByLabel("プロジェクトの箱で動かす")).toHaveCount(1);
    const review = page.getByLabel("自動レビュー");
    await expect(review).toHaveCount(1);
    await review.click();
    await expect.poll(() => workflowPut).toEqual({ auto_review: false });
    await expect(review).not.toBeChecked();
    await expect(build).toHaveValue("strata-plan");
    await page.getByRole("button", { name: "役割とモデルを保存" }).click();
    await expect.poll(() => workflowPut?.roles?.build).toBe("strata-plan");
    expect(workflowPut).not.toHaveProperty("auto_review");
    await expect(review).not.toBeChecked();
    await expect(page.getByRole("button", { name: "役割とモデルを保存" })).toBeDisabled();
    await page.screenshot({ path: `test-results/dev-workspace-settings-${width}.png`, fullPage: true });

    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}
