/** 機械の様子の言葉と形（1 つの部品。docs/design-one-computer.md の 8.1）・名前の札・切り替え・使えないときの案内。
 *  言葉の表は mood.ts（純粋な表。ホームの盤の試験からも読む）。画面は、機械の様子をここの部品と言葉だけで出す。手元だけのときは、どれも何も出さない。 */
import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { refreshMachines, useMachine } from "../../api/machine";
import { primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { HERE_NAME, useMachines, useMachineView, useRests, useWakeMachine, type MachineView } from "./machines";
import { MOOD, agoWords, moodOf, moodText, type Mood, type MoodFacts, type Rest } from "./mood";
import { recall, type SeenRow } from "./seen";

export { MOOD, WAKE_DAILY_LIMIT, moodOf, moodSentence, moodText, wakeNote, type Mood, type MoodFacts, type Rest, type WakeFacts } from "./mood";

/** 様子の形。色だけで伝えない: 使える = 塗りの点／休んでいる・更新待ち = 輪／応答が無い = 破線の輪／届かない = 欠けた輪（注意の色）／
 *  起こしている = 脈打つ点／ゲーム中 = 四角。色は親の文字色（機械の色を付けるなら、親に color を）。動きは「動きを減らす」で止まる。 */
export function MoodDot({ mood, className = "" }: { mood: Mood; className?: string }) {
  const ring = { fill: "none", stroke: "currentColor", strokeWidth: 1.6 } as const;
  return <svg viewBox="0 0 12 12" width="10" height="10" aria-hidden data-mood-dot={mood}
    className={`mood-dot inline-block shrink-0 ${mood === "unreachable" ? "text-amber-600 dark:text-amber-400" : ""} ${className}`}>
    {mood === "ready" && <circle cx="6" cy="6" r="4.2" fill="currentColor" />}
    {(mood === "resting" || mood === "update") && <circle cx="6" cy="6" r="4.2" {...ring} />}
    {mood === "silent" && <circle cx="6" cy="6" r="4.2" {...ring} strokeDasharray="2.2 2.2" />}
    {mood === "unreachable" && <path d="M9.6 3.9A4.2 4.2 0 1 0 10.2 6" {...ring} strokeLinecap="round" />}
    {mood === "waking" && <circle cx="6" cy="6" r="4.2" fill="currentColor" className="mood-pulse" />}
    {mood === "gaming" && <rect x="2" y="2" width="8" height="8" rx="1.4" fill="currentColor" />}
  </svg>;
}

/** 様子の 1 行（形 ＋ 言葉）。children は、出来る 1 手（ボタン）。使える機械では、text を渡した時だけ出す。 */
export function MoodLine({ mood, facts, text, className = "", children }: { mood: Mood; facts?: MoodFacts; text?: string; className?: string; children?: ReactNode }) {
  const said = text ?? moodText(mood, facts);
  if (!said && !children) return null;
  return <span data-mood={mood} className={`inline-flex min-w-0 max-w-full items-center gap-1.5 ${className}`}>
    <MoodDot mood={mood} /><span className="min-w-0 break-words">{said}</span>{children}
  </span>;
}

/** 起こしている間の帯。「待たずに、いまある力で」は、待つのをやめて先へ進める所だけが渡す（onSkip）。 */
export function WakingBar({ name, left_s, onSkip, className = "" }: { name: string; left_s?: number | null; onSkip?: () => void; className?: string }) {
  return <div role="status" data-testid="waking-bar" className={`flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-zinc-200 bg-zinc-50 px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900 ${className}`}>
    <span className="flex min-w-0 flex-1 basis-40 items-center gap-2 text-sky-700 dark:text-sky-300"><MoodDot mood="waking" />
      <span className="min-w-0 text-zinc-700 dark:text-zinc-200">{name} を{moodText("waking", { left_s })}。起きたら、そのまま進めます。</span></span>
    {onSkip && <button type="button" onClick={onSkip} className="min-h-11 shrink-0 rounded-xl border border-zinc-300 px-3 text-sm font-medium dark:border-zinc-600">{MOOD.waking.act}</button>}
  </div>;
}

const STATE: Record<MachineView["state"], string> = {
  ready: "", asleep: MOOD.silent.word, not_allowed: "許可がありません", old_version: MOOD.update.word, unreachable: MOOD.silent.word,
};
const HELP: Record<MachineView["state"], string> = {
  ready: "", asleep: "", not_allowed: "相手の画面で、もう一度許可が要ります。",
  old_version: "両方の AONEXIS が同じ版になると使えます。", unreachable: "電源と回線を確かめてください。",
};
/** 机（/at）の機械の様子を、休ませた記録と合わせて読む。 */
export const viewMood = (view: MachineView | undefined, rest?: Rest | null): Mood => moodOf(view?.state === "not_allowed" ? "ready" : view?.state, view?.state === "asleep" || view?.state === "unreachable" ? rest : "");
/** 選択肢・札に添える短い様子。rest は、休ませた記録（useRests）。 */
export const stateLabel = (view: MachineView | undefined, rest?: Rest | null) => (!view ? ""
  : view.state === "asleep" || view.state === "unreachable" ? MOOD[viewMood(view, rest)].word : STATE[view.state] ?? STATE.unreachable);

/** ほかの機械の物に付ける名前。手元の物には付けない。 */
export function MachineTag({ id, className = "" }: { id?: string; className?: string }) {
  const { machine, name } = useMachineView(id);
  if (machine.here) return null;
  return <span data-testid="machine-tag" title={`${name} にあります`}
    className={`inline-flex min-w-0 max-w-[9rem] shrink-0 items-center rounded-md bg-violet-100 px-1.5 py-0.5 text-[10px] font-semibold leading-4 text-violet-800 dark:bg-violet-950 dark:text-violet-300 ${className}`}>
    <span className="truncate">{name}</span></span>;
}

/** 「起こして開く」。起きたら、開いている画面がひとりでに中身を読む。 */
export function WakeButton({ id, className = secondaryButtonClass, label = "起こして開く", onWake }: { id: string; className?: string; label?: string; onWake?: () => void }) {
  const { waking, wake } = useWakeMachine(id);
  return <button type="button" disabled={waking} className={className} onClick={() => { wake(); onWake?.(); }}>{waking ? `${MOOD.waking.word}…` : label}</button>;
}

/** 今の機械が使えないときの案内と、最後に見た一覧。文の型は「何が起きたか。いまどうしているか。（出来る 1 手）」。 */
export function MachineNotice({ seen, label = "最後に見た一覧" }: { seen?: string; label?: string }) {
  const { machine, view, name, missing } = useMachineView();
  const { waking } = useWakeMachine(machine.id);
  const down = view?.state === "asleep" || view?.state === "unreachable";
  const known = useRests(down).get(machine.id);
  const last = seen ? recall(machine.id, seen) : null;
  const asleep = view?.state === "asleep";
  const mood: Mood = waking && asleep ? "waking" : viewMood(view, known?.rest);
  const title = missing ? "選んだ機械は使えません" : view?.state === "not_allowed" ? `${name} を使う許可がありません`
    : mood === "waking" ? `${name} を${MOOD.waking.word}` : mood === "silent" ? `${name} から${MOOD.silent.word}` : mood === "unreachable" ? `${name} へ${MOOD.unreachable.word}` : `${name} は${MOOD[mood].word}`;
  const help = missing ? "登録が消えたか、使う権限がありません。"
    : mood === "waking" ? "1 分ほどかかることがあります。起きたら、このまま開きます。"
      : mood === "resting" ? (view?.can_wake ? "起こすと、このまま開きます。" : "その機械の電源を入れてください。")
        : mood === "silent" ? (view?.can_wake ? "休んでいるか、電源が切れています。起こしてみることができます。" : "休んでいるか、電源が切れています。電源と回線を確かめてください。")
          : mood === "unreachable" ? `起こしましたが、応答しませんでした。${known?.seen_at ? `最後に見たのは ${agoWords(Date.now() / 1000 - known.seen_at)}です。` : ""}電源と回線を確かめてください。`
            : view?.message || HELP[view?.state ?? "unreachable"];
  return <div data-testid="machine-notice" className="space-y-4">
    <section role="status" className="rounded-2xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
      <h2 className="flex min-w-0 items-center gap-2 break-words font-semibold">{!missing && view?.state !== "not_allowed" && <span className="text-zinc-400"><MoodDot mood={mood} /></span>}<span className="min-w-0">{title}</span></h2>
      {help && <p className="mt-1.5 text-sm leading-relaxed text-zinc-500 dark:text-zinc-400">{help}</p>}
      <div className="mt-4 flex flex-wrap gap-2 empty:hidden">
        {asleep && view?.can_wake && <WakeButton id={machine.id} className={primaryButtonClass} label={mood === "unreachable" ? "もう一度起こす" : "起こして開く"} />}
        {view?.state === "not_allowed" && <Link to="/settings/placement" className={primaryButtonClass}>許可を頼む</Link>}
        {(missing || view?.state === "unreachable" || view?.state === "old_version" || mood === "unreachable") && <button type="button" className={secondaryButtonClass}
          onClick={() => void refreshMachines()}>もう一度確かめる</button>}
      </div>
    </section>
    {last && last.rows.length > 0 && <section aria-label={label} className="opacity-60">
      <h3 className="mb-1.5 flex flex-wrap items-baseline gap-x-2 text-xs font-semibold text-zinc-500">{label}<span className="font-normal">{new Date(last.at).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}</span></h3>
      <SeenRows rows={last.rows} />
    </section>}
  </div>;
}

function SeenRows({ rows }: { rows: SeenRow[] }) {
  return <ul className="divide-y divide-zinc-100 rounded-2xl border border-zinc-200 dark:divide-zinc-800 dark:border-zinc-800">
    {rows.map((row) => <li key={row.id} className="flex min-w-0 items-baseline gap-2 px-3 py-2.5 text-sm">
      <span className="min-w-0 flex-1 truncate">{row.name}{row.folder ? "/" : ""}</span>
      {row.detail && <span className="max-w-[45%] shrink-0 truncate text-xs text-zinc-500">{row.detail}</span>}
    </li>)}
  </ul>;
}

/** 端末を開く機械の選択。端末だけを許されていない機械も、そうと分かるように並べる。 */
export function MachineSwitch({ to, label = "機械" }: { to: string; label?: string }) {
  const machine = useMachine();
  const { others } = useMachines();
  const navigate = useNavigate();
  const rests = useRests(others.some((item) => item.state === "asleep" || item.state === "unreachable"));
  if (!others.length && machine.here) return null;
  const known = others.some((item) => item.id === machine.id) || machine.here;
  return <label className="flex min-w-0 items-center gap-2 text-sm">
    <span className="shrink-0 text-xs font-medium text-zinc-500">{label}</span>
    <select aria-label={label} value={machine.id} onChange={(event) => navigate(event.target.value ? `${to}?on=${event.target.value}` : to)}
      className="min-h-11 min-w-0 flex-1 rounded-xl border border-zinc-300 bg-transparent px-3 dark:border-zinc-700 dark:bg-zinc-900">
      <option value="">{HERE_NAME}</option>
      {!known && <option value={machine.id}>{machine.id}</option>}
      {others.map((item) => <option key={item.id} value={item.id}>{item.name}{item.shell_refusal ? "（端末は使えません）" : item.state === "ready" ? "" : `（${stateLabel(item, rests.get(item.id)?.rest)}）`}</option>)}
    </select>
  </label>;
}
