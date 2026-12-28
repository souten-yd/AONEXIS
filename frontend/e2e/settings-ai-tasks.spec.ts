import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** 設定 › AI を使う作業。入切を 1 枚で変える・ニュースのモデルをその場で選ぶ・メインの Noesis と行き先（AONEXIS／OpenRouter）を選ぶ。
 *  対象: AiTasksSettings・NoesisMainCard・ModelSelect。1 本目は検証用のサーバーの本物の API（保存と読み直し）、残りは Noesis の応答だけを模擬する。
 *  根拠: 2026-12-23 利用者「LLM を使う作業については入り切りをまとめて設定できるように」「複数の Noesis があってもメインの Noesis のみ」「OpenRouter の LLM も選べるように」。
 *  撮影は test-results/settings-ai-tasks-*.png。 */
const link = (o: object) => ({ epoch: 7, cluster_id: "c1", version: "0.2.35", remote_latest: 10, reachable: true, probed_at: "", probe_error: "", gateway_key: true, ...o });
const PC = link({ id: "n-pc", platform: "linux", role: "primary", url: "http://127.0.0.1:8790" });
const NAS = link({ id: "n-nas", platform: "qnap", role: "replica", url: "http://192.0.2.20:8790", epoch: 6, gateway_key: false });
const AI = {
  paused: false, route: "aonexis_first", aonexis: { base_url: "http://127.0.0.1:8765", model: "auto", key_set: true }, openrouter: { model: "meta/llama:free", key_set: true },
  tasks: [
    { id: "prep", label: "記事の下ごしらえ", description: "日本語の概要と話題の語", enabled: true, parent: "", blocked: false },
    { id: "extract", label: "事実の取り出し", description: "数値と関係を取り出す", enabled: true, parent: "prep", blocked: false },
    { id: "daily", label: "日刊のまとめ", description: "毎朝のまとめ", enabled: false, parent: "", blocked: false },
  ],
  today: { openrouter: 12, openrouter_limit: 200, aonexis: 34, failed: 0 },
};
const OPTIONS = { local: [{ id: "auto", name: "自動" }, { id: "maya", name: "Maya-S" }], cloud: [{ id: "cloud:openrouter/meta/llama:free", name: "Llama", free: true }, { id: "cloud:openrouter/x/paid", name: "Paid X", free: false }], egress: true, caller_label: "ニュース" };
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

async function mockNoesis(page: Page, first: object) {
  const state = { view: first as Record<string, unknown> & { ai: typeof AI | null }, puts: [] as Record<string, unknown>[], main: [] as string[] };
  await page.route(/\/api\/v1\/news\/llm-options$/, (r) => r.fulfill({ json: OPTIONS }));
  await page.route(/\/api\/v1\/news\/hub\/ai$/, (r) => {
    if (r.request().method() === "PUT") {
      const body = r.request().postDataJSON() as Record<string, unknown>;
      state.puts.push(body);
      const ai = state.view.ai!;
      const tasks = (body.tasks ?? {}) as Record<string, boolean>;
      state.view = { ...state.view, ai: { ...ai, ...("route" in body ? { route: body.route as string } : {}), ...("paused" in body ? { paused: body.paused as boolean } : {}),
        openrouter: { ...ai.openrouter, model: (body.openrouter_model as string) ?? ai.openrouter.model }, tasks: ai.tasks.map((t) => ({ ...t, enabled: tasks[t.id] ?? t.enabled })) } };
    }
    return r.fulfill({ json: state.view });
  });
  await page.route(/\/api\/v1\/news\/hub\/main$/, (r) => {
    const id = r.request().postDataJSON().link_id as string;
    state.main.push(id);
    state.view = { ...state.view, mode: id, main: id === "n-nas" ? NAS : PC };
    return r.fulfill({ json: state.view });
  });
  return state;
}

test("AI を使う作業: まとめて止める・用途を切る・ニュースの作業を切ると保存され、読み直しても残る", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await page.setViewportSize({ width: 1280, height: 900 });
  await establishSession(page, context);
  await page.goto("/settings/aitasks");
  const power = page.getByTestId("ai-auto-power");
  const daily = page.getByTestId("ai-task-news_digest_daily");
  const nexarch = page.getByTestId("ai-usage-switch-nexarch");
  await expect(power).toBeChecked();
  const before = await daily.isChecked();
  const saved = () => page.waitForResponse((r) => r.url().endsWith("/models/ai-tasks") && r.request().method() === "PUT" && r.ok());
  for (const box of [power, daily, nexarch]) await Promise.all([saved(), box.click()]);
  await page.reload();
  await expect(power).not.toBeChecked();
  await expect(nexarch).not.toBeChecked();
  await expect(daily).toBeChecked({ checked: !before });                    // まとめて止めても、個別の入切は覚えている
  await expect(page.getByTestId("ai-usage-news")).toBeVisible();
  await page.goto("/settings/news");
  await expect(page.getByTestId("digest-ai-note")).toContainText("まとめて止めている");      // 時刻を決める画面でも、動かない理由が分かる
  await page.goto("/settings/aitasks");
  for (const box of [power, daily, nexarch]) await Promise.all([saved(), box.click()]);      // ほかの試験のために戻す
  await expect(power).toBeChecked();
});

test("AI を使う作業: つないだ Noesis が無ければ、つなぐ行き先の 1 行だけを出す", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await establishSession(page, context);
  await mockNoesis(page, { mode: "", main: null, links: [], two_primaries: false, ai: null, error: "" });
  await page.goto("/settings/aitasks");
  await expect(page.getByTestId("ai-tasks")).toBeVisible();
  await expect(page.getByTestId("noesis-connect")).toHaveAttribute("href", "/settings/news?tab=hub");
  await expect(page.getByTestId("noesis-main").getByRole("switch")).toHaveCount(0);
});

for (const [width, scheme] of [[1280, "light"], [320, "dark"]] as const) {
  test(`メインの Noesis: 行き先・OpenRouter のモデル・入切・メインの固定（${width}px・${scheme}）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await page.emulateMedia({ colorScheme: scheme });
    await page.addInitScript((s) => localStorage.setItem("cd-theme", s), scheme);
    await establishSession(page, context);
    const state = await mockNoesis(page, { mode: "", main: PC, links: [PC, NAS], two_primaries: true, ai: AI, error: "" });
    await page.goto("/settings/aitasks");
    const card = page.getByTestId("noesis-main");
    await expect(card.getByTestId("noesis-two-primaries")).toContainText("正本");
    await expect(card.getByTestId("noesis-main-select").locator("option").first()).toContainText("自動（いまは Linux");
    await card.getByTestId("noesis-route-openrouter").click();
    await expect.poll(() => state.puts.at(-1)).toEqual({ route: "openrouter" });
    await expect(card.getByTestId("noesis-aonexis-model")).toHaveCount(0);                 // 使わない行き先のモデルは出さない
    await card.getByTestId("noesis-openrouter-model").selectOption("x/paid");                // Noesis へは cloud:openrouter/ を外した名前で渡す
    await expect.poll(() => state.puts.at(-1)).toEqual({ openrouter_model: "x/paid" });
    await card.getByTestId("noesis-task-daily").click();
    await expect.poll(() => state.puts.at(-1)).toEqual({ tasks: { daily: true } });
    await card.getByTestId("noesis-ai-power").click();
    await expect.poll(() => state.puts.at(-1)).toEqual({ paused: true });
    await card.getByTestId("noesis-main-select").selectOption("n-nas");
    await expect.poll(() => state.main).toEqual(["n-nas"]);
    await card.getByTestId("noesis-route-aonexis").click();
    await expect(card.getByTestId("noesis-key-missing")).toBeVisible();                     // 鍵が渡っていない 1 台だけに出す
    expect(await noOverflow(page)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/settings-ai-tasks-${width}-${scheme}.png`, fullPage: true });
    // ニュースの設定の Noesis のタブには、いまの値と行き先だけ（変える場所は 1 つ）
    await page.goto("/settings/news?tab=hub");
    await expect(page.getByTestId("noesis-ai-summary").getByRole("link")).toHaveAttribute("href", "/settings/aitasks");
    await expect(page.getByTestId("noesis-main")).toHaveCount(0);
    expect(await noOverflow(page)).toBeLessThanOrEqual(0);
  });
}
