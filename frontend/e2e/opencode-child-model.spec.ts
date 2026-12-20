// 目的: (1) 設定の「子エージェントのモデル」で、親と同じ・指定・自動を選べ、別の機械（登録ノード）のモデルが選べること。
//       (2) 裏の子がモデルの順番待ちのとき、カードに「止まっているかも」ではなく「モデルの順番待ち（同時 N・他に M 件）」と
//           どの機械のモデルで動くかが出ること。320px で横にあふれず、押せる所は 44px 以上。
// 根拠: 2026-12-20 本番。親と裏の子 2 つが同時 1 の Maya を取り合い、子が 99 分経っても終わらず「16 分動きなし」と出た。
//       利用者「別の推論 API PC を使って子の動作ができるようにしてほしい。例えば、この作業をゲーム用 PC に任せられるようにする」。
// 評価: 選択肢の中身・順番待ちの言葉・stalled が出ないこと・横あふれ 0。画面写真を目で見る。
// 対象: file:frontend/src/features/opencode/RolesPanel.tsx, file:frontend/src/features/workflows/OpenCodeActivity.tsx
import { expect, test } from "@playwright/test";
import { openOpenCode } from "./support/opencode";
import { establishSession, hasSession } from "./support/session";

const workflow = {
  superpowers: false, adversarial_review: false, auto_review: true, auto_advisor: "off",
  developer_agent: false, roles: {}, ui_verify: false, ui_verify_allow_external: false,
  research_tool: true, research_external: false, context7: false, github_cli: false, isolation: "box",
  child_mode: "parent", child_model: "", child_candidates: [], child_unavailable: "parent",
  models: [{ alias: "maya-ds4", runtime: "maya-s" }],
  child_choices: [
    { alias: "maya-ds4", label: "maya-ds4", kind: "local", machine: "この PC", tier: "local", cost: "free" },
    { alias: "radiance-game", label: "radiance-game", kind: "node", machine: "ゲーム用 PC", tier: "local", cost: "free" },
    { alias: "pod-qwen", label: "pod-qwen", kind: "runpod", machine: "RunPod", tier: "external", cost: "paid" },
    { alias: "cloud:openrouter/x/y", label: "OpenRouter / x/y", kind: "cloud", machine: "openrouter", tier: "external", cost: "paid" },
    { alias: "opencode-go/glm-5.3", label: "GLM-5.3", kind: "zen", machine: "OpenCode Go/Zen", tier: "external", cost: "paid" }],
  cloud_models: [], cloud_blocked: false, installed: {}, features: {}, browser: false, review_tool: false,
  github: { installed: false, configured: false }, isolation_effective: "box",
};

for (const width of [320, 1280]) {
  test(`子のモデル: 別の機械のモデルを選べる (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials are required");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    await page.route("**/api/v1/opencode/roles/check", (route) => route.fulfill({ json: { error: "", notes: [], effective: {} } }));
    await openOpenCode(page, workflow);
    await page.getByRole("button", { name: "OpenCode 設定を開く" }).click();
    const sheet = page.getByRole("dialog");
    const section = sheet.locator("[data-child-model]");
    await section.scrollIntoViewIfNeeded();
    const mode = section.getByLabel("子エージェントのモデルの選び方");
    expect((await mode.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await expect(mode.locator("option")).toHaveText(["親と同じ", "指定する", "自動"]);
    await mode.selectOption("model");
    const model = section.getByLabel("子のモデル", { exact: true });
    await expect(model.locator("option").first()).toContainText("ゲーム用 PC");   // 別の機械が先頭
    await expect(model.locator("option", { hasText: "radiance-game" })).toContainText("手元");
    for (const [name, marks] of [["pod-qwen", "外部・費用あり"], ["OpenRouter", "外部・費用あり"], ["GLM-5.3", "外部・費用あり"]])
      await expect(model.locator("option", { hasText: name })).toContainText(marks);       // 外部・費用ありは言葉で出す
    await expect(section.locator("[data-child-locked]")).toContainText("秘密の会話");           // 鍵の会話で外部を使わない理由
    await model.selectOption("radiance-game");
    await section.getByText("エキスパート: 使えないとき・自動の候補").click();
    await expect(section.getByLabel("子のモデルが使えないときの動き")).toHaveValue("parent");   // 既定は親のモデルへ戻す
    await mode.selectOption("auto");
    await expect(section.getByLabel("自動の候補")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/child-model-settings-${width}.png` });
  });
}

const user = { id: "u", role: "user", content: "作って", thinking: "", status: "completed", job_id: null, model: "", error: "", meta: {}, created_at: "2026-11-23T00:00:00Z" };

for (const width of [320, 1280]) {
  test(`裏の子がモデルの順番待ちのとき、止まっているかもと出さず機械名を出す (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const id = `q${width}`;
    const now = Date.now() / 1000;
    const tools = [{ id: "t1", name: "subagent", status: "running", input: { agent: "reviewer", description: "差分を確認" }, output: "",
      started_at: now - 3600, last_active_at: now - 1200, model: "controldeck/maya-ds4", machine: "この PC",
      waiting: { slots: 1, busy: 3, waiting: 2 }, external: true,
      note: "秘密の会話では手元のモデルだけを使うため、外部の pod-qwen は使わず、親のモデルへ戻しました" }];
    await page.route(new RegExp(`/api/v1/chat/conversations/${id}/messages$`), (route) => route.fulfill({ json: {
      conversation: { id, title: "状態" },
      messages: [user, { id: "a", role: "assistant", thinking: "", model: "", error: "", created_at: "2026-11-23T00:00:01Z", job_id: "j", status: "generating",
        content: "", meta: { mode: "code", tools, timeline: tools.map((t) => ({ k: "u", id: t.id })) } }],
    } }));
    await page.route(new RegExp(`/api/v1/chat/conversations/${id}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: "a", held: false } }));
    await page.routeWebSocket(/\/chat\/messages\/a\/stream/, () => undefined);
    await page.evaluate((cid) => localStorage.setItem("cd-chat-conversation", cid), id);
    await page.goto("/assistant");
    const queued = page.locator("[data-subagent-queued]");
    await expect(queued).toContainText("モデルの順番待ち");
    await expect(queued).toContainText("同時 1");
    await expect(queued).toContainText("他に 2 件");
    await expect(page.locator("[data-subagent-external]")).toHaveText("外部");
    await expect(page.locator("[data-subagent-note]")).toContainText("親のモデルへ戻しました");
    await expect(page.locator("[data-subagent-stalled]")).toHaveCount(0);          // 20 分動きがなくても、待ちなら止まっているとは言わない
    await expect(page.locator("[data-subagent-model]")).toContainText("この PC・controldeck/maya-ds4");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/child-queued-${width}.png` });
  });
}
