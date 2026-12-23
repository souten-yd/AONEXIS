/**
 * 目的: 設定 → 機能と拡張 → この PC の動き →「画面表示（RAM の解放）」の見え方を守る。
 * 補助が未設定なら案内（sudo ./deck.sh service を 1 回）が出てスイッチは押せない／準備済みで入ならスイッチが押せて、押すと PUT が出る／
 * 切った状態では「なし」「入にする」が分かる／320px と 1280px・ライトとダークで横にはみ出さない。
 * 根拠: 利用者の依頼（2026-11-30）「RAM の占有を解放するため、ディスプレイ表示の有効化／無効化を選択できるように」。実機の gdm は触らない（API は page.route で差し替え）。
 * 撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const base = {
  unit: "gdm.service", on: true, ram: { total_mb: 96304, available_mb: 88900 }, display_ram: { mb: 1107, processes: 74 },
  vram: [{ card: "card1", used_mb: 987, total_mb: 32620, boot_display: false }, { card: "card2", used_mb: 659, total_mb: 2048, boot_display: true }],
  helper_ready: false, setup_message: "", linger: true, can_turn_off: false, can_turn_on: false, off_blocked_reason: "",
};

for (const [label, width, height] of [["pc-1280", 1280, 800], ["mobile-320", 320, 700]] as const) {
  for (const scheme of ["light", "dark"] as const) {
    test(`display settings: setup note and switch (${label}, ${scheme})`, async ({ page, context }, testInfo) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      const shot = async (name: string) => {
        await page.waitForTimeout(400);  // スイッチの動きが終わってから撮る
        const dir = process.env.E2E_SHOT_DIR || testInfo.outputDir;
        await page.screenshot({ path: `${dir}/display-${label}-${scheme}-${name}.png` });
      };
      const noOverflow = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height });
      await establishSession(page, context);
      let state = { ...base };
      let put: unknown = null;
      await page.route(/\/api\/v1\/settings\/display$/, async (route) => {
        if (route.request().method() === "PUT") {
          put = route.request().postDataJSON();
          state = { ...state, on: false, display_ram: { mb: 0, processes: 0 }, can_turn_on: true, can_turn_off: false };
          return route.fulfill({ json: { state: "ok", message: "", status: state } });
        }
        return route.fulfill({ json: state });
      });
      await page.goto("/settings/machine");
      const card = page.locator("[data-display-settings]");
      await expect(card).toBeVisible();
      await expect(card.locator("[data-display-setup]")).toContainText("sudo ./deck.sh service");
      await expect(card.getByRole("switch")).toBeDisabled();
      expect(await noOverflow()).toBe(true);
      await shot("setup-needed");

      state = { ...base, helper_ready: true, can_turn_off: true };
      await page.reload();
      await expect(card.locator("[data-display-setup]")).toHaveCount(0);
      await expect(card.getByRole("switch")).toBeEnabled();
      await shot("ready-on");
      await card.getByRole("switch").click();
      await expect.poll(() => put).toEqual({ enabled: false });
      await expect(card.getByRole("switch")).toHaveAttribute("aria-checked", "false");
      await expect(card.getByRole("switch")).toBeEnabled();
      expect(await noOverflow()).toBe(true);
      await shot("off");
    });
  }
}
