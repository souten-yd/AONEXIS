import type { Page } from "@playwright/test";

/** 新しいホームの E2E 用の模擬: 要約（GET /home/summary）とメトリクスの WebSocket を固定の値で返す。
 *  画面の写真・はみ出し・祝いなど「見た目と動き」を確かめるためのもので、API の実体は home-summary-calls.spec.ts が確かめる。 */
const GB = 1024 ** 3;

export const snapshot = () => ({
  timestamp: new Date().toISOString(),
  cpu: { percent: 23, per_cpu: [20, 26], load: [1, 1, 1], freq_mhz: 4200, temperature_c: 54, cores: 16, fan_rpm: 920, fan_percent: 40 },
  memory: { total: 128 * GB, used: 52 * GB, available: 76 * GB, percent: 41, swap_total: 0, swap_used: 0, swap_percent: 0, mapped_files: 30 * GB },
  gpu: { name: "R9700", utilization_percent: 68, vram_used_bytes: 24.1 * GB, vram_total_bytes: 32 * GB, temperature_c: 62, hotspot_c: 70, power_watts: 250, power_cap_watts: 300, fan_rpm: 1480 },
  io: { disk_read_bps: 0, disk_write_bps: 0, net_rx_bps: 1.2e6, net_tx_bps: 84e3 },
  power: { available: true, source: "psu", is_estimate: false, cpu_watts_estimated: 60, gpu_watts: 250, total_watts_estimated: 330, output_power_w: 312, estimated_input_power_w: 340,
    vrm_temperature_c: 48, case_temperature_c: 36, fan_rpm: 700, fan_percent: 30, session_energy_kwh: 1, session_cost_yen: 30, today_energy_kwh: 1.5, today_cost_yen: 48,
    month_energy_kwh: 36, month_cost_yen: 1120, price_per_kwh_yen: 31, psu_efficiency: 0.92 },
  uptime_seconds: 6 * 86400 + 4 * 3600,
});

const LONG_TELOP = "とても長い 1 本目の見出しで、狭い画面では収まらず右から左へ流れていく必要がある文章です。さらにもう少しだけ長くして確実にはみ出させます。";

export type BoardState = "busy" | "quiet" | "down" | "single" | "idle" | "one" | "rest" | "lost";
export interface SummaryOptions { attention?: unknown[]; idle?: boolean; news?: boolean; longTelop?: boolean; board?: BoardState; appsOk?: boolean;
  /** 読めずに抜けた区画・前の値を返した区画（と、その値の時刻からの分）・機械の台数（2・4・5）・20 字の名前 */
  errors?: string[]; stale?: string[]; staleMin?: Record<string, number>; machines?: number; longName?: boolean }

/** 盤の区画（machines・work）の作り物。idle = 作業が 1 つも無い（控えは端末の作業で動いていて、ゲーム用は電源が切れている）、one = 作業が 1 件だけ。忙しい（3 台・4 つに枝分かれ）・静か（その日に終わった作業だけ）・1 台つながらない＋ゲーム中・1 台だけ。
 *  rest = 推論 PC は休ませてあり、開いていた CLI などが「最後に見た様子」で残る。lost = 動いている途中で、推論 PC が応答しなくなった。 */
export function boardSections(state: BoardState) {
  const now = Math.floor(Date.now() / 1000);
  const ago = (m: number) => now - m * 60;
  const gb = (u: number, t: number) => ({ used_mb: u * 1024, total_mb: t * 1024 });
  const base = { reason: "", can_wake: false, gpu: null, cpu: null, memory: null, models: [], slots: { total: 0, busy: 0 }, uses: [], game: null, seen_at: ago(0), since: null };
  const mac = { ...base, id: "local", name: "Mac mini", here: true, role: "command", kind: "mac", state: "working", gpu: { name: null, busy: 45, vram_used_mb: null, vram_total_mb: null, temp: null }, cpu: 30, memory: gb(38, 64),
    models: [{ id: "gemma-4-26b", kind: "llm", runtime: "mlx", tps: 42 }], slots: { total: 4, busy: 2 }, uses: ["会話", "チームの作業"] };
  const pc = { ...base, id: "pc", name: "推論 PC", here: false, role: "standby", kind: "linux", state: "working", gpu: { name: "GPU", busy: 85, vram_used_mb: 27 * 1024, vram_total_mb: 32 * 1024, temp: 71 }, cpu: 35, memory: gb(41, 128),
    models: [{ id: "coder-32b", kind: "llm", runtime: "strata", tps: 31 }], slots: { total: 4, busy: 3 }, uses: ["チームの作業"] };
  const game = { ...base, id: "game", name: "ゲーム PC", here: false, role: "gaming", kind: "linux", state: "working", gpu: { name: "GPU", busy: 70, vram_used_mb: 11 * 1024, vram_total_mb: 24 * 1024, temp: 64 }, cpu: 20, memory: gb(14, 32),
    models: [{ id: "image-xl", kind: "image", runtime: null, tps: null }], slots: { total: 1, busy: 1 }, uses: ["画像の生成"] };
  const part = (id: string, title: string, machine: string, start: number, end: number | null, extra = {}) => ({ id, title, status: end == null ? "running" : "done", machine, model: machine === "local" ? "gemma-4-26b" : "coder-32b",
    branch: null, progress: null, started_at: ago(start), finished_at: end == null ? null : ago(end), to: `/teams?part=${id}`, ask: null, ...extra });
  const standby = { active: "local", standby: "pc", copied_at: ago(190), state: "ok" };
  if (state === "quiet") {
    return { machines: { standby, items: [{ ...mac, state: "ready", gpu: { ...mac.gpu, busy: 5 }, memory: gb(22, 64), slots: { total: 4, busy: 0 }, uses: [] },
      { ...pc, state: "asleep", rest: "resting", rest_text: "休んでいます", reason: "02:14 から休んでいます", can_wake: true, since: ago(400), gpu: null, memory: null, cpu: null, models: [], slots: { total: 0, busy: 0 }, uses: [] },
      { ...game, state: "ready", gpu: { ...game.gpu, busy: 0, vram_used_mb: 1024 }, memory: gb(6, 32), models: [], slots: { total: 1, busy: 0 }, uses: [] }] },
    work: { running: 0, waiting: 0, items: [
      { ...part("w-week", "週報をまとめる", "local", 41, 12), kind: "team", to: "/teams?id=w-week", branch: { repo: "notes", name: "weekly", base: "main", changes: 3 }, parts: [part("q-a", "記録を集める", "pc", 38, 21), part("q-b", "下書きを書く", "local", 30, 15)] },
      { ...part("w-chat", "旅行の計画を相談", "local", 200, 185), kind: "chat", to: "/assistant?c=1", parts: [] },
      { ...part("w-img", "画像の生成　夕暮れの港", "game", 320, 300, { model: "image-xl" }), kind: "media", to: "/apps", parts: [] }] } };
  }
  if (state === "down") {
    return { machines: { standby: { ...standby, state: "late" }, items: [{ ...mac, gpu: { ...mac.gpu, busy: 60 }, memory: gb(44, 64), slots: { total: 4, busy: 3 }, uses: ["会話", "コード"] },
      { ...pc, state: "unreachable", reason: "電源と回線を確かめてください", seen_at: ago(14), gpu: null, memory: null, cpu: null, models: [], slots: { total: 0, busy: 0 }, uses: [] },
      { ...game, state: "gaming", reason: "ゲームを優先しています", game: null, since: ago(130), gpu: { ...game.gpu, busy: 90, vram_used_mb: 19 * 1024, temp: 74 }, memory: gb(21, 32), models: [], slots: { total: 0, busy: 0 }, uses: [] }] },
    work: { running: 2, waiting: 0, items: [
      { ...part("w-fix", "設定画面の不具合を直す", "local", 12, null, { progress: { done: 0, total: 2, text: "" } }), kind: "code", to: "/code?id=w-fix", branch: { repo: "app", name: "fix/settings", base: "main", changes: 4 },
        parts: [part("d-a", "原因を直す", "local", 10, null, { branch: { name: "fix/settings" }, progress: { done: 2, total: 5, text: "" } }), part("d-b", "手順を書き直す", "local", 6, null, { status: "queued", progress: { done: null, total: null, text: "順番待ち" } })] },
      { ...part("w-chat", "献立を考える", "local", 4, null, { progress: { done: null, total: null, text: "返事を書いています" } }), kind: "chat", to: "/assistant?c=2", parts: [] }] } };
  }
  if (state === "rest" || state === "lost") {
    const far = (id: string, title: string, start: number, extra = {}) => ({ ...part(`pc:${id}`, title, "pc", start, null, { model: null, seen_at: ago(38) - 20, ...extra }), kind: "code", to: `/terminal?on=pc&session=${id}`, parts: [] });
    const pcRow = { ...pc, gpu: null, memory: null, cpu: null, models: [], slots: { total: 0, busy: 0 }, uses: [], can_wake: true };
    return { machines: { standby, items: [{ ...mac, slots: { total: 4, busy: 1 }, uses: ["会話"] },
      state === "rest" ? { ...pcRow, state: "asleep", rest: "resting", rest_text: "休んでいます", reason: "休んでいます", since: ago(38) } : { ...pcRow, state: "asleep", rest: "silent", rest_text: "応答がありません（休んでいるか、電源が切れています）", reason: "電源と回線を確かめてください", since: null },
      { ...game, state: "ready", gpu: { ...game.gpu, busy: 0, vram_used_mb: 1024 }, memory: gb(6, 32), models: [], slots: { total: 1, busy: 0 }, uses: [] }] },
    work: { running: 1, waiting: 0, items: [
      { ...part("w-chat", "旅行の計画を相談", "local", 9, null, { progress: { done: null, total: null, text: "返事を書いています" } }), kind: "chat", to: "/assistant?c=1", parts: [] },
      { ...part("terminal:aaaaaaaa", "claude（notes）", "local", 90, null, { status: "idle", model: null, branch: { repo: "notes", name: "main" } }), kind: "code", to: "/terminal?session=aaaaaaaa", parts: [] },
      state === "rest" ? far("bbbbbbbb", "claude（app）", 260, { status: "idle", branch: { repo: "app", name: "feat/search" } }) : far("bbbbbbbb", "make（app）", 52),
      far("cccccccc", "codex（とても長い名前のプロジェクトのフォルダー）", 300, { status: "idle" }),
      { ...part("pc:terminal:dddddddd", "opencode（tools）", "pc", 500, 30, { status: "gone", model: null, progress: { done: null, total: null, text: "終わりを確かめられません" } }), kind: "code", to: "/files?on=pc", parts: [] }] } };
  }
  if (state === "idle" || state === "one") {
    return { machines: { standby, items: [{ ...mac, state: "ready", slots: { total: 4, busy: 0 }, uses: [] },
      { ...pc, cpu: 10, gpu: { ...pc.gpu, busy: 5 }, slots: { total: 4, busy: 0 }, since: ago(1200), can_wake: true, uses: ["端末で動いている作業 2 件", "SSH で使っている人がいる"] },
      { ...game, state: "unreachable", reason: "つながりません。電源が切れているか、離れています", seen_at: null, gpu: null, cpu: null, memory: null, models: [], slots: { total: 1, busy: 0 }, uses: [] }] },
    work: state === "idle" ? { running: 0, waiting: 0, items: [] } : { running: 1, waiting: 0, items: [
      { ...part("w-chat", "旅行の計画を相談", "local", 6, null, { progress: { done: null, total: null, text: "返事を書いています" } }), kind: "chat", to: "/assistant?c=1", parts: [] }] } };
  }
  if (state === "single") {
    return { machines: { standby: null, items: [{ ...mac, role: "node", gpu: { ...mac.gpu, busy: 75 }, memory: gb(47, 64), slots: { total: 4, busy: 3 } }] },
    work: { running: 2, waiting: 0, items: [
      { ...part("w-home", "家計の表を整える", "local", 14, null, { progress: { done: 0, total: 2, text: "" } }), kind: "team", to: "/teams?id=w-home", branch: { repo: "home", name: "tidy/budget", base: "main", changes: 2 },
        parts: [part("s-1", "項目をそろえる", "local", 12, null, { branch: { name: "tidy/items" }, progress: { done: 4, total: 6, text: "" } }), part("s-2", "月ごとに集計する", "local", 8, null, { branch: { name: "tidy/monthly" }, progress: { done: 1, total: 4, text: "" } })] },
      { ...part("w-chat", "読書の感想をまとめる", "local", 3, null, { progress: { done: null, total: null, text: "返事を書いています" } }), kind: "chat", to: "/assistant?c=3", parts: [] }] } };
  }
  return { machines: { standby, items: [mac, pc, game] },
    work: { running: 3, waiting: 1, items: [
      { ...part("w-team", "検索の作り直し", "pc", 18, null, { progress: { done: 1, total: 4, text: "" } }), kind: "team", to: "/teams?id=w-team", branch: { repo: "app", name: "feat/search", base: "main", changes: 12 }, parts: [
        part("p-ui", "画面の部品を書く", "local", 16, null, { branch: { name: "feat/search-ui" }, progress: { done: 5, total: 8, text: "" } }),
        part("p-test", "結合テストを流す", "game", 15, 2, { model: null }),
        part("p-index", "索引の設計", "pc", 11, null, { status: "waiting", ask: "索引を作り直す範囲は？", branch: { name: "feat/search-index" } }),
        part("p-api", "API を実装する", "pc", 7, null, { branch: { name: "feat/search-api" }, progress: { done: 3, total: 7, text: "" } })] },
      { ...part("w-chat", "旅行の計画を相談", "local", 9, null, { progress: { done: null, total: null, text: "返事を書いています" } }), kind: "chat", to: "/assistant?c=1", parts: [] },
      { ...part("w-img", "画像の生成　夕暮れの港", "game", 5, null, { model: "image-xl", progress: { done: 12, total: 30, text: "" } }), kind: "media", to: "/apps", parts: [] }] } };
}

export const attentionItems = [
  { key: "app:1", level: "error", title: "Noesis が失敗しています", message: "ログを確認してください", to: "/logs?app=1&stream=stderr", at: 3 },
  { key: "approval:2", level: "attention", title: "PR #814 のマージ", message: "関門は合格・L2 の変更を含みます", to: "/?approvals=1", at: 2 },
];

export function summaryBody(opt: SummaryOptions = {}) {
  const body = baseBody(opt) as ReturnType<typeof baseBody> & { errors?: string[]; stale?: string[]; stale_at?: Record<string, number> };
  const sec = body.sections as Record<string, any>;
  if (opt.machines && sec.machines) {
    const items = sec.machines.items as any[];
    const extra = Array.from({ length: Math.max(0, opt.machines - items.length) }, (_, i) => ({ ...items[1], id: `n${i + 4}`, name: `作業用 ${i + 4}`, role: "node", state: i % 2 ? "asleep" : "ready", can_wake: true, uses: [], models: [], since: null }));
    sec.machines.items = [...items, ...extra].slice(0, opt.machines);
    if (opt.machines < 3 && sec.machines.standby && !sec.machines.items.some((m: any) => m.id === sec.machines.standby.standby)) sec.machines.standby = null;
  }
  if (opt.longName && sec.machines?.items[1]) sec.machines.items[1].name = "とても長い名前の推論用の機械その二号機";
  for (const name of opt.errors ?? []) delete sec[name];
  if (opt.errors) body.errors = opt.errors;
  if (opt.stale) body.stale = opt.stale;
  if (opt.staleMin) body.stale_at = Object.fromEntries(Object.entries(opt.staleMin).map(([k, m]) => [k, Math.floor(Date.now() / 1000) - m * 60]));
  return body;
}
function baseBody(opt: SummaryOptions = {}) {
  const attention = opt.attention ?? attentionItems;
  const ep = { id: "a", label: "a", port: 8091, running_alias: "qwen-4-32b", available: true, slots: 4, busy: opt.idle ? 0 : 2, ctx_total: 262144, ctx_used: 38912, ctx_free: 0, usable: 4, deferred: 0, accepting: true,
    tokens_per_second: opt.idle ? 0 : 74.2, tokens_per_second_single: 40, phase: opt.idle ? "idle" : "generate", prefill_tokens_per_second: 1020, prefilling: 0, prompt_tokens: 0, prompt_tokens_done: 0, runtime: "strata", timed_by_controldeck: false };
  const quietBoard = opt.board === "idle" || opt.board === "quiet" || opt.board === "down";      // 静かな盤では、外の AI も動いていない（動いていれば「静かです」と言わない）
  const now = Date.now();
  const iso = (m: number) => new Date(now - m * 60_000).toISOString();
  return {
    busy: !opt.idle,
    sections: {
      runtimes: { endpoints: [ep], failed: [], power: { enabled: true, today_yen: 12.3 }, last_local: null },
      apps: { total: 6, running: 5, failed: 1, items: ["Noesis", "MediaForge", "SonicForge", "Web 収集", "RDH", "SearXNG"].map((name, i) => ({
        id: i + 1, name, application_type: "service", status: i === 0 && !opt.appsOk ? "FAILED" : "RUNNING", web_port: null, url: null, started_at: iso(300 + i), listening_ports: [], icon_path: null, updated_at: 0 })) },
      attention: { items: attention, total: attention.length },
      jobs: { running: 2, items: [
        { id: "j1", kind: "addon.agent_tool.mediaforge.image", title: "mediaforge: image", status: "running", error: "", created_at: now / 1000 - 90, progress: { completed: 5, total: 8 } },
        { id: "j2", kind: "addon.agent_tool.sonicforge.music", title: "sonicforge: music", status: "queued", error: "", created_at: now / 1000 - 30 },
        { id: "j3", kind: "addon.agent_tool.rdh.fetch", title: "rdh: fetch", status: "succeeded", error: "", created_at: now / 1000 - 400, finished_at: now / 1000 - 180 },
      ] },
      cloud: { running: quietBoard ? [] : [{ provider: "openrouter", model: "deepseek/flash", caller: "research", caller_label: "調べものの要約", elapsed_s: 5, phase: "generate", tokens: 1204, tokens_per_second: 50, ttft_s: 1 }],
        today: { calls: 1, errors: 0, prompt_tokens: 1, completion_tokens: 1, cost_usd: 0.1 }, month: { calls: 1, errors: 0, prompt_tokens: 1, completion_tokens: 1, cost_usd: 1 }, last: null, account: null },
      news: opt.news === false ? null : {
        digests: { daily: { period: "daily", day: new Date().toLocaleDateString("en-CA"), body: opt.longTelop ? `## 今日の 3 行\n- ${LONG_TELOP}\n- 省電力の話題が 3 件\n` : "## 今日の 3 行\n- 推論エンジンの更新が相次ぐ\n- 省電力の話題が 3 件\n", fallback: false }, weekly: null },
        items: [
          ["ローカル LLM の量子化、新しい手法で長文の精度が改善", "開発者ブログ", 12], ["Open-source inference engine ships a major update with new scheduler", "Release", 34],
          ["省電力 GPU の新しいドライバが公開", "Driver", 60], ["特許の公開公報、検索 API の仕様が変更", "Patent", 120],
        ].map(([title, source, m], i) => ({ id: i + 1, kind: "news", source, source_key: String(source), title, url: `https://example.invalid/${i}`, summary: "", image_url: null, published_at: iso(m as number), topics: [], state: {},
          ...(i === 1 ? { title_ja: "オープンソースの推論エンジンが大型更新" } : {}) })) },
      addons: { revision: 1, items: [{ id: "mediaforge", name: "MediaForge", state: "healthy", pending: 0 }, { id: "sonicforge", name: "SonicForge", state: "degraded", pending: 0 }] },
      host: { boot_time: Math.floor(now / 1000 - 6 * 86400) },
      ...(opt.board ? boardSections(opt.board) : {}),
    },
  };
}

/** 要約とメトリクスを模擬する。返す関数で要約の中身を差し替えられる。 */
export async function mockNewHome(page: Page, opt: SummaryOptions = {}, metrics: { everyMs?: number; make?: (i: number) => ReturnType<typeof snapshot> } = {}) {
  let current = opt;
  await page.route(/\/api\/v1\/home\/summary$/, (route) => route.fulfill({ json: summaryBody(current) }));
  await page.routeWebSocket(/\/system\/metrics\/stream/, (ws) => {
    let i = 0;
    const send = () => { try { ws.send(JSON.stringify(metrics.make ? metrics.make(i++) : snapshot())); } catch { /* 閉じた後 */ } };
    send();
    const t = setInterval(send, metrics.everyMs ?? 700);
    ws.onClose(() => clearInterval(t));
  });
  return { set: (next: SummaryOptions) => { current = next; } };
}

/** 新しいホームを入にして（端末の設定）、エキスパート・画面の動きを決めてから開く前の準備をする。 */
export async function presetNewHome(page: Page, o: { expert?: boolean; motion?: "calm" | "full" | "system"; celebrate?: boolean; theme?: "light" | "dark" } = {}) {
  await page.addInitScript((v) => {
    try {
      localStorage.setItem("cd-ux-prefs-v1", JSON.stringify({ homeCelebrate: v.celebrate !== false }));
      localStorage.setItem("control-deck:commander-expert", v.expert ? "1" : "0");
      if (v.motion && v.motion !== "system") localStorage.setItem("cd-motion", v.motion);
      if (v.theme) localStorage.setItem("cd-theme", v.theme);
    } catch { /* 保存できない環境では既定のまま */ }
  }, o);
}
