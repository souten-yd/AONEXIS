import type { Page } from "@playwright/test";
import { mockNewHome, snapshot, summaryBody } from "./new-home-mock";

/** スマホの 1 画面のホーム（home-dense-mobile.spec.ts）の作り物。ふだん・忙しい・静か・異常あり の 4 つ。
 *  名前は全部が架空（機械は役の名前、Add-on は作った名前）。要約の形は new-home-mock.ts と同じで、区画だけを差し替える。 */
export type DenseState = "normal" | "busy" | "quiet" | "alert";
export const DENSE_STATES: DenseState[] = ["normal", "busy", "quiet", "alert"];

const GB = 1024 ** 3;
/** この機械（Mac）のメトリクス: GPU は内蔵（VRAM は無い）、温度とファンはある */
const hereSnapshot = (state: DenseState) => {
  const s = snapshot() as ReturnType<typeof snapshot> & { gpu: Record<string, unknown> };
  const busy = state === "busy" ? 88 : state === "quiet" ? 4 : 46;
  return { ...s, cpu: { ...s.cpu, percent: state === "quiet" ? 6 : 31, temperature_c: state === "busy" ? 71 : 52 },
    memory: { ...s.memory, total: 64 * GB, used: (state === "busy" ? 51 : state === "quiet" ? 24 : 38) * GB, available: 20 * GB, percent: state === "busy" ? 80 : state === "quiet" ? 38 : 59 },
    gpu: { name: "内蔵 GPU", utilization_percent: busy, vram_used_bytes: 12 * 1024 ** 3, vram_total_bytes: 64 * 1024 ** 3, temperature_c: state === "busy" ? 74 : 55, hotspot_c: null, power_watts: null, power_cap_watts: null, fan_rpm: null } };
};

export function denseSections(state: DenseState) {
  const now = Math.floor(Date.now() / 1000);
  const ago = (m: number) => now - m * 60;
  const gb = (u: number, t: number) => ({ used_mb: u * 1024, total_mb: t * 1024 });
  const base = { reason: "", can_wake: false, gpu: null, cpu: null, memory: null, models: [], slots: { total: 0, busy: 0 }, uses: [], game: null, seen_at: ago(0), since: null, hold: null, ours: false };
  const mac = { ...base, id: "local", name: "Mac mini", here: true, role: "command", kind: "mac", state: "working", ours: true, gpu: { name: null, busy: 45, vram_used_mb: 12 * 1024, vram_total_mb: 64 * 1024, temp: 55 }, cpu: 30, memory: gb(38, 64),      // 共用のメモリの Mac は、GPU が RAM の全部を自分の物と言う（本物と同じ形）
    models: [{ id: "gemma-4-26b", kind: "llm", runtime: "mlx", tps: 42 }], slots: { total: 4, busy: 2 }, uses: ["会話"] };
  const pc = { ...base, id: "pc", name: "推論 PC", here: false, role: "standby", kind: "linux", state: "working", ours: true, can_wake: true, since: ago(95), gpu: { name: "GPU", busy: 85, vram_used_mb: 27 * 1024, vram_total_mb: 32 * 1024, temp: 71 }, cpu: 35, memory: gb(41, 128),
    models: [{ id: "coder-32b", kind: "llm", runtime: "strata", tps: 31 }], slots: { total: 4, busy: 3 }, uses: ["チームの作業"] };
  const game = { ...base, id: "game", name: "ゲーム PC", here: false, role: "gaming", kind: "linux", state: "gaming", reason: "ゲームを優先しています", game: "ゲーム中", since: ago(48), gpu: { name: "GPU", busy: 90, vram_used_mb: 19 * 1024, vram_total_mb: 24 * 1024, temp: 74 }, cpu: 40, memory: gb(21, 32) };
  const standby = { active: "local", standby: "pc", copied_at: ago(12), state: "ok" };
  const part = (id: string, title: string, machine: string, start: number, extra: Record<string, unknown> = {}) => ({ id, title, status: "running", machine, model: machine === "local" ? "gemma-4-26b" : machine === "pc" ? "coder-32b" : "image-xl",
    branch: null, progress: null, started_at: ago(start), finished_at: null, to: `/teams?part=${id}`, ask: null, via: null, ...extra });
  const work = (id: string, kind: string, title: string, machine: string, start: number, extra: Record<string, unknown> = {}, parts: unknown[] = []) => ({ ...part(id, title, machine, start, extra), kind, to: kind === "chat" ? `/assistant?c=${id}` : `/teams?id=${id}`, parts, parts_total: parts.length, ...(extra.to ? { to: extra.to } : {}) });

  if (state === "quiet") {
    return { machines: { standby: { ...standby, copied_at: ago(190) }, items: [
      { ...mac, state: "ready", ours: false, gpu: { ...mac.gpu, busy: 5 }, cpu: 6, memory: gb(24, 64), models: [{ id: "gemma-4-26b", kind: "llm", runtime: "mlx", tps: null }], slots: { total: 4, busy: 0 }, uses: [] },
      { ...pc, state: "asleep", rest: "resting", rest_text: "休んでいます", ours: false, reason: "02:14 から休んでいます", since: ago(400), gpu: null, cpu: null, memory: null, models: [], slots: { total: 0, busy: 0 }, uses: [] },
      { ...game, state: "unreachable", reason: "つながりません。電源が切れているか、離れています", game: null, since: null, seen_at: ago(700), gpu: null, cpu: null, memory: null }] },
    work: { running: 0, waiting: 0, items: [] } };
  }
  if (state === "normal") {
    return { machines: { standby, items: [mac, pc, { ...game, state: "asleep", rest: "resting", rest_text: "休んでいます", reason: "21:40 から休んでいます", game: null, can_wake: false, since: ago(300), gpu: null, cpu: null, memory: null }] },
    work: { running: 3, waiting: 0, items: [
      work("w-search", "team", "検索の作り直し", "pc", 18, { progress: { done: 1, total: 3, text: "" }, branch: { repo: "app", name: "feat/search", base: "main", changes: 12 } }, [
        part("n-ui", "画面の部品を書く", "local", 16, { branch: { name: "feat/search-ui" }, progress: { done: 5, total: 8, text: "" } }),
        part("n-api", "API を実装する", "pc", 7, { branch: { name: "feat/search-api" }, progress: { done: 3, total: 7, text: "" } })]),
      work("w-trip", "chat", "旅行の計画を相談", "local", 4, { progress: { done: null, total: null, text: "返事を書いています" } }),
      work("w-report", "workflow", "週報をまとめる", "pc", 2, { status: "queued", progress: { done: null, total: null, text: "順番待ち" } })] } };
  }
  if (state === "busy") {
    // 作業 12 件・3 台・長い名前・質問待ち 1 件
    const names = ["請求書の読み取りと仕訳の下書きを月ごとにまとめ直す長い名前の作業", "特許の下調べ", "翻訳の見直し", "議事録の要約", "画像の生成　夕暮れの港", "家計の表を整える", "試験を流す", "資料の索引を作り直す", "献立を考える"];
    const ms = ["pc", "local", "pc", "local", "game", "local", "pc", "pc", "local"];
    return { machines: { standby, items: [
      { ...mac, gpu: { ...mac.gpu, busy: 90, temp: 74 }, cpu: 70, memory: gb(51, 64), slots: { total: 4, busy: 4 }, models: [{ id: "gemma-4-26b", kind: "llm", runtime: "mlx", tps: 38 }, { id: "embed-multilingual-large", kind: "embedding", runtime: "mlx", tps: null }], uses: ["会話", "チームの作業"] },
      { ...pc, name: "とても長い名前の推論用の機械その二号機", gpu: { ...pc.gpu, busy: 100, vram_used_mb: 31 * 1024, temp: 83 }, cpu: 65, memory: gb(96, 128), slots: { total: 4, busy: 4 }, models: [{ id: "coder-32b-instruct-q6-long-context", kind: "llm", runtime: "strata", tps: 128 }] },
      { ...game, state: "working", ours: true, reason: "", game: null, since: ago(30), gpu: { ...game.gpu, busy: 70, vram_used_mb: 11 * 1024, temp: 64 }, cpu: 20, memory: gb(14, 32), models: [{ id: "image-xl", kind: "image", runtime: null, tps: null }], slots: { total: 1, busy: 1 }, uses: ["画像の生成"] }] },
    work: { running: 11, waiting: 1, items: [
      work("b-search", "team", "検索の作り直し", "pc", 38, { progress: { done: 2, total: 5, text: "" }, branch: { repo: "app", name: "feat/search", base: "main", changes: 12 } }, [
        part("b-index", "索引の設計", "pc", 30, { status: "waiting", ask: "索引を作り直す範囲は？", branch: { name: "feat/search-index" } }),
        part("b-ui", "画面の部品を書く", "local", 26, { branch: { name: "feat/search-ui-with-a-very-long-branch-name" }, progress: { done: 5, total: 8, text: "" } }),
        part("b-api", "API を実装する", "pc", 20, { branch: { name: "feat/search-api" }, progress: { done: 3, total: 7, text: "" } })]),
      work("b-move", "code", "設定画面の引っ越し", "local", 33, { progress: { done: 4, total: 9, text: "" }, branch: { repo: "app", name: "feat/settings-move", base: "main", changes: 31 } }),
      work("b-trip", "chat", "旅行の計画を相談", "local", 6, { progress: { done: null, total: null, text: "返事を書いています" } }),
      ...names.map((title, i) => work(`b-${i}`, i === 4 ? "media" : i % 3 === 0 ? "workflow" : "team", title, ms[i], 25 - i * 2, i === 8 ? { status: "queued", progress: { done: null, total: null, text: "順番待ち" } } : { progress: { done: i + 1, total: 12, text: "" } }))] } };
  }
  // 異常あり: 控えにつながらない（作業が残る）・失敗した作業・質問待ち・止まった Add-on
  return { machines: { standby: { ...standby, copied_at: ago(140), state: "late" }, items: [
    { ...mac, slots: { total: 4, busy: 3 }, uses: ["会話", "コード"] },
    { ...pc, state: "unreachable", ours: false, can_wake: false, reason: "電源と回線を確かめてください", since: null, seen_at: ago(14), gpu: null, cpu: null, memory: null, models: [], slots: { total: 0, busy: 0 }, uses: [] },
    { ...game, since: ago(130) }] },
  work: { running: 2, waiting: 1, items: [
    work("a-fix", "code", "設定画面の不具合を直す", "local", 22, { progress: { done: 1, total: 3, text: "" }, branch: { repo: "app", name: "fix/settings", base: "main", changes: 4 } }, [
      part("a-cause", "原因を直す", "local", 20, { status: "waiting", ask: "古い設定は消してよいですか？", branch: { name: "fix/settings" } }),
      part("a-test", "結合テストを流す", "pc", 15, { progress: { done: 2, total: 6, text: "" } })]),
    work("a-trip", "chat", "献立を考える", "local", 4, { progress: { done: null, total: null, text: "返事を書いています" } }),
    work("a-import", "workflow", "資料の取り込み", "local", 50, { status: "failed", finished_at: ago(9) })] } };
}

/** 架空の常駐 Add-on とアプリ */
const addons = (state: DenseState) => ({ revision: 1, items: [
  { id: "tidewatch", name: "Tidewatch", state: state === "alert" ? "failed" : "healthy", pending: 0 },
  { id: "lanternlog", name: "Lanternlog", state: "healthy", pending: 0 },
  { id: "quillmill", name: "Quillmill", state: "healthy", pending: 0 }] });
const apps = (now: number) => ({ total: 2, running: 2, failed: 0, items: ["資料の収集", "検索の窓口"].map((name, i) => ({ id: i + 1, name, application_type: "service", status: "RUNNING", web_port: null, url: null,
  started_at: new Date(now - (300 + i) * 60_000).toISOString(), listening_ports: [], icon_path: null, updated_at: 0 })) });
const ATTENTION = [
  { key: "app:7", level: "error", title: "Tidewatch が止まりました", message: "ログを確認してください", to: "/logs?app=7&stream=stderr", at: 3 },
  { key: "approval:2", level: "attention", title: "変更の取り込みの許可", message: "関門は合格", to: "/?approvals=1", at: 2 },
  { key: "tests:1", level: "warning", title: "夜の試験が 2 件、失敗しています", message: "試験の結果を確認してください", to: "/diagnostics", at: 1 },
];

export function denseBody(state: DenseState) {
  const body = summaryBody({ attention: state === "alert" ? ATTENTION : [], appsOk: true, idle: state === "quiet", board: state === "quiet" ? "idle" : "busy" });
  const sec = body.sections as Record<string, unknown>;
  Object.assign(sec, denseSections(state), { addons: addons(state), apps: apps(Date.now()) });
  const rt = sec.runtimes as { endpoints: Record<string, unknown>[] };
  rt.endpoints = state === "quiet" ? [] : [{ ...rt.endpoints[0], running_alias: "gemma-4-26b", runtime: "mlx", busy: state === "busy" ? 4 : 2, tokens_per_second: state === "busy" ? 38 : 42 }];
  (sec.cloud as { running: unknown[] }).running = [];
  sec.jobs = { running: 0, items: [] };
  return body;
}

/** 要約とメトリクスを、その様子の作り物にする。 */
export async function mockDenseHome(page: Page, state: DenseState) {
  await mockNewHome(page, {}, { make: () => hereSnapshot(state) as unknown as ReturnType<typeof snapshot> });
  await page.route(/\/api\/v1\/home\/summary$/, (route) => route.fulfill({ json: denseBody(state) }));      // 後から置いた方が先に当たる
}
