/** ホームの盤の元（docs/design-home-three-machines.md）。要約の machines・work を、機械の列と行と時間の並びへ直す。
 *  ここは純粋な関数だけ（画面・取得・時計に触らない）。試験は model.test.mjs。 */

export type MachineState = "ready" | "working" | "gaming" | "asleep" | "waking" | "unreachable" | "off";
export type WorkStatus = "running" | "queued" | "waiting" | "done" | "failed";

export interface HomeMachine {
  id: string; name: string; here: boolean;
  role: "command" | "standby" | "gaming" | "node";
  kind: "mac" | "linux" | string;
  state: MachineState; reason: string; can_wake: boolean;
  gpu: { name?: string | null; busy: number | null; vram_used_mb: number | null; vram_total_mb: number | null; temp: number | null } | null;
  cpu: number | null; memory: { used_mb: number; total_mb: number } | null;
  models: { id: string; kind?: string; runtime?: string | null; tps?: number | null }[];
  slots: { total: number; busy: number };
  uses: string[]; game: string | null; seen_at: number | null;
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
}
export interface HomeMachines { items: HomeMachine[]; standby: HomeStandby | null }
export interface HomeWorkSection { items: HomeWork[]; running: number; waiting: number }

/** 盤の 1 行（幹・枝・ひとりの作業）。 */
export interface Track {
  id: string; work: string; kind: string; title: string; status: WorkStatus; machine: string; model: string | null;
  branch: HomeBranch | null; progress: HomeProgress | null; to: string; ask: string | null; via: string | null;
  /** 盤に出していない枝の数（幹だけ） */
  more: number;
  trunk: boolean; part: boolean; solo: boolean;
  /** 始まり・終わり（秒）。終わっていなければ end は null */
  start: number; end: number | null;
  /** 横の並びの番号（古い順）。endCol は終わっていなければ null（「いま」まで伸びる） */
  col: number; endCol: number | null;
}
export interface Lane { machine: HomeMachine; slot: number; tracks: string[] }
export interface Board { lanes: Lane[]; tracks: Record<string, Track>; works: { id: string; parts: string[] }[]; columns: number; oldest: number | null; active: boolean }

const ACTIVE: WorkStatus[] = ["running", "queued", "waiting"];
export const isActive = (status: WorkStatus) => ACTIVE.includes(status);
const ended = (status: WorkStatus) => status === "done" || status === "failed";

/** 行を作る。始まりの時刻が無い枝は、幹の始まりのすぐ後（並び順）に置く。知らない機械の行は、幹の機械（無ければ先頭）へ寄せる。 */
function toTracks(work: HomeWork[], known: Set<string>, first: string, now: number): { tracks: Record<string, Track>; works: Board["works"] } {
  const tracks: Record<string, Track> = {};
  const works: Board["works"] = [];
  work.forEach((w, wi) => {
    if (tracks[w.id]) return;
    const wm = known.has(w.machine) ? w.machine : first;
    const wStart = w.started_at ?? now - (work.length - wi);
    const wEnd = ended(w.status) ? w.finished_at ?? now : null;
    const parts = (w.parts ?? []).filter((p) => !tracks[p.id] && p.id !== w.id);
    tracks[w.id] = { id: w.id, work: w.id, kind: w.kind, title: w.title, status: w.status, machine: wm, model: w.model ?? null, branch: w.branch ?? null, progress: w.progress ?? null,
      to: w.to || "/", ask: w.ask ?? null, via: w.via ?? null, more: Math.max(0, (w.parts_total ?? 0) - (w.parts?.length ?? 0)), trunk: parts.length > 0, part: false, solo: parts.length === 0, start: wStart, end: wEnd, col: 0, endCol: null };
    const ids: string[] = [];
    parts.forEach((p, pi) => {
      // 枝は幹より前に始まらず、幹より後に終わらない
      const start = Math.max(wStart + 1e-3 * (pi + 1), p.started_at ?? 0);
      let end = ended(p.status) ? p.finished_at ?? wEnd ?? now : null;
      if (end != null) end = Math.max(start + 1e-3, wEnd != null ? Math.min(end, wEnd - 1e-3 * (parts.length - pi)) : end);
      tracks[p.id] = { id: p.id, work: w.id, kind: "part", title: p.title, status: p.status, machine: known.has(p.machine) ? p.machine : wm, model: p.model ?? null, branch: p.branch ?? null,
        progress: p.progress ?? null, to: p.to || w.to || "/", ask: p.ask ?? null, via: p.via ?? null, more: 0, trunk: false, part: true, solo: false, start, end, col: 0, endCol: null };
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

/** 機械と作業から盤を作る。横は時刻に比べず、出来事の順番（始まり・終わり）で並べる。 */
export function buildBoard(machines: HomeMachine[], work: HomeWork[], slots: Record<string, number>, now: number): Board {
  const known = new Set(machines.map((m) => m.id));
  const first = machines.find((m) => m.here)?.id ?? machines[0]?.id ?? "";
  const { tracks, works } = toTracks(work, known, first, now);
  const list = Object.values(tracks);
  const times = [...new Set(list.flatMap((t) => (t.end == null ? [t.start] : [t.start, t.end])))].sort((a, b) => a - b);
  const index = new Map(times.map((t, i) => [t, i]));
  for (const t of list) { t.col = index.get(t.start) ?? 0; t.endCol = t.end == null ? null : index.get(t.end) ?? null; }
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
export const STATE_LABEL: Record<MachineState, string> = { ready: "空いている", working: "動いている", gaming: "ゲーム中", asleep: "寝ている", waking: "起こしています", unreachable: "つながらない", off: "電源オフ" };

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
  if (m.state === "unreachable") return m.seen_at ? `最後に話せたのは ${agoText(m.seen_at, now)}` : "";
  const game = m.game && m.game !== STATE_LABEL.gaming ? m.game : "";      // 様子の言葉と同じなら、2 度は書かない
  if (m.since == null) return m.state === "gaming" ? game : "";
  if (m.state === "asleep" || m.state === "off") return `${hm(m.since)} から`;
  if (m.state === "gaming") return [game, spanText(now - m.since)].filter(Boolean).join("　");
  return "";
}

/** 行の下の小さな 1 行の部品（モデル・枝・時間）。machine は機械の名前を頭に付けるとき。 */
export function trackMeta(t: Track, now: number, machine = ""): { machine: string; model: string; branch: string; tail: string } {
  if (t.via) machine = t.via;      // 機械の外で動く物は、機械の名前の代わりにその名前
  const tail = t.status === "done" ? `${agoText(t.end ?? now, now)}に${t.part ? "合流" : "完了"}`
    : t.status === "failed" ? "失敗" : t.progress?.text ? t.progress.text : t.status === "queued" ? "順番待ち" : spanText(now - t.start);
  return { machine, model: t.model ?? "", branch: t.branch?.name ?? "", tail: t.more ? `${tail}　ほか ${t.more}` : tail };
}

// ---- 見出し ----
export interface LeadView { tone: "wait" | "warn" | "ok" | "calm"; title: string; ask: string; sub: string; action: { label: string; to: string | null } | null }

/** 動いている作業を持つ機械の id。 */
export const busyMachines = (board: Board) => new Set(Object.values(board.tracks).filter((t) => isActive(t.status)).map((t) => t.machine));
/** 答えない機械のうち、心配の要る物か。電源が切れているだけ（ゲーム用・起こせる機械・ふつうの機械）は心配しない。
 *  心配するのは、動いている作業がその機械に残っている時と、控え・司令塔が起こせないのに答えない時だけ。 */
export function downWorry(m: HomeMachine, busy: Set<string>): boolean {
  if (m.here || !(m.state === "unreachable" || m.state === "asleep" || m.state === "off")) return false;
  if (busy.has(m.id)) return true;
  return m.state === "unreachable" && (m.role === "standby" || m.role === "command") && !m.can_wake;
}
/** 機械の様子の言葉。心配の要らない「つながらない」は、静かな言い方にする。 */
export const stateText = (m: HomeMachine, worry: boolean) => (m.state === "unreachable" && !worry ? "切れているか、離れています" : STATE_LABEL[m.state]);

/** いちばん上の 1 文。待っている事 → 心配の要る機械・滞った写し → 進んでいる作業 → 静か、の順。 */
export function leadOf(o: { attention: { title: string; to: string; act: string }[]; attentionTotal: number; board: Board; running: number; startTo: string; standby?: HomeStandby | null; missWork?: boolean; missMachines?: boolean }): LeadView {
  const ms = o.board.lanes.map((l) => l.machine);
  const tracks = Object.values(o.board.tracks);
  const busySet = busyMachines(o.board);
  const busy = busySet.size;
  const bits: string[] = [];
  if (o.running > 0) bits.push(ms.length > 1 ? `${o.running} つの作業が ${busy} 台で進行中` : `${o.running} つの作業が進行中`);
  for (const m of ms) if (!m.here && m.state === "asleep" && !downWorry(m, busySet)) bits.push(`${m.name} は寝ています`);
  for (const m of ms) if (!m.here && m.state === "gaming") bits.push(`${m.name} はゲーム中`);
  const down = ms.filter((m) => downWorry(m, busySet));
  const late = o.standby?.state === "late" ? ms.find((m) => m.id === o.standby!.standby && !m.here && !down.includes(m)) : undefined;
  const sub = (skip = "") => bits.filter((b) => b !== skip).join("　");
  if (o.attentionTotal >= 2) return { tone: "wait", title: `${o.attentionTotal} 件が待っています`, ask: o.attention[0]?.title ?? "", sub: sub(), action: { label: "見る", to: null } };
  if (o.attentionTotal === 1 && o.attention[0]) return { tone: "wait", title: "1 件が待っています", ask: o.attention[0].title, sub: sub(), action: { label: o.attention[0].act, to: o.attention[0].to } };
  const asks = tracks.filter((t) => t.status === "waiting");
  if (asks.length) return { tone: "wait", title: `質問が ${asks.length} 件、待っています`, ask: asks[0].ask ?? asks[0].title, sub: sub(), action: { label: "答える", to: asks[0].to } };
  // 読めなかった区画があれば、分からない事を「静かです」「進行中」と言い切らない
  if (o.missWork) return { tone: "warn", title: "作業の様子を読めませんでした", ask: "", sub: o.missMachines ? "機械の様子も読めませんでした" : sub(), action: null };
  if (o.missMachines) return { tone: "warn", title: "機械の様子を読めませんでした", ask: "", sub: sub(), action: null };
  if (down.length) return { tone: "warn", title: `${down.map((m) => m.name).join("・")} につながりません`, ask: "", sub: sub(), action: null };
  if (late) return { tone: "warn", title: `${late.name} への写しが遅れています`, ask: "", sub: sub(), action: null };
  if (o.running > 0) return { tone: "ok", title: bits[0], ask: "", sub: sub(bits[0]) || "待っていることはありません", action: null };
  const used = ms.filter((m) => m.state === "working" && m.uses.length).map((m) => `${m.name} は使われています`);
  return { tone: "calm", title: "静かです", ask: "", sub: ["動いている作業はありません", ...used, ...bits].join("　"), action: { label: "作業を始める", to: o.startTo } };
}
