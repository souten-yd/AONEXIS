import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Settings →「別の機械」→「控えと交代」: 控えの側（番号を見くらべて許可 → 写しが届く → 表にする前の確かめ → やめる）と、司令塔の側（写した時刻・決まり・戻す・取り残された会話）。
 *  根拠: 2026-12-28 利用者「推論PCはAoNexisのミラーとして稼働させて、主要機能をMACの代わりに代替できるようにしたい」。docs/design-standby.md。
 *  控えの側は本物の口で試す（司令塔の役はこの試験が務める）。司令塔の側は 2 台要るので、口の答えを作って画面だけを見る。2 台の通しは lend-test/standby.py が見る。 */
const API = "/api/v1/llm/v1/lend/standby";
const HOST = { "X-Requested-With": "ControlDeck" };
const NOW = Math.floor(Date.now() / 1000);

const overview = {
  role: "active", epoch: 1, version: "abc", configured: true, problem: "", projects_at: "",
  commander: {
    peer: { node: "pc", name: "推論 PC", state: "approved", code: "" }, seen: { at: NOW, version: "abc", copy: { skipped: 2, unknown: [] } }, work: {}, back: {},
    last_copy: { made_at: NOW - 600, at: NOW - 590, bytes: 2_500_000_000, files: 4321, sent: 12_000_000 },
    settings: { interval_min: 60, after_work: true, before_sleep: true, daily: "", projects: false }, candidates: [],
  },
  standby: { seen_at: null, work: {}, copies: [], receiving: null, own_newer: false, requests: [], permit: null }, kept: [] as object[], last_swap: {},
};

for (const width of [1280, 320]) {
  test(`Settings: 控えになる・表にする（${width}px）`, async ({ page, context, request }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    const card = page.getByTestId("standby");
    const banner = page.getByTestId("standby-banner");
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await page.goto("/settings/nodes");
    await expect(card.getByText("控えにできる機械がありません")).toBeVisible();
    await expect(banner).toHaveCount(0);                                                  // 決めていなければ、上の知らせは出ない
    const asked = await request.post(`${API}/ask`, { data: { name: "司令塔", instance_id: crypto.randomUUID() }, headers: HOST });
    const { secret, code } = await asked.json() as { secret: string; code: string };
    const call = { ...HOST, "X-Control-Deck-Standby": secret };
    const waiting = page.getByTestId("standby-request");
    await expect(waiting.getByText(code)).toBeVisible({ timeout: 10_000 });
    await expect(waiting).toBeInViewport();
    await page.screenshot({ path: `test-results/standby-request-${width}.png`, fullPage: true });
    await fits();
    await waiting.getByRole("button", { name: "許可する" }).click();
    await expect(card.getByText("この機械は 司令塔 の控えです")).toBeVisible();
    await expect(banner).toContainText("これは控えです。司令塔 が表です");
    await expect(card.getByText("使える写しはまだありません")).toBeVisible();
    await expect(card.getByRole("button", { name: "こちらを表にする" })).toHaveCount(0);

    const me = await (await request.get(`${API}/me`, { headers: call })).json();
    const head = { id: "e2e", files: 0, bytes: 1234, made_at: NOW, version: me.version, schema: me.schema, key: me.peer_key, epoch: 1, name: "司令塔" };
    expect((await request.put(`${API}/manifest`, { data: Buffer.from(`${JSON.stringify(head)}\n`), headers: call })).ok()).toBe(true);
    expect((await request.post(`${API}/copies`, { headers: call })).status()).toBe(202);
    await request.get(`${API}/copies/e2e?wait=10`, { headers: call });
    await request.post(`${API}/copies/e2e/finish`, { headers: call });
    expect((await (await request.get(`${API}/copies/e2e?wait=10`, { headers: call })).json()).state).toBe("ready");
    await expect(card.getByTestId("standby-copy").first()).toBeVisible({ timeout: 10_000 });
    await card.getByRole("button", { name: "こちらを表にする" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("それより後に 司令塔 で書いた物は、入っていません");
    await expect(dialog).toContainText("まだ動いているなら、先に止めてください");               // さっき連絡があった
    await page.screenshot({ path: `test-results/standby-takeover-${width}.png` });
    await fits();
    await dialog.getByRole("checkbox", { name: /自分で確かめた/ }).click();
    await dialog.getByRole("button", { name: "表にする" }).click();
    await expect(page.getByText("少し前まで司令塔が表として動いていました")).toBeVisible();      // さっきまで表だった間は、印を付けても進まない
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "やめる" }).click();

    await card.getByRole("button", { name: "控えをやめる" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "やめる", exact: true }).click();
    await expect(card.getByText("控えにできる機械がありません")).toBeVisible();
    await expect(banner).toHaveCount(0);
    expect((await (await request.get(`${API}/me`, { headers: call })).json()).detail.code).toBe("standby_not_approved");
  });

  test(`Settings: 司令塔の側の控えと交代（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    let shown = structuredClone(overview);
    const sent: { path: string; body: unknown }[] = [];
    let refuse = false;
    await page.route("**/api/v1/standby{,/**}", async (route) => {
      const path = new URL(route.request().url()).pathname.replace("/api/v1/standby", "");
      if (route.request().method() !== "GET") sent.push({ path, body: route.request().postDataJSON() });
      if (path === "/banner") return route.fulfill({ json: { role: shown.role, active_name: "推論 PC", frozen: false, projects_at: shown.projects_at } });
      if (refuse) return route.fulfill({ status: 409, json: { detail: { code: "peer_unreachable", message: "相手が控えになったことを確かめられません" } } });
      if (path.endsWith("/conversations")) return route.fulfill({ json: route.request().method() === "GET"
        ? { conversations: [{ id: "a", title: "夜に書いた相談", updated_at: "2026-12-28T01:00:00Z", messages: 3, kind: "new" }, { id: "b", title: "長い題名の会話".repeat(8), updated_at: "2026-12-28T01:00:00Z", messages: 1, kind: "more" }] }
        : { taken: 1, conversations: [] } });
      return route.fulfill({ json: shown });
    });
    const card = page.getByTestId("standby");
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await page.goto("/settings/nodes");
    await expect(card.getByText("推論 PC が控えです")).toBeVisible();
    await expect(card.getByText(/最後に写した時刻: .*全部で 2\.\d GB/)).toBeVisible();
    await expect(card.getByText("写せない物が 2 件")).toBeVisible();
    await expect(card.getByText("表の番号")).toHaveCount(0);                                // 細かい物はエキスパート
    await card.getByText("写す時の決まり").click();
    await card.getByRole("checkbox", { name: "仕事が終わったとき" }).click();
    await card.getByRole("combobox").selectOption({ label: "15 分ごと" });
    await expect(card.getByRole("checkbox", { name: "プロジェクトも写す" })).not.toBeChecked();   // 既定は写さない
    await card.getByRole("checkbox", { name: "プロジェクトも写す" }).click();
    await expect.poll(() => sent.map((row) => row.body)).toEqual([{ after_work: false }, { interval_min: 15 }, { projects: true }]);
    await card.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/standby-commander-${width}.png`, fullPage: true });
    await fits();

    shown = { ...structuredClone(overview), role: "standby", kept: [{ name: "20261228-010203", at: NOW, from: "推論 PC", bytes: 2_600_000_000 }] };
    shown.commander.back = { state: "failed", message: "推論 PC の仕事が終わりません。待たずに戻すこともできます" };
    await expect(card.getByText("いまは 推論 PC が表です")).toBeVisible({ timeout: 10_000 });
    await expect(card.getByRole("alert")).toContainText("仕事が終わりません");
    await card.getByRole("button", { name: "こちらを表に戻す" }).click();
    await page.getByRole("alertdialog").getByRole("checkbox", { name: "動いている仕事を待たない" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "戻す", exact: true }).click();
    await expect.poll(() => sent.at(-1)).toEqual({ path: "/return", body: { force: true } });
    await card.getByRole("button", { name: "推論 PC が壊れたとき" }).click();                // いまのデータのまま表にする
    const lead = page.getByRole("alertdialog");
    await expect(lead).toContainText("2 台が同時に表になり");
    await page.screenshot({ path: `test-results/standby-lead-${width}.png` });
    await fits();
    refuse = true;
    await lead.getByRole("button", { name: "表にする" }).click();
    await expect.poll(() => sent.at(-1)).toEqual({ path: "/resume", body: { force: false } });
    await expect(page.getByText("控えになったことを確かめられません")).toBeVisible();
    await expect(lead).toBeVisible();                                                       // 断られても閉じない。読んで印を付ければ進める
    refuse = false;
    await lead.getByRole("checkbox", { name: /自分で確かめた/ }).click();
    await lead.getByRole("button", { name: "表にする" }).click();
    await expect.poll(() => sent.at(-1)).toEqual({ path: "/resume", body: { force: true } });
    await expect(lead).toHaveCount(0);
    await card.getByRole("button", { name: "取り残された会話を見る" }).click();
    await card.getByRole("checkbox", { name: "夜に書いた相談 を取り込む" }).click();
    await page.screenshot({ path: `test-results/standby-return-${width}.png`, fullPage: true });
    await fits();
    await card.getByRole("button", { name: "選んだ会話を取り込む" }).click();
    await expect(card.getByText("取り残された会話はありません")).toBeVisible();
    expect(sent.at(-1)).toEqual({ path: "/kept/20261228-010203/conversations", body: { ids: ["a"] } });

    shown = { ...structuredClone(overview), projects_at: "推論 PC" };                          // 引き継いだ機械を、司令塔にした後
    await page.reload();
    await card.getByText("写す時の決まり").click();
    await expect(card.getByRole("checkbox", { name: "プロジェクトも写す" })).toBeDisabled();
    await expect(card.getByText("プロジェクトは 推論 PC にあるので、写しません")).toBeVisible();
    await page.goto("/project-lab");
    await expect(page.getByTestId("projects-elsewhere")).toContainText("プロジェクトは 推論 PC にあります");
    await page.screenshot({ path: `test-results/standby-projects-elsewhere-${width}.png` });
    await fits();
  });

  // 2027-01-01: 控えだった機械が表になると、画面に押せる物が無く、写しがどこにも無いまま続いた。表を続ける道（前の司令塔を新しい控えにする）を画面から。
  test(`Settings: 代わりに表になった機械が、表を続ける（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    const leading = () => {
      const made = structuredClone(overview) as typeof overview & { commander: { peer: unknown; reverse: unknown; candidates: unknown[] }; standby: { permit: unknown; copies: unknown[] } };
      made.commander.peer = null;
      made.commander.reverse = null;
      made.commander.candidates = [{ id: "mac", name: "司令塔", reason: "" }];
      made.standby.permit = { id: "p1", name: "司令塔" };
      made.standby.copies = [{ id: "c1", made_at: NOW - 7200, received_at: NOW - 7100, bytes: 2_500_000_000, files: 10, version: "abc" }];
      made.kept = [{ name: "20261228-010203", at: NOW, from: "司令塔", bytes: 2_600_000_000 }];
      return made;
    };
    let shown = leading();
    const sent: { path: string; body: unknown }[] = [];
    await page.route("**/api/v1/standby{,/**}", async (route) => {
      const path = new URL(route.request().url()).pathname.replace("/api/v1/standby", "");
      if (route.request().method() !== "GET") sent.push({ path, body: route.request().postDataJSON() });
      if (path === "/banner") return route.fulfill({ json: { role: "active", active_name: "", frozen: false, projects_at: "", unmirrored: shown.standby.permit ? "司令塔" : "" } });
      if (path === "/reverse" && route.request().method() === "POST") shown.commander.reverse = { node: "mac", name: "司令塔", state: "pending", code: "246810", expires_at: NOW + 600, message: "" };
      if (path === "/reverse" && route.request().method() === "DELETE") shown.commander.reverse = null;
      return route.fulfill({ json: shown });
    });
    const card = page.getByTestId("standby");
    const notice = page.getByTestId("standby-unmirrored");
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await page.goto("/");                                                                   // 設定を開く前から、決まるまで見える
    await expect(notice).toContainText("写しは、まだどこにもありません");
    await fits();
    await notice.getByRole("link", { name: "どうするか決める" }).click();
    await expect(card.getByText("司令塔 の代わりに、この機械が表です")).toBeVisible();
    await expect(card.getByText("元へ戻す", { exact: true })).toBeVisible();                   // 戻す道の案内は、そのまま
    await card.getByRole("button", { name: "司令塔 を控えにする" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("許可するまで、何も変わりません");
    await expect(dialog.getByTestId("standby-reverse-effects")).toContainText(/写し（1 件・2\.\d GB/);
    await expect(dialog.getByTestId("standby-reverse-effects")).toContainText("取り残された会話（1 件）");
    await page.screenshot({ path: `test-results/standby-reverse-confirm-${width}.png` });
    await fits();
    await dialog.getByRole("button", { name: "頼む" }).click();
    await expect.poll(() => sent.find((row) => row.path === "/reverse")).toEqual({ path: "/reverse", body: { node: "mac" } });
    await expect(card.getByText("246810")).toBeVisible();
    await expect(card.getByText("許可されるまで、何も変わりません")).toBeVisible();
    await expect.poll(() => sent.some((row) => row.path === "/look"), { timeout: 10_000 }).toBe(true);      // 開いている間は、許可されたかを聞きに行く
    await card.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/standby-reverse-waiting-${width}.png`, fullPage: true });
    await fits();

    // 相手はもう許可したのに、進めない理由がある: 頼みは捨てず、理由と、続きから進むことを出す（行き止まりにしない）
    shown.commander.reverse = { node: "mac", name: "司令塔", state: "pending", code: "246810", expires_at: NOW + 600, message: "司令塔 の登録が見つかりません。上の一覧に 司令塔 を登録し直すと、続きから進みます" };
    await expect(card.getByTestId("standby-reverse-stuck")).toContainText("登録し直すと、続きから進みます", { timeout: 10_000 });
    await expect(card.getByTestId("standby-reverse-stuck")).toContainText("「やめる」を押しても向きを替え終えます");
    await expect(card.getByRole("button", { name: "やめる" })).toBeVisible();
    await page.screenshot({ path: `test-results/standby-reverse-stuck-${width}.png`, fullPage: true });
    await fits();

    shown.commander.reverse = { node: "mac", name: "司令塔", state: "refused", code: "", expires_at: NOW, message: "" };      // 相手が断った・10 分で切れた
    await expect(card.getByRole("alert")).toContainText("何も変わっていません。もう一度頼めます", { timeout: 10_000 });
    await expect(notice).toBeVisible();                                                      // 決まっていないので、出たまま
    await card.getByRole("button", { name: "司令塔 を控えにする" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "頼む" }).click();
    await expect(card.getByText("246810")).toBeVisible();

    const turned = structuredClone(overview);                                                // 相手が許可した: 相手を控えに持つ表になる
    turned.commander.peer = { node: "mac", name: "司令塔", state: "approved", code: "" };
    turned.kept = shown.kept;
    shown = turned as typeof shown;
    await expect(card.getByText("司令塔 が控えです")).toBeVisible({ timeout: 10_000 });
    await expect(notice).toHaveCount(0);
    await expect(card.getByTestId("standby-kept")).toBeVisible();                            // 退けたデータは残る
    await fits();
  });

  test(`Settings: 前の司令塔の側の頼み（向きを変える）（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    const shown = { ...structuredClone(overview), role: "standby" } as Record<string, any>;      // eslint-disable-line @typescript-eslint/no-explicit-any
    (shown.standby.requests as unknown[]) = [{ id: "r1", name: "推論 PC", code: "135790", created_at: NOW }];
    const quits: string[] = [];
    await page.route("**/api/v1/standby{,/**}", async (route) => {
      const url = new URL(route.request().url());
      const path = url.pathname.replace("/api/v1/standby", "");
      if (path === "/banner") return route.fulfill({ json: { role: "standby", active_name: "推論 PC", frozen: false, projects_at: "", unmirrored: "" } });
      if (path === "/requests/r1/approve") {                       // 許可した: この機械は、推論 PC の控えになる（表だったデータを持ったまま）
        shown.standby.requests = [];
        shown.commander.peer = null;
        shown.standby.permit = { id: "r1", name: "推論 PC", approved_at: NOW, last_used_at: NOW };
        shown.standby.seen_at = Date.now() / 1000;
        shown.standby.led = true;
      }
      if (path === "/requests/r1" && route.request().method() === "DELETE") {
        quits.push(url.search);
        return route.fulfill({ status: 409, json: { detail: { code: "peer_active", message: "少し前まで司令塔が表として動いていました。2 台が同時に表になるので、先に司令塔を止めてください" } } });
      }
      return route.fulfill({ json: shown });
    });
    await page.goto("/settings/nodes");
    const waiting = page.getByTestId("standby-request");
    await expect(waiting).toContainText("135790");
    await expect(waiting).toContainText("推論 PC がこのまま表を続け、この機械はその控えになります");
    await expect(waiting).toContainText("「こちらを表に戻す」は使えなくなります");
    await expect(page.getByTestId("standby").getByRole("button", { name: "こちらを表に戻す" })).toBeVisible();      // 許可するまでは、戻す道もそのまま
    await expect(page.getByTestId("standby-banner")).toContainText("これは控えです。推論 PC が表です");
    await expect(waiting).toContainText("まだ 推論 PC へ写っていなかった会話は消えません。次にこの機械が表になったとき、「取り残された会話」から取り込めます");
    await page.screenshot({ path: `test-results/standby-reverse-request-${width}.png`, fullPage: true });
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await fits();

    // 許可した後: 取り残された会話の行き先が書いてある。「控えをやめる」は、2 台とも表になる出口なので、危険とふつうのやり方を書き、確かめ無しには進まない
    await waiting.getByRole("button", { name: "許可する" }).click();
    const card = page.getByTestId("standby");
    await expect(card.getByText("この機械は 推論 PC の控えです")).toBeVisible();
    await expect(card.getByTestId("standby-left-note")).toContainText("「取り残された会話」から取り込めます");
    await card.getByRole("button", { name: "控えをやめる" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("推論 PC も表のままなので、予定・通知・ニュースが二重に動き");
    await expect(dialog).toContainText("ふつうは、推論 PC を止めてから「こちらを表にする」を押します");
    await expect(dialog).toContainText("まだ動いているなら、やめられません");
    await page.screenshot({ path: `test-results/standby-quit-led-${width}.png` });
    await fits();
    await dialog.getByRole("button", { name: "やめる", exact: true }).click();
    await expect(page.getByText("先に司令塔を止めてください")).toBeVisible();                  // サーバーが断った。控えのまま
    await expect(card.getByText("この機械は 推論 PC の控えです")).toBeVisible();
    await card.getByRole("button", { name: "控えをやめる" }).click();
    await dialog.getByRole("checkbox", { name: /自分で確かめた/ }).click();
    await dialog.getByRole("button", { name: "やめる", exact: true }).click();
    await expect.poll(() => quits).toEqual(["", "?force=true"]);                             // 印は、人が付けたときだけ送る
  });
}
