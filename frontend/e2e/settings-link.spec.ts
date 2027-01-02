import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** AONEXIS どうしを 6 桁でつなぐ（docs/connect-machines.md）。
 *  根拠: 2026-12-28 利用者「2 台を結ぶ最初の一歩を、つなぐを押す → 出た 6 桁を入れる、だけにしたい」。同日「推論 PC の開発に、Mac の推論の力を当てたい」＝ 1 回で両方向。
 *  つながせる側は本物の口で確かめ（つなぐ相手の役はこの試験が務める）、つなぐ側は宛先が要るので page.route の見本で画面を見る。 */
const HOST = { "X-Requested-With": "ControlDeck" };
const WIDTHS = [1280, 390, 320];

for (const width of WIDTHS) {
  test(`Settings: ほかの AONEXIS につながせる（${width}px）`, async ({ page, context, request }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 900 : 800 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    const card = page.getByTestId("link-offer");
    const code = card.getByTestId("link-code");
    const info = async () => (await request.get("/api/v1/link/info", { headers: HOST })).json();
    const pair = (value: string, back = false) => request.post("/api/v1/link/pair", { data: { code: value, name: `司令塔${width}`, instance_id: crypto.randomUUID(), back }, headers: HOST });
    const shot = (name: string) => card.screenshot({ path: `test-results/link-offer-${name}-${width}.png` });
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await page.goto("/settings/nodes");
    await expect(card.getByTestId("link-things")).toHaveText(/^使わせる物: モデル・.*Nexarch のチーム・コマンドの実行・ファイル・プロジェクト・会話・電源$/);   // 既定は、端末のほか全部
    await expect(card.getByTestId("link-strong")).toContainText("ファイルを読む・書く・消す、プロジェクトのプログラムを動かす、GitHub へ出すことができます");   // 強い許可は、押す前に中身を見せる
    const shell = card.getByRole("checkbox", { name: "この機械の端末と CLI も、相手の画面から使わせる" });
    await expect(shell).not.toBeChecked();                                                             // 端末は、選んだときだけ
    await expect(card.getByText(/切だと、相手の画面から、この機械の端末と Claude Code・Codex・OpenCode のコンソールを開けません/)).toBeVisible();
    expect(await info()).toMatchObject({ schema: "aonexis-link/1", open: false });
    expect(Object.keys(await info()).sort()).toEqual(["instance", "name", "open", "os", "schema", "version"]);
    await shot("start"); await fits();

    await card.getByRole("button", { name: "選んで使わせる" }).click();
    await expect(card.getByTestId("link-things")).toHaveText("使わせる物: モデル");                       // 何も選ばなければ、モデルだけ
    await card.getByRole("checkbox", { name: "コマンドの実行も任せられるようにする" }).click();
    await expect(card.getByTestId("link-things")).toHaveText("使わせる物: モデル・コマンドの実行");
    await expect(shell).toBeDisabled();                                                                // 端末だけは許せない
    await card.getByRole("button", { name: "自分の機械に使わせる" }).click();
    await shell.click();                                                                               // どちらの選び方でも、端末の印は 1 つ
    await card.getByRole("button", { name: "選んで使わせる" }).click();
    await expect(shell).toBeChecked();
    await expect(card.getByTestId("link-things")).toHaveText("使わせる物: モデル・コマンドの実行・ファイル・プロジェクト・会話・端末と CLI");
    await card.getByRole("checkbox", { name: "この機械のファイル・プロジェクト・会話を、そのまま使わせる" }).click();
    await expect(shell).not.toBeChecked();
    await page.screenshot({ path: `test-results/link-offer-choose-${width}.png`, fullPage: true }); await fits();

    await card.getByRole("button", { name: "つなぐ", exact: true }).click();
    await expect(code).toHaveText(/^\d{6}$/);
    await expect(card.getByText("あと 10 分")).toBeVisible();
    await shot("code"); await fits();
    await page.emulateMedia({ colorScheme: "dark" }); await shot("code-dark"); await page.emulateMedia({ colorScheme: "light" });
    const first = (await code.textContent())!;
    await card.getByRole("button", { name: "やめる" }).click();
    await expect(code).toHaveCount(0);
    expect((await pair(first)).status()).toBe(409);                                                    // やめた後の番号は使えない

    if (width === 390) {                                                                               // 番号を試せるのは 1 分に 10 回までなので、1 つの幅だけで見る
      await card.getByRole("button", { name: "つなぐ", exact: true }).click();
      await expect(code).toHaveText(/^\d{6}$/);
      const stopped = await (await pair((await code.textContent())!)).json();
      await expect(card.getByText(`司令塔${width} とつないでいます…`)).toBeVisible({ timeout: 10_000 });
      await card.getByRole("button", { name: "やめる" }).click();                                          // 相手が番号を入れた後でも、やめられる
      await expect(card.getByRole("button", { name: "つなぐ", exact: true })).toBeVisible();
      expect((await request.put("/api/v1/llm/v1/lend/borrowers/me", { headers: { ...HOST, Authorization: `Bearer ${stopped.api_key}`, "X-Control-Deck-Lend": stopped.secret } })).status()).toBe(403);
    }

    await card.getByRole("button", { name: "自分の機械に使わせる" }).click();
    await shell.click();
    await expect(card.getByTestId("link-things")).toHaveText(/会話・端末と CLI・電源$/);
    await card.getByRole("button", { name: "つなぐ", exact: true }).click();
    await expect(code).toHaveText(/^\d{6}$/);
    const second = (await code.textContent())!;
    expect((await pair(second === "000000" ? "000001" : "000000")).status()).toBe(403);
    const given = await (await pair(second, true)).json();
    await expect(card.getByText(`司令塔${width} とつないでいます…`)).toBeVisible({ timeout: 10_000 });
    const mine = { ...HOST, Authorization: `Bearer ${given.api_key}`, "X-Control-Deck-Lend": given.secret };
    expect((await request.put("/api/v1/llm/v1/lend/borrowers/me", { headers: mine })).status()).toBe(200);
    await expect(card.getByTestId("link-done")).toContainText(`司令塔${width} とつながりました`, { timeout: 10_000 });
    await expect(card.getByTestId("link-done-back")).toHaveText(`この機械からも 司令塔${width} を使えるようにしています…`);
    const nowhere = { os: "mac", hosts: [{ url: "http://192.168.1.1", address: "192.168.1.1" }], api_key: "k".repeat(20), secret: "s".repeat(20), borrower_id: "b".repeat(32), network: {} };
    expect((await request.post("/api/v1/llm/v1/lend/back", { data: nowhere, headers: mine })).status()).toBe(502);   // Tailscale の住所でない候補は、見に行かない
    await expect(card.getByTestId("link-done-back")).toHaveText(`この機械から 司令塔${width} を使えるようにはできませんでした。理由は、番号を入れた機械の画面に出ています。`, { timeout: 10_000 });
    await shot("done"); await fits();
    await expect(page.getByText(given.api_key)).toHaveCount(0);
    await expect(page.getByText(given.secret)).toHaveCount(0);

    const row = page.getByTestId("addon-lending").getByTestId("addon-borrower").filter({ hasText: `司令塔${width}` });   // 今ある「ほかの機械へ貸す」に並ぶ
    await expect(row.getByText(/^貸している物: .*コマンドの実行・ファイル・プロジェクト・会話・端末と CLI・電源$/)).toBeVisible();
    await expect(shell).not.toBeChecked();                                                             // 次につなぐ機械へ、選びを持ち越さない
    await expect(card.getByTestId("link-shell-before")).toContainText(`司令塔${width} は、いま端末と CLI も使えます`);
    await row.getByRole("button", { name: "貸す物を変える" }).click();
    await expect(row.getByRole("checkbox", { name: "電源も任せられるようにする" })).toBeChecked();
    const opened = await request.post("/api/v1/llm/v1/lend/desk/api", { data: {}, headers: { ...mine, "X-Control-Deck-Version": (await info()).version, "X-Control-Deck-Desk-Path": "terminals" } });
    expect(opened.status()).toBe(201);
    const terminal = (await opened.json()).id;
    const terminals = async () => (await (await page.request.get("/api/v1/terminals", { headers: HOST })).json()).sessions.map((one: { id: string }) => one.id);
    expect(await terminals()).toContain(terminal);
    await row.getByRole("checkbox", { name: "この機械のファイル・プロジェクト・会話を、そのまま使わせる" }).click();
    await expect(row.getByText(`保存すると、司令塔${width} が始めて、まだ動いている物も止まります（端末 1 つ）。`)).toBeVisible({ timeout: 10_000 });
    await page.screenshot({ path: `test-results/link-offer-closing-${width}.png`, fullPage: true }); await fits();
    await row.getByRole("button", { name: "取り消す" }).click();
    await expect(page.getByRole("alertdialog")).toContainText("まだ動いている物も止まります（端末 1 つ）");       // 何が止まるかを、押す前に見せる
    await page.getByRole("alertdialog").screenshot({ path: `test-results/link-offer-revoke-${width}.png` });
    await page.getByRole("alertdialog").getByRole("button", { name: "取り消す" }).click();
    await expect(row).toHaveCount(0);
    expect(await terminals()).not.toContain(terminal);                                                 // 相手が開いた端末は、取り消すと閉じる
    expect((await request.get("/api/v1/llm/v1/lend/borrowers/me", { headers: mine })).status()).toBe(403);   // 取り消した相手は、もう借りられない
    await page.reload();
    await expect(card.getByRole("button", { name: "つなぐ", exact: true })).toBeVisible();
    await expect(card.getByTestId("link-ended")).toHaveCount(0);                                       // 自分で取り消したのを、失敗とは言わない
  });
}

const power = { wake: "none", mac_address: "", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, can_suspend: false, idle_suspend_min: 20 };
const pc = {
  id: "pc", name: "推論 PC", base_url: "http://100.64.0.5:8765/api/v1/llm/v1", kind: "linux", trust: "home_lan", effective_trust: "home_lan", trust_reason: "",
  has_key: true, secure_transport: true, models: ["chat-a", "chat-b"], slots: 0, slots_total: 2, slots_busy: 0, on_demand: false, enabled: true, status: "up", latency_ms: 5, power,
  pair_auto: { fields: ["name"], wake: "none", wake_interface: "", wake_reason: "wifi_only", wake_reason_text: "Wi-Fi だけの機械です。Wake-on-LAN では起こせません（有線が要ります）", network_reported: true },
  agent_power: { can_suspend: true, can_poweroff: true, can_reboot: false, mem_sleep: "" },
  remote: { paired: true, reason: "", agent: false, agent_version: "", alerts: 0, lent_power: true, reports_use: true, idle_wait: [], role: "", client_id: "", can_manage: true, manage_reason: "" },
};
const body = (value: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(value) });

for (const width of WIDTHS) {
  test(`Settings: 機械を追加で AONEXIS を選び、6 桁でつなぐ（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 900 : 800 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    const found = { via: "aonexis", host: "100.64.0.5", label: "pc", name: "推論 PC", kind: "linux", profile: "", version: "0.468.0", pairing_open: false, registered: false, registered_as: "", relink: false };
    let asked: unknown = null; const sent: unknown[] = [];
    await page.route("**/api/v1/inference-nodes/pair/discover", (r) => r.fulfill(body({ tailscale: "ok", tried: 3, found: [
      found, { ...found, host: "100.64.0.7", name: "ゲーム PC", registered: true, registered_as: "ゲーム PC" }, { ...found, host: "100.64.0.9", name: "前からの PC", relink: true }],
      skipped: [{ host: "192.168.1.8", reason: "AONEXIS は見つかりましたが、つなげません。この道は暗号化されていないため、番号と鍵が見えてしまいます" }] })));
    await page.route("**/api/v1/inference-nodes/pair/info", (r) => { asked = r.request().postDataJSON(); return r.fulfill(body({ found: { ...found, pairing_open: true } })); });
    await page.route("**/api/v1/inference-nodes/pair/link", (r) => {
      sent.push(r.request().postDataJSON());
      return r.fulfill(sent.length === 1 ? body({ detail: "番号が違います" }, 403) : body({ ...pc, homehub_suggest: "", back: { state: "linked", message: "" } }));
    });
    const join = page.getByTestId("link-join");
    const submit = join.getByRole("button", { name: "自分の機械としてつなぐ" });
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await page.goto("/settings/nodes");
    await page.getByRole("button", { name: "機械を追加" }).click();
    const list = page.getByTestId("pair-found");
    await expect(list.getByRole("button", { name: /ゲーム PC/ })).toBeDisabled();                         // 代理でつないである機械は、二重に登録しない
    await expect(list.getByText("登録済み（代理でつながっています: ゲーム PC）")).toBeVisible();
    await expect(list.getByText("登録済み。相手で「つなぐ」を押すと、入れ直せます")).toBeVisible();
    await expect(page.getByTestId("pair-skipped")).toHaveText(/^192\.168\.1\.8: AONEXIS は見つかりましたが、つなげません/);    // 見つかった機械があっても、つなげない理由は出す
    await page.getByTestId("inference-node-form").screenshot({ path: `test-results/link-join-list-${width}.png` }); await fits();
    await list.getByRole("button", { name: /推論 PC/ }).click();
    await expect(page.getByText("指紋を見比べる")).toHaveCount(0);                                       // AONEXIS どうしに、指紋の段は無い
    await expect(join.getByTestId("pair-window-open")).toBeVisible({ timeout: 10_000 });                // 相手で番号が出ると、表示が変わる
    expect(asked).toEqual({ host: "100.64.0.5", via: "aonexis" });
    await expect(join.getByText("鍵をかけた会話などの守る資料も渡せる相手になります", { exact: false })).toBeVisible();
    const both = join.getByTestId("link-both");
    await expect(both.getByRole("checkbox", { name: "こちらの機械も使えるようにする" })).toBeChecked();             // 初めから両方向。モデルだけを使わせる
    await expect(both.getByText("使わせる物: モデル", { exact: true })).toBeVisible();
    await join.getByLabel("つなぐ番号").fill("12345");
    await expect(submit).toBeDisabled();
    await join.getByLabel("つなぐ番号").fill("123456");
    expect(sent).toHaveLength(0);                                                                      // 番号を入れただけでは、つながない（ボタンが同意になる）
    await page.getByTestId("inference-node-form").screenshot({ path: `test-results/link-join-code-${width}.png` }); await fits();
    await page.emulateMedia({ colorScheme: "dark" });
    await page.getByTestId("inference-node-form").screenshot({ path: `test-results/link-join-code-dark-${width}.png` });
    await page.emulateMedia({ colorScheme: "light" });
    await submit.click();
    await expect(join.getByTestId("link-error")).toHaveText("番号が違います");
    await expect(join.getByLabel("つなぐ番号")).toHaveValue("");
    await join.getByLabel("つなぐ番号").fill("654321");
    await submit.click();
    const done = page.getByTestId("link-joined");
    await expect(done).toContainText("推論 PC につながりました");
    await expect(done).toContainText("モデル 2 個が使えます");
    await expect(done).toContainText("Wi-Fi だけの機械です");
    await expect(done.getByTestId("link-back")).toContainText("推論 PC からも、この機械のモデルを使えます。");
    expect(sent[1]).toEqual({ host: "100.64.0.5", code: "654321", trust_ack: true, back: { addons: [], teams: false, work: false, desk: false, shell: false, power: false } });
    await page.getByTestId("inference-node-form").screenshot({ path: `test-results/link-join-done-${width}.png` }); await fits();
    await expect(done.getByRole("link", { name: /仕事の配り方/ })).toHaveAttribute("href", "/settings/placement");
    await done.getByRole("button", { name: "完了" }).click();
    await expect(page.getByTestId("inference-node-form")).toHaveCount(0);
  });

  test(`Settings: つなぐとき、逆向きに使わせる物を選ぶ・やめる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 900 : 800 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    const found = { via: "aonexis", host: "https://pc.example.ts.net", label: "pc", name: "推論 PC", kind: "linux", profile: "", version: "0.468.0", pairing_open: true, registered: false, registered_as: "", relink: false };
    const sent: { back: unknown }[] = [];
    const why = "この機械の AONEXIS は、外からの通信を受けていません。この機械で「tailscale serve --bg 8765」を 1 回動かし、もう一度「機械を追加」でつないでください";
    await page.route("**/api/v1/inference-nodes/pair/discover", (r) => r.fulfill(body({ tailscale: "ok", tried: 1, found: [found], skipped: [] })));
    await page.route("**/api/v1/inference-nodes/pair/link", (r) => {
      sent.push(r.request().postDataJSON());
      return r.fulfill(body({ ...pc, homehub_suggest: "", ...(sent.length === 1 ? { back: { state: "failed", message: why } } : {}) }));
    });
    const join = page.getByTestId("link-join"), done = page.getByTestId("link-joined"), form = page.getByTestId("inference-node-form");
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    const enter = async () => {
      await page.getByRole("button", { name: "機械を追加" }).click();
      await page.getByTestId("pair-found").getByRole("button", { name: /推論 PC/ }).click();
      await join.getByLabel("つなぐ番号").fill("123456");
    };

    await page.goto("/settings/nodes");
    await enter();
    await join.getByText("使わせる物を足す").click();
    await join.getByRole("checkbox", { name: "この機械のファイル・プロジェクト・会話を、そのまま使わせる" }).click();
    await expect(join.getByText("使わせる物: モデル・ファイル・プロジェクト・会話", { exact: true })).toBeVisible();
    await form.screenshot({ path: `test-results/link-both-choose-${width}.png` }); await fits();
    for (const target of [join.getByText("使わせる物を足す"), join.getByRole("button", { name: "自分の機械としてつなぐ" })]) {
      expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    await join.getByRole("button", { name: "自分の機械としてつなぐ" }).click();
    await expect(done).toContainText("推論 PC につながりました");                                          // 逆向きだけ失敗しても、つながりは残る
    await expect(done.getByTestId("link-back-failed")).toHaveText(`推論 PC からこちらは使えません${why}`);
    expect(sent[0].back).toEqual({ addons: [], teams: false, work: false, desk: true, shell: false, power: false });
    await form.screenshot({ path: `test-results/link-both-failed-${width}.png` }); await fits();
    await page.emulateMedia({ colorScheme: "dark" });
    await form.screenshot({ path: `test-results/link-both-failed-dark-${width}.png` });
    await done.getByRole("button", { name: "完了" }).click();

    await enter();
    await join.getByRole("checkbox", { name: "こちらの機械も使えるようにする" }).click();
    await expect(join.getByText("使わせる物を足す")).toHaveCount(0);
    await join.getByRole("button", { name: "自分の機械としてつなぐ" }).click();
    await expect(done).toContainText("推論 PC につながりました");
    await expect(done.getByTestId(/^link-back/)).toHaveCount(0);
    expect(sent[1].back).toBeNull();                                                                   // 切れば、片道だけ
  });

  test(`Settings: つなぎ直すと何が変わるかを、押す前に見せる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 900 : 800 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    const lent = { addons: [], teams: false, work: true, desk: true, shell: true, power: false };
    const found = { via: "aonexis", host: "https://pc.example.ts.net", label: "pc", name: "推論 PC", kind: "linux", profile: "", version: "0.468.0", pairing_open: true, registered: false, registered_as: "", relink: true, off: true, lent };
    const backs = [{ state: "kept", message: "推論 PC から、この機械へ届きませんでした。" }, { state: "revoked", message: "" }], sent: { back: unknown }[] = [];
    await page.route("**/api/v1/inference-nodes/pair/discover", (r) => r.fulfill(body({ tailscale: "ok", tried: 1, found: [found], skipped: [] })));
    await page.route("**/api/v1/inference-nodes/pair/link", (r) => { sent.push(r.request().postDataJSON()); return r.fulfill(body({ ...pc, homehub_suggest: "", back: backs[sent.length - 1] })); });
    const join = page.getByTestId("link-join"), done = page.getByTestId("link-joined"), form = page.getByTestId("inference-node-form");
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    const enter = async () => {
      await page.getByRole("button", { name: "機械を追加" }).click();
      await page.getByTestId("pair-found").getByRole("button", { name: /推論 PC/ }).click();
      await join.getByLabel("つなぐ番号").fill("123456");
    };

    await page.goto("/settings/nodes");
    await enter();
    await expect(join.getByTestId("link-again")).toContainText("いまは「無効」ですが、つなぐと有効に戻ります。");
    await expect(join.getByText("使わせる物: モデル・コマンドの実行・ファイル・プロジェクト・会話", { exact: true })).toBeVisible();        // 前に許した物から始める
    await expect(join.getByTestId("link-shell-before")).toContainText("つなぎ直すと、切になります");                                          // 端末だけは選び直してもらう（黙って切らない）
    await join.getByRole("button", { name: "自分の機械としてつなぐ" }).click();
    await expect(done.getByTestId("link-back-failed")).toHaveText("推論 PC に使わせる物は、前のままです推論 PC から、この機械へ届きませんでした。");
    expect(sent[0].back).toEqual({ ...lent, shell: false });
    await form.screenshot({ path: `test-results/link-again-kept-${width}.png` }); await fits();
    await done.getByRole("button", { name: "完了" }).click();

    await enter();
    await join.getByRole("checkbox", { name: "こちらの機械も使えるようにする" }).click();
    await expect(join.getByText("つなぐと、前から使わせている物（モデル・コマンドの実行・ファイル・プロジェクト・会話・端末と CLI）を取り消します。推論 PC が始めて、まだ動いている物も止まります", { exact: true })).toBeVisible();
    await form.screenshot({ path: `test-results/link-again-off-${width}.png` }); await fits();
    await page.emulateMedia({ colorScheme: "dark" });
    await form.screenshot({ path: `test-results/link-again-off-dark-${width}.png` });
    await join.getByRole("button", { name: "自分の機械としてつなぐ" }).click();
    await expect(done.getByTestId("link-back-revoked")).toHaveText("推論 PC に前から使わせていた物は、取り消しました。");
    expect(sent[1].back).toBeNull();
    await form.screenshot({ path: `test-results/link-again-revoked-${width}.png` }); await fits();
  });

  test(`Settings: 代理の無い AONEXIS の電源（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 1280 ? 900 : 800 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "1"));
    const denied = { ...pc, id: "denied", name: "許していない PC", agent_power: { ...pc.agent_power, can_suspend: false, can_poweroff: false } };
    const unlent = { ...pc, id: "unlent", name: "任せていない PC", remote: { ...pc.remote, lent_power: false, reports_use: false } };
    const sent: unknown[] = [];
    await page.route("**/api/v1/inference-nodes", async (r) => {
      const real = await (await r.fetch()).json();
      return r.fulfill(body({ ...real, nodes: [{ ...pc, power: { ...power, wake: "wol", mac_address: "aa:bb:cc:dd:ee:ff" } }, denied, unlent] }));
    });
    await page.route("**/api/v1/inference-nodes/pc/power", (r) => { sent.push(r.request().postDataJSON()); return r.fulfill(body({ detail: "使用中なので止めません（生成中）" }, 409)); });
    await page.goto("/settings/nodes");
    await expect(page.getByTestId("power-disabled-denied")).toHaveText("電源の操作は使えません（相手の OS が許していません）");
    await expect(page.getByTestId("power-limit-denied")).toContainText("「眠らせる」「電源を切る」を許していません");
    await expect(page.getByTestId("power-limit-unlent")).toContainText("「ほかの機械へ貸す › 貸す物を変える」で、電源を選ぶと使えます");
    await expect(page.getByRole("button", { name: "任せていない PC のその他の操作" })).toHaveCount(0);
    await expect(page.getByTestId("remote-unpaired-pc")).toHaveCount(0);                               // 代理の話は出さない
    await expect(page.getByLabel("使っていないとき").first().locator("option[value=poweroff]")).toBeEnabled();
    await page.getByTestId("node-denied").screenshot({ path: `test-results/link-power-denied-${width}.png` });
    await page.getByTestId("node-pc").screenshot({ path: `test-results/link-power-${width}.png` });
    await page.getByRole("button", { name: "推論 PC のその他の操作" }).click();
    await expect(page.getByRole("menuitem", { name: "電源を切る" })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: "再起動" })).toHaveCount(0);                         // 頼めるのは、眠らせる・切るだけ
    await page.getByRole("menuitem", { name: "眠らせる" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "眠らせる" }).click();
    await expect(page.getByText("使用中なので止めません（生成中）").first()).toBeVisible();
    expect(sent).toEqual([{ action: "suspend", force: false }]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}
