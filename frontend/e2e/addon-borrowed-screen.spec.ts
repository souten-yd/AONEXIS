import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** 目的: ほかの機械で動いている（借りている）Add-on の画面が、手元のログインだけで、手元の枠の中にそのまま出ること。
 *        出せない間（寝ている・許可が無い・版が違う・管理者でない）は、理由と次の一手が 1 枚で出て、開いただけでは機械を起こさず、つながったらひとりでに画面へ替わること。
 *        画面の中から選ぶファイルは、手元の物（選ぶと相手へ渡す）と相手の物（機械の名前つき）のどちらも選べ、仕事とプロジェクトは動かしている機械の物を見ること。
 *        ゲーム中は「つながりません」ではなくそう出し、不通の間に断りの答えへ替わった枠は、戻ったときに読み直すこと。届いた知らせは、開き直しても 1 回だけ出すこと。
 *        貸す側で増えた権限は、手元の管理者が設定で承認するまで渡らないこと。
 *  評価: API と枠の中身を page.route で差し替えた状態を実画面で見る（本物の機械へは何も送らない）。1280px と 390px で横にはみ出さない。
 *        CONTROL_DECK_E2E_REAL_SCREEN（lend-test/screen.py hold が書く控え）があれば、本物の 2 台（手元と貸す側）と見本の Add-on で、同じ操作を差し替え無しで確かめる。
 *  対象: route:/x/:addonId/:viewId, file:frontend/src/features/addons/BorrowedAddons.tsx, file:frontend/src/features/addons/EmbeddedAddonView.tsx,
 *        file:frontend/src/pages/AddonHost.tsx, file:frontend/src/api/addonBorrow.ts, file:frontend/src/api/machine.ts
 *  根拠: 2027-01-01 利用者「推論 PC で実行するアドオンは、推論 PC にログイン操作をさせることなくシームレスに操作できるようにして」。約束は docs/one-desk.md「借りた Add-on の画面」 */
const addon = { api_version: "2", id: "media-forge", name: "Media Forge", version: "1.0.0", publisher: "Example", installed: true, enabled: true, machine: "pc", state: "healthy",
  host_capabilities: ["files.pick", "files.export"], granted_capabilities: ["files.pick", "files.export"], warnings: [],
  health: { status: "healthy", contract_version: "2.0", message: "推論 PC で動いています", contributions: {}, setup: [] }, health_checked_at: 1 };
const FAR = "grant:11111111-1111-4111-8111-111111111111";
const LOCAL = "grant:22222222-2222-4222-8222-222222222222";
const THERE = "grant:33333333-3333-4333-8333-333333333333";
const FRAME = `<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body style="font:14px system-ui;margin:16px">
  <h1>本物の画面</h1><p id="state">つないでいます</p><button id="pick" style="min-height:44px">ファイルを選ぶ</button><pre id="out"></pre><script>
  let port, nonce, n = 0; const waiting = new Map();
  const call = (method, params = {}) => new Promise((resolve, reject) => { const id = 'r' + (++n); waiting.set(id, { resolve, reject }); port.postMessage({ type: 'request', id, method, params, session_nonce: nonce }); });
  addEventListener('message', (event) => {
    if (event.data.type !== 'control-deck-host.connected') return;
    nonce = event.data.session_nonce; port = event.ports[0];
    port.onmessage = ({ data }) => { const w = waiting.get(data.id); if (!w) return; waiting.delete(data.id); data.ok === false ? w.reject(new Error(data.error.message)) : w.resolve(data.result); };
    port.start(); document.getElementById('state').textContent = 'つながりました'; document.documentElement.dataset.origin = self.origin;
  });
  document.getElementById('pick').onclick = async () => { try { document.getElementById('out').textContent = (await call('host.file.pick', { title: '渡すファイル' })).grant_id; } catch (e) { document.getElementById('out').textContent = 'error: ' + e.message; } };
  parent.postMessage({ type: 'control-deck-addon.connect', bridge_version: '1.0' }, '*');
</script></body></html>`;

async function fake(page: Page, screen: string, message = "") {
  const state = { screen, message, status: "up", wakes: 0, frames: 0, grants: [] as string[], passed: [] as unknown[], delivered: [] as unknown[], url: "", refuse: false };
  await page.route("**/api/v1/addons/effective", (r) => r.fulfill({ json: { revision: 1, etag: "x", addons: [addon],
    contributions: { embedded_views: [{ addon_id: "media-forge", id: "workspace", label: "Media", permission: "", availability: "available", path: "/" }] } } }));
  await page.route("**/api/v1/addon-borrow/addons/media-forge", (r) => r.fulfill({ json: { machine: "pc", name: "推論 PC", status: state.status, can_wake: true, screen_url: state.url,
    screen: state.screen, message: state.message, delivered: state.delivered } }));
  await page.route("**/api/v1/at", (r) => r.fulfill({ json: [{ id: "pc", name: "推論 PC", state: state.screen === "ready" ? "ready" : "asleep", can_wake: true, message: "" }] }));
  await page.route("**/api/v1/inference-nodes/pc/wake", (r) => { state.wakes += 1; state.status = "waking"; return r.fulfill({ status: 202, json: {} }); });
  await page.route("**/api/v1/addons/media-forge/bridge/handshake", (r) => r.fulfill({ json: { addon_id: "media-forge", view_id: "workspace", bridge_version: "1.0", session_nonce: "nonce-1", expires_in: 600,
    allowed_methods: ["host.file.pick", "host.file.export"] } }));
  await page.route("**/api/v1/addons/media-forge/bridge/call", (r) => r.fulfill({ json: { ok: true, method: (r.request().postDataJSON() as { method: string }).method } }));
  await page.route("**/addon-frame/media-forge/", (r) => { if (r.request().method() === "GET") state.frames += 1;
    if (state.refuse) return r.fulfill({ status: 503, json: { detail: { code: "machine_unreachable", message: "推論 PC は使用中です（ゲーム中）" } } });      // 不通の間の、手元の断り
    return r.fulfill({ contentType: "text/html; charset=utf-8", body: FRAME }); });
  // 手元のファイルと、相手のファイル（同じ口を、機械の宛先つきで呼ぶ）
  await page.route("**/api/v1/files/roots", (r) => r.fulfill({ json: ["/home/me"] }));
  await page.route("**/api/v1/files/list?*", (r) => r.fulfill({ json: { path: "/home/me", entries: [{ name: "手元の絵.png", path: "/home/me/手元の絵.png", is_dir: false, size: 10, hidden: false }] } }));
  await page.route("**/api/v1/at/pc/files/roots", (r) => r.fulfill({ json: ["/srv/pc"] }));
  await page.route("**/api/v1/at/pc/files/list?*", (r) => r.fulfill({ json: { path: "/srv/pc", entries: [{ name: "相手の絵.png", path: "/srv/pc/相手の絵.png", is_dir: false, size: 10, hidden: false }] } }));
  await page.route("**/api/v1/addons/media-forge/file-grants", (r) => { state.grants.push(`here ${(r.request().postDataJSON() as { path: string }).path}`);
    return r.fulfill({ status: 201, json: { grant_id: LOCAL, kind: "read", name: "手元の絵.png", size: 10, expires_at: Date.now() / 1000 + 3600 } }); });
  await page.route("**/api/v1/at/pc/addons/media-forge/file-grants", (r) => { state.grants.push(`there ${(r.request().postDataJSON() as { path: string }).path}`);
    return r.fulfill({ status: 201, json: { grant_id: THERE, kind: "read", name: "相手の絵.png", size: 10, expires_at: Date.now() / 1000 + 3600 } }); });
  await page.route("**/api/v1/addon-borrow/addons/media-forge/grants", (r) => { state.passed.push(r.request().postDataJSON());
    return r.fulfill({ status: 201, json: { grant_id: FAR, kind: "read", name: "手元の絵.png", size: 10, expires_at: Date.now() / 1000 + 3600 } }); });
  return state;
}

const noOverflow = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

for (const width of [1280, 390]) {
  test.describe(`借りた Add-on の画面（${width}px）`, () => {
    test.beforeEach(async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await establishSession(page, context);
    });

    test("つながっていれば、手元の枠に画面が出て、手元と相手のファイルを選べる", async ({ page }, info) => {
      const state = await fake(page, "ready");
      await page.goto("/x/media-forge/workspace");
      const frame = page.frameLocator("iframe");
      await expect(frame.locator("#state")).toHaveText("つながりました");
      await expect(frame.locator("html")).toHaveAttribute("data-origin", "null");                    // 別の生まれ（手元の画面・API を動かせない）
      await expect(page.locator("iframe")).toHaveAttribute("src", "/addon-frame/media-forge/");     // 入口は手元のまま
      await expect(page.locator("iframe")).toHaveAttribute("sandbox", "allow-scripts allow-forms allow-popups allow-downloads");
      await expect(page.getByTestId("borrowed-guide")).toHaveCount(0);
      await page.screenshot({ path: info.outputPath(`screen-${width}.png`) });
      // 手元のファイル: 手元で許可を作り、相手で通じる許可に替えてから、Add-on へ返す
      await frame.getByRole("button", { name: "ファイルを選ぶ" }).click();
      const picker = page.getByRole("dialog", { name: "渡すファイル" });
      await expect(picker.getByLabel("どの機械のファイルか")).toHaveValue("here");
      await page.screenshot({ path: info.outputPath(`picker-${width}.png`) });
      await picker.getByRole("button", { name: "手元の絵.png" }).click();
      await expect(frame.locator("#out")).toHaveText(FAR);
      expect(state.passed).toEqual([{ grant_id: LOCAL }]);
      // 相手のファイル: 機械の名前で選び、相手でそのまま許可を作る（手元へは写さない）
      await frame.getByRole("button", { name: "ファイルを選ぶ" }).click();
      await picker.getByLabel("どの機械のファイルか").selectOption({ label: "推論 PC" });
      await picker.getByRole("button", { name: "相手の絵.png" }).click();
      await expect(frame.locator("#out")).toHaveText(THERE);
      expect(state.grants).toEqual(["here /home/me/手元の絵.png", "there /srv/pc/相手の絵.png"]);
      expect(state.passed).toHaveLength(1);
      // 開いている間の一時の不通では、枠を外さない（中の作業を失わせない）。書き出しが届いたら知らせる
      state.screen = "unreachable";
      state.delivered = [{ at: 1, name: "絵.png", folder: "受け取り", error: "" }];
      await expect(page.getByText("推論 PC につながりません。つながると、このまま続けられます。")).toBeVisible({ timeout: 15_000 });
      await expect(page.getByText("「絵.png」を、この機械の「受け取り」へ受け取りました")).toBeVisible();
      await expect(frame.locator("#out")).toHaveText(THERE);
      expect(state.frames).toBe(1);
      expect(state.wakes).toBe(0);
      await noOverflow(page);
    });

    test("応答の無い機械は、開いただけでは起こさない。起こすと、ひとりでに画面へ替わる", async ({ page }, info) => {
      const state = await fake(page, "asleep", "推論 PC: 応答がありません（休んでいるか、電源が切れています）");
      state.status = "asleep";
      state.url = "https://192.168.1.20:8443/x/media-forge";
      await page.goto("/x/media-forge/workspace");
      const guide = page.getByTestId("borrowed-guide");
      await expect(guide).toContainText("推論 PC から応答がありません");
      await expect(page.locator("iframe")).toHaveCount(0);
      await expect(guide.getByRole("link", { name: "別タブで 推論 PC を開く" })).toHaveAttribute("href", "https://192.168.1.20:8443/x/media-forge/workspace");    // 予備の道
      await page.screenshot({ path: info.outputPath(`asleep-${width}.png`) });
      await noOverflow(page);
      expect(state.wakes).toBe(0);
      await guide.getByRole("button", { name: "起こして開く" }).click();
      await expect(guide).toContainText("起こしています");
      expect(state.wakes).toBe(1);
      state.screen = "ready";
      state.status = "up";
      await expect(page.frameLocator("iframe").locator("#state")).toHaveText("つながりました", { timeout: 15_000 });
      await expect(guide).toHaveCount(0);
    });

    test("出せない理由（許可が無い・版が違う・管理者でない）を、それぞれの文で出す", async ({ page }, info) => {
      const state = await fake(page, "not_allowed", "推論 PC の画面で、この Add-on を貸す許可をしてください");
      await page.goto("/x/media-forge/workspace");
      const guide = page.getByTestId("borrowed-guide");
      await expect(guide).toContainText("推論 PC で許可が要ります");
      await expect(guide).toContainText("この Add-on を貸す許可をしてください");
      await expect(guide.getByRole("button", { name: "起こして開く" })).toHaveCount(0);
      await page.screenshot({ path: info.outputPath(`not-allowed-${width}.png`) });
      state.screen = "old_version";
      await expect(guide).toContainText("推論 PC と AONEXIS の版が違います", { timeout: 15_000 });
      await expect(guide).toContainText("同じ版になると、ひとりでに開きます");
      state.screen = "forbidden";
      await expect(guide).toContainText("管理者だけが開けます", { timeout: 15_000 });
      await expect(page.locator("iframe")).toHaveCount(0);
      await noOverflow(page);
    });

    test("ゲーム中はそう出し、戻ったら断りのままの枠を読み直す。届いた知らせは、開き直しても 1 回だけ", async ({ page }, info) => {
      const state = await fake(page, "ready");
      const arrived = page.getByText("「絵.png」を、この機械の「受け取り」へ受け取りました");
      state.delivered = [{ id: `note-${width}-${Date.now()}`, at: 1, name: "絵.png", folder: "受け取り", error: "" }];
      await page.goto("/x/media-forge/workspace");
      const frame = page.frameLocator("iframe");
      await expect(frame.locator("#state")).toHaveText("つながりました");
      await expect(arrived).toBeVisible();
      // 開いている間に、動かしている機械でゲームが始まった。「つながりません」ではなく、そう出す
      state.screen = "gaming";
      state.message = "推論 PC は使用中です（ゲーム中）。空いてからもう一度頼んでください";
      state.refuse = true;
      await expect(page.getByText("推論 PC はゲーム中です。終わると、このまま続けられます。")).toBeVisible({ timeout: 15_000 });
      await page.screenshot({ path: info.outputPath(`gaming-${width}.png`) });
      // その間に、枠が読み直された（Add-on が自分で読み直した）。出るのは断りの答え
      await page.evaluate(() => { const inner = document.querySelector("iframe")!; inner.src = inner.getAttribute("src")!; });
      await expect(frame.locator("body")).toContainText("machine_unreachable");
      // ゲームが終わった。断りのままにせず、画面を読み直す
      state.refuse = false;
      state.screen = "ready";
      await expect(frame.locator("#state")).toHaveText("つながりました", { timeout: 15_000 });
      await expect(page.getByText("推論 PC はゲーム中です")).toHaveCount(0);
      // 画面を開き直しても、同じ知らせをもう一度出さない
      await page.goto("/");
      await page.goto("/x/media-forge/workspace");
      await expect(frame.locator("#state")).toHaveText("つながりました");
      await page.waitForTimeout(800);
      await expect(arrived).toHaveCount(0);
      // ゲーム中に開いたときの見出し
      state.screen = "gaming";
      await page.goto("/x/media-forge/workspace");
      const guide = page.getByTestId("borrowed-guide");
      await expect(guide).toContainText("推論 PC はゲーム中です");
      await expect(guide).toContainText("ゲームが終わると、ひとりでに開きます");
      await expect(guide).not.toContainText("つながりません");
      await noOverflow(page);
    });

    test("貸す側で増えた権限は、手元で承認するまで使えず、設定の承認で渡る", async ({ page }, info) => {
      await fake(page, "ready");
      const grown = { ...addon, host_capabilities: [...addon.host_capabilities, "audio.capture"] };
      const state = { granted: addon.granted_capabilities, enabled: [] as unknown[] };
      await page.route("**/api/v1/addons/effective", (r) => r.fulfill({ json: { revision: 1, etag: "x", addons: [{ ...grown, pending_capabilities: grown.host_capabilities.filter((item) => !state.granted.includes(item)) }],
        contributions: { embedded_views: [{ addon_id: "media-forge", id: "workspace", label: "Media", permission: "", availability: "available", path: "/" }] } } }));
      await page.route("**/api/v1/addons", (r) => r.fulfill({ json: [{ ...grown, granted_capabilities: state.granted }] }));
      await page.route("**/api/v1/addons/media-forge/activity", (r) => r.fulfill({ json: [] }));
      await page.route("**/api/v1/addons/media-forge/enable", (r) => { const body = r.request().postDataJSON() as { granted_capabilities: string[] }; state.enabled.push(body); state.granted = body.granted_capabilities;
        return r.fulfill({ json: { ...grown, granted_capabilities: state.granted } }); });
      await page.goto("/x/media-forge/workspace");
      await expect(page.frameLocator("iframe").locator("#state")).toHaveText("つながりました");
      await page.getByRole("button", { name: "権限の承認が必要" }).click();                            // 画面は使えるまま、承認の入口が出る
      const pending = page.getByTestId("extension-pending-capabilities");
      await expect(pending).toContainText("貸している機械の側で、求める権限が増えました");
      await expect(pending).toContainText("audio.capture");
      await page.screenshot({ path: info.outputPath(`pending-${width}.png`) });
      expect(state.enabled).toEqual([]);                                                               // 見ただけでは渡らない
      await pending.getByRole("button", { name: "増えた権限を確認する" }).click();
      const review = page.getByRole("dialog", { name: "要求する権限を確認" });
      await expect(review).toContainText("audio.capture");
      await review.getByRole("button", { name: "許可して有効化" }).click();
      await expect.poll(() => state.enabled).toEqual([{ granted_capabilities: ["files.pick", "files.export", "audio.capture"], approved_delegations: [] }]);
      await expect(pending).toHaveCount(0);
      await noOverflow(page);
    });

    test("本物の 2 台: 手元のログインだけで、借りた画面が動く", async ({ page, context }, info) => {
      test.skip(!process.env.CONTROL_DECK_E2E_REAL_SCREEN, "lend-test/screen.py hold で 2 台を起こしたときだけ");
      const real = JSON.parse(readFileSync(process.env.CONTROL_DECK_E2E_REAL_SCREEN!, "utf8")) as { url: string };
      test.setTimeout(90_000);
      const errors: string[] = [];
      page.on("pageerror", (error) => errors.push(error.message));
      expect((await context.cookies()).every((cookie) => real.url.includes(cookie.domain))).toBe(true);      // 持っているのは、手元の cookie だけ
      await page.goto("/x/screen-probe/workspace");
      const frame = page.frameLocator("iframe");
      const html = frame.locator("html");
      await expect(frame.locator("#state")).toHaveText("つながりました", { timeout: 20_000 });
      await expect(html).toHaveAttribute("data-origin", "null");
      await expect(html).toHaveAttribute("data-echo", /こんにちは/);                                 // POST（bridge の印）
      await expect(html).toHaveAttribute("data-sse", "3");                                            // SSE
      await expect.poll(async () => Number(await html.getAttribute("data-sse-spread")), { timeout: 10_000 }).toBeGreaterThan(300);    // 溜めずに、送った端から届く
      await expect(html).toHaveAttribute("data-ws", "返事: やあ");                                    // WebSocket
      await expect(html).toHaveAttribute("data-title", "ok");                                         // Host Bridge は手元で完結
      await page.screenshot({ path: info.outputPath(`real-${width}.png`) });
      // 音（Range）
      expect(await frame.locator("#tone").evaluate(async (audio: HTMLAudioElement) => { audio.load(); await new Promise((done) => audio.addEventListener("loadedmetadata", done, { once: true })); return Math.round(audio.duration); })).toBe(38);
      // 手元のファイルを選んで渡す
      await frame.getByRole("button", { name: "ファイルを選ぶ" }).click();
      const picker = page.getByRole("dialog", { name: "渡すファイル" });
      await picker.getByRole("button", { name: /\/borrower\/work$/ }).click();
      await picker.getByRole("button", { name: "手元の 絵.bin" }).click();
      await expect(html).toHaveAttribute("data-picked", /"name":"手元の 絵.bin"/, { timeout: 20_000 });
      // 相手のファイル
      await frame.getByRole("button", { name: "ファイルを選ぶ" }).click();
      await picker.getByLabel("どの機械のファイルか").selectOption({ label: "推論 PC" });
      await picker.getByRole("button", { name: /\/lender\/work$/ }).click();
      await picker.getByRole("button", { name: "相手の 物.bin" }).click();
      await expect(html).toHaveAttribute("data-picked", /"name":"相手の 物.bin"/, { timeout: 20_000 });
      // 書き出しが手元へ届く
      await frame.getByRole("button", { name: "書き出す" }).click();
      const folder = page.getByRole("dialog", { name: "書き出し先を選択" });
      await folder.getByLabel("どの機械のファイルか").selectOption("here");
      await folder.getByRole("button", { name: /\/borrower\/work$/ }).click();
      await folder.getByRole("button", { name: "受け取り" }).click();
      await folder.getByRole("button", { name: "このフォルダを選択" }).click();
      await expect(html).toHaveAttribute("data-exported", /probe\.txt/, { timeout: 20_000 });
      await expect(page.getByText(/を、この機械の「受け取り」へ受け取りました/).first()).toBeVisible({ timeout: 30_000 });
      await page.screenshot({ path: info.outputPath(`real-delivered-${width}.png`) });
      // 仕事は、動かしている機械の物を見る
      await frame.getByRole("button", { name: "仕事を見る" }).click();
      await expect(page.getByRole("dialog", { name: "ジョブ詳細" })).toContainText(/running|queued|succeeded/i, { timeout: 15_000 });
      await expect(html).toHaveAttribute("data-job-event", /.+/);
      expect(errors).toEqual([]);
      await noOverflow(page);
    });
  });
}
