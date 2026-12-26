/**
 * 目的: 動いている間の守り（スキル段 7）の画面を守る。
 * - 診断の「スキル」欄に、未読の検知（許可していない宛先・関所の断り）が 1 行ずつ出て、「既読にする」で POST /skills/watch/ack が送られる。
 * - ホームの「開く」（/diagnostics#skills）で来ると、この欄まで動き、「すべて既読にする」で key: null が送られる（2026-12-26 利用者「要対応が出ており、消せない」）。
 * - 設定 →「スキル」の「外のスキルを全部止める」は確認ダイアログを通ってから POST /skills/kill-switch（on・confirm）を送る。止めたあとは「止めるのをやめる」が出る。
 * - 320px と 1280px・ライトとダークで横にはみ出さない。
 * 根拠: 設計書 docs/design-skill-system.md 9 章・11 章 段 7、利用者の要望「おかしな動きをするスキルはチェックできるようにして」。API は page.route で差し替える。撮影: E2E_SHOT_DIR。
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const signal = (key: string, kind: string, label: string, level: string, details: Record<string, number>) =>
  ({ key, kind, skill_id: "demo", skill_name: "demo", label, level, count: 3, last_at: 1_790_000_000, details });
const summary = {
  kill_switch: { on: false }, acked: 1, rules_version: "abc123def456", rescan: { at: "2026-12-02", checked: 2, worse: [] }, rescan_needed: false,
  skills: [{ id: "demo", name: "demo", source: "git", enabled: true, integrity: "ok", disabled_reason: "", egress: ["cdn.example.com"] }],
  open: [signal("sk-1", "egress_denied", "許可していない宛先へ出ようとした", "warning", { "evil.example": 2, "x.example": 1 }),
         signal("sk-2", "gate_denied", "守る資料の関所が断った実行で使われていた", "attention", { "守る資料の指紋 gateway": 1 })],
};

for (const [label, width, height] of [["pc-1280", 1280, 900], ["mobile-320", 320, 700]] as const) {
  for (const scheme of ["light", "dark"] as const) {
    test(`skill watch: signals and ack (${label}, ${scheme})`, async ({ page, context }, testInfo) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height });
      await presetExpert(page, false);
      await establishSession(page, context);
      const acks: unknown[] = [];
      await page.route(/\/api\/v1\/diagnostics\/skills$/, (r) => r.fulfill({ json: summary }));
      await page.route(/\/api\/v1\/skills\/watch\/ack$/, (r) => { acks.push(r.request().postDataJSON()); return r.fulfill({ json: { acknowledged: 1 } }); });
      await page.goto("/diagnostics");
      const rows = page.locator('[data-testid="skill-signal"]');
      await expect(rows).toHaveCount(2, { timeout: 45_000 });
      await expect(rows.first()).toContainText("demo: 許可していない宛先へ出ようとした");
      await expect(rows.first()).toContainText("evil.example（2）");
      await expect(page.locator('[data-testid="skill-watch-expert"]')).toHaveCount(0);
      await rows.first().locator("[data-skill-ack]").click();
      await expect.poll(() => acks.length).toBe(1);
      expect(acks[0]).toEqual({ key: "sk-1" });
      await page.locator("[data-skill-ack-all]").click();
      await expect.poll(() => acks.length).toBe(2);
      expect(acks[1]).toEqual({ key: null });
      await page.goto("/");
      await page.goto("/diagnostics#skills");
      const head = page.getByTestId("skill-watch").getByRole("heading");
      await expect(head).toBeInViewport({ timeout: 15_000 });
      // 上の欄の中身が後から届いて伸びても、この欄に合わせ直す（2026-12-26 Linux で、記録がたまると画面の外へ押し出された）
      await page.addStyleTag({ content: '[data-testid="load-history"] { min-height: 1600px }' });
      await page.waitForTimeout(400);
      await expect(head).toBeInViewport();
      // 自分で動かしたあとは、伸びても引き戻さない
      await page.mouse.move(width / 2, height / 2);
      await page.mouse.wheel(0, -20_000);
      await expect(head).not.toBeInViewport();
      await page.addStyleTag({ content: '[data-testid="load-history"] { min-height: 2000px !important }' });
      await page.waitForTimeout(400);
      await expect(head).not.toBeInViewport();
      await page.waitForTimeout(300);
      await page.screenshot({ path: `${process.env.E2E_SHOT_DIR || testInfo.outputDir}/skill-watch-${label}-${scheme}.png`, fullPage: true });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    });

    test(`skill kill switch: confirm then stop (${label}, ${scheme})`, async ({ page, context }, testInfo) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height });
      await presetExpert(page, false);
      await establishSession(page, context);
      let on = false;
      const posts: unknown[] = [];
      await page.route(/\/api\/v1\/skills$/, (r) => r.fulfill({ json: { items: [] } }));
      await page.route(/\/api\/v1\/skills\/watch$/, (r) => r.fulfill({ json: { ...summary, kill_switch: { on } } }));
      await page.route(/\/api\/v1\/skills\/kill-switch$/, (r) => { const body = r.request().postDataJSON(); posts.push(body); on = body.on; return r.fulfill({ json: { on } }); });
      await page.goto("/settings/features?tab=skills");
      await page.locator("[data-skill-kill-on]").click();
      await expect(page.getByRole("alertdialog")).toContainText("外から入れたスキルを全部止めますか");
      await page.getByRole("alertdialog").getByRole("button", { name: "全部止める", exact: true }).click();
      await expect.poll(() => posts.length).toBe(1);
      expect(posts[0]).toEqual({ on: true, confirm: true });
      await expect(page.locator("[data-skill-kill-off]")).toBeVisible();
      await page.screenshot({ path: `${process.env.E2E_SHOT_DIR || testInfo.outputDir}/skill-kill-${label}-${scheme}.png`, fullPage: true });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    });
  }
}
