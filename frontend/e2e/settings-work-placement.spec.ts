import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

/** 目的: 設定の「仕事の配り方」で、仕事の種類ごとに動かす場所（自動・この機械・別の機械）を選べ、選べない機械は理由が読め、
 *        今頼むとどこへ行くかが 1 行で分かり、保存に失敗したら前の設定のまま理由が出ること。許可が無い・待っている・取り消された機械は、
 *        その行と「選べません」の横から、頼む面をその場で開けること。前の設定「チャットの主の機械」が残る人には、何に効くかと外す所が出ること。AI の作業ごとの割り当てと、ほかの機械の
 *        Add-on を借りる手順がここから開き、同じ値を変える部品がほかの画面に無いこと。
 *  評価: API（/placement・/models/usage-placement・/addon-borrow）を差し替えた状態を実画面で見る。1280px と 320px で横にはみ出さず、押す所は 44px（PC は 34px）以上。
 *  対象: route:/settings/placement, file:frontend/src/features/settings/WorkPlacementSettings.tsx,
 *        file:frontend/src/features/settings/UsagePlacementSettings.tsx, file:frontend/src/features/addons/BorrowedAddons.tsx
 *        AONEXIS が無く LLM だけを貸す機械（permission が llm_only）には、頼むボタンを出さず、そのことを書く（2027-01-01 の評価: 押しても必ず断られた）。
 *  根拠: 2026-12-28 利用者「自動で分散する方法と、手動で設定できる方法を持って」。約束は docs/distributed-work.md の 1 節 */

const machines = [
  { id: "local", name: "司令塔", here: true, os: "mac", arch: "arm64", awake: true, wakeable: false, wake_s: null, cores: 10, load: 2.14, memory_free_gb: 18.4, memory_total_gb: 64,
    slots: { total: 5, busy: 1 }, tools: { python: "3.12.8", node: "26.15.1" }, allows: { work: true, teams: true, addons: [] }, hand: true, permission: "approved", reason: "" },
  { id: "pc", name: "推論 PC", here: false, os: "linux", arch: "x86_64", awake: false, wakeable: true, wake_s: 24.6, cores: 32, load: null, memory_free_gb: null, memory_total_gb: 128,
    slots: null, tools: { python: "3.12.3", node: "26.15.1" }, allows: { work: true, teams: true, addons: ["media-forge"] }, hand: true, permission: "approved", reason: "" },
  { id: "game", name: "ゲーム PC", here: false, os: "linux", arch: "x86_64", awake: true, wakeable: true, wake_s: 30, cores: 16, load: 0.4, memory_free_gb: 9.1, memory_total_gb: 32,
    slots: null, tools: {}, allows: { work: false, teams: false, addons: [] }, hand: true, permission: "none", reason: "まだ許可をもらっていません" },
];
const no = { machine: "game", ok: false, reason: "まだ許可をもらっていません" };
const here = { machine: "local", ok: true, reason: "" }, pc = { machine: "pc", ok: true, reason: "" };
const auto = { mode: "auto", machines: [] as string[], spread: "auto", wake: true };
const both = ["auto", "fixed"];
const start = () => [
  { kind: "llm", modes: both, label: "会話・コード・調査などの AI", setting: { mode: "auto", machines: [] as string[] }, now: { machines: ["local"], why: "この機械で動いています" }, choices: [here, pc, { ...no, ok: true, reason: "" }] },
  { kind: "addon:media-forge", modes: ["fixed"], label: "Media Forge", setting: { mode: "fixed", machines: ["pc"] }, now: { machines: ["pc"], why: "起こしてから始めます" }, choices: [{ machine: "local", ok: false, reason: "この拡張機能は、この機械に入っていません" }, pc] },
  { kind: "team", modes: both, label: "Nexarch のチーム", setting: { mode: "auto", machines: [] as string[], wake: true }, now: { machines: ["local"], why: "空き枠があり、すぐ始められます" }, choices: [here, pc, no] },
  { kind: "check", modes: both, label: "試験・確認のコマンド", setting: { ...auto }, now: { machines: ["local", "pc"], why: "並べた方が速く終わります" }, choices: [here, pc, no] },
  { kind: "run", modes: both, label: "頼まれたコマンド", setting: { ...auto }, now: { machines: ["local"], why: "空き枠があり、すぐ始められます" }, choices: [here, pc, no] },
];
const none = { mode: "auto", node: "", model: "", chain: [], last: "auto", effective_from: "" };
const usages = {
  usages: [
    { id: "assistant", parent: "", label: "AI アシスタント › 会話", description: "会話の返事", expert: false, group: "main", placement: none },
    { id: "research", parent: "assistant", label: "AI アシスタント › 調査・知識の処理", description: "調べもの", expert: false, group: "main",
      placement: { ...none, mode: "prefer", node: "game", chain: [{ node: "game", model: "", when: [] }], effective_from: "research" } },
    { id: "other", parent: "", label: "そのほか（既定）", description: "既定", expert: true, group: "main", placement: none },
  ],
  nodes: [{ id: "game", name: "ゲーム PC", kind: "linux", hand: true, status: "up", models: ["model-a"] }], ledger: [], conditions: [], lasts: ["auto", "local", "wait", "refuse"],
};

async function fake(page: Page) {
  const state = { machines: machines as (typeof machines[number])[], kinds: start() as (ReturnType<typeof start>[number] & { old_main?: string })[], dropped: 0, puts: [] as { kind: string; body: Record<string, unknown> }[], refuse: "" };
  await page.route("**/api/v1/placement", (r) => r.fulfill({ json: { machines: state.machines, kinds: state.kinds } }));
  await page.route("**/api/v1/placement/*", (r) => {
    const kind = decodeURIComponent(new URL(r.request().url()).pathname.split("/").pop()!);
    if (["prefs", "pins", "asks"].includes(kind)) return r.fallback();      // まかせ方の口は、本物のまま（まだ選んでいない = 前のとおり）
    const body = r.request().postDataJSON() as Record<string, unknown>;
    state.puts.push({ kind, body });
    if (state.refuse) return r.fulfill({ status: 409, json: { detail: state.refuse } });
    const row = state.kinds.find((k) => k.kind === kind)!;
    row.setting = body as typeof row.setting;
    if (body.mode === "fixed") row.now = { machines: body.machines as string[], why: "この機械に決めています" };
    return r.fulfill({ json: { machines: state.machines, kinds: state.kinds } });
  });
  await page.route("**/api/v1/inference-nodes/settings", (r) => { state.dropped += 1; state.kinds.forEach((k) => { k.old_main = ""; }); return r.fulfill({ json: { chat_main_node: "" } }); });
  await page.route("**/api/v1/models/usage-placement**", (r) => r.fulfill({ json: usages }));
  await page.route("**/api/v1/addon-borrow", (r) => r.fulfill({ json: { borrowed: [], machines: [
    { id: "pc", name: "推論 PC", status: "asleep", busy_reason: "", can_wake: true, hand: true, permission: "approved", code: "", expires_at: null, lender: {} },
    { id: "game", name: "ゲーム PC", status: "up", busy_reason: "", can_wake: true, hand: true, permission: "none", code: "", expires_at: null, lender: {} }] } }));
  return state;
}

for (const width of [1280, 320]) {
  test.describe(`仕事の配り方（${width}px）`, () => {
    test.beforeEach(async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: width === 320 ? 3000 : 1900 });
      await presetExpert(page, false);
      await establishSession(page, context);
    });
    const tidy = async (page: Page) => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      const low = await page.getByTestId("work-placement").evaluate((root, least) => [...root.querySelectorAll<HTMLElement>("button, a, select")]
        .filter((el) => el.offsetParent && el.getBoundingClientRect().height < least).map((el) => `${el.textContent} ${el.getBoundingClientRect().height}`), width === 320 ? 44 : 34);
      expect(low).toEqual([]);
    };

    test("機械が 1 台で使えない仕事があるとき、理由は 1 度だけ出て、名前も重ならない", async ({ page }) => {
      const state = await fake(page);
      const reason = "チームリーダーになる Claude Code が入っていません";
      state.machines = [{ ...machines[0], name: "この機械" }];
      state.kinds = [{ ...start()[2], now: { machines: [], why: `使える機械がありません（この機械: ${reason}）` }, choices: [{ machine: "local", ok: false, reason }] }];
      await page.goto("/settings/placement");
      const team = page.locator('[data-placement-kind="team"]');
      await expect(team.locator("[data-placement-now]")).toHaveText(`今頼むと 動かせません: 使える機械がありません（この機械: ${reason}）`);
      await expect(team.getByText(reason)).toHaveCount(1);
      await expect(page.locator('[data-placement-machine="local"]')).toContainText("この機械");
      await expect(page.locator('[data-placement-machine="local"]')).not.toContainText("この機械（");
      await expect(team.locator("[data-placement-refused]")).toHaveCount(0);

      state.machines = [state.machines[0], machines[2]];                 // 許可の無い機械があれば、理由は繰り返さず、頼むボタンだけが出る
      state.kinds[0].choices.push(no);
      await page.reload();
      await expect(team.locator("[data-placement-refused]")).toHaveText("「ゲーム PC」に任せるには:許可を頼む");
      await expect(team.getByText(reason)).toHaveCount(1);
    });

    test("機械の様子と、今頼むとどこへ行くかが読め、選べない機械は理由つきで選べない", async ({ page }, info) => {
      await fake(page);
      await page.goto("/settings/placement");
      const pcRow = page.locator("[data-placement-machine='pc']"), gameRow = page.locator("[data-placement-machine='game']");
      await expect(page.locator("[data-placement-machine='local']")).toContainText("枠の空き 4 / 5");
      await expect(pcRow).toContainText("応答がありません（休んでいるか、電源が切れています）・起こすと約 25 秒");
      await expect(pcRow).toContainText("任せられること: コマンドと試験・AI チーム・Media Forge");
      await expect(gameRow).toContainText("まだ許可をもらっていません");
      await expect(gameRow.getByRole("button", { name: "許可を頼む" })).toBeVisible();
      const check = page.locator("[data-placement-kind='check']");
      await expect(check.locator("[data-placement-now]")).toHaveText("今頼むと この機械・推論 PC（並べた方が速く終わります）");
      await expect(check.getByRole("button", { name: "ゲーム PC", exact: true })).toBeDisabled();
      await expect(check.locator("[data-placement-refused]")).toHaveText("「ゲーム PC」は選べません: まだ許可をもらっていません許可を頼む");
      const here = page.locator("[data-placement-kind='addon:media-forge']");
      await expect(here.locator("[data-placement-refused]")).toHaveText("「この機械」は選べません: この拡張機能は、この機械に入っていません");      // 許可の話ではないので、頼むボタンは無い
      await expect(page.locator("[data-placement-kind='addon:media-forge']").getByRole("button", { name: "自動" })).toHaveCount(0);   // Add-on は 1 台に決める
      await expect(page.getByText("x86_64")).toHaveCount(0);                                           // 細かい値はエキスパートだけ
      await tidy(page);
      await page.getByTestId("work-placement").screenshot({ path: info.outputPath("placement.png") });
    });

    test("場所・台数・起こすかを選ぶとその場で保存し、断られたら前の設定のまま理由が出る", async ({ page }, info) => {
      const state = await fake(page);
      await page.goto("/settings/placement");
      const check = page.locator("[data-placement-kind='check']");
      const place = check.getByRole("group", { name: "試験・確認のコマンドを動かす場所" });
      await place.getByRole("button", { name: "推論 PC" }).click();
      await expect.poll(() => state.puts).toEqual([{ kind: "check", body: { mode: "fixed", machines: ["pc"], spread: "auto", wake: true } }]);
      await expect(place.getByRole("button", { name: "推論 PC" })).toHaveAttribute("aria-pressed", "true");
      await expect(check.locator("[data-placement-now]")).toContainText("今頼むと 推論 PC");
      await check.getByRole("button", { name: /^動かし方/ }).click();
      await check.getByRole("button", { name: "並べて" }).click();
      await expect.poll(() => state.puts.at(-1)?.body.spread).toBe("many");
      await check.getByLabel("この機械も使う").click();
      await expect.poll(() => state.puts.at(-1)?.body.machines).toEqual(["pc", "local"]);
      await expect(check.getByLabel("この機械も使う")).toBeChecked();
      await check.getByLabel("試験・確認のコマンドで、休んでいる機械を起こす").click();
      await expect.poll(() => state.puts.at(-1)?.body.wake).toBe(false);
      await expect(check.getByRole("button", { name: /^動かし方/ })).toContainText("並べて・休んでいる機械は起こさない");
      await tidy(page);
      await page.getByTestId("work-placement").screenshot({ path: info.outputPath("open.png") });

      state.refuse = "推論 PC の許可が取り消されています";
      const run = page.locator("[data-placement-kind='run']");
      await run.getByRole("button", { name: "推論 PC" }).click();
      await expect(run.getByRole("alert")).toHaveText("保存できませんでした。前の設定のままです。推論 PC の許可が取り消されています");
      await expect(run.getByRole("button", { name: "自動", exact: true })).toHaveAttribute("aria-pressed", "true");
      await tidy(page);
      await run.screenshot({ path: info.outputPath("refused.png") });
    });

    test("AI の作業ごとの割り当てと、借りる手順はここから開き、ほかの画面には値と行き先だけがある", async ({ page }, info) => {
      const state = await fake(page);
      await page.goto("/settings/aitasks");
      const value = page.locator("[data-usage-machine='research']");
      await expect(value).toContainText("ゲーム PC を優先");
      await expect(page.locator("[data-usage-row]")).toHaveCount(0);
      await value.click();
      await expect(page).toHaveURL(/\/settings\/placement$/);
      const usage = page.locator("[data-usage-row='research']");
      await expect(usage.locator("select").first()).toHaveValue("prefer:game");
      await expect(page.locator("[data-usage-row='other']")).toHaveCount(0);                            // 既定は、上の「どこで」が変える
      await tidy(page);
      await page.getByTestId("work-placement").screenshot({ path: info.outputPath("usage.png") });

      await page.locator("[data-placement-machine='game']").getByRole("button", { name: "許可を頼む" }).click();
      const sheet = page.getByRole("dialog", { name: "ほかの機械を使う" });
      await expect(sheet.getByTestId("borrow-machine")).toContainText("ゲーム PC");
      await sheet.getByRole("button", { name: "閉じる" }).click();
      await page.locator("[data-placement-kind='check']").getByRole("button", { name: "ゲーム PC: 許可を頼む" }).click();      // 「選べません」の横からも同じ面
      await expect(sheet.getByTestId("borrow-machine")).toContainText("ゲーム PC");
      await sheet.getByRole("button", { name: "閉じる" }).click();
      expect(state.puts).toEqual([]);
    });

    test("LLM だけを貸す機械（AONEXIS が無い）には、必ず断られる「許可を頼む」を出さない", async ({ page }, info) => {
      const state = await fake(page);
      const bare = "LLM だけ使えます（この機械には AONEXIS がありません）";
      state.machines = state.machines.map((m) => (m.id === "game" ? { ...m, permission: "llm_only", reason: bare } : m));
      state.kinds.forEach((k) => { k.choices = k.choices.map((c) => (c.machine === "game" && !c.ok ? { ...c, reason: bare } : c)); });
      await page.goto("/settings/placement");
      const gameRow = page.locator("[data-placement-machine='game']");
      await expect(gameRow).toContainText(bare);
      await expect(gameRow.locator("[data-placement-permission='llm_only']")).toBeVisible();
      await expect(gameRow.getByRole("button")).toHaveCount(0);
      const check = page.locator("[data-placement-kind='check']");
      await expect(check.locator("[data-placement-refused]")).toHaveText(`「ゲーム PC」は選べません: ${bare}`);      // 横にも、頼むボタンを出さない
      await expect(page.locator("[data-placement-machine='pc']").getByRole("button")).toHaveCount(1);                 // ほかの機械の行は、今までどおり
      await page.screenshot({ path: info.outputPath(`llm-only-${width}.png`) });
      await tidy(page);
    });

    test("待っている・取り消された機械は、行に様子とボタンが出て、許可されるとひとりでに変わる", async ({ page }, info) => {
      const state = await fake(page);
      const game = (over: Partial<typeof machines[number]>) => { state.machines = [machines[0], machines[1], { ...machines[2], ...over }]; };
      game({ permission: "revoked", reason: "許可が取り消されています", allows: { work: true, teams: true, addons: [] } });      // 前に任せていた値が残っていても
      await page.goto("/settings/placement");
      const row = page.locator("[data-placement-machine='game']");
      await expect(row).toContainText("許可が取り消されています");
      await expect(row.getByRole("button", { name: "もう一度頼む" })).toBeVisible();
      await expect(page.locator("[data-placement-kind='team']").getByRole("button", { name: "ゲーム PC: もう一度頼む" })).toBeVisible();
      await tidy(page);
      await page.getByTestId("placement-machines").screenshot({ path: info.outputPath("revoked.png") });
      game({ permission: "pending", reason: "許可を待っています" });
      await page.reload();
      await expect(row).toContainText("許可を待っています");
      await expect(row.getByRole("button", { name: "番号を見る" })).toBeVisible();
      game({ permission: "approved", reason: "", allows: { work: true, teams: false, addons: [] } });
      await expect(row).toContainText("任せられること: コマンドと試験", { timeout: 10_000 });          // 待つ間は短い間で読み直す
      await expect(row.getByRole("button", { name: "任せられることを見る・増やす" })).toBeVisible();
      await tidy(page);
    });

    test("前の「チャットの主の機械」が残る人には、何に効くかが出て、その場で外せる", async ({ page }, info) => {
      const state = await fake(page);
      state.kinds[0].old_main = "pc";
      await page.goto("/settings/placement");
      const old = page.locator("[data-placement-kind='llm']").getByTestId("old-chat-main");
      await expect(old).toContainText("前の設定「チャットの主の機械: 推論 PC」が残っています");
      await tidy(page);
      await page.locator("[data-placement-kind='llm']").screenshot({ path: info.outputPath("old-main.png") });
      await old.getByRole("button", { name: "この指定を外す" }).click();
      await expect(old).toHaveCount(0);
      expect(state.dropped).toBe(1);
    });
  });
}

test("仕事の配り方: 別の機械が無いときは、つなぐ所への案内が出る。エキスパートでは CPU と道具の版も出る", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await presetExpert(page, true);
  await establishSession(page, context);
  await page.route("**/api/v1/placement", (r) => r.fulfill({ json: { machines: machines.slice(0, 1), kinds: [{ ...start()[4], choices: [here] }] } }));
  await page.goto("/settings/placement");
  await expect(page.getByTestId("placement-machines")).toContainText("macOS・arm64・10 コア・python 3.12.8・node 26.15.1");
  await page.getByRole("link", { name: "別の機械をつなぐ", exact: true }).click();
  await expect(page).toHaveURL(/\/settings\/nodes$/);
});
