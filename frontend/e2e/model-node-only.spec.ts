import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** モデルごとの「この PC では動かさない（別の機械だけで使う）」: エキスパートで開き、入にすると一覧に札が付く。入のときはエキスパートが切でも設定が見える。
 *  根拠: 2026-12-20 利用者「ゲーム PC 側へ委譲したい。メイン PC（推論 PC）は別で使いたい」。
 *  検証用インスタンスには Strata のモデルが無いので、一覧・登録・node-only の応答を差し替える（模擬）。 */
const INSTANCE = {
  alias: "qwen4-strata-balanced", family: "qwen4", model: "balanced", context: "32k", port: 8097,
  model_path: "/data1tb/LLM/qwen4/balanced.gguf",
  kv: "int8", vision: "gpu", parallel: 1, drafting: "auto", loaded: false, runtime_status: "STOPPED",
};

for (const width of [1280, 320]) {
  test(`Models: この PC では動かさない（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 700 : 900 });
    await establishSession(page, context);
    let aliases: string[] = [];
    await page.route("**/api/v1/models/node-only", (route) => route.fulfill({ json: { aliases } }));
    await page.route("**/api/v1/models/node-only/**", async (route) => {
      const enabled = route.request().postDataJSON().enabled;
      aliases = enabled ? [INSTANCE.alias] : [];
      await route.fulfill({ json: { alias: INSTANCE.alias, enabled } });
    });
    await page.route("**/api/v1/models/providers/strata/models", (route) => route.fulfill({ json: [{
      id: INSTANCE.alias, name: "Strata", size_bytes: 11_000_000_000, loaded: false,
      details: { runtime: "strata", display_name: "Qwen4 Balanced", quantization: "Q4", port: 8097 } }] }));
    await page.route("**/api/v1/models/strata/instances", (route) =>
      route.fulfill({ json: { runtime: { installed: true, models_dir: "" }, instances: [INSTANCE] } }));
    await page.route("**/api/v1/models/runtime-environment", async (route) => {
      const snapshot = await (await route.fetch()).json();
      snapshot.policy = { ...snapshot.policy, selected_runtime: "strata", selected_backend: "" };
      snapshot.runtimes = [{ id: "strata", runtime: "strata", backend: "", label: "Strata", installed: true, available: true }];
      await route.fulfill({ json: snapshot });
    });
    for (const other of ["llama.cpp", "maya-s", "radiance", "sly-radiance"]) {
      await page.route(`**/api/v1/models/providers/${other}/models`, (route) => route.fulfill({ json: [] }));
    }
    await page.goto("/models");
    await page.getByRole("button", { name: `${INSTANCE.alias}の個別設定を開く` }).click();
    await expect(page.getByRole("switch", { name: "この PC では動かさない" })).toHaveCount(0);     // 既定（エキスパート切）には出ない
    await page.keyboard.press("Escape");
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.reload();
    await page.getByRole("button", { name: `${INSTANCE.alias}の個別設定を開く` }).click();
    const sw = page.getByRole("switch", { name: "この PC では動かさない" });
    await expect(sw).toHaveAttribute("aria-checked", "false");
    await sw.click();
    await expect(page.getByText("この PC では動かさない設定にしました")).toBeVisible();
    await expect(sw).toHaveAttribute("aria-checked", "true");
    await page.screenshot({ path: `test-results/model-node-only-${width}-expert.png` });
    await page.keyboard.press("Escape");
    await expect(page.locator("[data-node-only-badge]")).toBeVisible();
    await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "0"));
    await page.reload();
    await expect(page.locator("[data-node-only-badge]")).toBeVisible();                              // 入の印は切でも出る
    await page.screenshot({ path: `test-results/model-node-only-${width}-list.png` });
    await page.getByRole("button", { name: `${INSTANCE.alias}の個別設定を開く` }).click();
    await expect(page.getByRole("switch", { name: "この PC では動かさない" })).toBeVisible();     // 入のときは切でも見える
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}
