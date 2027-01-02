import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Settings →「推論の機械」: 別の機械（Mac mini・ゲーム用 PC）の登録。普段は一覧と状態だけ、宛先・区分・枠はエキスパート。鍵は画面に出さない。
 *  根拠: 2026-12-03 利用者「Mac mini とゲーム用 PC を足して実質 2 台の API サーバにする」。応答の無い宛先（この機械の空きポート）で登録し、外れた状態の表示・削除までを見る。 */
// 「機械を追加」は、押すとすぐ Tailscale の相手を探す。試験が、本物の機械へ問い合わせないようにする（見本が要る試験は、あとから上書きする）
test.beforeEach(({ page }) => page.route("**/api/v1/inference-nodes/pair/discover", (r) => r.fulfill({ contentType: "application/json", body: JSON.stringify({ found: [], skipped: [], tailscale: "ok", tried: 0 }) })));

for (const width of [1280, 320]) {
  test(`Settings: 推論の機械（${width}px・エキスパートの切と入）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    await page.goto("/settings/nodes");
    await expect(page.getByTestId("node-local")).toBeVisible();
    await page.getByRole("button", { name: "機械を追加" }).click();
    await expect(page.getByTestId("node-pairing")).toBeVisible();                 // 普段は 6 桁でつなぐ画面（探す→選ぶ→6 桁→指紋）
    await expect(page.getByLabel("宛先（OpenAI 互換）")).toHaveCount(0);           // 手入力の欄はエキスパートの中
    await page.getByRole("switch", { name: "エキスパート" }).first().click();
    await expect(page.getByLabel("宛先（OpenAI 互換）")).toBeVisible();
    await page.getByRole("switch", { name: "エキスパート" }).first().click();
    await page.getByTestId("inference-nodes").getByRole("button", { name: "閉じる", exact: true }).click();
    await page.getByRole("button", { name: "機械を追加" }).click();
    await page.getByRole("switch", { name: "エキスパート" }).first().click();
    const secret = `node-key-${width}-zzzz`;
    await page.getByLabel("名前", { exact: true }).fill(`E2E-${width}`);
    await page.getByLabel("宛先（OpenAI 互換）").fill(`http://127.0.0.1:${59000 + (width % 100)}/v1`);
    await page.getByLabel("鍵（Bearer）").fill(secret);
    await page.getByRole("button", { name: "登録して確かめる" }).click();
    const row = page.locator("li", { hasText: `E2E-${width}` });
    await expect(row).toBeVisible();
    await page.getByRole("switch", { name: "エキスパート" }).first().click();     // 普段の画面へ戻す
    await expect(row.getByText("応答がありません").first()).toBeVisible();          // 外れている状態は切のままでも見える
    await expect(page.getByText(secret)).toHaveCount(0);             // 鍵は出ない
    await expect(row.getByText("http://127.0.0.1")).toHaveCount(0);   // 宛先はエキスパートの中
    await page.screenshot({ path: `test-results/settings-nodes-off-${width}.png`, fullPage: true });
    await page.getByRole("switch", { name: "エキスパート" }).first().click();
    await expect(row.getByText("http://127.0.0.1")).toBeVisible();
    await expect(row.getByText("外部扱い").first()).toBeVisible();
    await page.screenshot({ path: `test-results/settings-nodes-on-${width}.png`, fullPage: true });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await row.getByRole("button", { name: "削除" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "削除" }).click();
    await expect(row).toHaveCount(0);
  });
}

/** 推論の機械の Wake-on-LAN（2026-12-04 利用者「寝ている場合も想定して WoL などの機能を」）。
 *  応答の無い宛先で WoL つきに登録し、「応答がありません」の状態と「起こしてみる」ボタン・エキスパートの項目・登録時の検査を見る。
 *  本物のパケットを LAN へ送らないよう、「起こす」は押さない（送る処理は backend の試験が模擬で確かめている）。 */
for (const width of [1280, 320]) {
  test(`Settings: 推論の機械の Wake-on-LAN（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    await page.goto("/settings/nodes");
    await page.getByRole("switch", { name: "エキスパート" }).first().click();
    await page.getByRole("button", { name: "機械を追加" }).click();
    const name = `WoL-${width}`;
    await page.getByLabel("名前", { exact: true }).fill(name);
    await page.getByLabel("宛先（OpenAI 互換）").fill(`http://127.0.0.1:${58000 + (width % 100)}/v1`);
    await page.getByLabel("鍵（Bearer）").fill("k-wol");
    await page.getByLabel("起こし方").selectOption("wol");
    await page.getByLabel("MAC アドレス").fill("aa:bb:cc:dd:ee:ff");
    await page.getByLabel("送り先（broadcast）").fill("8.8.8.8");           // 外の宛先は断る
    await page.getByRole("button", { name: "登録して確かめる" }).click();
    await expect(page.getByText("外のネットワークへは送りません").first()).toBeVisible();
    await page.getByLabel("送り先（broadcast）").fill("192.168.1.255");
    await page.getByRole("checkbox", { name: "休んでいたら自動で起こす" }).click();
    await page.screenshot({ path: `test-results/settings-nodes-wol-form-${width}.png`, fullPage: true });
    await page.getByRole("button", { name: "登録して確かめる" }).click();
    const row = page.locator("li", { hasText: name });
    await expect(row.locator("[data-node-state]")).toHaveText("応答がありません");      // 休ませた記録が無いので「休んでいます」と言い切らない
    await expect(row.getByRole("button", { name: "起こしてみる" })).toBeVisible();
    await expect(row.locator("[data-testid^=wake-settings-]")).toBeVisible();
    await page.screenshot({ path: `test-results/settings-nodes-wol-${width}.png`, fullPage: true });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await row.getByRole("button", { name: "削除" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "削除" }).click();
    await expect(row).toHaveCount(0);
  });
}

/** 機械を選んで 6 桁だけでつなぐ（2026-12-19 利用者「機械を追加を押す → どの機械か選ぶ → ピンコード。必要な情報は全部自動で」）。
 *  押したらすぐ探す → 一覧（つなぐ窓が閉じている機械・登録済みの機械を含む）→ 窓が閉じている機械の案内と、開いたときの表示替え → 6 桁 → 指紋 → 完了の画面の自動の内容。
 *  API を page.route で差し替えた状態を実画面で見る（本物の機械へは何も送らない）。鍵は画面に出ない。1280px と 320px で横にはみ出さない。 */
for (const width of [1280, 320]) {
  test(`Settings: 機械を選んで 6 桁でつなぐ・自動の内容（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    const body = (o: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(o) });
    const game = { host: "100.64.0.5", label: "pc", name: "ゲーム PC", kind: "linux", profile: "steamos", version: "0.5.0", pairing_open: false, registered: false };
    let discovered = 0; let infoCalls = 0; let started = 0; let confirmed: unknown = null; let patched: unknown = null;
    await page.route("**/api/v1/inference-nodes/pair/discover", (r) => { discovered += 1; r.fulfill(body({
      found: [game, { ...game, host: "100.64.0.9", name: "Mac mini", kind: "mac", profile: "mac", pairing_open: true },
        { ...game, host: "100.64.0.7", name: "登録済みの PC", registered: true }], skipped: [], tailscale: "ok", tried: 3 })); });
    await page.route("**/api/v1/inference-nodes/pair/info", (r) => { infoCalls += 1; r.fulfill(body({ found: { ...game, pairing_open: infoCalls >= 2 } })); });
    await page.route("**/api/v1/inference-nodes/pair/start", (r) => { started += 1; r.fulfill(body({ pending_id: "p1", fingerprint: "AB:CD:EF:01:23:45:67:89", name: "ゲーム PC", kind: "linux", profile: "steamos", version: "0.5.0", expires_in: 600, network_reported: true })); });
    const node = { id: "game-pc", name: "ゲーム PC", base_url: "https://100.64.0.5:8791/v1", kind: "linux", trust: "external", on_demand: true, status: "up",
      power: { wake: "wol", mac_address: "aa:bb:cc:dd:ee:ff", broadcast: "192.168.1.255", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: false, idle_suspend_min: 20 },
      pair_auto: { fields: ["name", "base_url", "power.mac_address"], wake: "wol", wake_interface: "enp5s0", wake_reason: "", wake_reason_text: "", network_reported: true },
      models: [], slots: 0, has_key: true, enabled: true };
    await page.route("**/api/v1/inference-nodes/pair/confirm", (r) => { confirmed = r.request().postDataJSON(); r.fulfill(body(node)); });
    await page.route("**/api/v1/inference-nodes/game-pc", (r) => { patched = r.request().postDataJSON(); r.fulfill(body({ ...node, trust: "home_lan" })); });
    await page.goto("/settings/nodes");
    await page.getByRole("button", { name: "機械を追加" }).click();
    await expect(page.getByTestId("pair-found")).toBeVisible();                       // 押したらすぐ探して一覧が出る
    expect(discovered).toBeGreaterThanOrEqual(1);
    await expect(page.getByText("「つなぐ」を押して待っています")).toBeVisible();
    await expect(page.getByText("相手で「つなぐ」を押してください")).toBeVisible();
    await expect(page.getByRole("button", { name: /登録済みの PC/ })).toBeDisabled();
    await page.screenshot({ path: `test-results/settings-nodes-pair-list-${width}.png`, fullPage: true });
    await page.getByRole("button", { name: /ゲーム PC/ }).click();                    // 窓が閉じている機械
    await expect(page.getByTestId("pair-window-closed")).toContainText("相手の機械で「つなぐ」を押して");
    await page.screenshot({ path: `test-results/settings-nodes-pair-closed-${width}.png`, fullPage: true });
    await expect(page.getByTestId("pair-window-open")).toBeVisible({ timeout: 15000 });   // 数秒おきの読み直しで、開いたら表示が変わる
    await page.getByLabel("つなぐ番号").fill("123456");                              // 6 桁で自動で次へ
    await expect(page.getByTestId("pair-fingerprint")).toHaveText("AB:CD:EF:01:23:45:67:89");
    expect(started).toBe(1);
    await page.screenshot({ path: `test-results/settings-nodes-pair-fingerprint-${width}.png`, fullPage: true });
    await page.getByRole("button", { name: "相手の画面と同じ" }).click();
    await expect.poll(() => confirmed).toEqual({ pending_id: "p1", match: true });          // 押した直後は、要求がまだ届いていない
    const summary = page.getByTestId("pair-auto-summary");
    await expect(summary).toContainText("https://100.64.0.5:8791/v1");
    await expect(summary).toContainText("aa:bb:cc:dd:ee:ff");
    await expect(summary).toContainText("enp5s0");
    await expect(page.getByRole("checkbox", { name: "自分の機械" })).not.toBeChecked();   // 既定は切
    await page.getByRole("checkbox", { name: "自分の機械" }).click();
    await expect.poll(() => patched).toEqual({ trust: "home_lan", trust_ack: true });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/settings-nodes-pair-done-${width}.png`, fullPage: true });
  });
}

/** 古い代理（network を返さない）と Wi-Fi だけの機械: 完了の画面に理由を出す。 */
test("Settings: 電源の情報が無い・使えないときの理由（320px）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 320, height: 640 });
  await establishSession(page, context);
  await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
  const body = (o: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(o) });
  await page.route("**/api/v1/inference-nodes/pair/discover", (r) => r.fulfill(body({
    found: [{ host: "100.64.0.5", label: "pc", name: "ゲーム PC", kind: "linux", profile: "steamos", version: "0.4.1", pairing_open: true, registered: false }], skipped: [], tailscale: "ok", tried: 1 })));
  await page.route("**/api/v1/inference-nodes/pair/start", (r) => r.fulfill(body({ pending_id: "p2", fingerprint: "AB:CD:EF:01:23:45:67:89", name: "ゲーム PC", kind: "linux", profile: "steamos", version: "0.4.1", expires_in: 600, network_reported: false })));
  await page.route("**/api/v1/inference-nodes/pair/confirm", (r) => r.fulfill(body({
    id: "game-pc", name: "ゲーム PC", base_url: "https://100.64.0.5:8791/v1", kind: "linux", trust: "external", on_demand: true, status: "up",
    power: { wake: "none", mac_address: "", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: false, idle_suspend_min: 20 },
    pair_auto: { fields: ["name"], wake: "none", wake_interface: "", wake_reason: "network_not_reported", wake_reason_text: "この代理は電源の情報を送りません（代理を更新すると自動で入ります）", network_reported: false },
    models: [], slots: 0, has_key: true, enabled: true })));
  await page.goto("/settings/nodes");
  await page.getByRole("button", { name: "機械を追加" }).click();
  await page.getByRole("button", { name: /ゲーム PC/ }).click();
  await page.getByLabel("つなぐ番号").fill("123456");
  await page.getByRole("button", { name: "相手の画面と同じ" }).click();
  await expect(page.getByTestId("pair-no-network")).toContainText("代理を更新すると自動で入ります");
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  await page.screenshot({ path: "test-results/settings-nodes-pair-old-agent-320.png", fullPage: true });
});

/** 家のハブ（QnapHomeHub）の SwitchBot で起こす（2026-12-19 利用者「ゲーム用 PC は WoL では切った状態から起こせない」）。
 *  エキスパート: ハブをつなぐ（宛先と鍵・鍵は画面に出ない）→ 機械の起こし方で「家のハブ」を選び、機器を選んで保存。
 *  普段の画面: 6 桁でつないだ後の完了の画面に、推しの機器を初期値に「SwitchBot で起こす」の選択が出る（ハブが未接続なら案内だけ）。
 *  API は page.route の模擬（本物のハブ・SwitchBot へは何も送らない）。1280px と 320px で横にはみ出さない。 */
for (const width of [1280, 320]) {
  test(`Settings: 家のハブ（SwitchBot）で起こす（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    const body = (o: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(o) });
    const secret = "hh_SECRET0123456789abcdef";
    const devices = [
      { id: "SteamMachine", name: "SteamMachine", deviceType: "Bot", mode: "press", controlProfile: "pc-power", actions: ["power", "press"] },
      { id: "lamp", name: "照明", deviceType: "Plug", mode: "", controlProfile: "", actions: ["on", "off"] },
    ];
    let hub: unknown = { id: "home", connected: false, base_url: "", has_key: false, devices: [], checked_at: "" };
    let hubBody: unknown = null; let patched: unknown = null;
    const power = { wake: "none", mac_address: "", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: false, idle_suspend_min: 20, homehub_device: "", wake_order: "homehub_first" };
    let node: Record<string, unknown> = { id: "steam", name: "SteamMachine", base_url: "https://100.64.0.5:8791/v1", kind: "linux", trust: "external", effective_trust: "external",
      trust_reason: "", on_demand: true, status: "asleep", power, models: [], slots: 0, slots_total: 1, slots_busy: 0, has_key: true, enabled: true, secure_transport: true, latency_ms: null };
    const local = { id: "local", name: "この機械", kind: "linux", trust: "local", effective_trust: "local", status: "up", power, models: [], slots: 0, slots_total: 1, slots_busy: 0, has_key: false, enabled: true, base_url: "", on_demand: false, secure_transport: true, latency_ms: null };
    await page.route("**/api/v1/inference-nodes", (r) => r.request().method() === "GET"
      ? r.fulfill(body({ local, nodes: [node], settings: { chat_main_node: "" }, decisions: [], homehub: hub })) : r.fallback());
    await page.route("**/api/v1/inference-nodes/homehub", (r) => { hubBody = r.request().postDataJSON();
      hub = { id: "home", connected: true, base_url: "http://192.168.68.57:8787", has_key: true, devices, checked_at: "2026-12-19T22:00:00" }; r.fulfill(body(hub)); });
    await page.route("**/api/v1/inference-nodes/steam", (r) => { patched = r.request().postDataJSON(); node = { ...node, power: { ...power, ...(patched as { power: object }).power } }; r.fulfill(body(node)); });
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "1"));
    await page.goto("/settings/nodes");
    const card = page.getByTestId("homehub-card");
    await expect(card).toBeVisible();
    await expect(card).toContainText("つなぐと、機械の起こし方に");
    await page.getByLabel("ハブの宛先").fill("http://192.168.68.57:8787");
    await page.getByLabel("ハブの鍵（hh_…）").fill(secret);
    await page.screenshot({ path: `test-results/settings-nodes-hub-form-${width}.png`, fullPage: true });
    await page.getByRole("button", { name: "つないで確かめる" }).click();
    await expect(page.getByTestId("homehub-status")).toContainText("SteamMachine");
    expect(hubBody).toEqual({ base_url: "http://192.168.68.57:8787", api_key: secret });
    await expect(page.getByText(secret)).toHaveCount(0);                              // 鍵は画面に残らない
    await expect(page.getByTestId("homehub-status")).not.toContainText("照明");        // 電源を押せない機器は選択に出さない
    const row = page.locator("li", { hasText: "SteamMachine" }).first();
    await row.getByLabel("起こし方").selectOption("homehub");
    await row.getByLabel("ハブの機器").selectOption("SteamMachine");
    await expect(row.getByRole("option", { name: "照明" })).toHaveCount(0);
    await page.screenshot({ path: `test-results/settings-nodes-hub-wake-${width}.png`, fullPage: true });
    await row.getByRole("button", { name: "電源の設定を保存" }).click();
    await expect.poll(() => patched).toMatchObject({ power: { wake: "homehub", homehub_device: "SteamMachine" } });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test(`Settings: 機械が知らせてきた MAC と送り先を自動で入れる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "1"));
    const body = (o: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(o) });
    const power = { wake: "none", mac_address: "", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: false, idle_suspend_min: 20 };
    const common = { kind: "linux", trust: "home_lan", effective_trust: "home_lan", status: "up", models: [], slots: 0, slots_total: 1, slots_busy: 0, has_key: true, enabled: true, on_demand: false, secure_transport: true, latency_ms: 5 };
    const seen = { interface: "eth0", mac: "aa:bb:cc:dd:ee:01", broadcast: "192.168.1.255", sure: true, reason: "", reason_text: "", auto: true };
    const nodes = [
      { ...common, id: "fresh", name: "新しい PC", base_url: "https://100.64.0.5:8791/v1", power, wake_seen: seen },
      { ...common, id: "typed", name: "手で入れた PC", base_url: "https://100.64.0.6:8791/v1", power: { ...power, wake: "wol", mac_address: "aa:bb:cc:dd:ee:99", broadcast: "192.168.1.255" },
        wake_seen: { ...seen, auto: false, reason: "wakeup_disabled", reason_text: "この機械の Wake-on-LAN が無効のため起こせません" } }];
    await page.route("**/api/v1/inference-nodes", (r) => r.fulfill(body({ local: { ...common, id: "local", name: "この機械", trust: "local", effective_trust: "local", power, base_url: "" }, nodes, settings: { chat_main_node: "" }, decisions: [] })));
    const patched: Record<string, unknown> = {};
    await page.route(/inference-nodes\/(fresh|typed)$/, (r) => { patched[r.request().url().split("/").pop()!] = r.request().postDataJSON(); return r.fulfill(body(nodes[0])); });
    await page.goto("/settings/nodes");
    const fresh = page.getByTestId("wake-settings-fresh");
    if (!(await fresh.isVisible())) for (const more of await page.getByText("詳細", { exact: true }).all()) await more.click();
    await fresh.getByLabel("起こし方").selectOption("wol");
    await expect(fresh.getByLabel("MAC アドレス")).toHaveValue(seen.mac);               // 選ぶだけで入る
    await expect(fresh.getByLabel("送り先（broadcast）")).toHaveValue(seen.broadcast);
    await expect(fresh.getByTestId("wake-seen")).toContainText("機械が知らせてきた値です（eth0）。変わったら自動で直します。");
    await fresh.getByLabel("ポート").fill("7");
    nodes[0] = { ...nodes[0], power: { ...power, wake_timeout_s: 200 } };                // 打っている途中に、読み直しで別の欄が変わった
    await page.waitForResponse((r) => r.url().endsWith("/api/v1/inference-nodes"), { timeout: 40_000 });
    await expect(fresh.getByLabel("起きるまで待つ上限（秒）")).toHaveValue("200");
    await expect(fresh.getByLabel("ポート")).toHaveValue("7");
    await fresh.getByRole("button", { name: "電源の設定を保存" }).click();
    await expect.poll(() => patched.fresh).toEqual({ power: { wake: "wol", mac_address: seen.mac, broadcast: seen.broadcast, wake_port: 7 } });       // 変えた欄だけを送る
    const typed = page.getByTestId("wake-settings-typed");
    await expect(typed.getByLabel("MAC アドレス")).toHaveValue("aa:bb:cc:dd:ee:99");      // 人が打った値は変えない
    await expect(typed.getByTestId("wake-seen")).toContainText("無効のため起こせません");
    await page.screenshot({ path: `test-results/settings-nodes-wake-seen-${width}.png`, fullPage: true });
    await typed.getByRole("button", { name: "この値を使う" }).click();
    await expect(typed.getByLabel("MAC アドレス")).toHaveValue(seen.mac);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });

  test(`Settings: つないだ後に SwitchBot で起こす（${width}px・普段の画面）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    const body = (o: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(o) });
    const power = { wake: "none", mac_address: "", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: false, idle_suspend_min: 20 };
    const devices = [{ id: "lamp", name: "照明", deviceType: "Plug", mode: "", controlProfile: "", actions: ["on", "off"] },
      { id: "SteamMachine", name: "SteamMachine", deviceType: "Bot", mode: "press", controlProfile: "pc-power", actions: ["power", "press"] }];
    for (const connected of [false, true]) {
      await page.unroute("**/api/v1/inference-nodes").catch(() => undefined);
      const local = { id: "local", name: "この機械", kind: "linux", trust: "local", effective_trust: "local", status: "up", power, models: [], slots: 0, slots_total: 1, slots_busy: 0, has_key: false, enabled: true, base_url: "", on_demand: false, secure_transport: true, latency_ms: null };
      const hub = { id: "home", connected, base_url: connected ? "http://192.168.68.57:8787" : "", has_key: connected, devices: connected ? devices : [], checked_at: "" };
      await page.route("**/api/v1/inference-nodes", (r) => r.fulfill(body({ local, nodes: [], settings: { chat_main_node: "" }, decisions: [], homehub: hub })));
      await page.route("**/api/v1/inference-nodes/pair/discover", (r) => r.fulfill(body({
        found: [{ host: "100.64.0.5", label: "pc", name: "SteamMachine", kind: "linux", profile: "steamos", version: "0.5.0", pairing_open: true, registered: false }], skipped: [], tailscale: "ok", tried: 1 })));
      await page.route("**/api/v1/inference-nodes/pair/start", (r) => r.fulfill(body({ pending_id: "p1", fingerprint: "AB:CD:EF:01:23:45:67:89", name: "SteamMachine", kind: "linux", profile: "steamos", version: "0.5.0", expires_in: 600, network_reported: true })));
      const node = { id: "steam", name: "SteamMachine", base_url: "https://100.64.0.5:8791/v1", kind: "linux", trust: "external", on_demand: true, status: "up", power, pair_auto: { fields: ["name"], wake: "none", wake_interface: "", wake_reason: "no_interface", wake_reason_text: "Wi-Fi だけの機械です", network_reported: true },
        models: [], slots: 0, has_key: true, enabled: true, homehub_suggest: connected ? "SteamMachine" : "" };
      await page.route("**/api/v1/inference-nodes/pair/confirm", (r) => r.fulfill(body(node)));
      let patched: unknown = null;
      await page.route("**/api/v1/inference-nodes/steam", (r) => { patched = r.request().postDataJSON(); r.fulfill(body({ ...node, power: { ...power, wake: "homehub", homehub_device: "SteamMachine" } })); });
      await page.goto("/settings/nodes");
      await page.getByRole("button", { name: "機械を追加" }).click();
      await page.getByRole("button", { name: /SteamMachine/ }).click();
      await page.getByLabel("つなぐ番号").fill("123456");
      await page.getByRole("button", { name: "相手の画面と同じ" }).click();
      if (!connected) {
        await expect(page.getByTestId("pair-hub-hint")).toContainText("家のハブをつなぐと、電源を切った状態からも起こせます");
        await page.screenshot({ path: `test-results/settings-nodes-pair-hub-hint-${width}.png`, fullPage: true });
      } else {
        const select = page.getByLabel("SwitchBot で起こす（電源を切った状態からも起こせます）");
        await expect(select).toHaveValue("SteamMachine");                                // 推しの機器が初期値
        await expect(select.locator("option", { hasText: "照明" })).toHaveCount(0);
        await page.screenshot({ path: `test-results/settings-nodes-pair-hub-select-${width}.png`, fullPage: true });
        await page.getByRole("button", { name: "SwitchBot で起こす", exact: true }).click();
        await expect.poll(() => patched).toEqual({ power: { wake: "homehub", homehub_device: "SteamMachine" } });
        await expect(page.getByTestId("pair-hub-set")).toBeVisible();
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        expect(overflow).toBeLessThanOrEqual(0);
      }
    }
  });
}
