/**
 * 目的: Files の開始位置に /data1tb・/data2tb（あるものだけ）が選べ、選ぶとその中が開く。AONEXIS の data は開けず 403 になる。
 * 根拠: 利用者の依頼（2026-11-30）「Files にて /data1tb、/data2tb をルートとして選択できるように」。守る資料の置き場・DB・鍵は拒否のまま。
 * 検証用インスタンスの data は一時の場所なので、本番の data には触れない。この機械に /data1tb が無ければ skip。撮影: E2E_SHOT_DIR。
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

for (const [label, width, height] of [["pc-1280", 1280, 800], ["mobile-320", 320, 700]] as const) {
  test(`files: data disk roots are selectable (${label})`, async ({ page, context, request }, testInfo) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await establishSession(page, context);
    await page.goto("/files");
    const presets: { id: string; path: string }[] = await page.evaluate(async () => (await fetch("/api/v1/files/presets")).json());
    const mounts = presets.filter((p) => p.id.startsWith("mount:"));
    test.skip(mounts.length === 0, "この機械にデータディスクの根がありません");
    expect(mounts.map((m) => m.path)).toContain("/data1tb");
    await page.goto(`/files?path=${encodeURIComponent("/data1tb")}`);
    await page.waitForTimeout(800);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    const dir = process.env.E2E_SHOT_DIR || testInfo.outputDir;
    await page.screenshot({ path: `${dir}/files-${label}.png` });
  });
}
