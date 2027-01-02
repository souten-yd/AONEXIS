import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

/** 目的: 「何台あっても 1 台として使う」の段 2 の画面。設定 ›「まかせ方」で、ふだん決める設定が 2 つ（休んでいる機械・家の外の AI）だけになり、
 *        まだ選んでいない人には休んでいる機械の決め方を 1 回だけ聞き、断られた選択は前のままで訳と直す所が出ること。前に決めた指定は
 *        「自分で決めた物」に並んで 1 押しでおまかせに戻せ、前からある細かい面（早見表・仕事の配り方・別の機械）は「くわしく」から前と同じ URL で開けること。
 *        機械の様子は、どの画面でも 1 つの言葉の表（休んでいます／応答がありません／届きません／起こしています）で言い、「寝ています」「眠っている」が残らないこと。
 *        「聞いてから」の断り（needs_ask）を受けた頼みは、その場の 1 つの部品で答えられ、答えた後に同じ頼みが送り直されること。
 *  評価: API（/placement/prefs・/placement/pins・/placement/asks・/placement・/inference-nodes）を作り物の記録に差し替えて実画面で見る。
 *        PC の 1440px とスマートフォンの 390px で横にはみ出さず、押す所は 44px 以上。明るい・暗い見た目の写真を一時の置き場に残す。
 *  対象: route:/settings/prefs, file:frontend/src/features/placement/PrefsSettings.tsx, file:frontend/src/features/placement/Pins.tsx,
 *        file:frontend/src/features/placement/AskDock.tsx, file:frontend/src/features/placement/asks.ts, file:frontend/src/features/machines/MachineParts.tsx,
 *        file:frontend/src/features/machines/mood.ts, file:frontend/src/features/settings/registry.ts, file:frontend/src/api/client.ts
 *  根拠: 2027-01-02 利用者「設定を最低限にして、複数の PC を 1 台のように意識せず使えるリッチな UI/UX。モバイルと PC それぞれに最適化」。設計は docs/design-one-computer.md の 3 節・8 節・9 の段 2 */

const SHOTS = "test-results/stage2";      // 写真の置き場（見た目を人が確かめる）
const SIZES = [[1440, 900, "pc"], [390, 844, "sp"]] as const;

type Prefs = { wake: string; outside: string; chosen: { wake: boolean; outside: boolean }; outside_available: boolean; outside_limit: { set: boolean; where: string }; wake_limit: number };
const pins = () => [
  { id: "usage:news", title: "ニュースのまとめ", text: "あかり（小さいモデル） で動かします。戻すと、この機械を先に使い、埋まっていれば空いている機械へ回します", where: "/settings/usage",
    reset: { method: "PUT", path: "/models/usage-placement/news", body: { mode: "auto" } } },
  { id: "child-model", title: "子エージェントのモデル", text: "親のモデルの枠が足りないとき、子エージェントを空いている別のモデルへ回します。戻すと、親と同じモデルで動きます", where: "/settings/dev",
    reset: { method: "PUT", path: "/opencode/workflow", body: { child_mode: "parent" } } },
  { id: "addon:paint", title: "絵を作る Add-on", text: "くら の物を借りて動かします。この機械には入っていないので、借りるのをやめると使えなくなります", where: "/settings/placement", reset: null },
];

const power = { wake: "wol", mac_address: "", broadcast: "", wake_port: 9, wake_timeout_s: 120, auto_wake: false, keep_asleep: false, can_suspend: true, idle_suspend_min: 0 };
const node = (id: string, name: string, extra: Record<string, unknown>) => ({
  id, name, base_url: `https://${id}.example.test:8443`, kind: "linux", trust: "home_lan", effective_trust: "home_lan", trust_reason: "", has_key: true, models: ["model-a"], slots: 2, slots_total: 2, slots_busy: 0,
  on_demand: false, enabled: true, status: "up", rest: "", rest_text: "", seen_at: 1_800_000_000, latency_ms: 12, power, ...extra,
});
const nodes = () => ({
  local: node("local", "あかり", { kind: "mac", trust: "local", effective_trust: "local", power: { ...power, wake: "none" } }),
  nodes: [
    node("kura", "くら", { status: "asleep", rest: "resting", rest_text: "休んでいます", wake_on: true }),
    node("asobi", "あそび", { status: "asleep", rest: "silent", rest_text: "応答がありません（休んでいるか、電源が切れています）" }),
    node("hanare", "はなれ", { status: "asleep", rest: "unreachable", rest_text: "届きません（起こしましたが、応答しませんでした）", last_error: "connect timeout" }),
    node("niwa", "にわ", { status: "waking", warming: true, wake_why: "この長さの頼みが収まるモデルが、起きている機械にありません" }),
  ],
  settings: { chat_main_node: "" }, decisions: [],
});
const facts = { wakeable: true, waking: false, failing: false, games: false as boolean | null, auto: false, kept: false, count: 0 };
const machines = [
  { id: "local", name: "あかり", here: true, os: "mac", arch: "arm64", awake: true, wakeable: false, wake_s: null, cores: 10, load: 1.2, memory_free_gb: 18, memory_total_gb: 64,
    slots: { total: 2, busy: 0 }, tools: {}, allows: { work: true, teams: true, addons: [] }, hand: true, permission: "approved", reason: "" },
  { id: "kura", name: "くら", here: false, os: "linux", arch: "x86_64", awake: false, wakeable: true, wake_s: 41.6, cores: 32, load: null, memory_free_gb: null, memory_total_gb: 128, rest: "resting", rest_text: "休んでいます", seen_at: 1_800_000_000, wake_note: "使う前に、起こしてよいか聞きます", facts,
    slots: null, tools: {}, allows: { work: true, teams: true, addons: [] }, hand: true, permission: "approved", reason: "" },
  { id: "asobi", name: "あそび", here: false, os: "linux", arch: "x86_64", awake: false, wakeable: true, wake_s: null, cores: 16, load: null, memory_free_gb: null, memory_total_gb: 32, rest: "silent", rest_text: "応答がありません（休んでいるか、電源が切れています）", seen_at: 1_800_000_000, wake_note: "ゲームをする機械なので、起こすのは、人の待つ仕事がほかの機械では足りないときだけです", facts: { ...facts, games: true },
    slots: null, tools: {}, allows: { work: true, teams: false, addons: [] }, hand: true, permission: "approved", reason: "" },
  { id: "hanare", name: "はなれ", here: false, os: "linux", arch: "x86_64", awake: false, wakeable: true, wake_s: null, cores: 8, load: null, memory_free_gb: null, memory_total_gb: 16, rest: "silent", rest_text: "応答がありません（休んでいるか、電源が切れています）", seen_at: null, wake_note: "ゲームをする機械かを、まだ確かめていないので、起こすのを控えます（その機械の AONEXIS を更新して 1 度つなぐと分かります）", facts: { ...facts, games: null },
    slots: null, tools: {}, allows: { work: true, teams: false, addons: [] }, hand: true, permission: "approved", reason: "" },
  { id: "niwa", name: "にわ", here: false, os: "linux", arch: "x86_64", awake: false, wakeable: true, wake_s: 30, cores: 8, load: null, memory_free_gb: null, memory_total_gb: 16, rest: "resting", rest_text: "休んでいます", seen_at: null, wake_note: "この 24 時間に 12 回起こそうとしたので、自動ではもう起こしません（機械を傷めないため）", facts: { ...facts, count: 12 },
    slots: null, tools: {}, allows: { work: true, teams: false, addons: [] }, hand: true, permission: "approved", reason: "" },
];
const here = { machine: "local", ok: true, reason: "" }, kura = { machine: "kura", ok: true, reason: "" };
const kinds = () => [
  { kind: "check", modes: ["auto", "fixed"], label: "試験・確認のコマンド", setting: { mode: "auto", machines: [] as string[], spread: "auto", wake: true }, now: { machines: ["local"], why: "空き枠があり、すぐ始められます", ask: ["kura"] }, choices: [here, kura] },
];
const ask = (what: "wake" | "outside") => ({ id: what === "wake" ? "a1" : "b1", what, target: what === "wake" ? "kura" : "big-model", name: what === "wake" ? "くら" : "big-model",
  text: what === "wake" ? "くら を起こして使いますか（起こす前に聞く設定です）" : "この頼みを、家の外の AI（big-model）へ送りますか。送るのは今回だけです", code: "ask", answerable: true, who: "", wake_s: what === "wake" ? 41.6 : null, turn: "", at: 1_800_000_000, until: 1_800_000_600 });

/** 作り物のサーバー。state を変えると、次の答えが変わる。 */
async function fake(page: Page, start: Partial<Prefs> = {}) {
  const state = {
    prefs: { wake: "never", outside: "ask", chosen: { wake: false, outside: false }, outside_available: true, outside_limit: { set: false, where: "/settings/runpod" }, wake_limit: 12, ...start } as Prefs,
    pins: pins(), kinds: kinds(), puts: [] as Record<string, unknown>[], resets: [] as string[], answers: [] as string[], listed: [] as ReturnType<typeof ask>[],
    refuse: null as null | { message: string; where: string },
    /** 次の「配り方を変える」頼みに返す問い（1 回だけ）と、送り直しの見出し・送り直しを止める栓 */
    needs: null as null | ReturnType<typeof ask>, forbid: false, asked: false, resent: [] as (string | null)[], gate: null as null | Promise<void>, still: false,
  };
  await page.route("**/api/v1/placement", (r) => r.fulfill({ json: { machines, kinds: state.kinds } }));
  await page.route("**/api/v1/placement/*", (r) => {
    const body = r.request().postDataJSON() as Record<string, unknown>;
    return r.fulfill({ json: { machines, kinds: state.kinds.map((k) => ({ ...k, setting: body, now: { machines: body.machines as string[], why: "この機械に決めています" } })) } });
  });
  await page.route("**/api/v1/placement/check", async (r) => {
    const body = r.request().postDataJSON() as Record<string, unknown>;
    const no = await r.request().headerValue("x-placement-wake");
    const refuse = () => r.fulfill({ status: 409, json: { detail: { code: "needs_ask", message: `${state.needs!.name}: 起こす前に聞く設定です`, ask: state.needs, error: { code: "needs_ask", type: "needs_ask", message: "", ask: state.needs } } } });
    if (state.needs && !state.asked) { state.asked = true; return refuse(); }      // はじめの頼み: 何もせずに、聞く
    if (state.needs) {                                                             // 答えた後の送り直し
      state.resent.push(no);
      if (state.still) return refuse();
      if (state.gate && !no) await state.gate;
    }
    state.kinds[0].setting = body as typeof state.kinds[0]["setting"];
    state.kinds[0].now = { machines: body.machines as string[], why: "この機械に決めています" };
    return r.fulfill({ json: { machines, kinds: state.kinds } }).catch(() => undefined);      // 待つのをやめた頼みは、もう閉じている
  });
  await page.route("**/api/v1/placement/prefs", (r) => {
    if (r.request().method() !== "PUT") return r.fulfill({ json: state.prefs });
    const body = r.request().postDataJSON() as Record<string, string>;
    state.puts.push(body);
    if (state.refuse) return r.fulfill({ status: 422, json: { detail: { code: "prefs_refused", ...state.refuse } } });
    if (body.wake) { state.prefs.wake = body.wake; state.prefs.chosen.wake = true; }
    if (body.outside) { state.prefs.outside = body.outside; state.prefs.chosen.outside = true; }
    return r.fulfill({ json: state.prefs });
  });
  await page.route("**/api/v1/placement/pins", (r) => r.fulfill({ json: { pins: state.pins } }));
  await page.route("**/api/v1/placement/asks", (r) => r.fulfill({ json: { asks: state.listed } }));
  await page.route("**/api/v1/placement/asks/*", (r) => {
    const id = new URL(r.request().url()).pathname.split("/").pop()!;
    if (state.forbid) return r.fulfill({ status: 403, json: { detail: "くら: 答えられるのは、設定を管理できる人です" } });
    const yes = (r.request().postDataJSON() as { yes: boolean }).yes;
    state.answers.push(`${id}:${yes}`);
    state.listed = state.listed.filter((one) => one.id !== id);
    return r.fulfill({ json: { ok: yes, what: id === "a1" ? "wake" : "outside", target: "kura" } });
  });
  await page.route("**/api/v1/models/usage-placement/news", (r) => { state.resets.push(`${r.request().method()} ${JSON.stringify(r.request().postDataJSON())}`); state.pins = state.pins.filter((p) => p.id !== "usage:news"); return r.fulfill({ json: {} }); });
  await page.route("**/api/v1/models/usage-placement", (r) => r.fulfill({ json: { usages: [], nodes: [], ledger: [], conditions: [], lasts: ["auto", "local", "wait", "refuse"] } }));
  await page.route("**/api/v1/inference-nodes", (r) => r.fulfill({ json: nodes() }));
  await page.route("**/api/v1/addon-borrow", (r) => r.fulfill({ json: { borrowed: [], machines: [] } }));
  return state;
}

/** 横にはみ出さない・見えている押す所が 44px 以上。 */
async function tidy(page: Page, inside: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  const small = await page.locator(inside).locator("button, a[href]").evaluateAll((all) => all.filter((el) => (el as HTMLElement).offsetParent !== null)
    .map((el) => ({ text: (el.textContent ?? "").trim().slice(0, 20), h: Math.round(el.getBoundingClientRect().height) })).filter((one) => one.h < 44));
  expect(small).toEqual([]);
}

async function shot(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
}

/** 押す・選ぶ・入れる部品の数（見えている物。行き先へ進むだけのリンクは数えない）。 */
const controls = (page: Page, inside: string) => page.locator(inside).locator("button, input, select, textarea").evaluateAll((all) => all.filter((el) => (el as HTMLElement).offsetParent !== null).length);

test.beforeEach(async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await presetExpert(page, false);
  await establishSession(page, context);
});

for (const [width, height, name] of SIZES) {
  test(`まかせ方: 決めるのは 2 つ。初めは休んでいる機械を 1 回聞き、断りは前のままで訳が出る（${width}px）`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ colorScheme: "dark" });
    const state = await fake(page);
    await page.goto("/settings/prefs");
    const prefs = page.getByTestId("prefs");
    await expect(prefs.locator("[data-prefs-lead]")).toContainText("この 2 つだけ");
    await expect(page.getByTestId("settings-page")).toHaveAttribute("data-face", "prefs");
    await expect(page.locator("[data-settings-faces]")).toHaveCount(0);           // ふだんは、面の札を並べない
    await expect(prefs.locator("[data-pref]")).toHaveCount(2);

    // まだ選んでいない: 1 回だけ聞く形。どれも押されていず、前のとおりに動いていると言う
    const wake = prefs.locator('[data-pref="wake"]');
    await expect(wake).toHaveAttribute("data-first-time", "");
    await expect(wake).toContainText("はじめに、1 つだけ決めてください");
    await expect(wake.locator('button[aria-pressed="true"]')).toHaveCount(0);
    await expect(wake.locator("[data-pref-now]")).toContainText("まだ選んでいません。選ぶまでは、前のとおりに動きます（いまは「起こさない」に近い動きです）");
    await expect(wake.getByRole("button", { name: /自動で起こす/ })).toContainText("おすすめ");
    // どれを選んでも同じ決まり（上限・ゲームをする機械）は、畳んで 1 か所に
    await wake.locator("[data-pref-rules] summary").click();
    await expect(wake.locator("[data-pref-rules]")).toContainText("機械ごとに 24 時間で 12 回まで（機械を傷めないため）。使い切った機械は、聞かずに断ります");
    await expect(wake.locator("[data-pref-rules]")).toContainText("ゲームをする機械は最後に使い、ほかの機械では足りない時だけ起こします");
    await wake.locator("[data-pref-rules] summary").click();
    const outside = prefs.locator('[data-pref="outside"]');
    await expect(outside.getByRole("button", { name: "聞いてから" })).toHaveAttribute("aria-pressed", "true");
    await expect(outside.locator("[data-pref-unchosen]")).toHaveText("まだ選んでいません（前のとおりに動いています）");
    await expect(outside.locator("[data-pref-limit]")).toHaveAttribute("href", "/settings/runpod");
    await tidy(page, "[data-testid='prefs']");
    await shot(page, `${name}-prefs-first-dark`);

    // 選ぶとすぐ効く（保存のボタンは無い）。聞く形は消える
    await wake.getByRole("button", { name: /自動で起こす/ }).click();
    await expect(wake.getByRole("button", { name: "自動で起こす" })).toHaveAttribute("aria-pressed", "true");
    await expect(wake).not.toHaveAttribute("data-first-time", "");
    await expect(wake.locator("[data-pref-now]")).toContainText("要る時に、休んでいる機械を起こして使います");
    expect(state.puts).toEqual([{ wake: "auto" }]);
    await expect(prefs.getByRole("button", { name: /保存/ })).toHaveCount(0);

    // 断られた選択: 前のままで、訳と直す所が出る
    state.refuse = { message: "「上限まで自動」には、RunPod の 1 日の上限が要ります", where: "/settings/runpod" };
    await outside.getByRole("button", { name: "上限まで自動" }).click();
    await expect(outside.locator("[data-pref-refused]")).toContainText("「上限まで自動」には、RunPod の 1 日の上限が要ります");
    await expect(outside.locator("[data-pref-refused] a")).toHaveAttribute("href", "/settings/runpod");
    await expect(outside.getByRole("button", { name: "聞いてから" })).toHaveAttribute("aria-pressed", "true");
    state.refuse = null;
    await outside.getByRole("button", { name: "使わない" }).click();
    await expect(outside.getByRole("button", { name: "使わない" })).toHaveAttribute("aria-pressed", "true");
    await expect(outside.locator("[data-pref-unchosen]")).toHaveCount(0);
    await expect(outside.locator("[data-pref-refused]")).toHaveCount(0);
    expect(state.puts.at(-1)).toEqual({ outside: "never" });

    // 自分で決めた物: 1 押しで戻す。戻す口の無い行は、その設定へ送る
    const list = page.getByTestId("pins");
    await expect(list.locator("[data-pin]")).toHaveCount(3);
    await expect(list).toContainText("3 件");
    await expect(list.locator('[data-pin="addon:paint"] a')).toHaveAttribute("href", "/settings/placement");
    await list.getByRole("button", { name: "ニュースのまとめ を、おまかせに戻す" }).click();
    await expect(list.locator("[data-pin]")).toHaveCount(2);
    expect(state.resets).toEqual(['PUT {"mode":"auto"}']);
    await tidy(page, "[data-testid='prefs']");
    await shot(page, `${name}-prefs-dark`);
    await page.emulateMedia({ colorScheme: "light" });
    await shot(page, `${name}-prefs-light`);

    // ふだん決める部品の数: 2 つの設定（3 択 × 2）
    expect(await controls(page, "[data-testid='prefs'] [data-pref]")).toBe(6);
  });

  test(`くわしく: 前の細かい面は消さずに移り、前の URL でそのまま開く（${width}px）`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await fake(page, { wake: "auto", chosen: { wake: true, outside: true } });
    await page.goto("/settings/prefs");
    const more = page.getByTestId("prefs-details");
    await expect(more.getByRole("link")).toHaveCount(3);
    for (const [face, label] of [["ai-map", "早見表"], ["placement", "仕事の配り方"], ["nodes", "別の機械"]]) await expect(more.locator(`a[href="/settings/${face}"]`)).toContainText(label);
    await more.locator('a[href="/settings/placement"]').click();
    await expect(page.getByTestId("settings-page")).toHaveAttribute("data-face", "placement");
    await expect(page.locator("[data-settings-categories] a[aria-current='page']")).toContainText("まかせ方");
    await expect(page.locator("[data-settings-faces] a")).toHaveText(["早見表", "仕事の配り方", "別の機械"]);      // くわしくの面どうしの札
    if (width >= 768) await expect(page.locator("[data-settings-detail]")).toContainText("前からある細かい設定です");
    else await expect(page.locator("[data-settings-breadcrumb]")).toHaveText("AI とニュース › くわしく");      // 携帯は縦を使わない: 上の 1 行だけ
    // 起こすかどうかは「まかせ方」の 1 つが決める（種類ごとの切り替えは、選んだ後は出さない）
    await page.locator('[data-placement-kind="check"]').getByRole("button", { name: /動かし方/ }).click();
    await expect(page.locator("[data-placement-wake-moved]")).toContainText("まかせ方 で決めています（いま: 自動で起こす）");
    await expect(page.getByRole("checkbox", { name: /休んでいる機械を起こす/ })).toHaveCount(0);
    await (width >= 768 ? page.locator("[data-settings-detail] a") : page.locator("[data-settings-categories] a[aria-current='page']")).click();
    await expect(page.getByTestId("settings-page")).toHaveAttribute("data-face", "prefs");
    // 前の URL
    for (const face of ["nodes", "ai-map"]) {
      await page.goto(`/settings/${face}`);
      await expect(page.getByTestId("settings-page")).toHaveAttribute("data-face", face);
      await expect(page.locator("[data-settings-categories] a[aria-current='page']")).toContainText("まかせ方");
    }
    // 検索でも、移った先が分かる
    await page.getByRole("searchbox", { name: "設定を検索" }).fill("休んでいる機械");
    await expect(page.getByTestId("settings-search-results").locator("[data-search-hit]").first()).toContainText("AI とニュース › まかせ方");
    await page.getByRole("searchbox", { name: "設定を検索" }).fill("別の機械を登録");
    await expect(page.getByTestId("settings-search-results").locator("[data-search-where]").first()).toHaveText("AI とニュース › まかせ方 › くわしく › 別の機械");
  });
}

test("まかせ方: 家の外の AI の鍵が無ければ、その行を出さない。管理の権限が無い人には、見えるだけ", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await fake(page, { wake: "ask", outside: "never", chosen: { wake: true, outside: false }, outside_available: false });
  await page.goto("/settings/prefs");
  const prefs = page.getByTestId("prefs");
  await expect(prefs.locator("[data-prefs-lead]")).toContainText("この 1 つだけ");
  await expect(prefs.locator("[data-pref]")).toHaveCount(1);
  await expect(prefs.locator('[data-pref="wake"]').getByRole("button", { name: "聞いてから" })).toHaveAttribute("aria-pressed", "true");

  await page.route("**/api/v1/auth/me", async (route) => { const r = await route.fetch(); const me = await r.json(); return route.fulfill({ json: { ...me, permissions: (me.permissions as string[]).filter((p) => p !== "settings.manage") } }); });
  state.prefs.outside_available = true;
  await page.goto("/settings/prefs");
  await expect(prefs.locator("[data-prefs-readonly]")).toContainText("変えるには、設定を管理する権限が要ります");
  await expect(prefs.locator("[data-pref]")).toHaveCount(2);
  for (const button of await prefs.locator("[data-pref] button").all()) await expect(button).toBeDisabled();
  await expect(page.getByTestId("pins")).toHaveCount(0);
  await expect(page.getByTestId("prefs-details")).toHaveCount(0);
  await expect(prefs.locator("[data-prefs-more]")).toBeVisible();
  expect(state.puts).toEqual([]);
  await shot(page, "sp-prefs-readonly");
});

test("様子の言葉は 1 つの表から: 休ませた記録がある時だけ「休んでいます」。寝ています・眠っている が残らない", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1400 });
  await fake(page, { wake: "ask", chosen: { wake: true, outside: true } });
  await presetExpert(page, true);
  await page.goto("/settings/nodes");
  const row = (id: string) => page.getByTestId(`node-${id}`);
  await expect(row("kura").locator("[data-node-state]")).toHaveText("休んでいます");
  await expect(row("kura").locator("[data-node-state]")).toHaveAttribute("data-node-state", "resting");
  await expect(row("kura").getByRole("button", { name: "起こす", exact: true })).toBeVisible();
  await expect(row("asobi").locator("[data-node-state]")).toHaveText("応答がありません");
  await expect(row("asobi").locator("[data-node-rest]")).toContainText("応答がありません（休んでいるか、電源が切れています）・最後に見たのは");
  await expect(row("asobi").getByRole("button", { name: "起こしてみる", exact: true })).toBeVisible();
  await expect(row("hanare").locator("[data-node-state]")).toHaveText("届きません");
  await expect(row("hanare").getByRole("button", { name: "もう一度起こす", exact: true })).toBeVisible();
  await expect(row("niwa").locator("[data-node-state]")).toHaveText("起こしています");
  await expect(row("niwa").locator("[data-node-why]")).toHaveText("起こしている訳: この長さの頼みが収まるモデルが、起きている機械にありません");
  // 形は様子ごとに違う（色だけで伝えない）
  for (const [id, mood] of [["kura", "resting"], ["asobi", "silent"], ["hanare", "unreachable"], ["niwa", "waking"]]) await expect(row(id).locator(`[data-mood-dot="${mood}"]`)).toHaveCount(1);
  // 機械ごとの例外は、「まかせ方」を選んだ後だけ
  // 機械ごとに起こしてよいかは、くわしくの中の 1 つの切り替え（「まかせ方」を選んだ後は、入 = まかせ方のとおり。切 = この機械だけ起こさない）
  const auto = row("kura").getByRole("checkbox", { name: "休んでいたら自動で起こす" });
  await expect(auto).toHaveCount(1);
  await expect(auto).toBeChecked();
  await expect(row("kura")).toContainText("入の間は、「まかせ方」の「休んでいる機械」のとおりに起こします");
  await expect(page.locator("body")).not.toContainText(/寝ています|寝ている|眠っている|眠っています|スリープ中/);
  await shot(page, "pc-nodes-words");

  await page.goto("/settings/placement");
  const kura = page.locator('[data-placement-machine="kura"]');
  await expect(kura).toContainText("休んでいます・起こすと約 42 秒。使う前に、起こしてよいか聞きます");
  await expect(kura.locator("[data-machine-mood]")).toHaveAttribute("data-machine-mood", "resting");
  await expect(page.locator('[data-placement-machine="asobi"]')).toContainText("応答がありません（休んでいるか、電源が切れています）");
  // 選ぶ前でも変わらない決まりが、機械の行で分かる: ゲームをする機械は最後・分からない機械は控える・24 時間の上限
  await expect(page.locator('[data-placement-machine="asobi"]')).toContainText("ゲームをする機械なので、起こすのは、人の待つ仕事がほかの機械では足りないときだけです");
  await expect(page.locator('[data-placement-machine="hanare"]')).toContainText("ゲームをする機械かを、まだ確かめていないので、起こすのを控えます");
  await expect(page.locator('[data-placement-machine="niwa"]')).toContainText("この 24 時間に 12 回起こそうとしたので、自動ではもう起こしません（機械を傷めないため）");
  // 聞けば使える機械は、今頼むとどうなるかの行に出る
  await expect(page.locator('[data-placement-kind="check"] [data-placement-asks]')).toContainText("くら は、使う前に起こしてよいか聞きます");
  await expect(page.locator("body")).not.toContainText(/寝ています|寝ている|眠っている|眠っています|スリープ中/);
});

for (const [width, height, name] of SIZES) {
  test(`聞く形: needs_ask を受けた頼みは、その場の 1 つの部品で答え、同じ頼みを送り直す（${width}px）`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ colorScheme: width < 768 ? "dark" : "light" });
    const state = await fake(page, { wake: "ask", chosen: { wake: true, outside: true } });
    await page.goto("/settings/placement");
    const kind = page.locator('[data-placement-kind="check"]');
    const dock = page.getByTestId("ask-dock");
    await expect(dock).toHaveCount(0);

    // 起こす: 問い → 「起こす（約 42 秒）」→ 起きるのを待つ帯 → 終わると消え、頼みは通っている
    let open = () => {};
    state.needs = ask("wake"); state.gate = new Promise<void>((resolve) => { open = resolve; });
    await kind.getByRole("button", { name: "くら", exact: true }).click();
    await expect(dock.locator("#ask-dock-text")).toHaveText("くら を起こして使いますか（起こす前に聞く設定です）");
    await expect(dock.locator("[data-ask-yes]")).toHaveText("起こす（約 42 秒）");
    await expect(dock.locator("[data-ask-no]")).toHaveText("起こさずに、いまある力で");
    const box = (await dock.locator("section").boundingBox())!, yes = (await dock.locator("[data-ask-yes]").boundingBox())!, no = (await dock.locator("[data-ask-no]").boundingBox())!;
    expect(yes.height).toBeGreaterThanOrEqual(44); expect(no.height).toBeGreaterThanOrEqual(44);
    expect(box.y + box.height).toBeLessThanOrEqual(height);
    expect(box.y + box.height).toBeGreaterThan(height - 60);                    // 下の端（指の届く所）
    if (width < 768) expect(yes.y).toBeGreaterThan(no.y);                       // 「はい」が、親指にいちばん近い下
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await shot(page, `${name}-ask-wake`);
    await dock.locator("[data-ask-yes]").click();
    await expect(dock).toHaveAttribute("data-phase", "waiting");
    await expect(page.getByTestId("waking-bar")).toContainText("くら を起こしています（あと約 42 秒）。起きたら、そのまま進めます。");
    await expect(page.getByTestId("waking-bar").getByRole("button", { name: "待たずに、いまある力で" })).toBeVisible();
    await shot(page, `${name}-ask-waiting`);
    open();
    await expect(dock).toHaveCount(0);
    await expect(kind.getByRole("button", { name: "くら", exact: true })).toHaveAttribute("aria-pressed", "true");
    expect(state.answers).toEqual(["a1:true"]);
    expect(state.resent).toEqual([null]);                                       // 同じ頼みを 1 回だけ送り直した

    // 待たずに、いまある力で: 待つのをやめて、起こさない印を付けて送り直す
    Object.assign(state, { asked: false, answers: [], resent: [], needs: ask("wake"), gate: new Promise<void>(() => {}) });
    await kind.getByRole("button", { name: "この機械", exact: true }).click();
    await dock.locator("[data-ask-yes]").click();
    await page.getByTestId("waking-bar").getByRole("button", { name: "待たずに、いまある力で" }).click();
    await expect(dock).toHaveCount(0);
    expect(state.resent).toEqual([null, "no"]);

    // 起こさずに: 問いに「いいえ」→ 起こさない印で送り直す。サーバーがまだ聞いてくるなら、進めていないと、その場所に出す
    Object.assign(state, { asked: false, answers: [], resent: [], needs: ask("wake"), gate: null });
    await kind.getByRole("button", { name: "くら", exact: true }).click();
    await dock.locator("[data-ask-no]").click();
    await expect(dock).toHaveCount(0);
    expect(state.answers).toEqual(["a1:false"]);
    expect(state.resent).toEqual(["no"]);
    Object.assign(state, { asked: false, answers: [], resent: [], needs: ask("wake"), still: true });
    await kind.getByRole("button", { name: "この機械", exact: true }).click();
    await dock.locator("[data-ask-no]").click();
    await expect(kind.getByRole("alert")).toContainText("くら を起こさなかったので、この頼みは進めていません。");
    await expect(dock).toHaveCount(0);

    // 家の外へ送る: 「やめる」なら送り直さず、やめたと伝える
    Object.assign(state, { asked: false, answers: [], resent: [], needs: ask("outside"), still: false });
    await kind.getByRole("button", { name: "くら", exact: true }).click();
    await expect(dock.locator("[data-ask-yes]")).toHaveText("送る");
    await expect(dock.locator("[data-ask-no]")).toHaveText("やめる");
    await shot(page, `${name}-ask-outside`);
    await dock.locator("[data-ask-no]").click();
    await expect(kind.getByRole("alert")).toContainText("家の外の AI へは送らずに、やめました。");
    expect(state.answers).toEqual(["b1:false"]);
    expect(state.resent).toEqual([]);
  });
}

test("聞く形: 失敗の文だけが返る頼み（コマンド・チーム・Add-on・流れの途中）の問いは、一覧から同じ部品に出る", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  // 「自動で起こす」でも、上限を超えた機械・ゲームをする機械では聞くことがあるので、一覧はいつも見る
  const state = await fake(page, { wake: "auto", outside: "never", chosen: { wake: true, outside: true } });
  state.listed = [ask("wake")];
  await page.goto("/settings/prefs");
  const dock = page.getByTestId("ask-dock");
  await expect(dock.locator("#ask-dock-text")).toHaveText("くら を起こして使いますか（起こす前に聞く設定です）");
  await expect(dock).toContainText("答えた後に、もう一度頼んでください");
  await expect(dock.locator("[data-ask-no]")).toHaveText("起こさない");
  await dock.locator("[data-ask-yes]").click();
  await expect(dock).toHaveCount(0);
  expect(state.answers).toEqual(["a1:true"]);
});

test("聞く形: 自分では答えられない問い（管理者だけが答えられる物）は、だれに頼むかを 1 文で出し、進めていないと伝える", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await fake(page, { wake: "ask", chosen: { wake: true, outside: true } });
  await page.goto("/settings/placement");
  const kind = page.locator('[data-placement-kind="check"]');
  const dock = page.getByTestId("ask-dock");
  // はじめから答えられないと分かっている問い: 「はい・いいえ」を出さない
  state.needs = { ...ask("wake"), code: "kept", answerable: false, who: "設定を管理できる人" };
  await kind.getByRole("button", { name: "くら", exact: true }).click();
  await expect(dock.locator("[data-ask-else]")).toHaveText("くら を起こしてよいかは、設定を管理できる人が決めます。その人に頼んでください。");
  await expect(dock.locator("[data-ask-yes]")).toHaveCount(0);
  await dock.locator("[data-ask-close]").click();
  await expect(dock).toHaveCount(0);
  await expect(kind.getByRole("alert")).toContainText("設定を管理できる人が決めます。その人に頼んでください。この頼みは進めていません。");
  expect(state.answers).toEqual([]);
  // 答えたら断られた（403）: 同じ 1 文へ替わる
  Object.assign(state, { asked: false, needs: ask("wake"), forbid: true });
  await kind.getByRole("button", { name: "この機械", exact: true }).click();
  await dock.locator("[data-ask-yes]").click();
  await expect(dock.locator("[data-ask-else]")).toHaveText("くら: 答えられるのは、設定を管理できる人です");      // サーバーの訳を、そのまま
  await dock.locator("[data-ask-close]").click();
  await expect(kind.getByRole("alert")).toContainText("くら: 答えられるのは、設定を管理できる人です。この頼みは進めていません。");
  await expect(dock).toHaveCount(0);
  expect(state.resent).toEqual([]);
});

for (const [width, height] of [[390, 844], [320, 568]] as const) {
  test(`聞く形: スマホの 1 画面のホームでも、問いは下の端に収まり、はみ出さない（${width}×${height}）`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const state = await fake(page, { wake: "ask", chosen: { wake: true, outside: true } });
    state.listed = [ask("wake")];
    await page.goto("/");
    const dock = page.getByTestId("ask-dock");
    await expect(dock.locator("[data-ask-yes]")).toHaveText("起こす（約 42 秒）");
    const box = (await dock.locator("section").boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(width);
    expect(box.y + box.height).toBeLessThanOrEqual(height);
    expect(box.height).toBeLessThanOrEqual(height * 0.45);                      // ホームの上の半分（待っている事・機械）は見えたまま
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await shot(page, `sp-home-ask-${width}`);
    await dock.locator("[data-ask-no]").click();
    await expect(dock).toHaveCount(0);
    await shot(page, `sp-home-${width}`);
  });
}
