/** 機械の名前の札・切り替え・使えないときの案内。手元だけのときは、どれも何も出さない。 */
import { Link, useNavigate } from "react-router-dom";
import { refreshMachines, useMachine } from "../../api/machine";
import { primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { HERE_NAME, useMachines, useMachineView, useWakeMachine, type MachineView } from "./machines";
import { recall, type SeenRow } from "./seen";

const STATE: Record<MachineView["state"], string> = {
  ready: "", asleep: "寝ています", not_allowed: "許可がありません", old_version: "版が違います", unreachable: "つながりません",
};
const HELP: Record<MachineView["state"], string> = {
  ready: "", asleep: "", not_allowed: "相手の画面で、もう一度許可が要ります。",
  old_version: "両方の AONEXIS が同じ版になると使えます。", unreachable: "電源と回線を確かめてください。",
};
export const stateLabel = (view: MachineView | undefined) => (view ? STATE[view.state] ?? STATE.unreachable : "");

/** ほかの機械の物に付ける名前。手元の物には付けない。 */
export function MachineTag({ id, className = "" }: { id?: string; className?: string }) {
  const { machine, name } = useMachineView(id);
  if (machine.here) return null;
  return <span data-testid="machine-tag" title={`${name} にあります`}
    className={`inline-flex min-w-0 max-w-[9rem] shrink-0 items-center rounded-md bg-violet-100 px-1.5 py-0.5 text-[10px] font-semibold leading-4 text-violet-800 dark:bg-violet-950 dark:text-violet-300 ${className}`}>
    <span className="truncate">{name}</span></span>;
}

/** 「起こして開く」。起きたら、開いている画面がひとりでに中身を読む。 */
export function WakeButton({ id, className = secondaryButtonClass, onWake }: { id: string; className?: string; onWake?: () => void }) {
  const { waking, wake } = useWakeMachine(id);
  return <button type="button" disabled={waking} className={className} onClick={() => { wake(); onWake?.(); }}>{waking ? "起こしています…" : "起こして開く"}</button>;
}

/** 今の機械が使えないときの案内と、最後に見た一覧。 */
export function MachineNotice({ seen, label = "最後に見た一覧" }: { seen?: string; label?: string }) {
  const { machine, view, name, missing } = useMachineView();
  const { waking } = useWakeMachine(machine.id);
  const last = seen ? recall(machine.id, seen) : null;
  const asleep = view?.state === "asleep";
  const title = missing ? "この機械は使えません" : `${name} は${waking && asleep ? "起きるところです" : asleep ? "寝ています" : view?.state === "not_allowed" ? "許可がありません" : view?.state === "old_version" ? "版が違います" : "応答しません"}`;
  const help = missing ? "登録が消えたか、使う権限がありません。"
    : waking && asleep ? "1 分ほどかかることがあります。起きたら、このまま開きます。"
      : view?.message || (asleep && !view?.can_wake ? "その機械の電源を入れてください。" : HELP[view?.state ?? "unreachable"]);
  return <div data-testid="machine-notice" className="space-y-4">
    <section role="status" className="rounded-2xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
      <h2 className="break-words font-semibold">{title}</h2>
      {help && <p className="mt-1.5 text-sm leading-relaxed text-zinc-500 dark:text-zinc-400">{help}</p>}
      <div className="mt-4 flex flex-wrap gap-2 empty:hidden">
        {asleep && view?.can_wake && <WakeButton id={machine.id} className={primaryButtonClass} />}
        {view?.state === "not_allowed" && <Link to="/settings/placement" className={primaryButtonClass}>許可を頼む</Link>}
        {(missing || view?.state === "unreachable" || view?.state === "old_version") && <button type="button" className={secondaryButtonClass}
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

/** 動かした web の画面は、その機械でだけ開ける（中継する口が無い）。 */
export function WebAway() {
  const { name } = useMachineView();
  return <p data-testid="web-away" className="my-2 text-xs text-zinc-500 dark:text-zinc-400">動いている画面は、{name} の AONEXIS で開けます。</p>;
}

/** 開く機械の選択（端末など、機械ごとに画面を分ける所）。 */
export function MachineSwitch({ to, label = "機械" }: { to: string; label?: string }) {
  const machine = useMachine();
  const { others } = useMachines();
  const navigate = useNavigate();
  if (!others.length && machine.here) return null;
  const known = others.some((item) => item.id === machine.id) || machine.here;
  return <label className="flex min-w-0 items-center gap-2 text-sm">
    <span className="shrink-0 text-xs font-medium text-zinc-500">{label}</span>
    <select aria-label={label} value={machine.id} onChange={(event) => navigate(event.target.value ? `${to}?on=${event.target.value}` : to)}
      className="min-h-11 min-w-0 flex-1 rounded-xl border border-zinc-300 bg-transparent px-3 dark:border-zinc-700 dark:bg-zinc-900">
      <option value="">{HERE_NAME}</option>
      {!known && <option value={machine.id}>{machine.id}</option>}
      {others.map((item) => <option key={item.id} value={item.id}>{item.name}{item.state === "ready" ? "" : `（${stateLabel(item)}）`}</option>)}
    </select>
  </label>;
}
