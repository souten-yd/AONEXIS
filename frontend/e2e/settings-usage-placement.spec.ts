import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

/** 設定 › AI を動かす場所 ›「仕事の配り方」の AI の行から開く、作業ごとの「動かす機械」（2026-12-21 の用途ごとの割り当て。12-28 に「仕事の配り方」へ移した）。
 *  目的: (1) ふだんは主な用途ごとの選択だけが出て、機械の状態は「別の機械」の面にある (2) エキスパートで順番・条件・最後の手段を編集して保存できる（保存の本文を確かめる）
 *        (3) 前の URL（/settings/placement）で開ける (4) PC 幅と 320px で横にはみ出さない
 *  評価: API（/models/usage-placement）を差し替えた状態を実画面で見る。USAGE_SHOT_DIR があれば写しを残す。
 *  対象: route:/settings/placement, file:frontend/src/features/settings/UsagePlacementSettings.tsx,
 *        file:frontend/src/features/settings/WorkPlacementSettings.tsx
 *  根拠: docs/implementation-status.md「用途ごとの割り当て」。外部へは何も取りに行かない。 */

const shotDir = process.env.USAGE_SHOT_DIR ?? "";
const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const none = { mode: "auto", node: "", model: "", chain: [], last: "auto", effective_from: "" };
const usage = (id: string, label: string, parent = "", expert = false, placement = none) => ({ id, parent, label, description: "説明", expert, group: "main", placement });
const listing = {
  usages: [
    usage("assistant", "AI アシスタント › 会話"),
    usage("opencode", "AI アシスタント › コード（OpenCode）", "assistant"),
    usage("subagent", "AI アシスタント › 子エージェント", "opencode"),
    usage("research", "AI アシスタント › 調査・知識の処理", "assistant", false, { mode: "prefer", node: "game", model: "radiance-q", chain: [{ node: "game", model: "radiance-q", when: [] }], last: "auto", effective_from: "research" }),
    usage("noesis", "Noesis・ニュースの処理", "", false, { mode: "custom", node: "mini", model: "", chain: [{ node: "mini", model: "", when: ["no_game"] }, { node: "game", model: "", when: ["no_game", "free_slot"] }], last: "wait", effective_from: "noesis" }),
    usage("workflow", "ワークフロー", "", true),
  ],
  nodes: [
    { id: "game", name: "Deck", kind: "linux", hand: true, status: "up", models: ["radiance-q", "qwen4"] },
    { id: "mini", name: "Mini", kind: "mac", hand: true, status: "asleep", models: ["mlx-a"] },
  ],
  ledger: [
    { id: "local", name: "Prometheus", kind: "linux", status: "up", game: false, busy_reason: "", slots_total: 1, slots_busy: 0, models: ["a"], age_s: 0, fresh: true, last_error: "", ema_ms: null, source: "probe" },
    { id: "game", name: "Deck", kind: "linux", status: "busy", game: true, busy_reason: "gaming", slots_total: 2, slots_busy: 0, models: ["radiance-q"], age_s: 12, fresh: true, last_error: "", ema_ms: 80, source: "probe" },
    { id: "mini", name: "Mini", kind: "mac", status: "asleep", game: false, busy_reason: "", slots_total: 1, slots_busy: 0, models: ["mlx-a"], age_s: 300, fresh: false, last_error: "", ema_ms: null, source: "probe" },
  ],
  conditions: [{ id: "no_game", label: "ゲーム・配信をしていないとき" }, { id: "free_slot", label: "枠に空きがあるとき" }],
  lasts: ["auto", "local", "wait", "refuse"],
};

const placement = { machines: [], kinds: [{ kind: "llm", modes: ["auto", "fixed"], label: "AI のモデル", setting: { mode: "auto", machines: [] }, now: { machines: [], why: "" }, choices: [] }] };
/** 「仕事の配り方」を開き、AI の行の「作業ごとに変える」を広げる。 */
async function openUsages(page: Page) {
  await page.route("**/api/v1/placement", (route) => route.fulfill({ json: placement }));
  await page.goto("/settings/placement");
  const card = page.getByTestId("usage-placement");
  await card.getByRole("button", { name: /^作業ごとに変える/ }).click();
  return card;
}

for (const [label, width] of [["pc", 1280], ["320", 320]] as const) {
  test(`用途ごとの割り当て: 簡易の選択・順番と条件の編集・機械の状態（${label}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 1000 });
    await presetExpert(page, true);
    await establishSession(page, context);
    const saved: unknown[] = [];
    await page.route("**/api/v1/models/usage-placement**", async (route) => {
      if (route.request().method() === "PUT") { saved.push(route.request().postDataJSON()); return route.fulfill({ json: { ok: true } }); }
      return route.fulfill({ json: listing });
    });
    const card = await openUsages(page);
    await expect(card.locator("[data-usage-row='research'] select").first()).toHaveValue("prefer:game");
    await expect(card.locator("[data-usage-row='subagent']")).toBeVisible();
    // 順番と条件を開いて編集する
    await card.locator("[data-chain-toggle='noesis']").click();
    const editor = card.locator("[data-chain-editor='noesis']");
    await expect(editor.locator("[data-chain-item]")).toHaveCount(2);
    await editor.getByLabel("候補 2 を上へ").click();
    await editor.getByRole("button", { name: "候補を足す" }).click();
    await editor.locator("select").last().selectOption("refuse");
    await editor.getByRole("button", { name: "この順番で保存" }).click();
    await expect.poll(() => saved.length).toBe(1);
    const body = saved[0] as { chain: { node: string; when: string[] }[]; last: string };
    expect(body.chain.map((c) => c.node)).toEqual(["game", "mini", "game"]);
    expect(body.chain[0].when).toEqual(["no_game", "free_slot"]);
    expect(body.last).toBe("refuse");
    expect(await overflow(page)).toBeLessThanOrEqual(1);
    await page.goto("/settings/nodes");
    await expect(page.locator("[data-ledger-row='mini']")).toContainText("値が古い");
    await expect(page.locator("[data-ledger-row='game']")).toContainText("gaming");
    if (shotDir) { mkdirSync(shotDir, { recursive: true }); await page.screenshot({ path: `${shotDir}/usage-placement-${label}.png`, fullPage: true }); }
  });
}

test("用途ごとの割り当て: ふだん（エキスパートでない）は主な用途だけで、順番の編集は出ない", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 320, height: 900 });
  await presetExpert(page, false);
  await establishSession(page, context);
  await page.route("**/api/v1/models/usage-placement**", (route) => route.fulfill({ json: listing }));
  const card = await openUsages(page);
  await expect(card.locator("[data-usage-row='assistant']")).toBeVisible();
  await expect(page.locator("[data-usage-row='workflow']")).toHaveCount(0);
  await expect(page.locator("[data-chain-toggle]")).toHaveCount(0);
  expect(await overflow(page)).toBeLessThanOrEqual(1);
  if (shotDir) { mkdirSync(shotDir, { recursive: true }); await page.screenshot({ path: `${shotDir}/usage-placement-normal-320.png`, fullPage: true }); }
});

for (const [label, width] of [["pc", 1280], ["320", 320]] as const) {
  // 目的: 会話・コード・Nexarch・調査を、一度の選択で推論 PC へ向けて、一度で戻せる。
  // 評価: 書かれた割り当て（用途・本文・順番）と、書いた後の表示・眠っている時の一言・横のはみ出しを見る。
  // 対象: UsagePlacementSettings.tsx の QuickPlacementCard。根拠: 2026-12-28「Mac の作業も推論 PC の LLM で」。用途ごとに 5 回選ぶ手間があった。
  test(`まとめて機械を選ぶ: 一度で推論 PC へ・一度で戻す（${label}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: 1000 });
    await presetExpert(page, false);
    await establishSession(page, context);
    const state = structuredClone(listing) as typeof listing;
    state.usages.push(usage("nexarch", "Nexarch"));
    state.nodes = [
      { ...state.nodes[0], name: "推論 PC", loaded: ["qwen4"] },
      { ...state.nodes[1], loaded: [], note: "眠っています。使うと起こします（約 42 秒）" },
      { id: "out", name: "よその機械", kind: "linux", hand: false, status: "up", models: ["ext"] },
    ] as typeof listing.nodes;
    const saved: [string, string, string, string][] = [];
    await page.route("**/api/v1/models/usage-placement**", async (route) => {
      if (route.request().method() !== "PUT") return route.fulfill({ json: state });
      const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/").pop() ?? "");
      const body = route.request().postDataJSON() as { mode: string; node: string; model: string };
      saved.push([id, body.mode, body.node, body.model]);
      Object.assign(state.usages.find((u) => u.id === id)!, { placement: { ...none, ...body } });
      return route.fulfill({ json: { ok: true } });
    });
    await page.goto("/settings/placement");
    const card = page.getByTestId("quick-placement");
    const machine = card.getByLabel("まとめて動かす機械");
    await expect(machine.locator("option:checked")).toHaveText("作業ごとに違います（下の表）");
    await expect(machine.locator("option")).not.toContainText(["よその機械"]);
    await machine.selectOption("game");
    await expect(machine).toHaveValue("game");
    expect(saved).toEqual([["assistant", "prefer", "game", "qwen4"], ["nexarch", "prefer", "game", "qwen4"], ["research", "auto", "", ""]]);
    await expect(card.getByLabel("まとめて使うモデル")).toHaveValue("qwen4");
    await expect(card.getByTestId("quick-placement-status")).toHaveText("推論 PC: 使える");
    if (shotDir) { mkdirSync(shotDir, { recursive: true }); await page.screenshot({ path: `${shotDir}/quick-placement-${label}.png` }); }
    await machine.selectOption("mini");
    await expect(card.getByTestId("quick-placement-status")).toContainText("使うと起こします（約 42 秒）");
    expect(await overflow(page)).toBeLessThanOrEqual(1);
    await machine.selectOption("local");
    await expect(machine).toHaveValue("local");
    expect(state.usages.filter((u) => ["assistant", "nexarch", "opencode", "subagent", "research"].includes(u.id)).map((u) => u.placement.mode)).toEqual(Array(5).fill("auto"));
  });
}
