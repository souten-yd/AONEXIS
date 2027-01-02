/**
 * 目的: 設定 → 機能と拡張 → この PC の動き →「サーバーモード」の見え方を守る。
 * 補助が未設定なら案内（sudo ./deck.sh service を 1 回）が出てスイッチは押せない／準備済みでスイッチを押すと確かめの小窓が出て、
 * 注意（端末・Chrome が閉じる・tmux/SSH から）が読める／確かめて進むと PUT {enabled:true} が出て、前後の空き RAM が残る／
 * 試験の残りのプロセスがあれば「片付ける」の確かめの小窓が出る／Home の RAM の札に「サーバーモード」の印が出る／
 * 320px と 1280px・ライトとダークで横にはみ出さない。
 * 根拠: 利用者の依頼（2026-12-03）「推論 PC の場合、サーバーモードに変更する機能をつけて。RAM 消費を極限まで減らしたい」。
 * 実機の systemd・デスクトップは触らない（API は page.route で差し替え）。撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const ram = (available_mb: number) => ({ at: 1, total_mb: 94047, available_mb, top: [{ name: "radiance", rss_mb: 18563, processes: 1 }, { name: "chrome", rss_mb: 4000, processes: 30 }] });
const base = {
  enabled: false, since: null, display_on: true, default_target: "graphical.target", helper_ready: false, setup_message: "", linger: true,
  can_enable: false, can_disable: false, blocked_reason: "", idle_minutes: 10, dropins: [], ram: ram(52000), last_switch: null, isolated: false,
  warning: "入にすると、この PC のデスクトップが閉じます。デスクトップの端末（その中の Claude Code など）と Chrome も閉じます。tmux・SSH・別の機械の画面からこの切り替えを行ってください。",
  units: [{ id: "snapd", label: "snap の管理（snapd）", scope: "system", running: true }],
  leftovers: { count: 3, rss_mb: 420, age_minutes: 60, items: [{ pid: 1, kind: "noesis.cli run", workspace: "wt-x", age_seconds: 9000, rss_mb: 140 }] },
};

for (const [label, width, height] of [["pc-1280", 1280, 800], ["mobile-320", 320, 700]] as const) {
  for (const scheme of ["light", "dark"] as const) {
    test(`server mode: setup note, confirm with warning, switch, cleanup (${label}, ${scheme})`, async ({ page, context }, testInfo) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      const shot = async (name: string) => {
        await page.waitForTimeout(400);
        const dir = process.env.E2E_SHOT_DIR || testInfo.outputDir;
        await page.screenshot({ path: `${dir}/server-mode-${label}-${scheme}-${name}.png` });
      };
      const noOverflow = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height });
      await establishSession(page, context);
      let state: typeof base & Record<string, unknown> = { ...base };
      let put: unknown = null;
      let cleaned = false;
      await page.route(/\/api\/v1\/settings\/server-mode$/, async (route) => {
        if (route.request().method() === "PUT") {
          put = route.request().postDataJSON();
          state = { ...state, enabled: true, display_on: false, can_enable: false, can_disable: true, ram: ram(60000),
            last_switch: { enabled: true, at: 2, before: ram(52000), after: ram(60000) } };
          return route.fulfill({ json: { state: "ok", message: "", status: state } });
        }
        return route.fulfill({ json: state });
      });
      await page.route(/\/api\/v1\/settings\/server-mode\/leftovers\/cleanup$/, async (route) => {
        cleaned = true;
        state = { ...state, leftovers: { ...base.leftovers, count: 0, rss_mb: 0, items: [] } };
        return route.fulfill({ json: { killed: 3, remaining: 0, rss_mb: 420, leftovers: state.leftovers } });
      });
      await page.goto("/settings/machine");
      const card = page.locator("[data-server-mode]");
      await expect(card).toBeVisible();
      await expect(card.locator("[data-server-mode-setup]")).toContainText("sudo ./deck.sh service");
      await expect(card.getByRole("switch")).toBeDisabled();
      expect(await noOverflow()).toBe(true);
      await shot("setup-needed");

      state = { ...base, helper_ready: true, can_enable: true };
      await page.reload();
      await expect(card.locator("[data-server-mode-setup]")).toHaveCount(0);
      await card.getByRole("switch").click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog).toContainText("端末");
      await expect(dialog).toContainText("Chrome");
      await expect(dialog).toContainText("tmux");
      expect(put).toBeNull();                     // 確かめる前は何も送らない
      expect(await noOverflow()).toBe(true);
      await shot("confirm");
      await dialog.getByRole("button", { name: "入にする" }).click();
      await expect.poll(() => put).toEqual({ enabled: true });
      await expect(card.getByRole("switch")).toHaveAttribute("aria-checked", "true");
      await expect(card.locator("[data-server-mode-delta]")).toContainText("50.8 GB → 58.6 GB");
      await shot("on");

      await card.getByRole("button", { name: "片付ける" }).click();
      await expect(page.getByRole("alertdialog")).toContainText("本番の Noesis は対象外");
      await page.getByRole("alertdialog").getByRole("button", { name: "片付ける" }).click();
      await expect.poll(() => cleaned).toBe(true);
      await expect(card.locator("[data-server-mode-leftovers]")).toHaveCount(0);
      expect(await noOverflow()).toBe(true);
    });
  }
}

test("server mode: Home RAM tile shows the mark", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  await page.route(/\/api\/v1\/home\/summary/, async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    body.sections.host = { ...(body.sections.host ?? { boot_time: 1 }), server_mode: true };
    await route.fulfill({ response: res, json: body, headers: { ...res.headers(), etag: "" } });
  });
  await page.goto("/");
  await page.getByTestId("home-machine-local").click();          // 計器のカードは、この機械を開いた所に出る
  await expect(page.getByTestId("home-server-mode")).toHaveText("サーバーモード");
});
