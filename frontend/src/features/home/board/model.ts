/** ホームの盤の元（docs/design-home-three-machines.md）。要約の machines・work を、機械の列と行と時間の並びへ直す。
 *  ここは純粋な関数だけ（画面・取得・時計に触らない）。試験は model.test.mjs。機械の様子の言葉は、様子の表（features/machines/mood.ts）から。 */
import { agoWords, MOOD, moodOf, moodSentence, type Rest } from "../../machines/mood.ts";

export type MachineState = "ready" | "working" | "gaming" | "asleep" | "waking" | "unreachable" | "off";
/** idle = 開いたままで、次のひとことを待っている CLI（答えの要る質問 waiting とは別。進行中にも数えない）。gone = ほかの機械で、見ていない間に終わった物 */
export type WorkStatus = "running" | "queued" | "waiting" | "idle" | "done" | "failed" | "gone";

export interface HomeMachine {
  id: string; name: string; here: boolean;
  role: "command" | "standby" | "gaming" | "node";
  kind: "mac" | "linux" | string;
  state: MachineState; reason: string; can_wake: boolean;
  /** 応答しない機械の見分け（休ませた記録があるか）。要約が返さない間は無い（その間は「休んでいます」と言い切らない）。 */
  rest?: Rest | null;
  gpu: { name?: string | null; busy: number | null; vram_used_mb: number | null; vram_total_mb: number | null; temp: number | null } | null;
  cpu: number | null; memory: { used_mb: number; total_mb: number } | null;
  models: { id: string; kind?: string; runtime?: string | null; tps?: number | null }[];
  slots: { total: number; busy: number };
  uses: string[]; game: string | null; seen_at: number | null;
  /** 起こしても意味が無い訳（電源の操作中・AONEXIS が動いていない）。無ければ null */
  hold?: "power" | "server_down" | string | null;
  /** いまの様子になった時刻（秒）。無ければ null */
  since?: number | null;
}
export interface HomeStandby { active: string; standby: string; copied_at: number | null; state: "ok" | "late" | "none" }
export interface HomeProgress { done: number | null; total: number | null; text: string }
export interface HomeBranch { repo?: string; name: string; base?: string | null; changes?: number | null; /** 変更数が前の値（盤は変更数を出さないので印は無い） */ stale?: true }
export interface HomeWorkPart {
  id: string; title: string; status: WorkStatus; machine: string; model: string | null;
  branch: HomeBranch | null; progress: HomeProgress | null;
  started_at?: number | null; finished_at?: number | null; to?: string | null; ask?: string | null;
  /** モデルが機械の外（OpenRouter・契約の CLI など）で動くとき、その名前。machine は手元 */
  via?: string | null;
}
export interface HomeWork extends HomeWorkPart {
  kind: "chat" | "team" | "code" | "command" | "tool" | "media" | "workflow" | "terminal" | "lent" | string;
  parts: HomeWorkPart[];
  /** 分かれた仕事の全部の数（parts は最大 24 件） */
  parts_total?: number;
  /** ほかの機械の、いまの様子ではない行: 最後に見た時刻（秒）。status は、その時の様子 */
  seen_at?: number | null;
}
export interface HomeMachines { items: HomeMachine[]; standby: HomeStandby | null }
export interface HomeWorkSection { items: HomeWork[]; running: number; waiting: number }

/** 盤の 1 行（幹・枝・ひとりの作業）。 */
export interface Track {
  id: string; work: string; kind: string; title: string;
  /** seen = いまの様子が分からず、最後に見た様子（was）だけがある。進行中・質問・順番待ちのどれにも数えない */
  status: WorkStatus | "seen"; was: WorkStatus; seenAt: number | null; /** seen の時の、機械の様子の言葉 */ rest: string;
  machine: string; model: string | null;
  branch: HomeBranch | null; progress: HomeProgress | null; to: string; ask: string | null; via: string | null;
  /** 盤に出していない枝の数（幹だけ） */
  more: number;
  /** 機械が分かっている（要約の machine が、知っている機械）。未定・知らない機械の行は手元の列に寄せるが、台数には数えない */
  placed: boolean;
  trunk: boolean; part: boolean; solo: boolean;
  /** 始まり・終わり（秒）。終わっていなければ end は null */
  start: number; end: number | null;
  /** 横の並びの番号（古い順）。endCol は終わっていなければ null（「いま」まで伸びる） */
  col: number; endCol: number | null;
}
export interface Lane { machine: HomeMachine; slot: number; tracks: string[] }
export interface Board { lanes: Lane[]; tracks: Record<string, Track>; works: { id: string; parts: string[] }[]; columns: number; oldest: number | null; active: boolean }

const ACTIVE: string[] = ["running", "queued", "waiting"];
export const isActive = (status: Track["status"]) => ACTIVE.includes(status);
const ended = (status: WorkStatus) => status === "done" || status === "failed" || status === "gone";
const STOPPED = "止まったかもしれません";
/** 最後に見た様子の前に添える、機械の様子。動いていた物が、休ませた記録の無いまま応答しなくなったら、止まったかもしれないと言う。 */
function restWords(m: HomeMachine | undefined, was: WorkStatus): string {
  const mood = m ? moodOf(m.state, m.rest) : "silent";
  return was === "running" && (mood === "silent" || mood === "unreachable") ? STOPPED : mood === "gaming" ? "" : MOOD[mood].word;
}

/** 行を作る。始まりの時刻が無い枝は、幹の始まりのすぐ後（並び順）に置く。知らない機械の行は、幹の機械（無ければ先頭）へ寄せる。 */
function toTracks(work: HomeWork[], known: Map<string, HomeMachine>, first: string, now: number): { tracks: Record<string, Track>; works: Board["works"] } {
  const tracks: Record<string, Track> = {};
  const works: Board["works"] = [];
  work.forEach((w, wi) => {
    if (tracks[w.id]) return;
    const wm = known.has(w.machine) ? w.machine : first;
    const wStart = w.started_at ?? now - (work.length - wi);
    const wEnd = ended(w.status) ? w.finished_at ?? now : null;
    const parts = (w.parts ?? []).filter((p) => !tracks[p.id] && p.id !== w.id);
    tracks[w.id] = { id: w.id, work: w.id, kind: w.kind, title: w.title, status: w.seen_at ? "seen" : w.status, was: w.status, seenAt: w.seen_at ?? null, rest: w.seen_at ? restWords(known.get(w.machine), w.status) : "", machine: wm, model: w.model ?? null, branch: w.branch ?? null, progress: w.progress ?? null,
      to: w.to || "/", ask: w.ask ?? null, via: w.via ?? null, placed: known.has(w.machine), more: Math.max(0, (w.parts_total ?? 0) - (w.parts?.length ?? 0)), trunk: parts.length > 0, part: false, solo: parts.length === 0, start: wStart, end: wEnd, col: 0, endCol: null };
    const ids: string[] = [];
    parts.forEach((p, pi) => {
      // 枝は幹より前に始まらず、幹より後に終わらない
      const start = Math.max(wStart + 1e-3 * (pi + 1), p.started_at ?? 0);
      let end = ended(p.status) ? p.finished_at ?? wEnd ?? now : null;
      if (end != null) end = Math.max(start + 1e-3, wEnd != null ? Math.min(end, wEnd - 1e-3 * (parts.length - pi)) : end);
      tracks[p.id] = { id: p.id, work: w.id, kind: "part", title: p.title, status: p.status, was: p.status, seenAt: null, rest: "", machine: known.has(p.machine) ? p.machine : wm, model: p.model ?? null, branch: p.branch ?? null,
        progress: p.progress ?? null, to: p.to || w.to || "/", ask: p.ask ?? null, via: p.via ?? null, placed: known.has(p.machine) || (!p.machine && known.has(w.machine)), more: 0, trunk: false, part: true, solo: false, start, end, col: 0, endCol: null };
      ids.push(p.id);
    });
    works.push({ id: w.id, parts: ids });
  });
  return { tracks, works };
}

/** 機械の列の中の並び。線が交わりにくい順にする:
 *  - ほかの列の幹から来た枝は、その幹に近い側の端へ（上の列の幹から来た枝は上、下から来た枝は下）。
 *  - 同じ列の枝は幹の片側へまとめる（ほかの列へ出る枝が少ない側。同じなら上）。
 *  - どちらも、幹から遠い行ほど先に分かれた物（後から分かれた枝が、先にある線をまたがない）。
 *  - ひとりの作業は、幹の枝が出て行かない側へ。 */
export function orderLane(lane: number, laneOf: (machine: string) => number, tracks: Track[], all: Record<string, Track>): string[] {
  const here = tracks.filter((t) => laneOf(t.machine) === lane);
  const trunkLane = (t: Track) => laneOf(all[t.work].machine);
  const byStart = (a: Track, b: Track) => a.start - b.start || a.id.localeCompare(b.id);
  const fromAbove = here.filter((t) => t.part && trunkLane(t) < lane).sort((a, b) => trunkLane(b) - trunkLane(a) || byStart(b, a));   // 上ほど幹に近い = 後から分かれた物
  const fromBelow = here.filter((t) => t.part && trunkLane(t) > lane).sort((a, b) => trunkLane(b) - trunkLane(a) || byStart(a, b));   // 下ほど幹に近い
  const trunks = here.filter((t) => t.trunk).sort(byStart);
  const solos = here.filter((t) => t.solo).sort(byStart);
  let up = 0, down = 0;
  const groups: string[] = [];
  for (const trunk of trunks) {
    const parts = Object.values(all).filter((t) => t.part && t.work === trunk.id);
    const own = parts.filter((t) => laneOf(t.machine) === lane).sort(byStart);
    const u = parts.filter((t) => laneOf(t.machine) < lane).length, d = parts.filter((t) => laneOf(t.machine) > lane).length;
    up += u; down += d;
    if (u <= d) groups.push(...own.map((t) => t.id), trunk.id);            // 枝は幹の上（遠い = 先に分かれた物が上）
    else groups.push(trunk.id, ...own.slice().reverse().map((t) => t.id)); // 枝は幹の下（遠い = 先に分かれた物が下）
  }
  const solo = solos.map((t) => t.id);
  const middle = up > down ? [...groups, ...solo] : [...solo, ...groups];
  return [...fromAbove.map((t) => t.id), ...middle, ...fromBelow.map((t) => t.id)];
}

/** 横の並びの番号を振る（出来事の順）。返すのは、出来事の時刻の並び。 */
function indexColumns(list: Track[]): number[] {
  const times = [...new Set(list.flatMap((t) => (t.end == null ? [t.start] : [t.start, t.end])))].sort((a, b) => a - b);
  const index = new Map(times.map((t, i) => [t, i]));
  for (const t of list) { t.col = index.get(t.start) ?? 0; t.endCol = t.end == null ? null : index.get(t.end) ?? null; }
  return times;
}

/** 作業が多い時に、機械ごとに出す行を cap までに絞った盤（元の盤は変えない）。hidden は機械ごとの隠した数。
 *  隠す順は、終わった物 → 入力待ちの CLI・最後に見た様子 → 順番待ち → 最後に見た時は動いていた物 → 進行中 → 失敗。幹と質問待ちは隠さない（線の元と、答えを待っている物）。open の機械は絞らない。
 *  失敗は最後まで残す。それでも隠れた時は failed に数を入れる（「ほか 16（失敗 2）」）。 */
export function capBoard(board: Board, cap: number, open: ReadonlySet<string> = new Set()): { board: Board; hidden: Record<string, number>; failed: Record<string, number> } {
  const hidden: Record<string, number> = {}, failed: Record<string, number> = {};
  const drop = new Set<string>();
  const rank = (t: Track) => (t.status === "done" || t.status === "gone" ? 0 : wasRunning(t) ? 3 : t.status === "idle" || t.status === "seen" ? 1 : t.status === "queued" ? 2 : t.status === "failed" ? 5 : 4);
  for (const lane of board.lanes) {
    const over = lane.tracks.length - cap;
    if (over <= 0 || open.has(lane.machine.id)) continue;
    const can = lane.tracks.map((id) => board.tracks[id]).filter((t) => !t.trunk && t.status !== "waiting").sort((a, b) => rank(a) - rank(b) || a.start - b.start);
    const gone = can.slice(0, over + 1);      // 「ほか n」の行のぶん、1 つ多く隠す
    for (const t of gone) drop.add(t.id);
    hidden[lane.machine.id] = gone.length;
    failed[lane.machine.id] = gone.filter((t) => t.status === "failed").length;
  }
  if (!drop.size) return { board, hidden, failed };
  const tracks = Object.fromEntries(Object.entries(board.tracks).filter(([id]) => !drop.has(id)).map(([id, t]) => [id, { ...t }]));
  const times = indexColumns(Object.values(tracks));
  return { hidden, failed, board: { ...board, tracks, columns: times.length, lanes: board.lanes.map((l) => ({ ...l, tracks: l.tracks.filter((id) => !drop.has(id)) })),
    works: board.works.filter((w) => !drop.has(w.id)).map((w) => ({ id: w.id, parts: w.parts.filter((id) => !drop.has(id)) })) } };
}

/** スマホの 1 画面（Dense.tsx）に出す行を n 本に絞る。並びは盤と同じ（幹 → その枝）で、残す物だけを選ぶ。
 *  残す順は、質問待ち → 失敗 → 進行中の幹・ひとりの作業 → 進行中の枝 → 最後に見た時は動いていた物 → 順番待ち → 入力待ちの CLI・最後に見た様子 → 終わった物。hidden は隠した数、failed はそのうちの失敗。 */
export function pickRows(board: Board, n: number): { ids: string[]; hidden: number; failed: number } {
  const all = board.works.flatMap((w) => [w.id, ...w.parts]);
  if (all.length <= n) return { ids: all, hidden: 0, failed: 0 };
  const rank = (t: Track) => (t.status === "waiting" ? 0 : t.status === "failed" ? 1 : t.status === "running" ? (t.part ? 3 : 2) : wasRunning(t) ? 4 : t.status === "queued" ? 5 : t.status === "idle" || t.status === "seen" ? 6 : 7);
  const keep = new Set(all.map((id, i) => ({ id, i, r: rank(board.tracks[id]) })).sort((a, b) => a.r - b.r || a.i - b.i).slice(0, Math.max(0, n)).map((x) => x.id));
  const gone = all.filter((id) => !keep.has(id));
  return { ids: all.filter((id) => keep.has(id)), hidden: gone.length, failed: gone.filter((id) => board.tracks[id].status === "failed").length };
}

/** 機械と作業から盤を作る。横は時刻に比べず、出来事の順番（始まり・終わり）で並べる。 */
export function buildBoard(machines: HomeMachine[], work: HomeWork[], slots: Record<string, number>, now: number): Board {
  const known = new Map(machines.map((m) => [m.id, m]));
  const first = machines.find((m) => m.here)?.id ?? machines[0]?.id ?? "";
  const { tracks, works } = toTracks(work, known, first, now);
  const list = Object.values(tracks);
  const times = indexColumns(list);
  const laneOf = (machine: string) => Math.max(0, machines.findIndex((m) => m.id === machine));
  const lanes = machines.map((machine, i) => ({ machine, slot: slots[machine.id] ?? 0, tracks: orderLane(i, laneOf, list, tracks) }));
  return { lanes, tracks, works, columns: times.length, oldest: times.length ? times[0] : null, active: list.some((t) => isActive(t.status)) };
}

/** 線が交わる数（試験と、並びの良し悪しを比べるため）。枝が幹から自分の行へ渡る時と戻る時に、あいだの行で生きている線を数える。 */
export function countCrossings(board: Board): number {
  const rows = board.lanes.flatMap((l) => l.tracks);
  const rowOf = new Map(rows.map((id, i) => [id, i]));
  const alive = (t: Track, col: number) => t.col < col && (t.endCol == null || t.endCol > col);
  let n = 0;
  for (const p of Object.values(board.tracks)) {
    if (!p.part) continue;
    const a = rowOf.get(p.work)!, b = rowOf.get(p.id)!;
    const between = rows.slice(Math.min(a, b) + 1, Math.max(a, b)).map((id) => board.tracks[id]);
    for (const col of p.endCol == null ? [p.col] : [p.col, p.endCol]) n += between.filter((t) => t.id !== p.work && alive(t, col)).length;
  }
  return n;
}

// ---- 言葉（機械の役・様子・時刻） ----
export const ROLE_LABEL: Record<string, string> = { command: "司令塔", standby: "控え", gaming: "ゲーム", node: "" };
export const STATE_LABEL: Record<MachineState, string> = { ready: "空いている", working: "動いている", gaming: "ゲーム中", asleep: MOOD.silent.word, waking: MOOD.waking.word, unreachable: MOOD.silent.word, off: "使わない設定" };
/** 応答しない機械の言葉（休ませた記録がある時だけ「休んでいます」）。 */
const downWord = (m: HomeMachine) => MOOD[moodOf(m.state, m.rest)].word;      // off は、使わない設定の時だけ返る（電源が入っていても出る）

const hm = (at: number) => { const d = new Date(at * 1000); return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`; };
/** 「3 分」「2 時間 10 分」 */
export function spanText(seconds: number): string {
  const m = Math.max(0, Math.floor(seconds / 60));
  if (m < 1) return "たった今";
  if (m < 60) return `${m} 分`;
  const h = Math.floor(m / 60);
  return h < 24 ? (m % 60 ? `${h} 時間 ${m % 60} 分` : `${h} 時間`) : `${Math.floor(h / 24)} 日`;
}
export const agoText = (at: number, now: number) => { const s = spanText(now - at); return s === "たった今" ? s : `${s}前`; };

/** 機械の様子に添える短い 1 行（いつから）。無ければ空。 */
export function sinceText(m: HomeMachine, now: number): string {
  if (m.state === "unreachable") return m.seen_at ? `最後に見たのは ${agoText(m.seen_at, now)}` : "";
  const game = m.game && m.game !== STATE_LABEL.gaming ? m.game : "";      // 様子の言葉と同じなら、2 度は書かない
  if (m.since == null) return m.state === "gaming" ? game : "";
  if (m.state === "asleep" || m.state === "off") return `${hm(m.since)} から`;
  if (m.state === "gaming") return [game, spanText(now - m.since)].filter(Boolean).join("　");
  return "";
}

/** 行の下の小さな 1 行の部品（モデル・枝・時間）。machine は機械の名前を頭に付けるとき。 */
export function trackMeta(t: Track, now: number, machine = ""): { machine: string; model: string; branch: string; tail: string } {
  if (t.via) machine = t.via;      // 機械の外で動く物は、機械の名前の代わりにその名前
  const ago = agoText(Math.min(t.end ?? now, now), now), end = (word: string) => (ago === "たった今" ? `たった今、${word}` : `${ago}に${word}`);
  const opened = agoText(t.start, now);
  const tail = t.seenAt != null ? [t.rest, `${agoWords(now - t.seenAt)}${t.rest === STOPPED ? "" : "の様子"}`].filter(Boolean).join("・") : t.status === "gone" ? [t.progress?.text, ago].filter(Boolean).join("・")
    : t.status === "done" ? end(t.part ? "合流" : "完了")
    : t.status === "failed" ? end("失敗") : t.progress?.text ? t.progress.text : t.status === "queued" ? "順番待ち" : t.status === "idle" ? opened === "たった今" ? "たった今、開きました" : `${opened}に開きました` : spanText(now - t.start);
  return { machine, model: t.model ?? "", branch: t.branch?.name ?? "", tail: t.more ? `${tail}　ほか ${t.more}` : tail };
}

// ---- 見出し ----
export interface LeadView {
  tone: "wait" | "warn" | "ok" | "calm"; title: string; ask: string; sub: string;
  /** 主のボタン。to が null なら、要対応の一覧を開け閉めする */
  action: { label: string; to: string | null } | null;
  /** 待っている物の数（質問 + 要対応。印の数字） */
  count: number;
  /** 主のボタンが一覧でない時に、一覧を開け閉めする小さいボタン */
  list: string;
  /** 1 件だけの要対応を、その場で閉じる（既読にする） */
  dismiss: { key: string; title: string } | null;
}
export interface LeadNotice { title: string; to: string; act: string; key?: string }

/** 最後に見た時は動いていた行。 */
const wasRunning = (t: Track) => t.status === "seen" && t.was === "running";
/** 動いている作業を持つ機械の id（心配の判断に使う。最後に見た時に動いていた物も入れる。機械が未定の行は手元に寄せてある）。 */
export const busyMachines = (board: Board) => new Set(Object.values(board.tracks).filter((t) => isActive(t.status) || wasRunning(t)).map((t) => t.machine));
/** 実行中で、機械の中で動いていて、どの機械か分かっている作業の機械（「m 台で」の数）。外の AI・未定・知らない機械は数えない。 */
export const runningMachines = (board: Board) => new Set(Object.values(board.tracks).filter((t) => t.status === "running" && !t.via && t.placed).map((t) => t.machine));
/** 役。要約が役を付けていなくても、控えの相手（写しの元）は司令塔と読む。 */
export const roleOf = (m: HomeMachine, standby?: HomeStandby | null) => (m.role === "node" && standby && standby.active === m.id && standby.standby !== m.id ? "command" : m.role);
/** 答えない機械のうち、心配の要る物か。電源が切れているだけ（ゲーム用・起こせる機械・ふつうの機械）は心配しない。
 *  心配するのは、動いている作業がその機械に残っている時と、控え・司令塔が起こせないのに答えない時だけ。 */
export function downWorry(m: HomeMachine, busy: Set<string>, standby?: HomeStandby | null): boolean {
  if (m.here || !(m.state === "unreachable" || m.state === "asleep" || m.state === "off")) return false;
  if (busy.has(m.id)) return true;
  const role = roleOf(m, standby);
  return m.state === "unreachable" && (role === "standby" || role === "command") && !m.can_wake;
}
/** 機械の様子の言葉。応答しない機械は、心配の要る時も要らない時も同じ言葉で言う（違いは色と、見出しに出すかどうか）。 */
const HOLD_LABEL: Record<string, string> = { power: "電源の操作中", server_down: "AONEXIS が動いていない" };
export const stateText = (m: HomeMachine, _worry?: boolean) => (m.state === "unreachable" && m.hold && HOLD_LABEL[m.hold] ? HOLD_LABEL[m.hold] : m.state === "unreachable" || m.state === "asleep" ? downWord(m) : STATE_LABEL[m.state]);
/** 盤の列・板に出す短い言い方 */
export const stateShort = stateText;
/** 「起こす」を出せる機械か（静かな時も作業中も同じ）。寝ている・つながらないで、起こせる物。
 *  使わない設定（state が off）の機械と、起こしても意味が無い時（hold: 電源の操作中・AONEXIS が動いていない）には出さない。 */
/** 「起こす」のボタンの名前（様子の表の 1 手。休んでいる = 起こす・応答が無い = 起こしてみる）。 */
export const wakeAct = (m: HomeMachine) => { const mood = moodOf(m.state, m.rest); return mood === "unreachable" ? "もう一度起こす" : MOOD[mood].act || MOOD.resting.act; };
export const canWake = (m: HomeMachine) => !m.here && m.can_wake && !m.hold && (m.state === "asleep" || m.state === "unreachable");

export interface LeadInput {
  attention: LeadNotice[]; attentionTotal: number; board: Board; running: number; startTo: string; standby?: HomeStandby | null;
  /** 機械の外の AI（OpenRouter など）で、いま実行中の数 */
  cloud?: number;
  missWork?: boolean; missMachines?: boolean; missAttention?: boolean;
  /** 要約そのものを読めなかった */
  failed?: boolean;
}

/** いちばん上の 1 文。待っている事（質問 → 要対応）→ 読めなかった区画 → 心配の要る機械・滞った写し → 進んでいる作業・順番待ち → 静か、の順。 */
export function leadOf(o: LeadInput): LeadView {
  const ms = o.board.lanes.map((l) => l.machine);
  const tracks = Object.values(o.board.tracks);
  const busySet = busyMachines(o.board);
  const start = { label: "作業を始める", to: o.startTo };
  const view = (v: Partial<LeadView> & Pick<LeadView, "tone" | "title">): LeadView => ({ ask: "", sub: "", action: null, count: 0, list: "", dismiss: null, ...v });
  if (o.failed) return view({ tone: "warn", title: "様子を読めませんでした", sub: "もう一度読んでいます", action: start });
  const bits: string[] = [];
  const queued = tracks.filter((t) => !t.part && t.status === "queued").length;
  const cloud = o.cloud ?? 0;
  if (o.running > 0) {
    const on = runningMachines(o.board).size, out = tracks.some((t) => t.status === "running" && t.via);
    bits.push(ms.length > 1 && on > 0 ? `${o.running} 件の作業が ${on} 台${out ? "と外の AI " : ""}で進行中` : out && on === 0 ? `${o.running} 件の作業が外の AI で進行中` : `${o.running} 件の作業が進行中`);
  }
  if (queued > 0) bits.push(`${queued} 件が順番待ち`);
  if (o.running === 0 && cloud > 0) bits.push(`外の AI で ${cloud} 件が実行中`);
  const moving = bits.length > 0;
  for (const m of ms) if (!m.here && m.state === "asleep" && !downWorry(m, busySet, o.standby)) bits.push(moodSentence(m.name, moodOf(m.state, m.rest), { short: true }));
  for (const m of ms) if (!m.here && m.state === "gaming") bits.push(`${m.name} はゲーム中`);
  const down = ms.filter((m) => downWorry(m, busySet, o.standby));
  const lateM = o.standby?.state === "late" ? ms.find((m) => m.id === o.standby!.standby && !down.includes(m)) : undefined;
  const sub = (skip = "") => bits.filter((b) => b !== skip).join("　");

  // 待っている事: 質問（作業が答えを待っている）を先に、要対応を後に。同じ行き先の物は 2 度数えない
  //   - 幹と枝が両方とも質問待ちなら、枝の質問だけを数える（幹は、枝が待っているので待っている）
  //   - 質問と同じ行き先の要対応は、その質問の知らせなので数えない（質問の数で数える）
  const waiting = tracks.filter((t) => t.status === "waiting");
  const asks = waiting.filter((t) => !(t.trunk && waiting.some((p) => p.part && p.work === t.id)));
  const same = o.missAttention ? 0 : o.attention.filter((n) => !n.key?.startsWith("approval:") && asks.some((t) => t.to === n.to)).length;
  const att = o.missAttention ? 0 : Math.max(0, o.attentionTotal - same);
  const count = att + asks.length;
  const approvals = o.missAttention ? 0 : o.attention.filter((n) => n.key?.startsWith("approval:")).length;
  const kinds = [asks.length ? `質問 ${asks.length}` : "", approvals ? `許可 ${approvals}` : "", att - approvals > 0 ? `ほか ${att - approvals}` : ""].filter(Boolean);
  const missNote = o.missAttention ? "要対応は読めませんでした" : "";
  if (asks.length) {
    const only = att === 0;
    return view({ tone: "wait", title: only ? `質問が ${asks.length} 件、待っています` : `${count} 件が待っています`, ask: asks[0].ask ?? asks[0].title,
      sub: [only ? "" : kinds.join("・"), missNote, sub()].filter(Boolean).join("　"), action: { label: "答える", to: asks[0].to }, count, list: att > 0 ? `要対応 ${att} 件` : "" });
  }
  if (att >= 2) return view({ tone: "wait", title: approvals === att ? `許可待ちが ${att} 件あります` : `${att} 件が待っています`, ask: o.attention[0]?.title ?? "", sub: sub(), action: { label: "見る", to: null }, count });
  if (att === 1 && o.attention[0]) {
    const n = o.attention[0], approval = Boolean(n.key?.startsWith("approval:"));
    return view({ tone: "wait", title: approval ? "許可待ちが 1 件あります" : "1 件が待っています", ask: n.title, sub: sub(), action: { label: n.act, to: n.to }, count, dismiss: n.key && !approval ? { key: n.key, title: n.title } : null });
  }
  // 読めなかった区画があれば、分からない事を「静かです」「進行中」と言い切らない
  if (o.missWork) return view({ tone: "warn", title: "作業の様子を読めませんでした", sub: [o.missMachines ? "機械の様子も読めませんでした" : "", missNote, sub()].filter(Boolean).join("　"), action: start });
  if (o.missMachines) return view({ tone: "warn", title: "機械の様子を読めませんでした", sub: [missNote, sub()].filter(Boolean).join("　"), action: start });
  if (o.missAttention) return view({ tone: "warn", title: "要対応を読めませんでした", sub: sub(), action: start });
  if (down.length) {
    // 休ませた記録のある機械だけなら「休んでいます」と言う（作業が残っている事を言う）。ほかは「応答がありません」
    const names = down.map((m) => m.name).join("・"), mood = down.every((m) => moodOf(m.state, m.rest) === "resting") ? "resting" : down.every((m) => moodOf(m.state, m.rest) === "unreachable") ? "unreachable" : "silent";
    const on = (m: HomeMachine, status: WorkStatus) => tracks.some((t) => t.machine === m.id && (t.status === status || status === "running" && wasRunning(t)));
    const left = down.some((m) => on(m, "running")) ? "動いている作業が残っています" : "";      // 順番待ちだけなら言わない（「n 件が順番待ち」が下に出る）
    return view({ tone: "warn", title: moodSentence(names, mood, { short: true }), sub: [left, lateM ? "写しも遅れています" : "", sub()].filter(Boolean).join("　") });
  }
  if (lateM) return view({ tone: "warn", title: lateM.here ? "この機械への写しが遅れています" : `${lateM.name} への写しが遅れています`, sub: sub() });
  if (moving) return view({ tone: "ok", title: bits[0], sub: sub(bits[0]) || (queued > 0 ? "" : "待っていることはありません") });
  const used = ms.filter((m) => m.state === "working" && m.uses.length).map((m) => `${m.name} は使われています`);
  return view({ tone: "calm", title: "静かです", sub: ["動いている作業はありません", ...used, ...bits].join("　"), action: start });
}
