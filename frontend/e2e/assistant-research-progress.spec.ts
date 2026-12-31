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

// 目的: 調べ終わる前に、見つけた言葉と書けた所を読めること。照合の前だと分かり、狭い画面で崩れず、読み込み直しても残り、報告が出たら消えること。
for (const width of [320, 1280]) {
  test(`found words and finished parts are readable before the report (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const cid = `research-draft-${width}`, mid = "research-draft-message";
    await page.evaluate((id) => localStorage.setItem("cd-chat-conversation", id), cid);
    const base = { thinking: "", model: "", error: "", job_id: null, created_at: "2026-12-16T00:00:00Z" };
    const event = (phase: string, details: Record<string, unknown>) => ({ phase, label: phase, iteration: 1, details });
    const progress = [
      event("plan_ready", { research_progress: { stage: "strategy", completed: 1, total: 1, unit: "steps" } }),
      event("discovered", { words: ["ストレージパリティ", "V2H（Vehicle to Home）"], research_progress: { stage: "collection", revision: 2 } }),
      event("section_ready", { title: "導入費用の動き", text: "- 工事費込みの単価は 2019 年度の 18.7 万円から 12.1 万円に下がった。[3]\n- 目標は 2030 年に 7 万円。[4][5]", research_progress: { stage: "analysis", revision: 3 } }),
    ];
    let done = false;
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/messages$`), (route) => route.fulfill({ json: {
      conversation: { id: cid, title: "調査" },
      messages: [
        { ...base, id: "q", role: "user", content: "架空の調査", status: "completed", meta: {} },
        { ...base, id: mid, role: "assistant", content: done ? "## 結論\n\n報告の本文。" : "", status: done ? "completed" : "generating", meta: { mode: "deep", progress } },
      ],
    } }));
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: done ? null : mid, held: false } }));
    let send: ((message: string) => void) | undefined;
    await page.routeWebSocket(new RegExp(`/chat/messages/${mid}/stream`), (socket) => { send = (message) => socket.send(message); });
    await page.goto("/assistant");
    const draft = page.locator("[data-research-draft]");
    await expect(draft).toContainText("ストレージパリティ・V2H（Vehicle to Home）");
    await expect(draft).toContainText("根拠との照合はこれからです");
    await expect(draft.getByText("目標は 2030 年に 7 万円。")).toBeVisible();
    await expect(draft).not.toContainText("[4]");      // 番号はまだ仮なので出さない
    await expect.poll(() => !!send).toBeTruthy();
    send?.(JSON.stringify({ type: "progress", ...event("section_ready", { title: "とても長い観点の名前がここに入る場合の折り返しの確認", text: "- 次の観点。[1]", research_progress: { stage: "analysis", revision: 4 } }) }));
    await expect(draft.locator("details")).toHaveCount(2);
    await expect(draft.getByText("次の観点。")).toBeVisible();      // 新しく書けた所が開く
    expect(await draft.evaluate((el) => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    await page.screenshot({ path: test.info().outputPath("draft.png") });
    done = true;
    await page.reload();
    await expect(page.getByText("報告の本文。")).toBeVisible();
    await expect(draft).toHaveCount(0);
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

// 公開学術の集計だけをコピーする。あとから鍵をかけた会話・未計測の古い発言にはこの欄を出さない。
for (const width of [320, 1280]) {
  test(`finished evidence-stage counters are count-only (${width}px)`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 800 });
    await establishSession(page, context);
    const cid = `research-evidence-${width}`;
    await page.evaluate((id) => localStorage.setItem("cd-chat-conversation", id), cid);
    const stage = (n: number) => ({ rows: n, known_gather_keys: n, unidentified_or_duplicate_rows: 0, admitted_text_prefix_rows: 0 });
    const delta = (keep: number, remove: number) => ({ retained_keys: keep, removed_keys: remove, added_keys: 0,
      retained_keys_changed_snippet: 0, retained_keys_lost_admitted_prefix: 0, removed_keys_with_admitted_prefix: 0, added_keys_with_admitted_prefix: 0 });
    const evidence_stages = { discovered_rows: 8, read_scheduled_sources: 6, admitted_text_sources: 0,
      usable: stage(7), selected: stage(4), final: stage(4), usable_to_selected: delta(4, 3), selected_to_final: delta(4, 0),
      receipt_attestation: "not_available", edition_attestation: "not_measured", facet_attestation: "not_measured",
      query: "synthetic-private-marker" };
    const research = { rounds: 1, search_calls: 8, sources_discovered: 8, sources_selected: 4, repositories_inspected: 0,
      elapsed_s: 4, stage_log: [{ phase: "plan", t: 0 }, { phase: "verify", t: 3 }], evidence_stages };
    const base = { thinking: "", model: "", error: "", job_id: null, created_at: "2026-12-16T00:00:00Z" };
    let locked = false;
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/messages$`), (route) => route.fulfill({ json: {
      conversation: { id: cid, title: "調査", confidential: locked },
      messages: [
        { ...base, id: "q", role: "user", content: "架空の調査", status: "completed", meta: {} },
        { ...base, id: "a", role: "assistant", content: "合成の報告", status: "completed", meta: { mode: "deep", research } },
      ],
    } }));
    await page.route(new RegExp(`/api/v1/chat/conversations/${cid}/queue$`), (route) => route.fulfill({ json: { items: [], generating_message_id: null, held: false } }));
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (text: string) => { (window as unknown as { fixtureCopied?: string }).fixtureCopied = text; } } });
    });
    await page.goto("/assistant");
    await page.locator("[data-research-summary] summary").click();
    const panel = page.locator("[data-research-evidence-stages]");
    await expect(panel).toContainText("発見 8 件");
    await expect(panel).toContainText("版・根拠充足率: 未計測");
    await expect(panel).not.toContainText("synthetic-private-marker");
    await panel.getByRole("button", { name: "件数の診断をコピー" }).click();
    const copied = await page.evaluate(() => (window as unknown as { fixtureCopied?: string }).fixtureCopied);
    expect(copied).toBeDefined();
    expect(JSON.parse(copied!).usable.rows).toBe(7);
    expect(copied).not.toContain("synthetic-private-marker");
    expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    locked = true;
    await page.reload();
    await expect(page.locator("[data-secret-lock=locked]")).toBeVisible();
    await page.locator("[data-research-summary] summary").click();
    await expect(panel).toHaveCount(0);
  });
}
