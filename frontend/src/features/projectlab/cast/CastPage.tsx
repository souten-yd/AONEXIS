import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useCastApi, type BulkAction } from "../../../api/projectCast";
import { useMachine } from "../../../api/machine";
import { MachineNotice, MachineTag } from "../../machines/MachineParts";
import { useMachineView } from "../../machines/machines";
import { useCastSummary } from "./castSummary";
import { useAuth } from "../../../stores";
import { Skeleton } from "../../../components/ui";
import { PersonDetail } from "./CastPerson";
import { CastList } from "./CastList";
import { BulkSheet, LinesButton } from "./CastLinesButton";
import { CastOther, ImportBox, NewPersonBox } from "./CastOther";
import { Breadcrumb, textButtonClass } from "./castParts";
import { cardState, sortPeople, type CastFilter } from "./castState";
import { useToasts } from "../../../stores";

export default function CastPage() {
  const castApi = useCastApi();
  const { project = "", person: personId } = useParams<{ project: string; person?: string }>();
  const navigate = useNavigate();
  const show = useToasts((s) => s.show);
  const queryClient = useQueryClient();
  const can = useAuth((s) => s.can);
  const canRun = can("project_lab.run") && can("workflows.run");
  const [params, setParams] = useSearchParams();
  const filter: CastFilter = params.get("f") === "todo" ? "todo" : params.get("f") === "done" ? "done" : "all";
  const [query, setQuery] = useState("");
  const [bulk, setBulk] = useState<BulkAction | null>(null);
  const [other, setOther] = useState(false);
  const { link } = useMachine();
  const { ready } = useMachineView();
  const summaryQuery = useCastSummary(ready ? project : "");
  const summary = summaryQuery.data;
  // 一覧（人物ごとの詳しい状態）は重い。ふだんの読み直しは軽い要約で行い、要約が変わったときだけ取り直す。
  const overview = useQuery({ queryKey: ["project-cast", project], queryFn: () => castApi.overview(project), enabled: ready && !!project, staleTime: 60_000 });
  const signature = summary ? JSON.stringify([summary.people, summary.review, summary.errors, summary.working, summary.lines]) : "";
  useEffect(() => {
    if (signature) void queryClient.invalidateQueries({ queryKey: ["project-cast", project], exact: true });
  }, [signature, project, queryClient]);
  const data = overview.data;
  const people = useMemo(() => data?.people ?? [], [data]);
  const selected = people.find((p) => p.person.id === personId);
  const search = params.toString() ? `?${params.toString()}` : "";
  const base = `/project-lab/${encodeURIComponent(project)}/cast`;
  const open = (id: string | null) => navigate(id ? `${base}/${encodeURIComponent(id)}${search}` : `${base}${search}`);
  const setFilter = (f: CastFilter) => { const next = new URLSearchParams(params); if (f === "all") next.delete("f"); else next.set("f", f); setParams(next, { replace: true }); };
  const changed = () => { void queryClient.invalidateQueries({ queryKey: ["project-cast", project] }); };
  const projectName = summary?.project_name ?? project;
  const crumbs = [
    { label: "Project Lab", to: link("/project-lab") },
    { label: projectName, to: link(`/project-lab?project=${encodeURIComponent(project)}`) },
    personId ? { label: "声と立ち絵", to: `${base}${search}` } : { label: "声と立ち絵" },
    ...(personId ? [{ label: selected?.person.name ?? personId }] : []),
  ];
  const order = useMemo(() => sortPeople(people), [people]);
  const nextOf = (id: string): string | undefined => {
    const at = order.findIndex((p) => p.person.id === id);
    const after = [...order.slice(at + 1), ...order.slice(0, Math.max(at, 0))];
    return (after.find((p) => cardState(p).needsAction) ?? after[0])?.person.id;
  };
  const noPeople = ready && !overview.isLoading && people.length === 0;

  if (!ready) return <div className="mx-auto max-w-2xl space-y-3 p-3"><Breadcrumb items={crumbs} /><MachineNotice /></div>;
  return (
    <div className="mx-auto flex h-full min-h-0 w-full max-w-7xl flex-col gap-2 p-3">
      <header className={`${selected ? "hidden lg:block" : ""}`}>
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <Breadcrumb items={crumbs} />
            <h1 className="flex items-center gap-2 px-1.5 text-lg font-semibold">声と立ち絵<MachineTag /></h1>
          </div>
          <button type="button" className={`${textButtonClass} shrink-0 border border-zinc-300 dark:border-zinc-700`} onClick={() => setOther(true)} aria-haspopup="dialog">その他</button>
        </div>
      </header>
      {selected && <div className="lg:hidden"><Breadcrumb items={crumbs} /></div>}

      {!noPeople && (
        <div className={`${selected ? "hidden lg:block" : ""} w-full lg:max-w-xl`}>
          <LinesButton project={project} summary={summary} canRun={canRun} onOpen={setBulk} onChanged={changed} />
        </div>
      )}

      <div className="grid min-h-0 flex-1 gap-3 lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)]">
        <div className={`${selected ? "hidden lg:block" : ""} min-h-0 space-y-3 overflow-y-auto`}>
          {overview.isLoading && <Skeleton className="h-24 rounded-2xl" />}
          {overview.error && <p className="text-sm text-red-600">{overview.error instanceof Error ? overview.error.message : "読み込めません"}</p>}
          {noPeople && (
            <div className="space-y-3" data-testid="no-people">
              <p className="text-base font-semibold">まだ人物がいません</p>
              {canRun ? (
                <>
                  <section className="space-y-2"><h2 className="text-sm font-semibold">人物を取り込む</h2><ImportBox project={project} show={show} onDone={changed} /></section>
                  <section className="space-y-2"><h2 className="text-sm font-semibold">新しい人物を作る</h2><NewPersonBox project={project} show={show} onCreated={(id) => { changed(); open(id); }} /></section>
                </>
              ) : <p className="text-sm text-zinc-500">実行の権限がありません。</p>}
            </div>
          )}
          {people.length > 0 && <CastList project={project} people={people} filter={filter} query={query} selected={personId} onFilter={setFilter} onQuery={setQuery} onOpen={open} />}
        </div>
        <div className={`${selected ? "" : "hidden lg:block"} min-h-0 overflow-y-auto`}>
          {selected ? (
            <PersonDetail key={selected.person.id} project={project} view={selected} summary={summary}
              index={order.findIndex((p) => p.person.id === selected.person.id)} total={order.length}
              prevId={order[(order.findIndex((p) => p.person.id === selected.person.id) - 1 + order.length) % order.length]?.person.id}
              nextId={order.length > 1 ? nextOf(selected.person.id) : undefined}
              onOpen={open} onList={() => open(null)} />
          ) : (
            <p className="hidden rounded-2xl border border-dashed border-zinc-300 p-6 text-sm text-zinc-500 lg:block dark:border-zinc-700">左の一覧から人物を選ぶと、今の声が聞けます。</p>
          )}
        </div>
      </div>

      {bulk && (
        <BulkSheet project={project} action={bulk} firstTime={summary?.lines.first_time ?? false} allIds={people.map((p) => p.person.id)}
          onClose={() => setBulk(null)} onStarted={changed} />
      )}
      {other && (
        <CastOther project={project} data={data} summary={summary} canRun={canRun} onClose={() => setOther(false)} onChanged={changed}
          onBulk={(a) => { setOther(false); setBulk(a); }} onCreated={(id) => { setOther(false); open(id); }} />
      )}
    </div>
  );
}
