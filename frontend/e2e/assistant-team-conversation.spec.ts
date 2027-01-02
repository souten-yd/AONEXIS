// 目的: 会話から AI チームへ（CT1）。会話の入力欄の上に、その会話から頼んだチームのカードを出す。
//       - 下書き: 依頼書を読む・直す・「この内容で任せる」（直した文を送る）・「やめる」。押すまで走らない。
//       - 走っている: 進み具合・チームからの質問にカードで答える・「進み具合を説明して」で会話へ送る。
//       - 終わった: まとめ・「直してほしいこと」で入力欄へ下書き・チームの画面で取り込む。
//       ＋メニューに「AI チームに任せる」が出る。320px でもはみ出さない。
//       2026-12-20: 全操作を会話で（再開・取り込み・閉じる・止まった仕事のやり直し/外す）。取り込み・閉じるは 2 段の確認。
//       人を待つ 5 種だけをカードの上の「あなたの判断待ち」に出す。読み取りは一覧の要約（room）。入切（code_team）は会話に持つ。
// 根拠: 2026-11-29 利用者「AI アシスタントで色々話して、そのまま OpenCode で開発するか AI チームに依頼するかを選べる。
//       AI チームを選んだら、AI アシスタントで進捗や結果の説明・質疑・修正依頼ができると良い」。
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const NAME = "ws-20261129-1";
const REPO = `/data/sandboxes/${NAME}/work/repo`;

const msg = (id: string, role: "user" | "assistant", content: string, meta: Record<string, unknown> = {}) => ({
  id, role, content, thinking: "", status: "completed", job_id: null, model: "", error: "", meta,
  created_at: "2026-11-29T00:00:00Z",
});

const room = (extra: Record<string, unknown>) => ({
  state: "running", attention: [], phase: "implement", progress: { done: 0, total: 0 }, active: 0, leader_status: "", outcome: "",
  landed: false, request: "", started_at: 1, finished_at: 0, tokens: 0, cost_usd: 0, conversation_id: "tc1", last: "", summary: "",
  can_land: false, draft: "", ...extra,
});
const base = { tasks: [], created_at: 1 };
const DRAFT = { ...base, id: "t0000000a", name: "ログインを作る", room: room({
  state: "attention", leader_status: "", attention: [{ kind: "draft", conversation_id: "tc1" }],
  draft: "## 目的\nログインを作る\n\n## 受け入れ条件\npytest が通る" }) };
const RUNNING = { ...base, id: "t0000000b", name: "検索を速くする", created_at: 2,
  tasks: [{ id: 1, title: "a", status: "done" }, { id: 2, title: "b", status: "doing" }],
  room: room({ state: "attention", leader_status: "running", progress: { done: 1, total: 2 }, last: "仕事 #1 を統合しました",
    attention: [{ kind: "question", id: "q1", text: "索引はどれにしますか", options: ["FTS5", "trigram"], at: 1 }] }) };
const DONE = { ...base, id: "t0000000c", name: "画面を直す", created_at: 0, room: room({
  state: "attention", leader_status: "done", summary: "画面のはみ出しを直しました。試験 12 件合格。", can_land: true,
  attention: [{ kind: "land", text: "画面のはみ出しを直しました", changes: 3, checks: "passed" }] }) };
const STUCK = { ...base, id: "t0000000e", name: "検索の索引", created_at: 3, tasks: [{ id: 7, title: "索引を作る", status: "blocked" }],
  room: room({ state: "attention", leader_status: "running", last: "仕事 #7 が止まりました",
    attention: [{ kind: "stuck", task: 7, text: "索引を作る", reason: "blocked" }] }) };
const STOPPED = { ...base, id: "t0000000f", name: "夜の集計", created_at: 4, room: room({
  state: "attention", leader_status: "failed", attention: [{ kind: "stopped", status: "failed", text: "担い手が全部上限です" }] }) };
const OTHER = { ...DONE, id: "t0000000d", name: "別の会話", room: { ...DONE.room, conversation_id: "zz" } };

async function openAssistant(page: Page, opts: { codeTeam?: boolean; machines?: Record<string, unknown>; teams?: Record<string, unknown>[]; plain?: boolean; more?: Record<string, unknown>[] } = {}) {
  const calls: { url: string; body: unknown }[] = [];
  const sent: string[] = [];
  await page.route(/\/api\/v1\/meta$/, async (route) => {
    const response = await route.fetch();
    const meta = await response.json();
    meta.enabled_features = [...(meta.enabled_features ?? []), "opencode-v2"];
    return route.fulfill({ response, json: meta });
  });
  await page.route(/\/api\/v1\/opencode\/workspaces$/, (route) => route.fulfill({ json: { workspaces: [{
    name: NAME, source: "controldeck", source_label: "AONEXIS 本体", origin: "", branch: `sandbox/${NAME}`,
    dirty: false, unpushed: 0, created_at: 1, last_used: Date.now() / 1000 - 60, repo_path: REPO }] } }));
  await page.route(/\/api\/v1\/opencode\/projects$/, (route) => route.fulfill({ json: {
    root: "/CodeDEV", projects: opts.plain ? [{ name: "zaiko", path: "/CodeDEV/zaiko", git: true }] : [] } }));
  await page.route(/\/api\/v1\/chat\/opencode\/permission-mode$/, (route) => route.fulfill({ json: { mode: "auto" } }));
  await page.route(/\/api\/v1\/chat\/conversations\/tc1\/messages$/, (route) => {
    if (route.request().method() === "POST") {
      sent.push(String((route.request().postDataJSON() as { content?: string }).content ?? ""));
      return route.fulfill({ status: 503, json: { detail: "E2E では送らない" } });
    }
    return route.fulfill({ json: {
      conversation: { id: "tc1", title: "チームに頼む", code_team: opts.codeTeam ?? false },
      messages: [msg("u1", "user", "ログインを作りたい"), msg("a1", "assistant", "依頼書の下書きを作りました。", opts.plain ? { mode: "chat" } : { mode: "code", project_path: REPO, agent: "build" }), ...(opts.more ?? [])],
    } });
  });
  await page.route(/\/api\/v1\/chat\/conversations\/tc1\/send$/, (route) => {
    sent.push(String((route.request().postDataJSON() as { content?: string }).content ?? ""));
    return route.fulfill({ status: 503, json: { detail: "E2E では送らない" } });
  });
  await page.route(/\/api\/v1\/chat\/conversations\/tc1\/queue$/, (route) =>
    route.fulfill({ json: { items: [], generating_message_id: null, held: false } }));
  await page.route(/\/api\/v1\/commander\/team-machines$/, (route) => route.fulfill({ json: opts.machines ?? {
    default: "", here: { ready: true, reason: "", closed_reason: "" }, machines: [], recommended: "", opencode: true } }));
  const board = { teams: opts.teams ?? [DRAFT, RUNNING, DONE, STUCK, STOPPED, OTHER] as Record<string, unknown>[] };
  await page.route(/\/api\/v1\/commander\/teams\?summary=true$/, (route) => route.fulfill({ json: board }));
  await page.route(/\/api\/v1\/commander\/teams\/attention$/, (route) => route.fulfill({ json: {
    teams: 2, items: [{ team_id: "t0000000b", name: "検索を速くする", kind: "question", count: 1, conversation_id: "tc1" },
      { team_id: "t0000000x", name: "別の会話の件", kind: "land", count: 1, conversation_id: "zz" }] } }));
  await page.route(/\/api\/v1\/chat\/conversations\/tc1$/, (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    calls.push({ url: `conversation:${route.request().method()}`, body: route.request().postDataJSON() });
    return route.fulfill({ json: { id: "tc1", title: "チームに頼む", code_team: true } });
  });
  await page.route(/\/api\/v1\/commander\/teams\/t\w+\/(draft\/start|draft|questions\/q1\/answer|leader\/land|leader\/resume|leader\/run|leader\/note|close|tasks\/\d+\/(redo|drop))$/, (route) => {
    calls.push({ url: route.request().url().replace(/^.*\/teams\//, ""), body: route.request().postDataJSON() });
    return route.fulfill({ json: { ok: true } });
  });
  await page.evaluate(() => localStorage.setItem("cd-chat-conversation", "tc1"));
  await page.goto("/assistant");
  await expect(page.locator("[data-assistant-shell]")).toBeVisible();
  return { calls, sent, board };
}

for (const width of [320, 1280]) {
  test(`会話のチームのカード: 判断待ち・下書き・質問・取り込み・止まった仕事（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E 資格情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const { calls } = await openAssistant(page);
    const teams = page.locator("[data-conversation-teams]");
    await expect(teams).toBeVisible();
    await expect(page.locator("[data-conversation-team]")).toHaveCount(5);              // 別の会話のチームは出さない
    await expect(page.locator('[data-conversation-team="t0000000d"]')).toHaveCount(0);

    // 判断待ちを束ねる箱は置かない（件数は上の行の Nexarch の印だけ）。判断待ちのあるカードが上に並ぶ
    await expect(page.locator("[data-conversation-waiting]")).toHaveCount(0);
    const order = await page.locator("[data-conversation-team]").evaluateAll((els) => els.map((e) => e.getAttribute("data-conversation-team")));
    expect(order.slice(0, 5).sort()).toEqual(["t0000000a", "t0000000b", "t0000000c", "t0000000e", "t0000000f"]);
    // 選択肢の質問・下書きの「任せる」は、カードを開かずその場で答えられる
    const quick = page.locator('[data-conversation-team="t0000000b"] [data-team-quick-option]');
    await expect(quick).toHaveCount(2);
    await quick.filter({ hasText: "trigram" }).click();
    await expect.poll(() => calls.find((c) => c.url.endsWith("questions/q1/answer"))?.body).toEqual({ answer: "trigram" });
    await expect(page.locator('[data-conversation-team="t0000000a"] [data-team-quick-start]')).toBeVisible();

    // たたんだ行: 札（確認待ち・質問・取り込み待ち・仕事の停止・止まった）＋ 2 行目に最新の 1 行
    await expect(page.locator('[data-conversation-team="t0000000a"]')).toContainText("確認待ち");
    await expect(page.locator('[data-conversation-team="t0000000b"]')).toContainText("質問 1");
    await expect(page.locator('[data-conversation-team="t0000000b"] [data-team-last]')).toHaveText("索引はどれにしますか");
    await expect(page.locator('[data-conversation-team="t0000000c"] [data-team-chip]')).toHaveText("取り込み待ち");
    await expect(page.locator('[data-conversation-team="t0000000e"] [data-team-chip]')).toHaveText("仕事の停止 1");
    await expect(page.locator('[data-conversation-team="t0000000f"] [data-team-chip]')).toHaveText("止まった");
    await expect(page.locator("[data-conversation-team-body]")).toHaveCount(0);
    await expect(page.getByText("依頼書の下書きを作りました。")).toBeVisible();
    await expect(page.getByText("答えました")).toHaveCount(0, { timeout: 8000 });   // トーストは 1 つだけ・消えてから撮る
    await page.screenshot({ path: `test-results/assistant-team-rows-${width}.png`, fullPage: false });

    // 下書き: 開く → 読む → 直す → 直した文で任せる
    const draft = page.locator('[data-conversation-team="t0000000a"]');
    await draft.locator("[data-conversation-team-toggle]").click();
    await expect(draft.locator("[data-team-draft-text]")).toContainText("pytest が通る");
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/assistant-team-cards-${width}.png`, fullPage: false });
    await draft.getByRole("button", { name: "直す" }).click();
    await draft.getByLabel("依頼書").fill("## 目的\nログインを作る（メールで）");
    await draft.getByRole("button", { name: "この内容で任せる" }).click();
    await expect.poll(() => calls.find((c) => c.url.endsWith("draft/start"))?.body).toEqual({ text: "## 目的\nログインを作る（メールで）" });

    // 走っている: 開くと進み・最新の動き・質問。選択肢で答える
    const running = page.locator('[data-conversation-team="t0000000b"]');
    await running.locator("[data-conversation-team-toggle]").click();
    await expect(running).toContainText("仕事 1/2 済み");
    await expect(running).toContainText("仕事 #1 を統合しました");
    await running.getByRole("button", { name: "FTS5" }).click();
    await expect.poll(() => calls.filter((c) => c.url.endsWith("questions/q1/answer")).at(-1)?.body).toEqual({ answer: "FTS5" });

    // 終わった: まとめ・取り込みは 2 段の確認（1 回目は何も送らない）・閉じるも同じ
    const done = page.locator('[data-conversation-team="t0000000c"]');
    await done.locator("[data-conversation-team-toggle]").click();
    await expect(done).toContainText("画面のはみ出しを直しました");
    await expect(done.getByRole("link", { name: "Nexarch で開く" })).toHaveAttribute("href", /view=team&team=t0000000c/);
    await done.getByRole("button", { name: "取り込む" }).first().click();
    await expect(done.locator('[data-team-confirm-panel="land"]')).toContainText("3 件の変更が元のブランチへ入ります");
    expect(calls.find((c) => c.url.endsWith("leader/land"))).toBeUndefined();
    await page.screenshot({ path: `test-results/assistant-team-land-confirm-${width}.png`, fullPage: false });
    await done.locator('[data-team-confirm-go="land"]').click();
    await expect.poll(() => calls.some((c) => c.url.endsWith("leader/land"))).toBe(true);
    await done.getByRole("button", { name: "閉じる" }).click();
    expect(calls.find((c) => c.url.endsWith("/close"))).toBeUndefined();
    await done.locator('[data-team-confirm-go="close"]').click();
    await expect.poll(() => calls.some((c) => c.url.endsWith("/close"))).toBe(true);
    await done.locator("[data-team-more]").click();
    await done.getByRole("menuitem", { name: "直してほしいこと" }).click();
    await expect(page.locator("textarea").last()).toHaveValue(/チーム「画面を直す」（t0000000c）に、続けて直してほしいこと: /);

    // 止まった仕事: 指示つきでやり直す・外す（2 段）
    const stuck = page.locator('[data-conversation-team="t0000000e"]');
    await stuck.locator("[data-conversation-team-toggle]").click();
    await stuck.locator("[data-team-redo]").click();
    await stuck.getByLabel("やり直しの指示").fill("索引を FTS5 で");
    await stuck.getByRole("button", { name: "頼む" }).click();
    await expect.poll(() => calls.find((c) => c.url.endsWith("tasks/7/redo"))?.body).toEqual({ note: "索引を FTS5 で" });
    await stuck.getByRole("button", { name: "外す" }).first().click();
    expect(calls.find((c) => c.url.endsWith("tasks/7/drop"))).toBeUndefined();
    await stuck.locator('[data-team-confirm-go="drop-7"]').click();
    await expect.poll(() => calls.some((c) => c.url.endsWith("tasks/7/drop"))).toBe(true);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

    // リーダーが止まった: 理由と「再開」
    const stopped = page.locator('[data-conversation-team="t0000000f"]');
    await stopped.locator("[data-conversation-team-toggle]").click();
    await expect(stopped).toContainText("担い手が全部上限です");
    await stopped.locator("[data-team-resume]").click();
    await expect.poll(() => calls.some((c) => c.url.endsWith("leader/resume"))).toBe(true);
    await stopped.locator("[data-team-more]").click();
    await teams.screenshot({ path: `test-results/assistant-team-open-${width}.png` });
    await page.screenshot({ path: `test-results/assistant-team-open-view-${width}.png` });
  });
}

// 目的: 全チーム横断の「判断待ち」の印（上の行・目立たない）。押すと一覧、会話があればその会話へ。
// 根拠: 2026-12-20 利用者「ネクサークは AI アシスタントで全ての制御ができるか。ごちゃごちゃしない程度で」（調査 E の抜け 9）。
test("上の行の判断待ちの印は全チーム横断で、別の会話へ移れる（390px）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E 資格情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  await openAssistant(page);
  const mark = page.locator("[data-waiting-teams] button").first();
  await expect(mark).toHaveAttribute("aria-label", "判断待ち 2 チーム");
  await mark.click();
  await expect(page.locator('[data-waiting-team="t0000000b"]')).toContainText("この会話");
  await expect(page.locator('[data-waiting-team="t0000000x"]')).toContainText("会話へ");
  await page.screenshot({ path: "test-results/assistant-waiting-teams-390.png" });
});

// 目的: ＋の Nexarch の入切は会話に持つ（別の端末で開いても同じ）。サーバーの値で入っている状態になり、切ると PATCH で保存する。
test("＋の Nexarch の入切は会話に保存される（390px）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E 資格情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  const { calls } = await openAssistant(page, { codeTeam: true });
  const pill = page.locator('[data-composer-pill="nexarch"]');
  await expect(pill).toBeVisible();                       // この端末で入れていなくても、会話の値で入っている
  await pill.getByRole("button").click();
  await expect.poll(() => calls.find((c) => c.url === "conversation:PATCH")?.body).toEqual({ code_team: false });
});

// 目的: ＋の中の Nexarch のトグル（アイコンのボタン）が AI チームの入口。入れると入力欄に Nexarch の印が出て、
//       送る発言に code_team が付く（サーバーは「自分で書き換えず、依頼書の下書きを作る」指示を付ける）。印を押すと切れる。
// 根拠: 2026-11-29 利用者「AI アシスタントのプラスボタン内にネクサークボタンをトグルアイコンボタンとして追加し、AI チームの入口に」。
test("＋の Nexarch のトグルで AI チームに任せる（390px）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E 資格情報がありません");
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  const { sent } = await openAssistant(page);
  const bodies: Record<string, unknown>[] = [];
  page.on("request", (req) => {
    if (/\/chat\/conversations\/tc1\/(send|queue)$/.test(req.url()) && req.method() === "POST") {
      bodies.push(req.postDataJSON() as Record<string, unknown>);
    }
  });
  await page.getByRole("button", { name: "添付・機能・権限" }).click();
  const toggle = page.locator('[data-plus-toggle="nexarch"]');
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await page.screenshot({ path: "test-results/assistant-plus-nexarch-390.png" });
  await toggle.click();
  const pill = page.locator('[data-composer-pill="nexarch"]');
  await expect(pill).toBeVisible();
  await page.locator("textarea").last().fill("検索を速くしたい");
  await page.locator("textarea").last().press("Enter");
  await expect.poll(() => bodies.at(-1)?.code_team).toBe(true);
  expect(bodies.at(-1)?.mode).toBe("code");
  expect(sent.length + bodies.length).toBeGreaterThan(0);
  // 印を押すと切れる・＋でも切れていると分かる
  await pill.getByRole("button").click();
  await expect(pill).toHaveCount(0);
  await page.getByRole("button", { name: "添付・機能・権限" }).click();
  await expect(page.locator('[data-plus-toggle="nexarch"]')).toHaveAttribute("aria-checked", "false");
});

// 目的: 会話を開いている間にチームから新しい質問が来たら、知らせを出してその札を開く（CT2）。開いた最初の状態では鳴らさない。
// 根拠: 2026-11-29 利用者「AI チームを選んだら、AI アシスタントで進捗や結果の説明・質疑ができると良い」。
test("会話を開いている間の新しい質問で知らせて札を開く（390px）", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E 資格情報がありません");
  test.setTimeout(100_000);
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  const quiet = { ...RUNNING, room: { ...RUNNING.room, state: "running", attention: [] } };
  const { board } = await openAssistant(page);
  board.teams = [quiet];
  await page.reload();
  const card = page.locator('[data-conversation-team="t0000000b"]');
  await expect(card).toContainText("進行中 1/2");
  await expect(card.locator("[data-conversation-team-body]")).toHaveCount(0);
  board.teams = [{ ...RUNNING }];                                   // 次の読み直しで質問が来る
  // 読み直しは、待ちが無いとき 20 秒おき・あるとき 8 秒おき（ConversationTeams の POLL_QUIET_MS）。その 1 周より長く待つ。
  await expect(page.getByText("AI チーム「検索を速くする」から質問があります")).toBeVisible({ timeout: 35_000 });
  await expect(card.locator("[data-conversation-team-body]")).toBeVisible();
  await expect(card).toContainText("索引はどれにしますか");
});

// ---- ほかの機械（推論 PC）で動くチーム ----
const PC = { id: "pc", name: "推論 PC", ready: true, reason: "", closed_reason: "ローカル LLM のチームリーダーがいません", asleep: true, busy: false };
/** この機械にはチームリーダーになれる CLI が無い（全体が隔離の中で動く Mac）。 */
const MACHINES = { default: "", here: { ready: false, reason: "チームリーダーになれる CLI がありません", closed_reason: "チームリーダーになれる CLI がありません" },
  machines: [PC, { ...PC, id: "far", name: "借りた機械", ready: false, reason: "手元の機械として扱われていないため、作業場所を渡せません", closed_reason: "手元の機械ではありません" }],
  recommended: "pc", opencode: false };
const remote = (extra: Record<string, unknown>) => ({ machine: "pc", name: "推論 PC", step: "running", uncommitted: false, left_out: [], problem: "", seen: Date.now() / 1000,
  closed: false, lost: "", ...extra });

for (const width of [320, 1280]) {
  // 目的: 下書きを、選んだ機械へ任せられること。任せた後の段（送っている量・つながらない・受け取れない変更）が、会話のカードで分かること。
  // 評価: 使えない機械は理由つきで選べない。おすすめの機械が選ばれていて、そのまま任せると machine が付く。OpenCode の無い機械では、伝言・続きの依頼を
  //       会話の LLM を通さずカードから直接送る。横にはみ出さない。
  // 対象: file:frontend/src/features/workflows/ConversationTeams.tsx, file:frontend/src/features/commander/TeamMachine.tsx。根拠: docs/remote-teams.md。
  test(`ほかの機械へ任せたチームのカード（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E 資格情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const sending = { ...RUNNING, room: { ...RUNNING.room, attention: [], state: "running", progress: { done: 0, total: 0 } },
      machine: "pc", remote: remote({ step: "sending", said: "資料を送っています", done: 12_000_000, total: 40_000_000 }) };
    const lost = { ...sending, id: "t0000000g", name: "切れたチーム", remote: remote({ lost: "応答がありません", seen: Date.now() / 1000 - 300 }) };
    const landed = { ...DONE, machine: "pc", remote: remote({ uncommitted: true, left_out: [".env", "models/big.bin"], problem: "変更を受け取れませんでした: submodule が含まれています" }) };
    const back = { ...DRAFT, room: { ...DRAFT.room, draft_error: "推論 PC の Claude にログインしていません", draft_machine: "pc" } };
    const { calls } = await openAssistant(page, { codeTeam: true, machines: MACHINES, teams: [back, sending, lost, landed] });
    const card = (id: string) => page.locator(`[data-conversation-team="${id}"]`);
    await expect(card("t0000000a").locator("[data-team-quick-start]")).toHaveText("この内容で任せる（推論 PC）");
    await expect(card("t0000000a").locator("[data-team-last]")).toHaveText("推論 PC の Claude にログインしていません");
    await expect(card("t0000000b").locator("[data-team-last]")).toHaveText("推論 PC: 資料を送っています 12/40 MB");
    await expect(card("t0000000g").locator("[data-team-chip]")).toHaveText("つながりません");
    await expect(card("t0000000g").locator("[data-team-last]")).toHaveText("推論 PC とつながりません（最後に見たのは 5 分前）");

    const draft = card("t0000000a");
    await draft.locator("[data-conversation-team-toggle]").click();
    const select = draft.getByLabel("動かす機械");
    await expect(select).toHaveValue("pc");
    await expect(select.locator('option[value=""]')).toBeDisabled();
    await expect(select.locator('option[value="far"]')).toBeDisabled();
    await expect(draft.locator("[data-team-machine-problem]")).toHaveCount(2);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    const right = await page.locator("[data-conversation-team]").evaluateAll((els) => Math.max(...els.map((e) => e.getBoundingClientRect().right)));
    expect(right).toBeLessThanOrEqual(width);                                          // 親が隠すので、はみ出しは札の右端で見る
    await page.screenshot({ path: `test-results/team-remote-draft-${width}.png` });
    await draft.locator("[data-team-draft-start]").click();
    await expect.poll(() => calls.find((c) => c.url.endsWith("draft/start"))?.body).toEqual({ text: "", machine: "pc" });
    await draft.locator("[data-conversation-team-toggle]").click();

    const done = card("t0000000c");
    await done.locator("[data-conversation-team-toggle]").click();
    await expect(done.locator("[data-team-remote]")).toContainText("推論 PC で動かしました");
    await expect(done.locator("[data-team-remote-problem]")).toContainText("submodule");
    await expect(done.locator("[data-team-remote]")).toContainText("渡していない物: .env・models/big.bin");
    await expect(done.locator("[data-team-more]")).toHaveCount(0);
    await done.locator("[data-team-tell]").click();
    await done.getByLabel("直してほしいこと").fill("余白を広げて");
    await page.screenshot({ path: `test-results/team-remote-done-${width}.png` });
    await done.getByRole("button", { name: "頼む", exact: true }).click();
    await expect.poll(() => calls.find((c) => c.url.endsWith("leader/run"))?.body).toEqual({ goal: "余白を広げて" });
    await done.locator("[data-conversation-team-toggle]").click();
    const cut = card("t0000000g");
    await cut.locator("[data-conversation-team-toggle]").click();
    await cut.locator("[data-team-tell]").click();
    await cut.getByLabel("チームリーダーに伝える").fill("急がなくてよい");
    await cut.getByRole("button", { name: "伝える", exact: true }).last().click();
    await expect.poll(() => calls.find((c) => c.url.endsWith("leader/note"))?.body).toEqual({ text: "急がなくてよい" });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/team-remote-lost-${width}.png` });
  });

  // 目的: 休んでいる機械のチームを止めた時、「次に起きた時に止めます」と分かり、気が変わったら「再開」で取りやめられること。
  // 評価: 返事の文が知らせに出る。札・たたんだ行・開いた中に待ちが出て、「止める」の代わりに「再開」が出る。「チームは相手の側で続いています」とは出さない。横にはみ出さない。
  // 対象: file:frontend/src/features/workflows/ConversationTeams.tsx, file:frontend/src/features/commander/TeamMachine.tsx, file:frontend/src/features/commander/LeaderTimeline.tsx,
  //       api:POST /api/v1/commander/teams/{team_id}/leader/stop。根拠: docs/remote-teams.md の 7（2027-01-03 の点検）。
  test(`休んでいる機械のチームを止める（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E 資格情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const far = (extra: Record<string, unknown>) => ({ ...RUNNING, room: { ...RUNNING.room, attention: [], state: "running" }, machine: "pc",
      remote: remote({ lost: "応答がありません", seen: Date.now() / 1000 - 300, ...extra }) });
    const { board, calls } = await openAssistant(page, { codeTeam: true, machines: MACHINES, teams: [far({})] });
    const note = "推論 PC は休んでいるか、つながりません。起こさずに、次に起きた時に止めます";
    await page.route(/\/leader\/stop$/, (route) => { board.teams = [far({ stopping: true })]; return route.fulfill({ json: { stopped: false, note } }); });
    const card = page.locator('[data-conversation-team="t0000000b"]');
    await card.locator("[data-conversation-team-toggle]").click();
    await expect(card.locator("[data-team-remote]")).toContainText("チームは相手の側で続いています");
    await card.getByRole("button", { name: "止める", exact: true }).click();
    await expect(page.getByText(note)).toBeVisible();
    await expect(card.locator("[data-team-chip]")).toHaveText("止めます");
    await expect(card.locator("[data-team-remote]")).toContainText("推論 PC が次に起きた時に止めます");
    await expect(card.locator("[data-team-remote-stopping]")).toContainText("「再開」");
    await expect(card.locator("[data-team-remote]")).not.toContainText("続いています");
    await expect(card.getByRole("button", { name: "止める", exact: true })).toHaveCount(0);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/team-remote-stopping-${width}.png` });
    await card.locator("[data-team-resume]").click();
    await expect.poll(() => calls.some((c) => c.url.endsWith("leader/resume"))).toBe(true);
    await card.locator("[data-conversation-team-toggle]").click();
    await expect(card.locator("[data-team-last]")).toHaveText("推論 PC が次に起きた時に止めます");
  });

  // 目的: 会話を開いたまま、相手の機械で許可されると、＋に AI チームの入口がひとりでに出ること。
  // 評価: 許可を待つ間だけ読み直す（waiting が偽になった後は増えない）。読み込み直しも、設定の面を開くことも要らない。
  // 対象: file:frontend/src/features/commander/TeamMachine.tsx, api:GET /api/v1/commander/team-machines。根拠: 2026-12-28 の評価（30 秒待っても出なかった）。
  test(`相手が許可すると、＋に AI チームの入口が出る（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E 資格情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    let asked = 0;
    page.on("request", (req) => { if (/\/commander\/team-machines$/.test(req.url())) asked += 1; });
    const opts: Parameters<typeof openAssistant>[1] = { machines: { ...MACHINES, machines: [], recommended: "", waiting: true }, teams: [], plain: true };
    await openAssistant(page, opts);
    const plus = page.getByRole("button", { name: "添付・機能・権限" });
    await plus.click();
    await expect(page.getByRole("menu", { name: "添付・機能・権限" })).toBeVisible();
    await expect(page.locator('[data-plus-toggle="nexarch"]')).toHaveCount(0);
    opts!.machines = { ...MACHINES, waiting: false };
    await expect(page.locator('[data-plus-toggle="nexarch"]')).toBeVisible({ timeout: 8_000 });
    const settled = asked;
    await page.waitForTimeout(5_000);
    expect(asked).toBe(settled);
  });

  // 目的: 下書きができるまで札の場所に様子が出て、できたら待たずに札になること。任せた後は、札を閉じたままでも、切れた事が数秒〜十数秒で分かり、
  //       動いている間は現在形で書くこと。
  // 評価: 生成の流れ（下書き中 → 起こしている → 終わり）と一覧の答えを順に差し替え、札が出るまで・切断が出るまでの時間に上限を置いて見る。
  // 対象: file:frontend/src/features/workflows/ConversationTeams.tsx, file:frontend/src/features/workflows/AssistantChat.tsx, file:frontend/src/features/commander/TeamMachine.tsx
  // 根拠: 2026-12-28 の評価。札は次の取り直し（20 秒おき）まで出ず（約 19 秒）、閉じた札には切断が 37 秒たっても出ず、動いている最中に「動かしました」と出た。
  test(`下書きの場所と札の速さ・切断・現在形（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E 資格情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    let say: (body: Record<string, unknown>) => void = () => undefined;
    await page.routeWebSocket(/\/chat\/messages\/a2\/stream/, (ws) => { say = (body) => ws.send(JSON.stringify(body)); });
    const { board } = await openAssistant(page, { codeTeam: true, plain: true, machines: MACHINES, teams: [],
      more: [msg("u2", "user", "一覧に色を付けたい"), { ...msg("a2", "assistant", ""), status: "generating", job_id: "j2" }] });
    const drafting = page.locator("[data-team-drafting]"), cards = page.locator("[data-conversation-team]");
    await expect(drafting).toHaveCount(0);
    await expect.poll(async () => { say({ type: "progress", phase: "team_draft", label: "下書きを作っています", iteration: 0, details: {} }); return drafting.count(); }).toBe(1);
    await expect(drafting).toHaveText(/下書きを作っています$/);
    say({ type: "progress", phase: "team_draft", label: "下書きを作っています。推論 PC を起こしています（約 40 秒）", iteration: 0, details: {} });
    await expect(drafting).toContainText("推論 PC を起こしています（約 40 秒）");
    await expect(page.getByText("調査（実行中）")).toHaveCount(0);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/team-drafting-${width}.png` });

    board.teams = [DRAFT];
    say({ type: "delta", content: "入力欄の上のカードで読んで直し、「この内容で任せる」を押すと始まります。" });
    say({ type: "done", status: "succeeded", error: "", conversation_id: "tc1", reply_completed: true });
    await expect(cards).toHaveCount(1, { timeout: 4_000 });
    await expect(drafting).toHaveCount(0);

    const far = (extra: Record<string, unknown>) => ({ ...RUNNING, id: DRAFT.id, name: DRAFT.name, machine: "pc", remote: remote(extra),
      room: { ...RUNNING.room, attention: [], state: "running", last: "" } });
    board.teams = [far({ step: "sending", said: "起こしています" })];
    await cards.first().locator("[data-team-quick-start]").click();
    await expect(cards.first().locator("[data-team-last]")).toHaveText("推論 PC: 起こしています", { timeout: 4_000 });
    board.teams = [far({ step: "sending", said: "推論 PC とつながりません（つなぎ直しています）" })];
    await expect(cards.first().locator("[data-team-last]")).toHaveText("推論 PC とつながりません（つなぎ直しています）", { timeout: 5_000 });
    board.teams = [far({})];
    await expect(cards.first().locator("[data-team-last]")).toHaveCount(0, { timeout: 5_000 });
    board.teams = [far({ lost: "応答がありません" })];
    await expect(cards.first().locator("[data-team-chip]")).toHaveText("つながりません", { timeout: 8_000 });
    await expect(cards.first().locator("[data-conversation-team-toggle]")).toHaveAttribute("aria-expanded", "false");
    await page.screenshot({ path: `test-results/team-lost-closed-${width}.png` });
    board.teams = [far({})];
    await cards.first().locator("[data-conversation-team-toggle]").click();
    await expect(cards.first().locator("[data-team-remote]")).toHaveText("推論 PC で動いています", { timeout: 8_000 });
  });

  // 目的: OpenCode を動かせない機械でも、＋の Nexarch を入れて作業場所を選び、依頼書の下書きを頼めること。
  // 評価: 送る発言は mode が chat のまま code_team と作業場所が付く（行き先の判定は挟まない）。作業場所が無ければ送らずに案内する。
  // 対象: file:frontend/src/features/workflows/AssistantChat.tsx, api:GET /api/v1/commander/team-machines。根拠: 司令塔では OpenCode 用の箱を作れない（docs/remote-teams.md）。
  test(`OpenCode の動かない機械で AI チームに頼む（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E 資格情報がありません");
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    const bodies: Record<string, unknown>[] = [];
    let routed = 0;
    page.on("request", (req) => {
      if (/\/chat\/conversations\/tc1\/send$/.test(req.url())) bodies.push(req.postDataJSON() as Record<string, unknown>);
      if (/\/chat\/route$/.test(req.url())) routed += 1;
    });
    await openAssistant(page, { machines: MACHINES, teams: [], plain: true });
    await page.getByRole("button", { name: "添付・機能・権限" }).click();
    await page.locator('[data-plus-toggle="nexarch"]').click();
    await expect(page.locator('[data-composer-pill="nexarch"]')).toBeVisible();
    const place = page.getByLabel("チームの作業場所（プロジェクト）");
    await expect(place).toBeVisible();
    await expect(place.locator("option", { hasText: "作業場" })).toHaveCount(0);        // 箱の作業場は、この機械では使えない
    await page.locator("textarea").last().fill("一覧に色を付けたい");
    await page.locator("textarea").last().press("Enter");
    await expect(page.getByText("作業場所（プロジェクト）を、入力欄の上で選んでから")).toBeVisible();
    expect(bodies).toHaveLength(0);
    await place.selectOption("zaiko");
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/team-draft-by-chat-${width}.png` });
    await page.locator("textarea").last().press("Enter");
    await expect.poll(() => bodies.at(-1)).toMatchObject({ mode: "chat", code_team: true, code_project: "zaiko", code_project_path: "" });
    expect(routed).toBe(0);
  });
}
