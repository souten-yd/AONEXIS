// 目的:
// - 設定 → 通知 の「この端末で受け取る」で、ブラウザの購読をサーバーへ登録し、一覧に端末が出る。止めると消える。
// - Service Worker が push を受けたら通知を出し、押したら中の url（実行結果など）を開く。
//   push service は外にあるので、購読は差し替え、push は Chromium の DevTools から直接 Service Worker へ届ける。
// - push を受けたら、番号を添えて「受け取った」をサーバーへ返す（2026-11-21「届いていない気がする」）。
// 根拠: 2026-11-21 利用者の依頼（通知の片方向を塞ぐ）。本番は通知先が 0 件で、何も届いていなかった。
// - 機械を入れ替えた後など、端末の購読とサーバーの名簿・鍵がずれたら、通知の設定を開かなくても、起動のときに登録し直す。
//   人が外した端末は戻さない。自動で直せないとき（許可が外れた）は、理由と「登録し直す」を出す（2027-01-01）。
// - 作り直しの途中（前の購読を取り消した後）で途切れた端末は、購読が残らない。「受け取りたい」印で見つけ、次に開いたときに作り直す。
//   確かめの通信が失敗しただけのときは、ずれているとは言わない（起動のときは黙り、設定では「確かめられませんでした」）（2027-01-01 の評価）。
import { type BrowserContext, expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** 購読の偽物。前の鍵（いまのサーバーの鍵と違う）で購読したままの端末から始める。様子は localStorage に置き、読み込み直しても続く。 */
async function staleDevice(context: BrowserContext) {
  await context.addInitScript(() => {
    const KEY = "e2e-push";
    const b64 = (bytes: Uint8Array) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    const raw = (text: string) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
    type Held = { endpoint: string; p256dh: string; auth: string; key: string } | null;
    const load = (): Held => JSON.parse(localStorage.getItem(KEY) ?? "null");
    const save = (value: Held) => localStorage.setItem(KEY, JSON.stringify(value));
    const make = async (key: Uint8Array): Promise<Held> => {
      const pair = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
      const value = { endpoint: `https://fcm.googleapis.com/fcm/send/e2e-${Date.now()}-${Math.random().toString(36).slice(2)}`,
        p256dh: b64(new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey))), auth: b64(crypto.getRandomValues(new Uint8Array(16))), key: b64(key) };
      save(value);
      return value;
    };
    const wrap = (value: Held) => value && ({
      endpoint: value.endpoint, options: { applicationServerKey: raw(value.key).buffer, userVisibleOnly: true },
      toJSON: () => ({ endpoint: value.endpoint, keys: { p256dh: value.p256dh, auth: value.auth } }),
      unsubscribe: async () => { save(null); return true; },
    });
    const ready = localStorage.getItem(KEY) === null ? make(new Uint8Array(65).fill(7)) : Promise.resolve(load());      // 前の表の鍵
    PushManager.prototype.getSubscription = async function () { await ready; return wrap(load()) as unknown as PushSubscription | null; };
    PushManager.prototype.subscribe = async function (options?: PushSubscriptionOptionsInit) {
      if (localStorage.getItem("e2e-push-fail")) throw new DOMException("push service error", "AbortError");      // push service が断った・途切れた
      return wrap(await make(new Uint8Array(options!.applicationServerKey as ArrayBuffer))) as unknown as PushSubscription;
    };
  });
}

test("a device whose registration drifted is registered again at startup, but not one a person removed", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await context.grantPermissions(["notifications"]);
  await staleDevice(context);
  const urls: string[] = [];
  page.on("request", (request) => urls.push(request.url()));
  await establishSession(page, context);
  const api = page.context().request;
  const devices = async () => ((await (await api.get("/api/v1/push/subscriptions")).json()) as { items: { id: number }[] }).items;
  for (const item of await devices()) await api.delete(`/api/v1/push/subscriptions/${item.id}`, { headers: { "X-Requested-With": "ControlDeck" } });
  const key = (await (await api.get("/api/v1/push/public-key")).json() as { public_key: string }).public_key;

  // 通知の設定を開かずに: 起動のときに、鍵の違う購読を作り直して、名簿へ登録し直す（Service Worker がまだ無い初回は、次に開いたとき）
  await page.goto("/");
  await expect.poll(async () => { if ((await devices()).length === 0) await page.reload(); return (await devices()).length; }, { timeout: 30_000, intervals: [3000] }).toBe(1);
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("e2e-push")!).key as string)).toBe(key);      // 前の鍵の購読は、いまの鍵で作り直した
  expect(urls.filter((url) => url.includes("fcm.googleapis.com") || url.includes("e2e-"))).toEqual([]);      // endpoint を URL に置かない

  await page.goto("/settings/notifications");
  const panel = page.locator("[data-push-devices]");
  await expect(panel.locator("[data-push-state='on']")).toBeVisible();
  await expect(panel.getByRole("button", { name: "試しに送る" })).toBeVisible();

  // 一覧から人が外した端末は、購読が端末に残っていても、勝手に戻さない
  await panel.getByRole("button", { name: /を外す$/ }).click();
  await expect(panel.locator("[data-push-device-list]")).toHaveCount(0);
  await page.reload();
  await expect(panel.getByRole("button", { name: "この端末で受け取る" })).toBeEnabled();
  await expect(panel.locator("[data-push-state='on']")).toHaveCount(0);
  await page.waitForTimeout(1000);
  expect(await devices()).toEqual([]);
  // その後でブラウザが購読を捨てても（許可の入れ直し・期限切れ）、外した端末は戻らない
  await page.evaluate(() => localStorage.setItem("e2e-push", "null"));
  await page.reload();
  await expect(panel.getByRole("button", { name: "この端末で受け取る" })).toBeEnabled();
  await page.waitForTimeout(1000);
  expect(await devices()).toEqual([]);
  // 人がもう一度押せば、受け取る
  await panel.getByRole("button", { name: "この端末で受け取る" }).click();
  await expect(panel.locator("[data-push-state='on']")).toBeVisible();
  await panel.getByRole("button", { name: "止める" }).click();
  await expect(panel.getByRole("button", { name: "この端末で受け取る" })).toBeVisible();
  expect(await devices()).toEqual([]);
});

test("a device whose re-subscription broke off halfway is picked up again at the next start", async ({ page, context }) => {
  // 目的: 前の鍵の購読を取り消した後で、新しい購読を作れなかった端末が、次の起動から黙ったままにならない。
  // 評価: 途切れた直後は購読が無い。次に開くと、通知の設定を開かなくても、名簿に 1 台戻る。「止める」の後は戻らない。
  // 対象: pushSync.ts の「受け取りたい」印（localStorage）。根拠: 2027-01-01 の評価 C。
  test.skip(!hasSession(), "E2E credentials required");
  await context.grantPermissions(["notifications"]);
  await staleDevice(context);
  await context.addInitScript(() => { if (localStorage.getItem("e2e-push-fail") === null) localStorage.setItem("e2e-push-fail", "1"); });
  await establishSession(page, context);
  const api = page.context().request;
  const devices = async () => ((await (await api.get("/api/v1/push/subscriptions")).json()) as { items: { id: number }[] }).items;
  for (const item of await devices()) await api.delete(`/api/v1/push/subscriptions/${item.id}`, { headers: { "X-Requested-With": "ControlDeck" } });
  await page.goto("/");
  // 1 回め: 前の購読を取り消し、作り直しに失敗する（Service Worker がまだ無い初回は、次に開いたとき）
  await expect.poll(async () => { const held = await page.evaluate(() => localStorage.getItem("e2e-push")); if (held !== "null") await page.reload(); return held; }, { timeout: 30_000, intervals: [3000] }).toBe("null");
  expect(await devices()).toEqual([]);
  // 2 回め: push service が戻った。購読は無いが、印があるので作り直す
  await page.evaluate(() => localStorage.setItem("e2e-push-fail", ""));
  await page.reload();
  await expect.poll(async () => (await devices()).length, { timeout: 20_000 }).toBe(1);
  await page.goto("/settings/notifications");
  const panel = page.locator("[data-push-devices]");
  await expect(panel.locator("[data-push-state='on']")).toBeVisible();
  // 人が止めたら、印も消える: 購読が無くなった後で開いても、戻さない
  await panel.getByRole("button", { name: "止める" }).click();
  await expect(panel.getByRole("button", { name: "この端末で受け取る" })).toBeVisible();
  await page.reload();
  await expect(panel.getByRole("button", { name: "この端末で受け取る" })).toBeEnabled();
  await page.waitForTimeout(1000);
  expect(await devices()).toEqual([]);
});

test("a failed check is not reported as a drifted registration", async ({ page, context }) => {
  // 目的: 確かめの通信が 1 回失敗しただけで「登録がずれています」と赤く出さない。
  // 評価: 起動のときは何も知らせない。設定では「確かめられませんでした」と「確かめ直す」。通信が戻って押すと、受け取っている表示になる。
  // 対象: pushSync.ts の unknown、AppLayout の知らせ、PushDevices。根拠: 2027-01-01 の評価 D。
  test.skip(!hasSession(), "E2E credentials required");
  await context.grantPermissions(["notifications"]);
  await staleDevice(context);
  await establishSession(page, context);
  let asked = 0;
  await page.route("**/api/v1/push/subscriptions/check", (route) => { asked += 1; return route.abort("connectionfailed"); });
  await page.goto("/");
  await expect.poll(async () => { if (asked === 0) await page.reload(); return asked; }, { timeout: 30_000, intervals: [3000] }).toBeGreaterThan(0);
  await page.waitForTimeout(1500);
  await expect(page.getByText("この端末への通知の登録がずれています")).toHaveCount(0);
  await page.goto("/settings/notifications");
  const panel = page.locator("[data-push-devices]");
  await expect(panel.locator("[data-push-state='unknown']")).toContainText("確かめられませんでした");
  await expect(panel.locator("[data-push-state='stale']")).toHaveCount(0);
  await page.unroute("**/api/v1/push/subscriptions/check");
  await panel.getByRole("button", { name: "確かめ直す" }).click();
  await expect(panel.locator("[data-push-state='on']")).toBeVisible();
  await panel.getByRole("button", { name: "止める" }).click();
  await expect(panel.getByRole("button", { name: "この端末で受け取る" })).toBeVisible();
});

test("a drifted device that cannot be fixed silently says why and offers the button", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await staleDevice(context);                                    // 通知の許可が無い（外れた）端末
  await context.addInitScript(() => Object.defineProperty(Notification, "permission", { get: () => "denied" }));
  await establishSession(page, context);
  await page.goto("/");
  const told = page.getByText("この端末への通知の登録がずれています");
  let opened = true;
  await expect(async () => {                                     // 設定を開かなくても知らせる（Service Worker がまだ無い初回は、次に開いたとき）
    if (!opened) await page.reload();
    opened = false;
    await expect(told).toBeVisible({ timeout: 4000 });
  }).toPass({ timeout: 30_000 });
  await page.reload();                                           // 同じずれを、開くたびには言わない
  await expect(page.getByRole("main").first()).toBeVisible();
  await page.waitForTimeout(2000);
  await expect(told).toHaveCount(0);
  await page.goto("/settings/notifications");
  const panel = page.locator("[data-push-devices]");
  await expect(panel.locator("[data-push-state='stale']")).toContainText("通知の許可が外れています");
  await expect(panel.getByRole("button", { name: "登録し直す" })).toBeVisible();
  await expect(panel.locator("[data-push-state='on']")).toHaveCount(0);                  // 「受け取っています」「試しに送る」は出さない
  await expect(panel.getByRole("button", { name: "試しに送る" })).toHaveCount(0);
  for (const width of [320, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    await page.screenshot({ path: `test-results/web-push-stale-${width}.png` });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  }
});

test("subscribes this device, shows it, and the service worker shows pushed notifications", async ({ page, context, browserName }) => {
  test.skip(!hasSession(), "E2E credentials required");
  test.skip(browserName !== "chromium", "push の配達は Chromium の DevTools でだけ試せる");
  await context.grantPermissions(["notifications"]);
  // 本物の push service へは行かない。受け手の鍵だけは本物の形にする（サーバーが形を確かめる）
  await context.addInitScript(() => {
    let current: unknown = null;
    const b64 = (bytes: Uint8Array) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    const make = async () => {
      const pair = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
      const raw = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
      const auth = crypto.getRandomValues(new Uint8Array(16));
      const endpoint = `https://fcm.googleapis.com/fcm/send/e2e-${Date.now()}`;
      const sub = {
        endpoint,
        toJSON: () => ({ endpoint, keys: { p256dh: b64(raw), auth: b64(auth) } }),
        unsubscribe: async () => { current = null; return true; },
      };
      current = sub;
      return sub;
    };
    PushManager.prototype.getSubscription = async function () { return current as PushSubscription | null; };
    PushManager.prototype.subscribe = async function () { return (await make()) as unknown as PushSubscription; };
  });
  await establishSession(page, context);
  await page.goto("/settings/notifications");
  const panel = page.locator("[data-push-devices]");
  await expect(panel).toBeVisible();
  await panel.getByRole("button", { name: "この端末で受け取る" }).click();
  await expect(panel.locator("[data-push-state='on']")).toBeVisible();
  await expect(panel.locator("[data-push-device-list] li")).toHaveCount(1);
  await page.screenshot({ path: "test-results/web-push-settings.png" });

  // Service Worker へ push を届け、通知に渡す中身（題・本文・押したときの行き先）を確かめる。
  // headless の Chromium は通知を出せないので、Service Worker の中の showNotification を差し替えて控える。
  const worker = context.serviceWorkers()[0] ?? await context.waitForEvent("serviceworker");
  await worker.evaluate(() => {
    const scope = self as unknown as { registration: ServiceWorkerRegistration; __shown: unknown[] };
    scope.__shown = [];
    scope.registration.showNotification = async (title: string, options?: NotificationOptions) => {
      scope.__shown.push({ title, body: options?.body, tag: options?.tag, url: (options?.data as { url?: string })?.url });
    };
  });
  const cdp = await context.newCDPSession(page);
  const registrationId = new Promise<string>((resolve) => {
    cdp.on("ServiceWorker.workerRegistrationUpdated", (event) => {
      const found = event.registrations.find((item) => !item.isDeleted);
      if (found) resolve(found.registrationId);
    });
  });
  await cdp.send("ServiceWorker.enable");
  const origin = new URL(page.url()).origin;
  const deliver = async (data: string) => cdp.send("ServiceWorker.deliverPushMessage", { origin, registrationId: await registrationId, data });
  const receipt = page.context().waitForEvent("request", (request) => request.url().endsWith("/api/v1/push/receipts"));
  await deliver(JSON.stringify({ title: "Demo: test が完了しました", body: "実行 #3", url: "/project-lab?project=demo&run=3", tag: "project-run-3", rid: "e2e-receipt-1" }));
  // 受け取ったら番号を添えてサーバーへ返す（届いたかを画面で確かめるため）
  expect((await receipt).postDataJSON()).toEqual({ rid: "e2e-receipt-1", shown: true, error: "" });
  // 外への行き先は使わない（中のページへだけ）。読めない中身でも何か出す（iOS は出さないと購読を外す）
  await deliver(JSON.stringify({ title: "x", url: "//evil.example/" }));
  await deliver("not json");
  await expect.poll(() => worker.evaluate(() => (self as unknown as { __shown: unknown[] }).__shown)).toEqual([
    { title: "Demo: test が完了しました", body: "実行 #3", tag: "project-run-3", url: "/project-lab?project=demo&run=3" },
    { title: "x", body: "", url: "/" },
    { title: "ControlDeck", body: "not json", url: "/" },
  ]);

  // 止めると、サーバーの一覧からも消える
  await panel.getByRole("button", { name: "止める" }).click();
  await expect(panel.getByRole("button", { name: "この端末で受け取る" })).toBeVisible();
  await expect(panel.locator("[data-push-device-list]")).toHaveCount(0);

  for (const width of [320, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  }
});

test("opening a notification link selects the run in Project Lab", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.goto("/project-lab?project=no-such-project&run=5");
  // 通知の印（query）は読んだら消す。戻る・再読み込みで同じ実行を開き直さない
  await expect.poll(() => new URL(page.url()).search).toBe("");
});
