import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

/** 目的: Settings →「推論の機械」で、ペア済みの代理（node-agent）のノードを画面から操作できること。
 *        (a) 版と状態の印 (b) その他メニューの再起動は確認の後 POST /power {action:"reboot"} (c) 409 gaming は強行の確認から force:true で再送
 *        (d) エキスパートで診断の要約・使っていないときの動き（そのまま・眠らせる・電源を切る） (e) ペア済みでないノードには操作が出ない。1280px と 320px で横にはみ出さない。
 *  評価: API を page.route で差し替えた状態を実画面で見る（本物の機械へは何も送らない）。
 *  対象: route:/settings/nodes, file:frontend/src/features/settings/NodeRemote.tsx
 *  根拠: 2026-12-19 利用者の依頼（ゲーム用 PC をメインサーバーの画面から操作したい） */
const power = { wake: "wol", mac_address: "aa:bb:cc:dd:ee:ff", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: true, idle_suspend_min: 20 };
const base = { kind: "linux", trust: "home_lan", effective_trust: "home_lan", trust_reason: "", base_url: "https://pc.tailnet:8765/api/v1/llm/v1", has_key: true, secure_transport: true,
  slots: 0, slots_total: 2, slots_busy: 0, on_demand: true, enabled: true, latency_ms: 12, models: ["m"], power };
const state = {
  local: { ...base, id: "local", name: "この機械", status: "up" },
  nodes: [
    { ...base, id: "game", name: "ゲーム用 PC", status: "up", remote: { paired: true, reason: "", agent: true, agent_version: "0.5.1", alerts: 1, role: "primary" } },
    { ...base, id: "plain", name: "未ペアの機械", status: "up", remote: { paired: false, reason: "ペアしていません", agent: true, agent_version: "0.1.0", alerts: 0 } },
  ],
  settings: { chat_main_node: "" }, decisions: [],
};
const diag = { diag: { version: "0.5.1", current: "0.5.1", lkg: "0.5.0", bad_versions: ["0.4.9"], restarts: { starts_24h: 3, crashes_24h: 1 },
  child: { state: "running", loaded: ["chat-a"] }, gpu: { vendor: "amd", busy_percent: 10, vram_used_mb: 2048, vram_total_mb: 32768, temp_c: 55 },
  disk: [{ path: "/", free_gb: 200, total_gb: 500 }], memory: { available_mb: 8192, total_mb: 32768, core_rss_kb: 51200 },
  clock: { time: 1797660000, ntp_synced: true }, gaming: true, reason: "gaming", game: { app_id: "1245620", name: "ELDEN RING", source: "reaper" }, warnings: ["ディスクが少なめ"], errors: { recent: [] } }, alerts: [{ at: "x", kind: "k", text: "再起動が続いています" }] };

for (const width of [1280, 320]) {
  test.describe(`推論の機械の代理の操作（${width}px）`, () => {
    test.beforeEach(async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
      await establishSession(page, context);
      await page.route("**/api/v1/inference-nodes", (r) => (r.request().method() === "GET" ? r.fulfill({ json: state }) : r.fallback()));
      await page.route("**/api/v1/inference-nodes/game/agent/diag", (r) => r.fulfill({ json: diag }));
      await page.route("**/api/v1/inference-nodes/game/agent/logs**", (r) => r.fulfill({ json: { source: "agent", lines: ["line-1"] } }));
      await page.route("**/api/v1/inference-nodes/game/agent/models", (r) => r.fulfill({ json: { models: [], disk: { free_gb: 1, total_gb: 2 } } }));
    });

    test("印・電源メニュー・強行・未ペア", async ({ page }) => {
      await presetExpert(page, false);
      const posts: Record<string, unknown>[] = [];
      let first = true;
      await page.route("**/api/v1/inference-nodes/game/power", async (r) => {
        posts.push(r.request().postDataJSON());
        if (first) { first = false; await r.fulfill({ status: 409, headers: { "X-Node-Op-Code": "gaming" }, json: { detail: "ゲーム中です" } }); }
        else await r.fulfill({ status: 202, json: { accepted: true } });
      });
      await page.goto("/settings/nodes");
      const row = page.getByTestId("node-game");
      await expect(row.getByText("代理 0.5.1")).toBeVisible();                 // (a)
      await expect(row.getByText("要対応 1")).toBeVisible();
      await expect(row.getByText("使える")).toBeVisible();
      await expect(page.getByTestId("remote-role-game")).toHaveText("この AONEXIS が司令塔");      // 相手の機械の役割に読めない書き方（2027-01-01 利用者）
      for (const w of [width, 390]) {                                          // 札が「使え／る」と途中で折れない（11px の 1 行に収まる高さ）
        await page.setViewportSize({ width: w, height: 800 });
        expect((await row.getByText("使える").boundingBox())!.height).toBeLessThan(28);
      }
      await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
      await expect(page.getByTestId("remote-expert-game")).toHaveCount(0);    // 診断はエキスパートの中
      const plain = page.getByTestId("node-plain");                           // (e)
      await expect(plain.getByRole("button", { name: /その他の操作/ })).toHaveCount(0);
      await expect(plain.getByText("代理 0.1.0")).toHaveCount(0);
      await row.getByRole("button", { name: /その他の操作/ }).click();        // (b)
      await page.getByRole("menuitem", { name: "再起動" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "再起動する" }).click();
      await expect(page.getByRole("alertdialog", { name: "ゲーム中です。強行しますか" })).toBeVisible();   // (c)
      await page.getByRole("alertdialog").getByRole("button", { name: "強行する" }).click();
      await expect.poll(() => posts.length).toBe(2);
      expect(posts[0]).toMatchObject({ action: "reboot" });
      expect(posts[1]).toMatchObject({ action: "reboot", force: true });
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    });

    test("電源の節には、どこで眠らせるか・使えない機械はその理由が 1 行で出る", async ({ page }) => {
      await presetExpert(page, true);
      const reasons = { ...state, nodes: [...state.nodes, { ...base, id: "other", name: "人の機械", status: "up", remote: { paired: true, reason: "", agent: true, agent_version: "0.5.1", alerts: 0, can_manage: false, manage_reason: "ほかの司令塔が管理しています" } },
        { ...base, id: "quiet", name: "静かな機械", status: "up", remote: { paired: true, reason: "", agent: false, agent_version: "", alerts: 0 } }] };
      await page.route("**/api/v1/inference-nodes", (r) => (r.request().method() === "GET" ? r.fulfill({ json: reasons }) : r.fallback()));
      await page.goto("/settings/nodes");
      await expect(page.getByTestId("power-limit-game")).toContainText("ゲーム用 PC の名前の横の「⋯」にあります");
      await expect(page.getByTestId("power-limit-plain")).toContainText("6 桁の番号でつないだ機械だけの操作です");
      await expect(page.getByTestId("power-limit-other")).toContainText("ほかの司令塔が管理しています");
      await expect(page.getByTestId("power-limit-quiet")).toContainText("静かな機械 の代理（node-agent）が応答していません");
      await expect(page.getByLabel("チャットの主の機械")).toHaveCount(0);      // 会話の機械を決める所は「仕事の配り方」だけ
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      await page.screenshot({ path: `test-results/node-power-${width}.png`, fullPage: true });
    });

    test("使っていないときの動きを選んで保存・待っている理由", async ({ page }) => {
      await presetExpert(page, true);
      const waiting = { ...state, nodes: state.nodes.map((n) => (n.id === "game" ? { ...n, remote: { ...n.remote, idle_wait: ["実行中の Job 1 件"], reports_use: true, rest: { count: 4, limit: 12, wait_min: 120, left_min: 95, reason: "この 24 時間に 4 回止めたので、待つ時間を 120 分に延ばしています" } } } : n)) };
      await page.route("**/api/v1/inference-nodes", (r) => (r.request().method() === "GET" ? r.fulfill({ json: waiting }) : r.fallback()));
      let saved: { power?: Record<string, unknown> } = {};
      await page.route("**/api/v1/inference-nodes/game", async (r) => { saved = r.request().postDataJSON(); await r.fulfill({ json: waiting.nodes[0] }); });
      await page.goto("/settings/nodes");
      const box = page.getByTestId("wake-settings-game");
      await expect(box.getByLabel("使っていないとき")).toHaveValue("suspend");                    // 前の版の設定（can_suspend だけ）も読める
      await expect(page.getByTestId("idle-wait-game")).toContainText("実行中の Job 1 件");
      await expect(page.getByTestId("rest-game")).toContainText("4 / 12 回");                      // 止めた回数と、延ばした待ち（機械を傷めないため）
      await expect(page.getByTestId("rest-game")).toContainText("あと約 95 分");
      await expect(page.getByTestId("rest-game")).toContainText("120 分に延ばしています");
      await expect(page.getByTestId("wake-settings-plain").getByLabel("使っていないとき")).toHaveCount(0);   // 電源を操作できない機械には出さない
      await box.getByLabel("使っていないとき").selectOption({ label: "電源を切る" });
      await expect(box).toContainText("BIOS の設定も要ります");
      await box.getByLabel("止めるまでの時間（分）").fill("");                                     // 空のまま離れると既定へ戻る（1 分で切れる設定にしない）
      await box.getByLabel("止めるまでの時間（分）").blur();
      await expect(box.getByLabel("止めるまでの時間（分）")).toHaveValue("30");
      await box.getByLabel("止めるまでの時間（分）").fill("45");
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      await box.screenshot({ path: `test-results/node-idle-${width}.png` });
      await box.getByRole("button", { name: "電源の設定を保存" }).click();
      await expect.poll(() => saved.power).toMatchObject({ idle_action: "poweroff", can_suspend: true, idle_suspend_min: 45 });
    });

    test("使用中かを知らせてこない機械では、電源を切る方を選べない・代理の無い機械には欄を出さない", async ({ page }) => {
      await presetExpert(page, true);
      const bare = { ...state, nodes: state.nodes.map((n) => (n.id === "plain" ? { ...n, power: { ...power, can_suspend: false }, remote: { ...n.remote, paired: true, reason: "", agent: false } } : n)) };
      await page.route("**/api/v1/inference-nodes", (r) => (r.request().method() === "GET" ? r.fulfill({ json: bare }) : r.fallback()));
      await page.goto("/settings/nodes");
      const box = page.getByTestId("wake-settings-game");
      await expect(box.getByRole("option", { name: "電源を切る" })).toBeDisabled();
      await expect(box).toContainText("電源を切る方は選べません");
      await expect(page.getByTestId("wake-settings-plain")).toBeVisible();
      await expect(page.getByTestId("wake-settings-plain").getByLabel("使っていないとき")).toHaveCount(0);
    });

    test("エキスパートで診断の要約・未ペアは理由", async ({ page }) => {
      await presetExpert(page, true);
      await page.goto("/settings/nodes");
      await expect(page.getByTestId("remote-unpaired-plain")).toContainText("ペアしていません");   // (e)
      await page.getByTestId("remote-expert-game").getByRole("button", { name: /診断/ }).click();   // (d)
      const d = page.getByTestId("diag-game");
      await expect(d).toContainText("0.5.0");
      await expect(d).toContainText("0.4.9");
      await expect(d).toContainText("再起動 3 回・異常終了 1 回");
      await expect(d).toContainText("ディスクが少なめ");
      await expect(d).toContainText("ELDEN RING");
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    });
  });
}
