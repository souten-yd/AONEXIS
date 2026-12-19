import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Settings →「推論の機械」: 別の機械（Mac mini・ゲーム用 PC）の登録。普段は一覧と状態だけ、宛先・区分・枠はエキスパート。鍵は画面に出さない。
 *  根拠: 2026-12-03 利用者「Mac mini とゲーム用 PC を足して実質 2 台の API サーバにする」。応答の無い宛先（この機械の空きポート）で登録し、外れた状態の表示・削除までを見る。 */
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
    await page.getByLabel("名前").fill(`E2E-${width}`);
    await page.getByLabel("宛先（OpenAI 互換）").fill(`http://127.0.0.1:${59000 + (width % 100)}/v1`);
    await page.getByLabel("鍵（Bearer）").fill(secret);
    await page.getByRole("button", { name: "登録して確かめる" }).click();
    const row = page.locator("li", { hasText: `E2E-${width}` });
    await expect(row).toBeVisible();
    await page.getByRole("switch", { name: "エキスパート" }).first().click();     // 普段の画面へ戻す
    await expect(row.getByText("応答なし")).toBeVisible();          // 外れている状態は切のままでも見える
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
 *  応答の無い宛先で WoL つきに登録し、「寝ています」の状態と「起こす」ボタン・エキスパートの項目・登録時の検査を見る。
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
    await page.getByLabel("名前").fill(name);
    await page.getByLabel("宛先（OpenAI 互換）").fill(`http://127.0.0.1:${58000 + (width % 100)}/v1`);
    await page.getByLabel("鍵（Bearer）").fill("k-wol");
    await page.getByRole("checkbox", { name: "Wake-on-LAN" }).click();
    await page.getByLabel("MAC アドレス").fill("aa:bb:cc:dd:ee:ff");
    await page.getByLabel("送り先（broadcast）").fill("8.8.8.8");           // 外の宛先は断る
    await page.getByRole("button", { name: "登録して確かめる" }).click();
    await expect(page.getByText("外のネットワークへは送りません").first()).toBeVisible();
    await page.getByLabel("送り先（broadcast）").fill("192.168.1.255");
    await page.getByRole("checkbox", { name: "寝ていたら自動で起こす" }).click();
    await page.screenshot({ path: `test-results/settings-nodes-wol-form-${width}.png`, fullPage: true });
    await page.getByRole("button", { name: "登録して確かめる" }).click();
    const row = page.locator("li", { hasText: name });
    await expect(row.getByText("寝ています")).toBeVisible();
    await expect(row.getByRole("button", { name: "起こす" })).toBeVisible();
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
    expect(confirmed).toEqual({ pending_id: "p1", match: true });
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
