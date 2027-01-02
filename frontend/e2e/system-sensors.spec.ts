/**
 * 目的: 温度とファンの回転数が、その機械の値で Home と System に出ること。読めない項目を「N/A」や嘘の理由で並べないこと。
 *   - Mac: CPU・GPU の温度とファンが出る。前の「この Mac では読めません（管理者の権限が要るため）」は出ない。
 *   - Linux: System の温度は今までどおり出る。Mac 用のファンの行と「一番熱い所」の説明は出ない。
 * 対象: file:frontend/src/features/system/SystemBoard.tsx, file:frontend/src/pages/System.tsx, file:frontend/src/features/home/SystemCard.tsx
 * 根拠: 2026-12-27 利用者「MACの温度取得と、MACのファン速度とか見れないか？」「Linux側の取得を壊さないようにMACだとMAC用の適切な値に修正して」。
 * 値は検証用インスタンスの実物（ファンの無い Mac では、ファンの行が無いことを確かめる）。
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession, serverIsMac } from "./support/session";

const NOTE = "温度は、CPU と GPU それぞれの一番熱い所の値です。";

for (const [label, width, height] of [["pc-1440", 1440, 900], ["phone-390", 390, 844], ["phone-320", 320, 700]] as const) {
  test(`温度とファン: Home と System に、その機械の値が出る（${label}）`, async ({ page, context }, info) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    const mac = await serverIsMac(page);
    const now = ((await (await page.request.get("/api/v1/system/overview")).json()) as { metrics: { cpu: { temperature_c: number | null; fan_rpm: number | null }; gpu: { temperature_c: number | null } | null } }).metrics;
    const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

    await page.goto("/");
    // Home は、この機械を押して開いた所に出る（盤の下のシステムのカードと、開いた段の温度）
    await page.getByTestId("home-machine-local").click();
    if (now.cpu.temperature_c != null || now.gpu?.temperature_c != null) await expect(page.getByTestId("home-machine-detail")).toContainText(/\d+°C/);
    await expect(page.getByTestId("home-machine-detail")).not.toContainText("N/A");
    const tile = page.getByTestId("home-tile-cpu");
    await expect(tile).toBeVisible();
    if (now.cpu.temperature_c != null) await expect(tile).toContainText(/\d+°C/);
    await expect(tile.locator(".hm-fan")).toHaveCount(now.cpu.fan_rpm != null ? 1 : 0);
    expect(await fits()).toBe(true);
    await tile.scrollIntoViewIfNeeded();
    await expect(page.getByTestId("home-system")).toHaveCSS("opacity", "1");
    await page.screenshot({ path: info.outputPath(`home-${label}.png`) });

    await page.goto("/system");
    const heat = page.locator("dl").filter({ hasText: "ロード" }).first();
    await expect(heat).toBeVisible();
    await expect(page.getByText("この Mac では読めません")).toHaveCount(0);
    if (!mac) {
      await expect(heat).toContainText("温度");
      await expect(heat).not.toContainText("回転/分");
      await expect(page.getByText(NOTE)).toHaveCount(0);
    } else {
      await expect(heat.getByText("温度", { exact: true })).toHaveCount(now.cpu.temperature_c != null ? 1 : 0);
      await expect(heat.getByText(/^[\d,]+ 回転\/分$/)).toHaveCount(now.cpu.fan_rpm != null ? 1 : 0);
      await expect(page.getByText(NOTE)).toHaveCount(now.gpu?.temperature_c != null ? 1 : 0);
      await expect(page.locator("main")).not.toContainText("N/A");
    }
    expect(await fits()).toBe(true);
    await page.screenshot({ path: info.outputPath(`system-${label}.png`), fullPage: true });
  });
}
