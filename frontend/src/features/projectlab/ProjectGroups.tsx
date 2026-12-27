/** Project Lab のプロジェクトの一覧。ほかの機械が使えるときは、機械ごとに見出しを付けて並べる（手元だけなら、今までの一覧のまま）。 */
import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { machineOf, useMachine } from "../../api/machine";
import { projectLabOn, type ProjectLabSummary } from "../../api/projectLab";
import { Skeleton } from "../../components/ui";
import { stateLabel, WakeButton } from "../machines/MachineParts";
import { HERE_NAME, useMachines, useOnMachines } from "../machines/machines";
import { recall, remember } from "../machines/seen";

const CREATED_BY_LABELS: Record<string, string> = { nexarch: "Nexarch", team: "チーム", chat: "AI アシスタント" };

/** どこから作られた作業場所かの小さな印 */
export function CreatedByBadge({ createdBy }: { createdBy: string }) {
  return (
    <span data-testid="created-by" className="inline-block shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-medium text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400">
      {CREATED_BY_LABELS[createdBy] ?? createdBy}
    </span>
  );
}

function ProjectRow({ project, selected, onSelect }: { project: ProjectLabSummary; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={selected}
      className={`mb-1 flex min-h-12 w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ${
        selected ? "bg-accent-50 text-accent-900 dark:bg-accent-500/15 dark:text-accent-200" : "hover:bg-zinc-100 dark:hover:bg-zinc-800"
      }`}
    >
      <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-lg text-xs font-bold ${selected ? "bg-accent-600 text-white" : "bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400"}`}>
        {project.name.slice(0, 1).toUpperCase()}
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="truncate text-sm font-medium">{project.name}</span>
          {project.createdBy && <CreatedByBadge createdBy={project.createdBy} />}
        </span>
        <span className="num block truncate text-[11px] text-zinc-400">
          {project.artifactCount} files
          {project.git ? ` · ${project.git.branch}${project.git.dirty ? " *" : ""}` : ""}
          {project.technologies.length ? ` · ${project.technologies.slice(0, 3).join(" ")}` : ""}
        </span>
      </span>
    </button>
  );
}

const heading = "px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wider text-zinc-400";
const machineHeading = "flex min-h-7 items-center gap-2 px-2.5 pt-1.5 text-xs font-semibold text-zinc-600 dark:text-zinc-300";

export function ProjectGroups({ projects, loading, selected, empty, onSelect, onLeave }: {
  /** 今の機械のプロジェクト。 */
  projects: ProjectLabSummary[]; loading: boolean; selected: string | null; empty?: string;
  onSelect: (id: string) => void;
  /** 別の機械のプロジェクトを開いた（面を閉じる）。 */
  onLeave?: () => void;
}) {
  const machine = useMachine();
  const navigate = useNavigate();
  const { others } = useMachines();
  const ids = others.length ? ["", ...others.map((item) => item.id)] : [];
  const lists = useOnMachines(ids, (m) => ({
    queryKey: ["project-lab"], queryFn: () => projectLabOn(m).list(), retry: m.here ? 1 : false,
    enabled: m.here || others.some((item) => item.id === m.id && item.state === "ready"),
  }));
  useEffect(() => lists.forEach(({ id, result }) => remember(id, "projects", result.data, (list) => list.map((item) => ({ id: item.id, name: item.name })))));

  if (!others.length) return <>
    <p className={heading}>プロジェクト</p>
    {loading && <Skeleton className="mx-2 h-14 rounded-xl" />}
    {projects.map((project) => <ProjectRow key={project.id} project={project} selected={project.id === selected} onSelect={() => onSelect(project.id)} />)}
    {empty && !loading && projects.length === 0 && <p className="px-2.5 py-4 text-xs leading-relaxed text-zinc-500">{empty}</p>}
  </>;

  const open = (id: string, project: string) => {
    if (id === machine.id) return onSelect(project);
    onLeave?.();
    navigate(machineOf(id).link(`/project-lab?project=${encodeURIComponent(project)}`));
  };
  return <>{lists.map(({ id, result }) => {
    const view = others.find((item) => item.id === id);
    const away = !!view && view.state !== "ready";
    const seen = away ? recall(id, "projects")?.rows ?? [] : [];
    const name = view?.name ?? HERE_NAME;
    return <section key={id} aria-label={`${name} のプロジェクト`} data-machine={id || "here"} className="border-t border-zinc-100 pb-2 first:border-t-0 dark:border-zinc-800">
      <h3 className={machineHeading}><span className="min-w-0 truncate">{name}</span>
        {away && <span className="shrink-0 font-normal text-zinc-500">{stateLabel(view)}</span>}</h3>
      {away && view.state === "asleep" && view.can_wake && <WakeButton id={id} onWake={() => { if (id !== machine.id) { onLeave?.(); navigate(machineOf(id).link("/project-lab")); } }}
        className="mx-2.5 my-1 min-h-11 rounded-xl border border-zinc-300 px-3 text-xs font-medium disabled:opacity-60 dark:border-zinc-700" />}
      {seen.map((row) => <button key={row.id} type="button" onClick={() => open(id, row.id)}
        className="mb-1 flex min-h-11 w-full items-center rounded-xl px-2.5 text-left text-sm opacity-50 hover:bg-zinc-100 dark:hover:bg-zinc-800"><span className="truncate">{row.name}</span></button>)}
      {!away && result.isLoading && <Skeleton className="mx-2 h-14 rounded-xl" />}
      {!away && result.isError && <p className="px-2.5 py-2 text-xs text-red-600 dark:text-red-400">{result.error instanceof Error ? result.error.message : "読み込めません"}</p>}
      {!away && result.data?.map((project) => <ProjectRow key={project.id} project={project} selected={id === machine.id && project.id === selected} onSelect={() => open(id, project.id)} />)}
      {!away && result.data?.length === 0 && <p className="px-2.5 py-2 text-xs text-zinc-500">プロジェクトはありません</p>}
    </section>;
  })}</>;
}
