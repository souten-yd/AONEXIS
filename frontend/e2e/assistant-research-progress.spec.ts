// 目的: 保存済みの調査工程の再表示、実測値のみの表示、320pxでの収まり、停止表示、早期終了の言葉、完了後の 1 行、未計測の非表示、充足の評価の失敗、固定の検索語と書けなかった章の知らせ。
// 対象: file:frontend/src/features/workflows/ResearchProgressCard.tsx
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

for (const width of [320, 1280]) {
  test(`restored deep research counters and cancellation (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const cid = `research-progress-${width}`, mid = "research-progress-message";
    await page.evaluate((id) => localStorage.setItem("cd-chat-conversation", id), cid);
    const record = (phase: string, research_progress?: Record<string, unknown>) => ({
      phase, label: "合成の工程", iteration: 1, details: { research_progress },
    });
    const progress = [
      record("plan_ready", { stage: "strategy", completed: 1, total: 1, unit: "steps" }),
      record("search", { stage: "collection", completed: 4, total: 24, unit: "search_calls" }),
    ];
    const base = { thinking: "", model: "", error: "", job_id: null, created_at: "2026-12-16T00:00:00Z" };
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/messages$`), (route) => route.fulfill({ json: {
      conversation: { id: cid, title: "調査" },
      messages: [
        { ...base, id: "query", role: "user", content: "架空の調査", status: "completed", meta: {} },
        { ...base, id: mid, role: "assistant", content: "", status: "generating", meta: { mode: "deep", progress } },
      ],
    } }));
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: mid, held: false } }));
    let send: ((message: string) => void) | undefined;
    await page.routeWebSocket(new RegExp(`/chat/messages/${mid}/stream`), (socket) => { send = (message) => socket.send(message); });
    await page.goto("/assistant");
    const card = page.getByRole("region", { name: "調査の進捗" });
    await expect(card).toBeVisible();
    await expect(card.locator('[data-research-stage="collection"]')).toContainText("4/24");
    await expect(card).not.toContainText("根拠充足率");   // 未計測は普段は出さない（エキスパートのときだけ）
    await expect(card.locator('[data-research-stage="analysis"] progress')).toHaveCount(0);
    expect(await card.evaluate((el) => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    await expect.poll(() => !!send).toBeTruthy();
    send?.(JSON.stringify({ type: "snapshot", content: "", research_progress: [
      record("search", { stage: "collection", completed: 6, total: 24, unit: "search_calls", revision: 3 }),
    ] }));
    await expect(card.locator('[data-research-stage="collection"]')).toContainText("6/24");
    send?.(JSON.stringify({ type: "progress", ...record("search", { stage: "collection", completed: 2, total: 24, unit: "search_calls", revision: 2 }) }));
    send?.(JSON.stringify({ type: "progress", ...record("synthesize", { stage: "analysis", revision: 4 }) }));
    await expect(card.locator('[data-research-stage="collection"]')).toContainText("十分な資料で終了（6 回）");   // 24 枠中 6 回で次の工程へ
    await expect(card.locator('[data-research-stage="collection"]')).not.toContainText("6/24");
    await expect(card.locator('[data-research-stage="analysis"] progress')).toBeVisible();
    await expect(card.locator('[data-research-stage="analysis"] progress')).not.toHaveAttribute("value", /.+/);
    send?.(JSON.stringify({ type: "progress", ...record("synthesize_sections",
      { stage: "analysis", completed: 0, total: 6, unit: "sections", revision: 5 }) }));
    await expect(card.locator('[data-research-stage="analysis"]')).toContainText("完結した章 0/6");
    send?.(JSON.stringify({ type: "progress", ...record("verify_judged",
      { stage: "verification", completed: 2, total: 3, unit: "claims", revision: 6 }) }));
    await expect(card.locator('[data-research-stage="analysis"]')).toContainText("工程終了");
    await expect(card.locator('[data-research-stage="verification"]')).toContainText("初回判定 2/3");
    await expect(card).toContainText("根拠を確認できなかったものも含みます");
    send?.(JSON.stringify({ type: "done", status: "canceled" }));
    await expect(card.locator('[data-research-stage="verification"]')).toContainText("中断");
  });
}

test("expert view shows the unmeasured coverage note", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "1"));
  const cid = "research-progress-expert", mid = "research-progress-expert-message";
  await page.evaluate((id) => localStorage.setItem("cd-chat-conversation", id), cid);
  const base = { thinking: "", model: "", error: "", job_id: null, created_at: "2026-12-16T00:00:00Z" };
  const progress = [{ phase: "plan_ready", label: "x", iteration: 1, details: { research_progress: { stage: "strategy", completed: 1, total: 1, unit: "steps" } } }];
  await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/messages$`), (route) => route.fulfill({ json: {
    conversation: { id: cid, title: "調査" },
    messages: [
      { ...base, id: "q", role: "user", content: "架空の調査", status: "completed", meta: {} },
      { ...base, id: mid, role: "assistant", content: "", status: "generating", meta: { mode: "deep", progress } },
    ],
  } }));
  await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: mid, held: false } }));
  await page.routeWebSocket(new RegExp(`/chat/messages/${mid}/stream`), () => {});
  await page.goto("/assistant");
  await expect(page.getByRole("region", { name: "調査の進捗" })).toContainText("根拠充足率: 未計測");
});

for (const width of [320, 1280]) {
  test(`finished research keeps a one-line summary (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const cid = `research-summary-${width}`, mid = "research-summary-message";
    await page.evaluate((id) => localStorage.setItem("cd-chat-conversation", id), cid);
    const base = { thinking: "", model: "", error: "", job_id: null, created_at: "2026-12-16T00:00:00Z" };
    const research = {
      rounds: 3, search_calls: 21, sources_discovered: 30, sources_selected: 12, repositories_inspected: 0, elapsed_s: 125,
      stop: { reason: "sufficient" }, coverage: { coverage_score: 0, failed: true },
      stage_log: [{ phase: "plan", t: 1 }, { phase: "search", t: 10 }, { phase: "synthesize", t: 70 }, { phase: "verify_claims", t: 100 }],
    };
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/messages$`), (route) => route.fulfill({ json: {
      conversation: { id: cid, title: "調査" },
      messages: [
        { ...base, id: "q", role: "user", content: "架空の調査", status: "completed", meta: {} },
        { ...base, id: mid, role: "assistant", content: "調査結果の本文", status: "completed", meta: { mode: "deep", research } },
      ],
    } }));
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: null, held: false } }));
    await page.goto("/assistant");
    const line = page.locator("[data-research-summary]");
    await expect(line).toBeVisible();
    await expect(line.locator("summary")).toContainText("2分5秒");
    await expect(line.locator("summary")).toContainText("探索 21 回（十分な資料で終了）");
    await expect(page.getByRole("region", { name: "調査の進捗" })).toHaveCount(0);
    await line.locator("summary").click();
    await expect(page.getByText("coverage 評価できず")).toHaveCount(1);   // 評価の失敗を 0% と見せない
    await expect(line).toContainText("情報収集");
    await expect(line).toContainText("1分0秒");   // 情報収集 10→70 秒
    expect(await line.evaluate((el) => el.getBoundingClientRect().right <= innerWidth)).toBe(true);
  });
}

for (const width of [320, 1280]) {
  test(`fallback plan and missing chapters are shown (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const cid = `research-missing-${width}`, mid = "research-missing-message";
    await page.evaluate((id) => localStorage.setItem("cd-chat-conversation", id), cid);
    const base = { thinking: "", model: "", error: "", job_id: null, created_at: "2026-12-23T00:00:00Z" };
    const progress = [
      { phase: "plan_fallback", label: "調査の計画を作れなかったため、固定の検索語で調べます（返事が空です）", iteration: 0, details: { plan_fallback: "返事が空です" } },
      { phase: "synthesize_missing", label: "書けなかった章: 要約、結論", iteration: 1, details: {
        sections_missing: ["要約", "結論"], research_progress: { stage: "analysis", completed: 4, total: 6, unit: "sections" } } },
    ];
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/messages$`), (route) => route.fulfill({ json: {
      conversation: { id: cid, title: "調査" },
      messages: [
        { ...base, id: "q", role: "user", content: "架空の調査", status: "completed", meta: {} },
        { ...base, id: mid, role: "assistant", content: "", status: "generating", meta: { mode: "deep", progress } },
      ],
    } }));
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: mid, held: false } }));
    let send: ((message: string) => void) | undefined;
    await page.routeWebSocket(new RegExp(`/chat/messages/${mid}/stream`), (socket) => { send = (message) => socket.send(message); });
    await page.goto("/assistant");
    const card = page.getByRole("region", { name: "調査の進捗" });
    await expect(card).toContainText("固定の検索語で調べます（返事が空です）");
    await expect(card).toContainText("書けなかった章: 要約、結論");
    await expect(card.locator('[data-research-stage="analysis"]')).toContainText("完結した章 4/6");
    expect(await card.evaluate((el) => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    // 全体の書き直しで補えたら、知らせを消す
    await expect.poll(() => !!send).toBeTruthy();
    send?.(JSON.stringify({ type: "progress", phase: "synthesize_missing", label: "書けなかった章: なし", iteration: 1, details: { sections_missing: [] } }));
    await expect(card).not.toContainText("書けなかった章: 要約");
  });
}
