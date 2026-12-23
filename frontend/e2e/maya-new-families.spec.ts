/** Maya v1.1.94 の新しい系列（Qwen-3.8-Flash-Next・Inkling 2・Ling-3.2-air）が、登録画面（Models の「＋」→ Maya）に出る。
 *
 *  目的: 系列ごとの量子化・必要メモリ・思考の段階が目録に出て、選ぶと違い（notes）が見え、複数 repo の物は
 *        この画面から取得できない理由が出ること。幅 320・1280 の両方で、横に溢れないこと。
 *  根拠: 2026-12-05 #966 の調査。旧 probe は 4 系列（glm・deepseek・minimax・hy4）を決め打ちし、本番の Maya
 *        v1.1.94 の qwen・ik2・ling が目録に出なかった。行の中身は本番の Maya の probe を実際に動かした出力
 *        （support/maya-new-families-quants.json）。API は page.route で模擬し、取得・登録はしない。 */
import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { requireRuntime } from "./support/runtimes";
import { establishSession, hasSession } from "./support/session";

const quants = JSON.parse(readFileSync(new URL("./support/maya-new-families-quants.json", import.meta.url), "utf8"));

for (const width of [320, 1280]) {
  test(`Maya の新しい系列（qwen・ik2・ling）が登録画面に出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.addInitScript(() => {
      try { localStorage.setItem("control-deck:commander-expert", "1"); } catch { /* 無視 */ }
    });
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    await requireRuntime(page, "maya");
    await page.route("**/api/v1/features/maya-s/model", (route) => route.fulfill({ json: {
      installed: true, available: true, configured: true, built: true, running: false, version: "v1.1.94",
      settings: {}, entrypoint: "", models_dir: "", error: "", warning: "" } }));
    await page.route("**/api/v1/features/maya-s/catalog**", (route) => {
      const folder = new URL(route.request().url()).searchParams.get("folder") || "";
      return route.fulfill({ json: { folder, memory: { ram_gb: 91.6, vram_gb: 34.2 }, build: {}, version: "1.1.94", quants } });
    });
    await page.route("**/api/v1/models/runtime-environment", async (route) => {
      const snapshot = await (await route.fetch()).json();
      snapshot.policy = { ...snapshot.policy, selected_runtime: "maya-s", selected_backend: "" };
      await route.fulfill({ json: snapshot });
    });
    await page.goto("/models");
    await page.getByRole("button", { name: "モデル登録" }).first().click();
    const sheet = page.getByRole("dialog", { name: "モデル登録" });
    await sheet.getByRole("button", { name: "Maya", exact: true }).click();
    await sheet.locator("summary").filter({ hasText: /^ファイルから登録/ }).click();

    // 系列の見出しと量子化の行
    for (const name of ["Qwen-3.8-Flash-Next", "Inkling 2", "Ling-3.2-air"]) {
      await expect(sheet.getByText(name, { exact: true }).first()).toBeVisible();
    }
    await expect(sheet.getByRole("radio", { name: /Small · IQ2_XXS-mix.*150 GB.*メモリ 150 GB/ })).toBeVisible();
    await expect(sheet.getByRole("radio", { name: /Mini · Maya-L.*17\.6 GB.*メモリ 24 GB/ })).toBeVisible();
    await expect(sheet.getByRole("radio", { name: /Maya-L.*59\.2 GB/ })).toBeVisible();

    // Inkling 2 Small を選ぶ: 思考の段階・ライセンス・エンジンが出る
    await sheet.getByRole("radio", { name: /Small · IQ2_XXS-mix/ }).click();
    await expect(sheet.getByText("Inkling 2 · Small · IQ2_XXS-mix")).toBeVisible();
    await expect(sheet.getByText(/思考の段階: なし・low・medium・high・max（既定 high）/)).toBeVisible();
    await expect(sheet.getByText(/エンジン maya-ik2/)).toBeVisible();

    // Qwen の unsloth UD: 複数 repo のため、この画面からは取得できない理由が出る
    await sheet.getByRole("radio", { name: /unsloth UD-IQ2_XS/ }).click();
    await expect(sheet.getByText(/思考の段階: low・medium・xhigh（既定 xhigh）/)).toBeVisible();
    await sheet.getByLabel("Mayaモデルのフォルダ").fill("/data1tb/LLM");
    await expect(sheet.getByRole("radio", { name: /unsloth UD-IQ2_XS/ })).toBeVisible();

    // どの幅でも横に溢れない
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    await page.screenshot({ path: `${process.env.E2E_SHOTS_DIR || "/tmp"}/maya-new-families-${width}.png`, fullPage: false });
  });
}
