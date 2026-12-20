import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

/** 目的: Settings →「推論の機械」で、ノードのモデルの保存と取得（推論 PC の共有から取る）を画面から扱えること。
 *        (a) 普段は取得中の 1 行だけ (b) エキスパートで保存モデル・上限・固定・自動で消す・共有から選んで取る・取得の進み
 *        (c) 固定の切り替えと取得の依頼が代理への正しい POST になる。1280px と 320px で横にはみ出さない。
 *  評価: API を page.route で差し替えた状態を実画面で見る（本物の機械・共有へは何も送らない）。
 *  対象: route:/settings/nodes, file:frontend/src/features/settings/NodeCache.tsx
 *  根拠: 2026-12-20 利用者「モデルはサーバー立てて貸出を行い、容量が一定以内であれば保存しておくなどの設定もできるように」「推論 PC の LLM フォルダを共有し、読み取りのみ」 */
const power = { wake: "wol", mac_address: "aa:bb:cc:dd:ee:ff", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: true, idle_suspend_min: 20 };
const base = { kind: "linux", trust: "home_lan", effective_trust: "home_lan", trust_reason: "", base_url: "https://pc.tailnet:8765/api/v1/llm/v1", has_key: true, secure_transport: true,
  slots: 0, slots_total: 2, slots_busy: 0, on_demand: true, enabled: true, latency_ms: 12, models: ["m"], power };
const state = {
  local: { ...base, id: "local", name: "この機械", status: "up" },
  nodes: [{ ...base, id: "game", name: "ゲーム用 PC", status: "up", auto_fetch: false,
    fetch: { queued: 1, running: true, state: "running", target: "m/big-Q4.gguf", bytes_done: 2_500_000_000, bytes_total: 10_000_000_000, paused_reason: null },
    remote: { paired: true, reason: "", agent: true, agent_version: "0.7.0", alerts: 0, can_manage: true } }],
  settings: { chat_main_node: "" }, decisions: [],
};
const cache = {
  settings: { share_url: "http://192.168.68.10:8789", max_gb: 0, reserve_gb: 30, auto_evict: true, fetch_while_gaming: false, gaming_limit_mbps: 8, limit_mbps: 0 },
  limit_bytes: 200_000_000_000, limit_source: "auto", managed_bytes: 40_000_000_000, disk: { free_bytes: 300_000_000_000, total_bytes: 500_000_000_000 },
  items: [
    { id: "a-Q4.gguf", name: "a-Q4", size: 20_000_000_000, origin: "share", pinned: false, last_used_at: 1797000000, loaded: false, verified: true, files: 1, source: "r/a" },
    { id: "b.gguf", name: "b", size: 20_000_000_000, origin: "share", pinned: true, last_used_at: null, loaded: true, verified: false, files: 1, source: "r/b" },
    { id: "hand.gguf", name: "hand", size: 1_000_000_000, origin: "manual", pinned: true, last_used_at: null, loaded: false, verified: null, files: 1, source: "" },
  ],
  queue: [{ id: "q1", root: "r", paths: ["m/big-Q4.gguf"] }], job: { state: "running", bytes_done: 2_500_000_000, bytes_total: 10_000_000_000, target: "m/big-Q4.gguf", message: "取得中" },
  history: [], expected_share_url: "http://192.168.68.10:8789", problems: [], auto_fetch: false, can_manage: true,
};
const remote = { share_url: cache.settings.share_url, units: [{ kind: "gguf", root: "r", model: "m", label: "big-Q4", size: 10_000_000_000, paths: ["m/big-Q4.gguf"], files: 1 },
  { kind: "folder", root: "strata", model: "q", label: "qwen4-35b-a3b", size: 52_000_000_000, dir: "qwen4-35b-a3b", files: 30 }] };

for (const width of [1280, 320]) {
  test.describe(`ノードのモデルの保存と取得（${width}px）`, () => {
    test.beforeEach(async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
      await establishSession(page, context);
      await page.route("**/api/v1/inference-nodes", (r) => (r.request().method() === "GET" ? r.fulfill({ json: state }) : r.fallback()));
      await page.route("**/api/v1/inference-nodes/game/agent/cache", (r) => r.fulfill({ json: cache }));
      await page.route("**/api/v1/inference-nodes/game/agent/cache/remote", (r) => r.fulfill({ json: remote }));
    });

    test("普段は取得中の 1 行だけ", async ({ page }) => {
      await presetExpert(page, false);
      await page.goto("/settings/nodes");
      await expect(page.getByTestId("node-fetch-line")).toContainText("25%");
      await expect(page.getByTestId("node-cache-game")).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    });

    test("エキスパート: 保存モデル・固定・共有から取る", async ({ page }) => {
      await presetExpert(page, true);
      const posts: { path: string; body: Record<string, unknown> }[] = [];
      await page.route("**/api/v1/inference-nodes/game/agent/cache/*", async (r) => {
        if (r.request().method() === "POST") { posts.push({ path: new URL(r.request().url()).pathname, body: r.request().postDataJSON() }); await r.fulfill({ json: { ok: true } }); }
        else await r.fallback();
      });
      await page.goto("/settings/nodes");
      await page.getByTestId("remote-expert-game").getByRole("button", { name: /モデルの保存と取得/ }).click();
      const panel = page.getByTestId("node-cache-game");
      await expect(panel).toContainText("上限 200 GB（自動）");
      await expect(panel).toContainText("a-Q4");
      await expect(panel).toContainText("手で置いた");
      await expect(panel).toContainText("照合なし");
      await expect(page.getByTestId("cache-progress")).toContainText("25%");
      await panel.getByRole("button", { name: "固定する" }).click();
      await expect.poll(() => posts.length).toBe(1);
      expect(posts[0].body).toMatchObject({ id: "a-Q4.gguf", pinned: true });
      await panel.getByRole("button", { name: "共有から選ぶ" }).click();
      await expect(page.getByTestId("cache-remote-units")).toContainText("qwen4-35b-a3b");
      await page.getByTestId("cache-remote-units").getByRole("button", { name: "取る" }).first().click();
      await expect.poll(() => posts.length).toBe(2);
      expect(posts[1].body).toMatchObject({ root: "r", paths: ["m/big-Q4.gguf"] });
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      await page.screenshot({ path: process.env.NODE_CACHE_SHOT ? `${process.env.NODE_CACHE_SHOT}-${width}.png` : undefined, fullPage: true });
    });
  });
}
