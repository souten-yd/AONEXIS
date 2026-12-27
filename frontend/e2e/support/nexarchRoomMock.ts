/** Nexarch の管制室の spec・撮影で使う架空のデータ（在庫管理アプリの例）とモック。実在の作業場所・会話は使わない。
 *
 * 9 チーム: 要対応 3（質問・チームリーダーが止まった・完了して取り込み待ち）・進行中 1・終わった 5。
 * 要約（?summary=true の room）と全文（詳細）の両方を返す。答える・再開・取り込むは、モックの中の状態を変える。 */
import type { Page, Route } from "@playwright/test";

export type Json = Record<string, unknown>;
const T0 = 1764800000;
export const IDS = { csv: "t0aa00001", pdf: "t0aa00002", order: "t0aa00003", login: "t0aa00004" } as const;

const task = (id: number, title: string, tier: string, status: string, extra: Json = {}): Json => ({
  id, title, goal: "", acceptance: "", files: [], assignee: "", status, report: null, created_at: 1, updated_at: 1, history: [], warnings: [],
  assignee_state: "", leader_managed: true, tier, ...extra,
});
const plan = (rows: [string, string, string, string, number | null, string[]][]): Json => ({
  markdown: "# 計画", updated_at: T0,
  items: rows.map(([id, title, tier, status, task_id, depends_on]) => ({ id, title, tier, status, task_id, depends_on, files: [], checks: [] })),
});
const base = (id: string, name: string, extra: Json): Json => ({
  id, name, created_at: T0 - 86400, ...BUILTIN, overrides: [], roles: [], members: [], tasks: [], questions: [], timeline: [],
  leader_effective: { kind: "headless", cli: "claude", account: "default", model: "", effort: "" },
  workdir: `/data1tb/CodeDEV/zaiko-${id.slice(-1)}`, workdir_folder: `zaiko-${id.slice(-1)}`, workdir_name: "在庫管理アプリ", ...extra,
});
const members = [
  { kind: "headless", id: "h0000aaaa", key: "h0000aaaa", role: "researcher", cli: "claude", model: "sonnet", label: "調査の係", model_label: "Claude Sonnet" },
  { kind: "headless", id: "h0000bbbb", key: "h0000bbbb", role: "developer", cli: "opencode", model: "glm", label: "実装の係", model_label: "GLM-5.3" },
  { kind: "headless", id: "h0000cccc", key: "h0000cccc", role: "reviewer", cli: "codex", model: "gpt-a", label: "評価の係", model_label: "GPT A" },
];
const room = (state: string, extra: Json = {}): Json => ({
  state, attention: [], phase: "", progress: { done: 0, total: 0 }, active: 0, leader_status: "", outcome: "", landed: false,
  request: "", started_at: 0, finished_at: 0, tokens: 0, cost_usd: 0, ...extra,
});

export interface RoomWorld { full: Json[]; rooms: Record<string, Json>; calls: string[]; defaults: Json; machines?: Json }
/** チームの設定の組み込みの既定（backend の team_defaults.BUILTIN と同じ）。 */
export const BUILTIN: Json = {
  autonomy: "high", web_research: true, auto_resume: true, notify: true, local_only: false, git_init: true,
  on_limit: "handoff", max_parallel: 3, local_parallel: 1, swarm: false, swarm_max: 6, swarm_day_tokens: 3000000, swarm_task_tokens: 600000,
};
const LIVE = ["autonomy", "web_research", "auto_resume", "notify"];

export function makeWorld(): RoomWorld {
  const now = Math.floor(Date.now() / 1000);
  const csv = base(IDS.csv, "棚卸しの CSV 書き出し", {
    leader_run: { status: "running", endpoint: "Claude Code", n: 1, model_label: "Claude Opus", started_at: now - 1500 },
    requests: [{ at: T0, text: "棚卸しの結果を CSV で書き出せるようにして" }],
    plan: plan([["scan", "今の棚卸しの画面を調べる", "explore", "done", 1, []], ["csv", "CSV の書き出しを作る", "implement", "delegated", 2, ["scan"]],
      ["btn", "書き出しのボタンを足す", "implement", "delegated", 3, ["scan"]], ["eval", "全体を評価して試験を通す", "review", "planned", null, ["csv", "btn"]]]),
    questions: [{ id: "q1", question: "CSV の文字コードはどれにしますか", options: ["UTF-8（BOM つき）", "Shift_JIS", "両方"], asked_at: now - 300, answer: null, answered_at: null }],
    timeline: [{ at: T0, kind: "request", text: "依頼: 棚卸しの結果を CSV で書き出せるようにして" }, { at: T0 + 200, kind: "progress", text: "画面を調べ終えました。書き出しとボタンを並列で作ります" },
      { at: T0 + 400, kind: "ask", text: "利用者への質問: CSV の文字コードはどれにしますか" }],
    members, tasks: [task(1, "今の棚卸しの画面を調べる", "explore", "done", { assignee: "h0000aaaa", model_label: "Claude Sonnet" }),
      task(2, "CSV の書き出しを作る", "implement", "doing", { assignee: "h0000bbbb", model_label: "GLM-5.3",
        run: { run_id: "r1", status: "running", member: "h0000bbbb", cli: "opencode", started_at: 1, last_line: "pytest -q tests/test_export.py を実行中", progress: [], usage: null, tail: "", exit_code: null } }),
      task(3, "書き出しのボタンを足す", "implement", "todo", { model_label: "GLM-5.3" })],
  });
  const pdf = base(IDS.pdf, "帳票の PDF 出力", {
    leader_run: { status: "failed", endpoint: "Claude Code", n: 2, reason: "チームリーダーの担い手が全部上限です", started_at: now - 7200 },
    web_research: false, overrides: ["web_research"],   // このチームだけ Web の調査を禁止
    requests: [{ at: T0, text: "月次の帳票を PDF で出せるようにして" }],
    plan: plan([["scan", "帳票の項目を調べる", "explore", "done", 1, []], ["pdf", "PDF の組版を作る", "implement", "delegated", 2, ["scan"]], ["eval", "評価", "review", "planned", null, ["pdf"]]]),
    timeline: [{ at: T0, kind: "request", text: "依頼: 月次の帳票を PDF で出せるようにして" }, { at: T0 + 500, kind: "stop", text: "チームリーダーが止まりました（上限）" }],
    members, tasks: [task(1, "帳票の項目を調べる", "explore", "done"), task(2, "PDF の組版を作る", "implement", "todo")],
  });
  const order = base(IDS.order, "発注の速度改善", {
    leader_run: { status: "running", endpoint: "Claude Code", n: 1, model_label: "Claude Opus", started_at: now - 720 },
    requests: [{ at: T0, text: "発注の一覧が遅いので速くして" }],
    plan: plan([["scan", "遅い所を測る", "explore", "done", 1, []], ["idx", "索引を足す", "implement", "integrated", 2, ["scan"]], ["cache", "一覧をキャッシュする", "implement", "delegated", 3, ["scan"]],
      ["page", "ページ分けを直す", "implement", "delegated", 4, ["scan"]], ["eval", "速さを測り直す", "review", "planned", null, ["idx", "cache", "page"]]]),
    timeline: [{ at: T0, kind: "request", text: "依頼: 発注の一覧が遅いので速くして" }, { at: T0 + 300, kind: "integrate", text: "仕事 #2「索引を足す」を統合しました" }],
    members, tasks: [task(1, "遅い所を測る", "explore", "done"), task(2, "索引を足す", "implement", "done"),
      task(3, "一覧をキャッシュする", "implement", "doing", { assignee: "h0000bbbb", model_label: "GLM-5.3" }), task(4, "ページ分けを直す", "implement", "doing", { assignee: "h0000cccc", model_label: "GPT A" })],
    usage_total: { input_tokens: 412000, output_tokens: 38000, cost_usd: 1.2 },
  });
  const login = base(IDS.login, "ログインの試験", {
    leader_run: { status: "done", endpoint: "Claude Code", n: 1, model_label: "Claude Opus", started_at: now - 9000 },
    requests: [{ at: T0, text: "ログインまわりの試験を足して" }],
    plan: plan([["a", "試験の抜けを調べる", "explore", "done", 1, []], ["b", "試験を足す", "implement", "integrated", 2, ["a"]]]),
    timeline: [{ at: T0, kind: "request", text: "依頼: ログインまわりの試験を足して" }, { at: T0 + 900, kind: "finish", text: "完了: 試験を 12 件足して通しました" }],
    members, tasks: [task(1, "試験の抜けを調べる", "explore", "done"), task(2, "試験を足す", "implement", "done")],
    result: { summary: "ログインの試験を 12 件足し、全部通しました。", outcome: "done", finished_at: now - 600, remaining: [],
      checks: { status: "passed", ran_at: T0 + 800, commands: ["pytest -q"] }, changes: { files: ["tests/test_login.py", "tests/conftest.py", "src/auth.py", "README.md"], count: 4, added: 210, removed: 6 },
      usage: { input_tokens: 1, output_tokens: 1, cost_usd: 0 }, can_land: true, landed: false, team_branch: "nexarch/t0aa00004", base_branch: "main" },
  });
  const finished = ["在庫の一覧の並べ替え", "仕入先マスタの取り込み", "ラベルの印刷", "バーコードの読み取り", "月次の集計"].map((name, i) =>
    base(`t0bb0000${i + 1}`, name, {
      leader_run: { status: i === 3 ? "stopped" : "done", endpoint: "Claude Code", n: 1 }, requests: [{ at: T0, text: `${name}を作って` }],
      result: i === 3 ? undefined : { summary: `${name}を作りました`, outcome: "done", finished_at: now - 86400 * (i + 1), remaining: [], checks: null, changes: null,
        usage: { input_tokens: 0, output_tokens: 0, cost_usd: 0 }, can_land: false, landed: true, team_branch: "", base_branch: "main" },
    }));
  const rooms: Record<string, Json> = {
    [IDS.csv]: room("attention", { attention: [{ kind: "question", id: "q1", text: "CSV の文字コードはどれにしますか", options: ["UTF-8（BOM つき）", "Shift_JIS", "両方"], at: now - 300 }],
      phase: "implement", progress: { done: 1, total: 4 }, active: 1, leader_status: "running", started_at: now - 1500 }),
    [IDS.pdf]: room("attention", { attention: [{ kind: "stopped", status: "failed", text: "チームリーダーの担い手が全部上限です" }], progress: { done: 1, total: 3 }, leader_status: "failed", started_at: now - 7200 }),
    [IDS.login]: room("attention", { attention: [{ kind: "land", text: "ログインの試験を 12 件足し、全部通しました。", changes: 4, checks: "passed" }],
      progress: { done: 2, total: 2 }, leader_status: "done", outcome: "done", finished_at: now - 600 }),
    [IDS.order]: room("running", { phase: "implement", progress: { done: 2, total: 5 }, active: 2, leader_status: "running", started_at: now - 720, tokens: 450000, cost_usd: 1.2 }),
  };
  finished.forEach((t, i) => {
    rooms[t.id as string] = room("done", { leader_status: i === 3 ? "stopped" : "done", outcome: i === 3 ? "" : "done", landed: i !== 3, finished_at: i === 3 ? 0 : now - 86400 * (i + 1) });
  });
  return { full: [csv, pdf, order, login, ...finished], rooms, calls: [], defaults: { ...BUILTIN } };
}

const usage = (five: number, week: number) => ({ five_hour: { used_percent: five, resets_at: null }, seven_day: { used_percent: week, resets_at: null } });

/** Nexarch の API を架空のデータで返す。world.calls に、状態を変えた呼び出し（POST）を「メソッド パス」で残す。 */
export async function mockRoom(page: Page, world: RoomWorld, options: { money?: boolean } = {}) {
  await page.route(/\/api\/v1\/commander\//, async (route: Route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v1/commander/", "");
    const method = request.method();
    if (path === "consoles") return route.fulfill({ json: { consoles: [] } });
    const del = /^teams\/([^/]+)$/.exec(path);
    if (del && method === "DELETE") {      // 要対応のカードの「片付ける」（チームの削除）
      world.calls.push(`DELETE ${path}`);
      world.full = world.full.filter((t) => t.id !== del[1]);
      delete world.rooms[del[1]];
      return route.fulfill({ status: 204, body: "" });
    }
    if (path === "clis") return route.fulfill({ json: { clis: [] } });
    if (path === "teams/attention") {
      const waiting = world.full.filter((t) => world.rooms[t.id as string]?.state === "attention");
      return route.fulfill({ json: { teams: waiting.length, items: waiting.map((t) => ({ team_id: t.id, name: t.name, kind: "question", count: 1 })) } });
    }
    if (path === "teams" && method === "GET") {
      if (url.searchParams.get("summary") === "true") {
        return route.fulfill({ json: { teams: world.full.map((t) => ({ id: t.id, name: t.name, created_at: t.created_at, tasks: [], room: world.rooms[t.id as string] })) } });
      }
      return route.fulfill({ json: { teams: world.full } });
    }
    if (path === "accounts/claude") return route.fulfill({ json: { accounts: [{ name: "default", default: true, logged_in: true, label: "", usage: usage(62, 38) }] } });
    if (path === "accounts/codex") return route.fulfill({ json: { accounts: [{ name: "default", default: true, logged_in: true, label: "", usage: usage(12, 85) }] } });
    if (path.startsWith("accounts/")) return route.fulfill({ json: { accounts: [] } });
    if (path === "settings/team-default-values") {
      const view = () => ({ values: world.defaults, builtin: BUILTIN, live: LIVE, on_ask: Object.keys(BUILTIN).filter((k) => !LIVE.includes(k)) });
      if (method === "GET") return route.fulfill({ json: view() });
      // 全体の既定: 進め方・通知は、上書きしていないチームへすぐ届ける（backend の team_defaults.set_defaults と同じ）
      const body = request.postDataJSON() as Json;
      world.calls.push(`PUT ${path} ${JSON.stringify(body)}`);
      Object.assign(world.defaults, body);
      let reached = 0;
      for (const team of world.full) {
        const keys = Object.keys(body).filter((k) => LIVE.includes(k) && !(team.overrides as string[]).includes(k) && team[k] !== body[k]);
        keys.forEach((k) => { team[k] = body[k]; });
        if (keys.length) reached += 1;
      }
      return route.fulfill({ json: { ...view(), reached } });
    }
    if (path === "team-machines") {
      return route.fulfill({ json: world.machines ?? { default: "", here: { ready: true, reason: "", closed_reason: "" }, machines: [], recommended: "", opencode: true } });
    }
    if (path === "settings/team-machine") {
      const { machine } = request.postDataJSON() as { machine: string };
      world.calls.push(`PUT ${path} ${machine}`);
      world.machines = { ...world.machines, default: machine, recommended: machine };
      return route.fulfill({ json: {} });
    }
    if (path === "model-choices") return route.fulfill({ json: { note: "", choices: [] } });
    if (path === "settings") return route.fulfill({ json: { resume_message: "", default_resume_message: "", default_leader: null, default_roles: [], team_root: "/data1tb/CodeDEV", auto_restore: true } });
    if (method === "PUT" && /^teams\/[^/]+(\/notify)?$/.test(path)) {
      // チームの設定（送った欄だけ変える）。world.calls に「PUT パス 本文」を残す
      const body = request.postDataJSON() as Json;
      world.calls.push(`PUT ${path} ${JSON.stringify(body)}`);
      const team = world.full.find((t) => t.id === path.split("/")[1]);
      if (team) {
        const { reset, ...fields } = body as { reset?: string[] } & Json;
        Object.assign(team, fields);
        let own = [...new Set([...(team.overrides as string[]), ...Object.keys(fields).filter((k) => k in BUILTIN)])];
        if (reset) { own = own.filter((k) => !reset.includes(k)); reset.forEach((k) => { if (k in world.defaults) team[k] = world.defaults[k]; }); }
        team.overrides = own;
      }
      return route.fulfill({ json: team ?? {} });
    }
    if (method === "POST") {
      world.calls.push(`POST ${path}`);
      const id = path.split("/")[1];
      const team = world.full.find((t) => t.id === id);
      if (team && /\/questions\/[^/]+\/answer$/.test(path)) {
        (team.questions as Json[]).forEach((q) => { q.answer = (request.postDataJSON() as Json).answer; });
        world.rooms[id] = { ...world.rooms[id], state: "running", attention: [] };
        return route.fulfill({ json: { ok: true } });
      }
      if (team && path.endsWith("/leader/resume")) {
        team.leader_run = { ...(team.leader_run as Json), status: "running", reason: "" };
        world.rooms[id] = { ...world.rooms[id], state: "running", attention: [], leader_status: "running", phase: "implement" };
        return route.fulfill({ json: team });
      }
      if (team && path.endsWith("/land")) {
        team.result = { ...(team.result as Json), can_land: false, landed: true };
        world.rooms[id] = { ...world.rooms[id], state: "done", attention: [], landed: true };
        return route.fulfill({ json: team });
      }
      if (team && path.endsWith("/leader/stop")) {
        team.leader_run = { ...(team.leader_run as Json), status: "stopped", reason: "利用者が止めました" };
        world.rooms[id] = { ...world.rooms[id], state: "done", attention: [], leader_status: "stopped" };
        return route.fulfill({ json: { ok: true } });
      }
      if (team && path.endsWith("/close")) {
        team.leader_run = { ...(team.leader_run as Json), status: "done", reason: "" };
        team.questions = [];
        team.result = { summary: "完了にしました", outcome: "done", finished_at: Math.floor(Date.now() / 1000), remaining: [], checks: null, changes: null,
          usage: { input_tokens: 0, output_tokens: 0, cost_usd: 0 }, can_land: false, landed: false, team_branch: "", base_branch: "" };
        world.rooms[id] = { ...world.rooms[id], state: "done", attention: [], leader_status: "done", outcome: "done" };
        return route.fulfill({ json: team });
      }
      if (path === "teams/auto") {
        const machine = (request.postDataJSON() as Json).machine;
        if (machine) world.calls.push(`任せた機械 ${machine}`);
        const made = base("t0cc00001", "入荷の検品の画面", { leader_run: { status: "running", endpoint: "Claude Code", n: 1, started_at: Math.floor(Date.now() / 1000) },
          requests: [{ at: T0, text: (request.postDataJSON() as Json).goal }] });
        world.full.push(made);
        world.rooms.t0cc00001 = room("running", { phase: "plan", leader_status: "running", started_at: Math.floor(Date.now() / 1000) });
        return route.fulfill({ status: 201, json: made });
      }
    }
    return route.fulfill({ status: 404, json: { detail: `unmocked: ${method} ${path}` } });
  });
  // 金額が分かる物（RunPod）。計器の行に金額も出ることを確かめるときだけ
  await page.route(/\/api\/v1\/runpod\/overview/, (route) => route.fulfill({
    json: options.money
      ? { configured: true, settings: {}, endpoints: [], pods: [], warnings: [], balance_usd: 18.4, billing_mode: "prepaid", spend_today: 0.42, blocked: false, block_reason: "" }
      : { configured: false, settings: {}, endpoints: [], pods: [], warnings: [], balance_usd: null, billing_mode: "", spend_today: 0, blocked: false, block_reason: "" },
  }));
}
