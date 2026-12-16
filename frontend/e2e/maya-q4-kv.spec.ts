/** Maya Qwen4 MoE のライブKVページ設定。実モデルは起動しない。 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const alias = "maya-qwen4moe-qa";
const name = "Qwen4-35B-A3B · Maya QA";

for (const available of [true, false]) {
  test(`Maya Qwen4 KV pages setting, supported=${available}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await page.route("**/api/v1/models/runtime-environment", async route => {
      const response = await route.fetch();
      const env = await response.json();
      env.policy = { ...env.policy, selected_runtime: "maya-s" };
      await route.fulfill({ response, json: env });
    });
    await page.route(/\/api\/v1\/models\/providers\/(llama\.cpp|strata|radiance)\/models$/, route => route.fulfill({ json: [] }));
    await page.route("**/api/v1/models/providers/maya-s/models", route => route.fulfill({ json: [{
      id: alias, name, size_bytes: 0, loaded: false, details: { runtime: "maya-s", display_name: name },
    }] }));
    let saved: Record<string, unknown> | null = null;
    await page.route(`**/api/v1/features/maya-s/models/${alias}/settings`, route => {
      if (route.request().method() === "PUT") saved = route.request().postDataJSON();
      return route.fulfill({ json: {
        family: "qwen4moe", context: 8192, parallel: 1, gpu_index: 0, reasoning_effort: "high", thinking_budget: 0,
        temperature: 1, top_p: 1, vram_reserve_mib: 0, on_demand_start: true, idle_exclude: false, auto_start: false,
        running: false, kv_pages_available: available, kv_pages_placement: saved?.kv_pages_placement ?? "auto",
      } });
    });
    await page.goto("/models");
    await page.getByRole("listitem").filter({ hasText: name }).getByText(name, { exact: true }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    const select = page.getByLabel("KV ページの配置");
    if (available) {
      await expect(select).toHaveValue("auto");
      await select.selectOption("ram");
      await page.getByRole("button", { name: "保存", exact: true }).last().click();
      await expect.poll(() => saved).toEqual({ kv_pages_placement: "ram" });
    } else {
      await expect(page.getByLabel(`${name} コンテキスト長`, { exact: true })).toBeVisible();
      await expect(select).toHaveCount(0);
    }
  });
}
