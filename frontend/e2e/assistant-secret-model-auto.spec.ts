import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const BASE = "http://127.0.0.1:8765/api/v1/llm/v1";
const CLOUD = "cloud:openrouter/demo";
const ZEN = "opencode-go/demo";
const local = (id: string) => ({ id, name: id, hint: "ローカル", external: false, chat: true, code: true, detail: "" });
const localGroup = { id: "local", label: "ローカル", models: [local("auto"), local("qwen")] };
const cloudGroup = { id: "others", label: "外部", models: [
  { ...local(CLOUD), external: true },
  { ...local(ZEN), external: true, chat: false },
] };
const lock = (page: Page) => page.locator("[data-secret-lock]");
const pill = (page: Page) => page.locator("[data-model-pill]");

async function fixture(page: Page, { model, restored = true, locked = false, code = "", failList = false }:
  { model: string; restored?: boolean; locked?: boolean; code?: string; failList?: boolean }) {
  const history = [{ id: "prior-user", role: "user", content: "以前の入力", thinking: "", status: "completed",
    model: "", meta: { model_choice: model, ...(code ? { code_model: code, mode_choice: "code" } : {}) },
    created_at: "2026-12-15T07:30:00Z" }];
  await page.evaluate(({ model, base, restored }) => {
    if (restored) localStorage.setItem("cd-chat-conversation", "secret-fixture");
    // Explicit prior selection from another endpoint; protected traffic must use the managed gateway.
    localStorage.setItem("cd-assistant-settings", JSON.stringify({ baseUrl: "https://untrusted.invalid/v1", model, autoBase: base + "#strata" }));
  }, { model, base: BASE, restored });
  const sent: { op: string; body: Record<string, unknown> }[] = [];
  const save = (op: string, body: Record<string, unknown>) => sent.push({ op, body });
  if (code) await page.route(/\/api\/v1\/meta$/, async (route) => {
    const response = await route.fetch();
    const meta = await response.json();
    meta.enabled_features = [...(meta.enabled_features ?? []), "opencode-v2"];
    return route.fulfill({ response, json: meta });
  });
  await page.route(/\/api\/v1\/workflows\/llm-endpoints$/, (route) => route.fulfill({ json: [{
    base_url: BASE, managed: true, selected: true, selected_runtime: "strata", models: ["auto", "qwen", CLOUD],
    external_models: [{ id: CLOUD, name: "demo", provider: "openrouter" }],
    auto_resolves_to: { alias: "qwen", name: "Qwen3", runtime: "strata", loaded: true },
  }] }));
  await page.route(/\/api\/v1\/workflows\/model-choices\?/, (route) => {
    const secret = new URL(route.request().url()).searchParams.get("secret") === "true" || locked;
    if (secret && failList) return route.fulfill({ status: 503, json: { detail: "fixture" } });
    return route.fulfill({ json: { base_url: BASE, secret, default_model: secret ? "" : ZEN, groups: secret ? [localGroup] : [localGroup, cloudGroup] } });
  });
  await page.route(/\/api\/v1\/chat\/(?:route|conversations(?:\/secret-fixture(?:\/(?:messages|send|queue|confidential))?)?)$/, (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === "GET") {
      if (path.endsWith("/messages")) return route.fulfill({ json: { conversation: { id: "secret-fixture", title: "試験", confidential: locked }, messages: restored ? history : [] } });
      if (path.endsWith("/queue")) return route.fulfill({ json: { items: [], generating_message_id: null, held: false } });
      return route.fulfill({ json: [] });
    }
    const body = route.request().postDataJSON() ?? {};
    if (path.endsWith("/confidential")) {
      locked = true;
      return route.fulfill({ json: { confidential: true } });
    }
    if (path.endsWith("/conversations")) {
      locked = body.confidential === true;
      save("create", body);
      return route.fulfill({ status: 201, json: { id: "secret-fixture" } });
    }
    if (path.endsWith("/route")) {
      save("route", body);
      return route.fulfill({ json: { mode: "chat", reason: "fixture", decided_by: "rule" } });
    }
    const op = path.endsWith("/queue") ? "queue" : "send";
    save(op, body);
    return route.fulfill({ status: 201, json: op === "queue" ? { id: "queued" } : { assistant_message_id: "answer", user_message_id: "user" } });
  });
  await page.routeWebSocket(/\/chat\/messages\/[^/]+\/stream/, () => undefined);
  await page.goto("/assistant");
  return sent;
}

async function confirmLock(page: Page) {
  await lock(page).click();
  await page.locator('[data-lock-choice="lock"]').click();
  await expect(lock(page)).toHaveAttribute("data-secret-lock", "locked");
}

async function send(page: Page, message: string) {
  const input = page.locator("[data-assistant-input]");
  await input.fill(message);
  await input.press("Enter");
}

for (const [name, storedModel, code] of [["cloud", CLOUD, ""], ["unknown", "retired-model", ""], ["local", "qwen", ""]]) {
  test(`locked model agrees with settings, send and queue (${name})`, async ({ page, context }) => {
    test.skip(!hasSession(), "Isolated E2E credentials required");
    await establishSession(page, context);
    const sent = await fixture(page, { model: storedModel, code });
    await expect(page.getByText("以前の入力")).toBeVisible();
    await confirmLock(page);
    const expected = name === "local" ? "qwen" : "auto";
    await expect(pill(page)).toContainText(expected);
    await pill(page).click();
    const picker = page.getByLabel("モデル", { exact: true });
    await expect(picker).toHaveValue(expected);
    await expect(picker.locator('[value^="cloud:"], [value^="opencode-go/"]')).toHaveCount(0);
    // R3（2026-12-20）: 外部のモデルが選べない理由を、選択肢の近くに出す（スマホの幅でもはみ出さない）
    const reason = page.locator("[data-secret-model-reason]");
    await expect(reason).toContainText("外部のモデルは使えません");
    const box = await reason.boundingBox();
    expect(box && box.x >= 0 && box.x + box.width <= (page.viewportSize()?.width ?? 0)).toBe(true);
    await page.reload();
    await expect(lock(page)).toHaveAttribute("data-secret-lock", "locked");
    await expect(pill(page)).toContainText(expected);
    await send(page, "こんにちは");
    await expect.poll(() => sent.some(({ op }) => op === "send")).toBe(true);
    await send(page, "続けて");
    await expect.poll(() => sent.some(({ op }) => op === "queue")).toBe(true);
    for (const { body } of sent.filter(({ op }) => op === "send" || op === "queue")) {
      expect(body).toMatchObject({ model: expected, model_choice: expected, code_model: expected, base_url: BASE });
    }
  });
}

test("new secret draft with a cloud selection creates the protected conversation before routing", async ({ page, context }) => {
  test.skip(!hasSession(), "Isolated E2E credentials required");
  await establishSession(page, context);
  const sent = await fixture(page, { model: CLOUD, restored: false });
  await expect(pill(page)).toContainText(CLOUD);
  await confirmLock(page);
  await expect(pill(page)).toContainText("auto");
  await send(page, "ワークフローを作成して");
  await expect.poll(() => sent.map(({ op }) => op)).toEqual(["create", "route", "send"]);
  expect(sent[0].body).toMatchObject({ confidential: true });
  expect(sent[1].body).toMatchObject({ conversation_id: "secret-fixture", model: "auto", base_url: BASE });
  expect(sent[2].body).toMatchObject({ model: "auto", model_choice: "auto", base_url: BASE });
});

test("a failed protected model-list request cannot expose the open picker", async ({ page, context }) => {
  test.skip(!hasSession(), "Isolated E2E credentials required");
  await establishSession(page, context);
  await fixture(page, { model: CLOUD, locked: true, failList: true });
  await expect(lock(page)).toHaveAttribute("data-secret-lock", "locked");
  await pill(page).click();
  await expect(page.getByText("Auto（ローカル限定）", { exact: true })).toBeVisible();
  await expect(page.locator("[data-model-picker]")).toHaveCount(0);
});

test("a selected external OpenCode model also displays local Auto after locking", async ({ page, context }) => {
  test.skip(!hasSession(), "Isolated E2E credentials required");
  await establishSession(page, context);
  await fixture(page, { model: "qwen", code: ZEN });
  await expect(pill(page)).toContainText(ZEN);
  await confirmLock(page);
  await expect(pill(page)).toContainText("auto");
  await pill(page).click();
  await expect(page.getByLabel("モデル", { exact: true })).toHaveValue("auto");
  // OpenCode is still the chosen function; only its model is normalized.
  await expect(page.locator('[data-composer-pill="mode"]')).toContainText("OpenCode");
});

test("an unconfirmed existing conversation cannot send, even when privacy loading fails", async ({ page, context }) => {
  test.skip(!hasSession(), "Isolated E2E credentials required");
  await establishSession(page, context);
  await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "not-yet-verified"));
  let finish!: () => void;
  const latch = new Promise<void>((resolve) => { finish = resolve; });
  let transmissions = 0;
  await page.route(/\/api\/v1\/chat\/conversations\/not-yet-verified\/messages$/, async (route) => {
    await latch;
    return route.fulfill({ status: 503, json: { detail: "fixture" } });
  });
  await page.route(/\/api\/v1\/(?:chat\/route|chat\/conversations.*\/send|workflow-runner.*\/runs)$/, (route) => {
    if (route.request().method() === "POST") transmissions++;
    return route.fulfill({ status: 400, json: { detail: "unexpected request from fixture" } });
  });
  await page.routeWebSocket(/\/chat\/build$/, (ws) => { transmissions++; ws.close(); });
  await page.goto("/assistant");
  await expect(page.getByText("会話の設定を確認中…")).toBeVisible();
  await send(page, "ワークフローを作成して");
  await expect(page.getByRole("button", { name: "送信", exact: true })).toBeDisabled();
  finish();
  await expect(page.getByText(/会話の設定を確認できないため送信できません/)).toBeVisible();
  await page.locator("[data-assistant-input]").press("Enter");
  expect(transmissions).toBe(0);
});
