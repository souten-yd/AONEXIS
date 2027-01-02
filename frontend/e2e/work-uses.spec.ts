import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNewHome, presetNewHome, summaryBody } from "./support/new-home-mock";

/** 目的: 機械へ配ったコマンドが、ワークフロー・会話・ホームのどこで見ても、動かしている機械の名前と「終わった数 / 全部の数」で読め、
 *        ワークフローの部品では動かす機械を選べて、選べない機械は理由が読めること。
 *  評価: API（/placement・会話・/jobs・/home/summary）を差し替えた状態を実画面で見る。ワークフローの保存は本物へ書いて読み返す。1280px と 320px で横にはみ出さない。
 *  対象: file:frontend/src/features/workflows/WorkflowEditor.tsx, file:frontend/src/features/workflows/OpenCodeActivity.tsx, file:frontend/src/features/home/ActivityCard.tsx
 *  根拠: docs/distributed-work.md「入口」「会話・管制室・Jobs には、今と同じ Job として出る（機械の名前と、終わった数/全部の数）」 */

const choice = (machine: string, reason = "") => ({ machine, ok: !reason, reason });
const machine = (id: string, name: string) => ({ id, name, here: id === "local", os: "linux", arch: "x86_64", awake: true, wakeable: false, wake_s: null, cores: 8, load: 0.1, memory_free_gb: 8, memory_total_gb: 32,
  slots: null, tools: {}, allows: { work: true, teams: true, addons: [] }, hand: true, reason: "" });
const placement = {
  machines: [machine("local", "司令塔"), machine("pc", "推論 PC"), machine("game", "ゲーム PC")],
  kinds: [{ kind: "run", modes: ["auto", "fixed"], label: "頼まれたコマンド", setting: { mode: "auto", machines: [], spread: "auto", wake: true }, now: { machines: ["local"], why: "" },
    choices: [choice("local"), choice("pc"), choice("game", "コマンドを動かす許可がありません")] }],
};
const fits = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
const running = { id: "w1", kind: "work.run", title: "python -m pytest -q tests/unit ほか 7 件", status: "running", error: "", created_at: Date.now() / 1000 - 40,
  progress: { status: "推論 PC・司令塔 で動かしています", completed: 3, total: 8, machines: "推論 PC・司令塔" } };

for (const width of [1280, 320]) {
  test.describe(`機械へ配ったコマンド（${width}px）`, () => {
    test.beforeEach(async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height: 900 });
      await establishSession(page, context);
      await page.route("**/api/v1/placement", (r) => r.fulfill({ json: placement }));
    });

    test("ワークフローの部品で、コマンドと動かす機械を決めて保存できる", async ({ page }, info) => {
      const headers = { "Content-Type": "application/json", "X-Requested-With": "ControlDeck" };
      const id = await page.evaluate(async (h) => {
        const r = await fetch("/api/v1/workflows", { method: "POST", credentials: "same-origin", headers: h, body: JSON.stringify({ name: "E2E Work Node", definition: {
          nodes: [{ id: "t", type: "trigger", name: "開始", config: { mode: "manual" }, position: { x: 40, y: 120 } },
            { id: "w", type: "work.run", name: "試験を配る", config: { cwd: "/tmp", commands: "true", machine: "gone" }, position: { x: 340, y: 120 } }],
          edges: [{ source: "t", target: "w" }] } }) });
        if (!r.ok) throw new Error(await r.text());
        return (await r.json()).id as number;
      }, headers);
      try {
        await page.goto(`/workflows/${id}`);
        await page.locator(".react-flow__node").filter({ hasText: "試験を配る" }).click();
        const pick = page.getByLabel("動かす機械", { exact: true });
        await expect(pick).toHaveValue("gone");                                   // 登録を消した機械は、黙って別の機械にせず見せる
        await expect(pick.locator("option:checked")).toHaveText("gone（登録がありません）");
        await expect(pick.locator("option")).toContainText(["設定に従う", "この機械（司令塔）", "推論 PC", "ゲーム PC（選べません: コマンドを動かす許可がありません）"]);
        await expect(pick.locator("option[value=game]")).toBeDisabled();
        await pick.selectOption("pc");
        await page.getByLabel("コマンド（1 行に 1 つ）").fill("python -m pytest -q tests/unit\npython -m pytest -q tests/api");
        await pick.scrollIntoViewIfNeeded();
        await fits(page);
        await page.screenshot({ path: info.outputPath("node.png") });
        await expect.poll(() => page.evaluate(async (wid) => {
          const node = (await (await fetch(`/api/v1/workflows/${wid}`)).json()).definition.nodes.find((n: { id: string }) => n.id === "w");
          return [node.config.machine, node.config.commands];
        }, id), { timeout: 15_000 }).toEqual(["pc", "python -m pytest -q tests/unit\npython -m pytest -q tests/api"]);
      } finally {
        await page.evaluate(([wid, h]) => fetch(`/api/v1/workflows/${wid}`, { method: "DELETE", credentials: "same-origin", headers: h as Record<string, string> }), [id, headers] as const);
      }
    });

    test("会話の札に、動いている間も終わった後も、機械と数が出る", async ({ page }, info) => {
      const name = "controldeck_addons_control_deck_work_run", commands = ["python -m pytest -q tests/unit", ...Array.from({ length: 7 }, (_, i) => `python -m pytest -q tests/p${i}`)];
      const done = { state: "failed", job_id: "w0", done: 8, total: 8, failed: 1, seconds: 42.3, machines: [{ name: "推論 PC", done: 5, seconds: 40 }, { name: "司令塔", done: 3, seconds: 38 }],
        units: [{ command: commands[3], state: "failed", machine: "推論 PC", exit_code: 1, seconds: 9, output: "FAILED tests/p2/test_a.py::test_x - assert 1 == 2" }, { command: commands[0], state: "passed", machine: "司令塔", exit_code: 0, seconds: 12, output: "12 passed" }] };
      const tools = [
        { id: "c1", name, status: "completed", input: { commands }, output: JSON.stringify(done) },
        { id: "c2", name, status: "completed", input: { commands: ["make"] }, output: JSON.stringify({ state: "error", reason: "使える機械がありません（推論 PC: 応答しません）", done: 0, total: 1, machines: [] }) },
        { id: "c3", name, status: "running", input: { commands }, output: "" },
      ];
      await page.route(/\/api\/v1\/chat\/conversations\/w1\/messages$/, (r) => r.fulfill({ json: { conversation: { id: "w1", title: "試験を配る" }, messages: [
        { id: "u", role: "user", content: "試験を流して", thinking: "", status: "completed", job_id: null, model: "", error: "", meta: {}, created_at: "2026-12-28T00:00:00Z" },
        { id: "a", role: "assistant", content: "", thinking: "", status: "generating", job_id: "j", model: "", error: "", created_at: "2026-12-28T00:00:01Z", meta: { mode: "code", tools, timeline: tools.map((t) => ({ k: "u", id: t.id })) } }] } }));
      await page.route(/\/api\/v1\/chat\/conversations\/w1\/queue$/, (r) => r.fulfill({ json: { items: [], generating_message_id: "a", held: false } }));
      await page.route(/\/api\/v1\/jobs\?kind=work\.run/, (r) => r.fulfill({ json: [running] }));
      await page.routeWebSocket(/\/chat\/messages\/a\/stream/, () => undefined);
      await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "w1"));
      await page.goto("/assistant");
      const shell = page.locator("[data-assistant-shell]");
      await expect(shell.getByText("8 / 8 · 落ちた物があります（42 秒） · 推論 PC 5・司令塔 3")).toBeVisible();
      await expect(shell.getByText("0 / 1 · 動かせませんでした · 使える機械がありません（推論 PC: 応答しません）")).toBeVisible();
      await expect(shell.getByText("3 / 8 · 推論 PC・司令塔", { exact: true })).toBeVisible();
      await expect(shell.getByText("python -m pytest -q tests/unit ほか 7 件").first()).toBeVisible();
      await expect(shell.getByRole("img", { name: "失敗" })).toHaveCount(2);           // 落ちた・動かせなかった頼みを、緑の丸で済ませない
      await shell.getByText("8 / 8 · 落ちた物があります").click();
      await expect(shell.getByText("✕ python -m pytest -q tests/p2（推論 PC・終了 1）")).toBeVisible();
      await fits(page);
      await page.screenshot({ path: info.outputPath("chat.png") });
    });

    test("ホームで、頼まれて動いている物と、借りた拡張機能の機械・切断が分かる", async ({ page }, info) => {
      await presetNewHome(page, { motion: "calm", expert: true });      // 「動いているもの」はエキスパートで出る
      await mockNewHome(page);
      const job = (id: string, kind: string, title: string, progress: Record<string, unknown>) => ({ ...running, id, kind, title, progress });
      const cut = "推論 PC とつながりません（つなぎ直しています）";
      await page.route(/\/api\/v1\/home\/summary$/, (r) => {
        const body = summaryBody();
        body.sections.jobs.items = [job("lent:1", "lent", "pytest -q", { status: "司令塔 から · コマンド（app）", completed: null, total: null }),
          job("m1", "addon.agent_tool.media-forge.make_image", "画像", { status: "作っています", machine: "推論 PC", lost: false }),
          job("m2", "addon.agent_tool.media-forge.make_video", "動画", { status: cut, machine: "推論 PC", lost: true })] as never;
        return r.fulfill({ json: body });
      });
      await page.goto("/");
      const rows = page.getByTestId("home-job");
      await expect(rows.filter({ hasText: "pytest -q" })).toContainText("司令塔 から · コマンド（app） · 経過");
      await expect(rows.filter({ hasText: "推論 PC · 経過" })).toContainText("media-forge · 推論 PC · 経過");
      const lost = rows.filter({ hasText: cut });
      await expect(lost).toContainText("切断中");
      await expect(lost).not.toContainText("実行中");
      await lost.scrollIntoViewIfNeeded();
      await fits(page);
      await page.screenshot({ path: info.outputPath("home-machines.png") });
    });

    test("ホームの「動いているもの」に、機械と数と進みが出る", async ({ page }, info) => {
      await presetNewHome(page, { motion: "calm", expert: true });
      await mockNewHome(page);
      await page.route(/\/api\/v1\/home\/summary$/, (r) => {
        const body = summaryBody();
        body.sections.jobs.items.splice(0, 1, running as never);
        return r.fulfill({ json: body });
      });
      await page.goto("/");
      const row = page.getByTestId("home-job").filter({ hasText: "python -m pytest" });
      await expect(row).toContainText("3 / 8 · 推論 PC・司令塔 · 経過");
      await expect(row).toContainText("38%");
      await row.scrollIntoViewIfNeeded();
      await fits(page);
      await page.screenshot({ path: info.outputPath("home.png") });
    });
  });
}
