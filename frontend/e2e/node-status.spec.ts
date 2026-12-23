import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

/** 推論の機械（別のノード）の GPU・VRAM・空き・読み込み済みモデルの表示（2026-12-05 ノードの自己紹介と状態の口）。
 *
 *  目的: 司令塔の画面が、ノードの /node（フルの AONEXIS）・/status（node-agent）から取った GPU 名・VRAM の使用/総量/空き・使用率・温度と
 *        読み込み済みのモデルを、普段の画面（エキスパートでなくても）の各ノードの行に出すこと。計測が無いノードは行を出さないこと。
 *        PC 幅と 320px で横にはみ出さないこと。
 *  評価: API（/inference-nodes）を差し替えた状態を実画面で見る。NODE_SHOT_DIR があれば写しを残す。
 *  対象: route:/settings/nodes, file:frontend/src/features/settings/InferenceNodesSettings.tsx
 *  根拠: docs/implementation-status.md「ノードの自己紹介と状態の口」。外部へは何も取りに行かない。 */

const shotDir = process.env.NODE_SHOT_DIR ?? "";
const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const power = { wake: "none", mac_address: "", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: false, idle_suspend_min: 20 };
const base = { kind: "linux", trust: "home_lan", effective_trust: "home_lan", trust_reason: "", base_url: "https://pc.tailnet:8765/api/v1/llm/v1", has_key: true, secure_transport: true,
  slots: 0, on_demand: false, enabled: true, latency_ms: 12, power };
const state = {
  local: { ...base, id: "local", name: "この機械", models: ["a"], slots_total: 1, slots_busy: 0, status: "up" },
  nodes: [
    { ...base, id: "gpu", name: "推論 PC（R9700）", models: ["chat-a", "embed-a"], slots_total: 4, slots_busy: 1, status: "up",
      gpu: { vendor: "amd", name: "AMD Radeon AI PRO R9700", busy_percent: 37, vram_used_mb: 10240, vram_total_mb: 32768, vram_free_mb: 22528, temperature_c: 61 },
      loaded: ["chat-a", "embed-a"], info: { name: "pc", os: "linux 7.0", version: "8a441ab1", roles: ["chat", "embedding"] },
      model_info: [{ id: "chat-a", kind: "chat", loaded: true, context_length: 32768 }, { id: "embed-a", kind: "embedding", loaded: true, embedding_dim: 1024 }] },
    { ...base, id: "old", name: "計測なしの機械", models: ["m"], slots_total: 1, slots_busy: 0, status: "up", gpu: null, loaded: null },
  ],
  settings: { chat_main_node: "local" }, decisions: [],
};

for (const [label, width] of [["pc", 1280], ["320", 320]] as const) {
  test(`推論の機械: GPU・VRAM・空き・読み込み済みが行に出る（${label}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await presetExpert(page, false);
    await establishSession(page, context);
    await page.route("**/api/v1/inference-nodes", (route) => (route.request().method() === "GET" ? route.fulfill({ json: state }) : route.fallback()));
    await page.goto("/settings/nodes");
    await expect(page.getByTestId("node-old")).toBeVisible();
    const row = page.getByTestId("node-gpu-line");
    await expect(row).toHaveCount(1);                     // 計測なしの機械・この機械には出さない
    await expect(row).toContainText("AMD Radeon AI PRO R9700");
    await expect(row).toContainText("VRAM 10.0/32.0 GB（空き 22.0 GB）");
    await expect(row).toContainText("使用率 37%");
    await expect(row).toContainText("61℃");
    await expect(row).toContainText("読み込み済み: chat-a, embed-a");
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    if (shotDir) { mkdirSync(shotDir, { recursive: true }); await page.screenshot({ path: `${shotDir}/node-status-${label}.png`, fullPage: true }); }
  });
}
