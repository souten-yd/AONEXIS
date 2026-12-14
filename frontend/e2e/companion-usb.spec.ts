/**
 * 目的: 設定 › アカウント › コンパニオン機器の「USB でつないで登録」で、家の Wi-Fi を預け（パスワードは画面へ戻らない）、登録済みの機器は名前で見分け、
 *       USB の機器を選んで登録し（名前は空なら送らず機種から自動・入れたらそれを送る。2026-12-09 利用者「名前勝手につけてくれない？」）、結果（つながった／パスワード違い）が読める。使用中の口は押せない。PC 幅と 320px・ライトとダークで崩れない。
 * 評価: /companion/usb・/usb/wifi・/usb/provision は模擬（実機の USB は触らない。実機は PR に記録）。保存の本文にパスワードが入り、
 *       空のときは送らないこと、使用中の口のボタンが無効なこと、横にはみ出さないことを確かめる。
 *       艦隊ペア試験はサーバーの許可時だけ表示し、選んだ口の事前確認だけを送る。登録・保存を呼ばない。
 * 対象: route:companion-usb-provision, file:frontend/src/features/settings/CompanionSettings.tsx, file:frontend/e2e/companion-usb.spec.ts
 */
import { expect, test, type Page } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

async function login(page: Page) {
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  await page.goto("/login");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

test("registers a USB device with the saved Wi-Fi", async ({ page }) => {
  await login(page);
  let wifi = { ssid: "", url: "", has_pass: false };
  const saves: Record<string, unknown>[] = [];
  const provs: Record<string, unknown>[] = [];
  await page.route("**/api/v1/companion/usb", (route) => route.fulfill({ json: {
    ports: [
      { port: "/dev/ttyACM1", serial: "B8:1F:3F:00:00:01", busy: false },
      { port: "/dev/ttyACM0", serial: "44:1B:F6:00:00:02", busy: true },
      { port: "/dev/ttyACM2", serial: "44:1B:F6:00:00:03", busy: false,
        device: { id: "d3", name: "机の CoreS3", state: "active", last_seen_at: "2026-12-06T14:00:00Z" } },
    ],
    wifi, url_hint: "http://192.0.2.10:8765",
  } }));
  await page.route("**/api/v1/companion/usb/wifi", async (route) => {
    const body = route.request().postDataJSON();
    saves.push(body);
    wifi = { ssid: body.ssid, url: body.url, has_pass: wifi.has_pass || !!body.password };
    await route.fulfill({ json: wifi });
  });
  await page.route("**/api/v1/companion/usb/provision", (route) => {
    const sent = route.request().postDataJSON();
    provs.push(sent);
    return route.fulfill({ json: {
      launcher: "0.3.1", message: "Wi-Fi のパスワードが違います（鍵の交換に失敗しました）", test: { ok: 0, stage: "wifi", status: 6, reason: 15 },
      saved: { ok: 1 }, device: { id: "x", name: sent.name ?? "CoreS3", state: "active" },
    } });
  });

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/settings/companion");
  const box = page.locator("[data-companion-usb]");
  await expect(box).toBeVisible();
  const register = box.locator('[data-usb-port="/dev/ttyACM1"] button');
  await expect(register).toBeDisabled();   // Wi-Fi を預ける前は押せない
  await expect(box.locator("[data-usb-url]")).toHaveValue("http://192.0.2.10:8765");
  await box.locator("[data-usb-ssid]").fill("home");
  await box.locator("[data-usb-pass]").fill("pw-for-e2e");
  await box.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => saves.length).toBe(1);
  expect(saves[0]).toMatchObject({ ssid: "home", password: "pw-for-e2e", url: "http://192.0.2.10:8765" });
  await expect(box.locator("[data-usb-pass]")).toHaveValue("");   // 画面に残さない
  await expect(box.locator('[data-usb-port="/dev/ttyACM0"] button')).toBeDisabled();   // 使用中
  // 登録済みの機器は名前と「登録済み」を出し、ボタンは「登録し直す」
  const known = box.locator('[data-usb-port="/dev/ttyACM2"]');
  await expect(known).toContainText("机の CoreS3");
  await expect(known.locator("[data-usb-registered]")).toBeVisible();
  await expect(known.getByRole("button")).toHaveText("登録し直す");
  // 名前は畳んである（自動）。入れなければ name は送らず、機種から自動で付く
  const nameBox = box.locator("[data-usb-name-box]");
  await expect(nameBox.locator("[data-usb-name]")).toBeHidden();
  await expect(nameBox.locator("summary")).toContainText("自動");
  await register.click();
  await expect(box.locator("[data-usb-result]")).toContainText("CoreS3: Wi-Fi のパスワードが違います");
  expect(provs[0]).toEqual({ port: "/dev/ttyACM1" });
  await nameBox.locator("summary").click();
  await expect(nameBox.locator("[data-usb-name]")).toHaveAttribute("placeholder", "自動（StopWatch・CoreS3 など）");
  await nameBox.locator("[data-usb-name]").fill("うでどけい");
  await register.click();
  expect(provs[1]).toEqual({ port: "/dev/ttyACM1", name: "うでどけい" });
  await expect(box.locator("[data-usb-result]")).toContainText("うでどけい: Wi-Fi のパスワードが違います");

  // 一時の知らせ（トースト）が消えてから撮る（撮影にボタンを覆う知らせが写らないように）
  await expect(page.getByText("Wi-Fi を預かりました")).toBeHidden({ timeout: 15000 });
  for (const width of [1280, 320]) {
    for (const scheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height: 900 });
      await box.scrollIntoViewIfNeeded();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await box.screenshot({ path: `test-results/companion-usb-${width}-${scheme}.png` });
    }
  }
});

// 予備（2 つめ）の Wi-Fi: 畳んだ欄を開いて入れると ssid2/password2 が保存に載り、予備の名前だけでパスワードが無いと保存できない。
// 古いランチャー（secondary_supported:false）なら結果に「未対応」を添える。開いた欄が PC 幅と 320px で崩れない。
test("saves a secondary Wi-Fi and warns when the launcher does not support it", async ({ page }) => {
  await login(page);
  let wifi = { ssid: "home", url: "http://192.0.2.10:8765", has_pass: true, ssid2: "", has_pass2: false };
  const saves: Record<string, unknown>[] = [];
  await page.route("**/api/v1/companion/usb", (route) => route.fulfill({ json: {
    ports: [{ port: "/dev/ttyACM1", serial: "B8:1F:3F:00:00:01", busy: false }], wifi, url_hint: "http://192.0.2.10:8765",
  } }));
  await page.route("**/api/v1/companion/usb/wifi", async (route) => {
    const body = route.request().postDataJSON();
    saves.push(body);
    wifi = { ...wifi, ssid2: body.ssid2 ?? wifi.ssid2, has_pass2: wifi.has_pass2 || !!body.password2 };
    await route.fulfill({ json: wifi });
  });
  await page.route("**/api/v1/companion/usb/provision", (route) => route.fulfill({ json: {
    launcher: "0.4.1", message: "つながりました", test: { ok: 1 }, saved: { ok: 1 }, secondary_supported: false,
    device: { id: "x", name: "StopWatch", state: "active" },
  } }));

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/settings/companion");
  const box = page.locator("[data-companion-usb]");
  await expect(box).toBeVisible();
  // Wi-Fi の欄（外側の details）が畳まれていれば開く
  const ssidField = box.locator("[data-usb-ssid]");
  if (!(await ssidField.isVisible())) await box.locator("summary").first().click();
  const spare = box.locator("[data-usb-secondary]");
  await expect(spare.locator("[data-usb-ssid2]")).toBeHidden();   // 普段は畳んである
  await spare.locator("summary").click();
  await spare.locator("[data-usb-ssid2]").fill("phone");
  const saveBtn = box.getByRole("button", { name: "保存", exact: true });
  await expect(saveBtn).toBeDisabled();   // 予備の名前だけでパスワードが無い
  await spare.locator("[data-usb-pass2]").fill("pw2-for-e2e");
  await expect(saveBtn).toBeEnabled();
  await saveBtn.click();
  await expect.poll(() => saves.length).toBe(1);
  expect(saves[0]).toMatchObject({ ssid: "home", ssid2: "phone", password2: "pw2-for-e2e" });
  expect(saves[0]).not.toHaveProperty("password");
  await expect(spare.locator("[data-usb-pass2]")).toHaveValue("");   // 画面に残さない
  await expect(spare.locator("summary")).toContainText("phone");

  await box.locator('[data-usb-port="/dev/ttyACM1"] button').click();
  await expect(box.locator("[data-usb-result]")).toContainText("予備の接続先に未対応");

  // 一時の知らせ（トースト）が消えてから撮る（撮影にボタンを覆う知らせが写らないように）
  await expect(page.getByText("Wi-Fi を預かりました")).toBeHidden({ timeout: 15000 });
  for (const width of [1280, 320]) {
    for (const scheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height: 1600 });   // 予備の欄を開くと 320px で 900 を越える。全体を撮る
      await box.scrollIntoViewIfNeeded();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await box.screenshot({ path: `test-results/companion-usb-secondary-${width}-${scheme}.png` });
    }
  }
});

test("fleet USB preview shows only the opt-in read-only role and port check", async ({ page }) => {
  await login(page);
  let enabled = false;
  const sent: Record<string, unknown>[] = [];
  const writes: string[] = [];
  const display = { id: "a".repeat(32), name: "卓上機", state: "active" };
  const watch = { id: "b".repeat(32), name: "腕時計", state: "active" };
  await page.route("**/api/v1/companion/usb", (route) => route.fulfill({ json: {
    ports: [
      { port: "/dev/ttyACM1", serial: "DS", busy: false, device: display },
      { port: "/dev/ttyACM2", serial: "WS", busy: false, device: watch },
    ],
    wifi: { ssid: "test", url: "http://192.0.2.10:8765", has_pass: true, ssid2: "", has_pass2: false },
    url_hint: "http://192.0.2.10:8765",
    ...(enabled ? { fleet_preview: { devices: [
      { ...display, board: "cores3", registered: true }, { ...watch, board: "stopwatch", registered: true },
    ] } } : {}),
  } }));
  await page.route("**/api/v1/companion/usb/{provision,wifi}", (route) => {
    writes.push(route.request().url());
    return route.abort();
  });
  await page.route("**/api/v1/companion/usb/fleet-preview", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { dry_run: true, can_write: false, eligible: true, usb_role: sent.at(-1)?.usb_role } });
  });
  await page.goto("/settings/companion");
  const usb = page.locator("[data-companion-usb]");
  const preview = usb.locator("[data-fleet-usb-preview]");
  await expect(usb).toBeVisible();
  await expect(preview).toHaveCount(0);
  enabled = true;
  await page.reload();
  await preview.locator(":scope > summary").click();
  await expect(preview.getByRole("button", { name: "書き込まずに確認" })).toBeDisabled();
  await expect(preview.getByLabel("表示役（CoreS3）").getByRole("option", { name: "腕時計" })).toHaveCount(0);
  await preview.getByLabel("表示役（CoreS3）").selectOption(display.id);
  await preview.getByLabel("操作役（StopWatch）").selectOption(watch.id);
  const port = preview.getByLabel("確認するUSBの口");
  await expect(port.getByRole("option", { name: "/dev/ttyACM2" })).toHaveCount(0);
  await port.selectOption("/dev/ttyACM1");
  await preview.getByRole("button", { name: "書き込まずに確認" }).click();
  await expect(preview.getByRole("status")).toContainText("まだペアは保存されていません");
  expect(sent).toEqual([{ display_id: display.id, watch_id: watch.id, port: "/dev/ttyACM1", usb_role: "display" }]);
  const checklist = preview.getByRole("list", { name: "今回のUSB確認" });
  await expect(checklist.getByText("表示役（CoreS3）：確認済み")).toBeVisible();
  await expect(checklist.getByText("操作役（StopWatch）：未確認")).toBeVisible();
  await preview.getByLabel("USBでつないだ役割").selectOption("watch");
  await port.selectOption("/dev/ttyACM2");
  await preview.getByRole("button", { name: "書き込まずに確認" }).click();
  await expect(preview.getByText("ゲーム内での接続はまだ行っていません")).toBeVisible();
  expect(sent.at(-1)).toEqual({ display_id: display.id, watch_id: watch.id, port: "/dev/ttyACM2", usb_role: "watch" });

  const guide = preview.getByText("STARWAKEを機器だけで接続する手順（試験版）");
  await guide.click();
  await expect(preview.getByText("READY FOR ORDERS", { exact: false })).toBeVisible();
  await expect(preview.getByText("実機での接続は未検証です", { exact: false })).toBeVisible();
  await expect(preview.getByText("この画面はPINを発行・受信・保存しません", { exact: false })).toBeVisible();
  expect(sent).toHaveLength(2);
  expect(writes).toEqual([]);
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await preview.scrollIntoViewIfNeeded();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  }
  await preview.getByLabel("表示役（CoreS3）").selectOption("");
  await expect(checklist.getByText("表示役（CoreS3）：未確認")).toBeVisible();
  await expect(checklist.getByText("操作役（StopWatch）：未確認")).toBeVisible();
  await page.reload();
  await preview.locator(":scope > summary").click();
  await expect(checklist.getByText("操作役（StopWatch）：未確認")).toBeVisible();
});
