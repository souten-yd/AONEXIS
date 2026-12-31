import { useMemo } from "react";
import { useCastApi, type CastPersonView } from "../../../api/projectCast";
import { PlayButton, Pill } from "./castParts";
import { SEARCH_THRESHOLD, cardState, counts, filterPeople, type CastFilter } from "./castState";
import { inputClass } from "./castParts";

const FILTERS: { key: CastFilter; label: string }[] = [{ key: "all", label: "全員" }, { key: "todo", label: "対応が要る" }, { key: "done", label: "完了" }];

/** 絞り込み 3 つ + 名前で探す（20 人を超えるときだけ）+ 人物のカード。 */
export function CastList({ project, people, filter, query, selected, onFilter, onQuery, onOpen }: {
  project: string; people: CastPersonView[]; filter: CastFilter; query: string; selected: string | undefined;
  onFilter: (f: CastFilter) => void; onQuery: (q: string) => void; onOpen: (id: string) => void;
}) {
  const n = useMemo(() => counts(people), [people]);
  const visible = useMemo(() => filterPeople(people, filter, query), [people, filter, query]);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="絞り込み">
        {FILTERS.map((f) => (
          <button key={f.key} type="button" role="tab" aria-selected={filter === f.key} onClick={() => onFilter(f.key)}
            className={`inline-flex min-h-11 items-center gap-1 rounded-xl border px-3 text-sm ${filter === f.key ? "border-accent-600 bg-accent-50 font-semibold dark:bg-accent-500/10" : "border-zinc-300 dark:border-zinc-700"}`}>
            {f.label} <span className="tabular-nums">{n[f.key]}</span>
            {f.key === "todo" && n.todo > 0 && <span aria-hidden className="h-2 w-2 rounded-full bg-orange-500 shadow-[0_0_6px_rgba(251,146,60,0.9)]" />}
          </button>
        ))}
      </div>
      {people.length > SEARCH_THRESHOLD && (
        <input type="search" className={inputClass} value={query} onChange={(e) => onQuery(e.target.value)} placeholder="名前で探す" aria-label="名前で探す" />
      )}
      {visible.length === 0 && <p className="rounded-2xl border border-dashed border-zinc-300 p-4 text-sm text-zinc-500 dark:border-zinc-700">該当する人物はいません。</p>}
      <ul className="space-y-2" aria-label="人物">
        {visible.map((p) => <PersonCard key={p.person.id} project={project} view={p} selected={p.person.id === selected} onOpen={() => onOpen(p.person.id)} />)}
      </ul>
    </div>
  );
}

export function PersonCard({ project, view, selected, onOpen }: { project: string; view: CastPersonView; selected: boolean; onOpen: () => void }) {
  const castApi = useCastApi();
  const p = view.person;
  const st = cardState(view);
  const sample = view.current.voice?.sample || view.preset?.sample || view.display_voice;
  const border = st.glow ? "border-orange-400 shadow-[0_0_0_2px_rgba(251,146,60,0.35)]" : "border-zinc-200 dark:border-zinc-800";
  return (
    <li data-testid="person-card" data-row={st.row} className={`flex items-center gap-1 rounded-2xl border p-2 ${border} ${selected ? "bg-zinc-50 dark:bg-zinc-800/40" : ""}`}>
      <button type="button" onClick={onOpen} className="flex min-h-[56px] min-w-0 flex-1 items-center gap-3 text-left" aria-label={`${p.name} を開く`}>
        {view.display_image
          ? <img src={castApi.fileUrl(project, view.display_image, view.current.image?.at)} alt="" loading="lazy" className="h-14 w-14 shrink-0 rounded-xl bg-zinc-100 object-cover dark:bg-zinc-800" />
          : <span className="grid h-14 w-14 shrink-0 place-items-center rounded-xl bg-zinc-100 text-[11px] text-zinc-400 dark:bg-zinc-800">絵なし</span>}
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-semibold">{p.name}</span>
          <span className="block truncate text-xs text-zinc-500">{[p.group, p.role].filter(Boolean).join(" · ") || p.id}</span>
          <span className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5">
            <Pill tone={st.tone}>{st.label}</Pill>
            {st.next && <span className="truncate text-[11px] text-zinc-500" data-testid="card-next">{st.next}</span>}
            {st.extra.map((x) => <span key={x} className="text-[11px] text-zinc-500">· {x}</span>)}
          </span>
        </span>
      </button>
      {sample && <PlayButton src={castApi.fileUrl(project, sample, view.current.voice?.at)} label={`${p.name} の今の声を聞く`} />}
    </li>
  );
}
