/** ルートマップの Mac の見方: 分類（同じ・置き換え・作業中・無い・Mac だけ）と、証拠（動かした・試験・読んだだけ・通らない）。
 * 正本は backend/app/route_map_macos.py と、確かめる道具が書いた証拠の記録。ここは読むだけ。
 * 根拠: 2026-12-23 利用者「MAC 用のルートマップも作って適切な動作を評価確認して」。 */
import { macBroken, macWeak, type MacLine, type RouteMapData } from "./model";

const pill = "inline-flex shrink-0 items-center rounded-full px-2 py-0.5 text-[11px] font-medium";
const LEVEL_STYLE: Record<string, string> = {
  ran: "bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300",
  tested: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200",
  read: "border border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-300",
  failed: "bg-red-50 font-semibold text-red-700 dark:bg-red-500/15 dark:text-red-300",
};
const LEVEL_BAR: Record<string, string> = { ran: "bg-emerald-500", tested: "bg-zinc-500", read: "bg-zinc-300 dark:bg-zinc-600", failed: "bg-red-500" };
const WEAK = "bg-amber-50 text-amber-800 dark:bg-amber-500/10 dark:text-amber-300";
const label = (list: { id: string; label: string }[] | undefined, id: string) => list?.find((x) => x.id === id)?.label ?? id;

/** 行の印。「同じ」は印を出さない（多いので、違うものだけを目立たせる）。 */
export function MacBadges({ data, id }: { data: RouteMapData; id: string }) {
  const line = data.mac?.[id];
  if (!line) return null;
  return (
    <span data-mac-row={line.kind} className="mt-1 flex flex-wrap gap-1">
      {line.kind !== "same" && <span className={`${pill} bg-accent-50 text-accent-700 dark:bg-accent-600/15 dark:text-accent-300`}>{label(data.macos?.kinds, line.kind)}</span>}
      {line.kind !== "absent" && <span className={`${pill} ${LEVEL_STYLE[line.evidence.level] ?? ""}`}>{label(data.macos?.levels, line.evidence.level)}</span>}
      {macWeak(line) && <span className={`${pill} ${WEAK}`}>守りが弱い</span>}
      {line.evidence.level !== "failed" && macBroken(line) && <span className={`${pill} ${WEAK}`}>一部が動かない</span>}
    </span>
  );
}

export function MacDetail({ data, id }: { data: RouteMapData; id: string }) {
  const line: MacLine | undefined = data.mac?.[id];
  if (!line) return null;
  const { evidence } = line;
  const holes = evidence.guards.filter((g) => !g.ok);
  return (
    <section data-testid="route-mac" aria-label="Mac での形" className="space-y-2 rounded-xl border border-zinc-300 bg-zinc-50 p-2.5 leading-relaxed dark:border-zinc-700 dark:bg-zinc-800/60">
      <p className="font-semibold text-zinc-800 dark:text-zinc-100">Mac では: {label(data.macos?.kinds, line.kind)}</p>
      {line.how && <p className="break-words">{line.how}</p>}
      {line.screen_note && <p className="break-words text-zinc-600 dark:text-zinc-300">画面: {line.screen_note}</p>}
      {line.kind !== "absent" && (
        <div>
          <p className="flex flex-wrap items-center gap-1.5"><span className={`${pill} ${LEVEL_STYLE[evidence.level] ?? ""}`}>{label(data.macos?.levels, evidence.level)}</span>{evidence.date && <span className="tabular-nums text-zinc-500">{evidence.date}</span>}</p>
          {evidence.how && <p className="mt-1 break-words text-zinc-600 dark:text-zinc-300">{evidence.how}</p>}
        </div>
      )}
      {macWeak(line) && (
        <div role="note" className={`rounded-lg p-2 ${WEAK}`}>
          <p className="font-semibold">守り: {label(data.macos?.guard_states, line.guard)}</p>
          {line.guard_note && <p className="break-words">{line.guard_note}</p>}
          {holes.map((g) => <p key={g.how} className="break-words">確かめた結果: {g.how}</p>)}
        </div>
      )}
      {line.kind !== "absent" && evidence.problems.length > 0 && (
        <div><p className="font-semibold">動かない所</p><ul className="list-disc space-y-0.5 pl-4">{evidence.problems.map((p) => <li key={p} className="break-words">{p}</li>)}</ul></div>
      )}
      {line.owner.length > 0 && <ul className="space-y-0.5">{line.owner.map((p) => <li key={p}><code className="break-all text-[11px]">{p}</code></li>)}</ul>}
    </section>
  );
}

/** 俯瞰の上に出す Mac の要約。数を押すと、その線だけを見る。 */
export function MacSummary({ data, go, className }: { data: RouteMapData; go: (v: string) => void; className: string }) {
  const lines = Object.values(data.mac ?? {});
  const live = lines.filter((l) => l.kind !== "absent");
  const weak = live.filter(macWeak).length;
  const broken = live.filter(macBroken).length;
  const item = "flex min-h-11 w-full items-center gap-2 rounded-xl px-2 text-left text-xs hover:bg-zinc-100 dark:hover:bg-zinc-800";
  const levels = (data.macos?.levels ?? []).map((l) => ({ ...l, count: live.filter((x) => x.evidence.level === l.id).length }));
  return (
    <section data-testid="mac-summary" aria-label="Mac での動き" className={`${className} space-y-3 p-4`}>
      <h2 className="text-sm font-semibold">Mac での動き</h2>
      <div aria-hidden className="flex h-3 w-full gap-px overflow-hidden rounded-full">
        {levels.filter((l) => l.count).map((l) => <span key={l.id} style={{ flexGrow: l.count }} className={`min-w-1 basis-0 ${LEVEL_BAR[l.id] ?? ""}`} />)}
      </div>
      <ul aria-label="確かめ方" className="grid grid-cols-2 gap-x-2 sm:grid-cols-4">
        {levels.map((l) => (
          <li key={l.id}><button type="button" onClick={() => go(`mac:level.${l.id}`)} className={item}>
            <span aria-hidden className={`h-2.5 w-2.5 shrink-0 rounded-full ${LEVEL_BAR[l.id] ?? ""}`} /><span className="min-w-0 flex-1 break-words">{l.label}</span><span className="tabular-nums text-zinc-500">{l.count}</span>
          </button></li>
        ))}
      </ul>
      <ul aria-label="分類" className="flex flex-wrap gap-2">
        {(data.macos?.kinds ?? []).map((k) => (
          <li key={k.id}><button type="button" onClick={() => go(`mac:kind.${k.id}`)} className="inline-flex min-h-11 items-center gap-1.5 rounded-xl border border-zinc-300 px-3 text-xs font-medium hover:border-zinc-400 dark:border-zinc-700 dark:hover:border-zinc-500">
            {k.label}<span className="tabular-nums text-zinc-500">{lines.filter((l) => l.kind === k.id).length}</span>
          </button></li>
        ))}
      </ul>
      {(weak > 0 || broken > 0) && (
        <div className="flex flex-wrap gap-2">
          {weak > 0 && <button type="button" data-testid="mac-weak" onClick={() => go("mac:weak")} className={`inline-flex min-h-11 items-center gap-2 rounded-xl px-3 text-sm font-semibold ${WEAK}`}>守りが弱い線 {weak} 本<span aria-hidden>→</span></button>}
          {broken > 0 && <button type="button" data-testid="mac-broken" onClick={() => go("mac:broken")} className={`inline-flex min-h-11 items-center gap-2 rounded-xl px-3 text-sm font-semibold ${WEAK}`}>動かない所がある線 {broken} 本<span aria-hidden>→</span></button>}
        </div>
      )}
    </section>
  );
}
