// 目的: 保存済みの調査工程の再表示、実測値のみの表示、320pxでの収まり、停止表示。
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
    await expect(card).toContainText("根拠充足率: 未計測");
    await expect(card.locator('[data-research-stage="analysis"] progress')).toHaveCount(0);
    expect(await card.evaluate((el) => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    await expect.poll(() => !!send).toBeTruthy();
    send?.(JSON.stringify({ type: "snapshot", content: "", research_progress: [
      record("search", { stage: "collection", completed: 6, total: 24, unit: "search_calls", revision: 3 }),
    ] }));
    await expect(card.locator('[data-research-stage="collection"]')).toContainText("6/24");
    send?.(JSON.stringify({ type: "progress", ...record("search", { stage: "collection", completed: 2, total: 24, unit: "search_calls", revision: 2 }) }));
    send?.(JSON.stringify({ type: "progress", ...record("synthesize", { stage: "analysis", revision: 4 }) }));
    await expect(card.locator('[data-research-stage="collection"]')).toContainText("6/24");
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
