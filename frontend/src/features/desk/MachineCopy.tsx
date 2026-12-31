/** 機械の間でファイルとフォルダを写す（Files の行のメニューと、Project Lab の情報の面から）。写すのは Job なので、画面を閉じても続く（backend/app/addons/desk_copy.py）。 */
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { HERE as HOME, machineOf } from "../../api/machine";
import { clientOf, shellClient } from "../../api/queryClient";
import { FilePicker } from "../../components/FilePicker";
import type { MenuItem } from "../../components/ui";
import { formatBytes } from "../../lib/format";
import { useToasts } from "../../stores";
import { copyId, HERE, useOtherMachines, useProjectRoot, type Place } from "./machines";
import { MachinePicker } from "./MachinePicker";

interface Source { path: string; name: string }
interface Transfer {
  id: string; title: string; status: string; error: string; finished_at: number | null;
  progress?: { status?: string; completed?: number; total?: number };
  result?: { path: string; machine?: string; skipped?: { path: string; why: string }[]; skipped_count?: number; rebuilt?: string[] } | null;
}

const key = ["machine-copies"];
const running = (item: Transfer) => item.status === "queued" || item.status === "running";
const SHOW_S = 600;                         // 終わった物を出しておく秒数
const closed = new Set<string>();           // 閉じた結果
/** 出さない行: 自分で止めた物と、再起動のあと別の行で続いている物。 */
const gone = (item: Transfer) => item.status === "canceled" || (item.status === "interrupted" && item.error.includes("続きから再開しました"));

/** 写し始める入口。on は、写す元の物がある機械（手元は空）。使える相手がいなければ label は空で、items も空。
 *  project なら、入れ先を相手のプロジェクトの置き場から始める（写した物が、そのままその機械のプロジェクトになる）。作り直せる部品は、初めは除く。 */
export function useMachineCopy(on = "", project = false) {
  const machine = copyId(on);
  const show = useToasts((s) => s.show);
  const others = useOtherMachines();
  const [from, setFrom] = useState<Source | null>(null);
  const [whole, setWhole] = useState(false);
  const open = (source: Source) => { setWhole(false); setFrom(source); };
  const start = useMutation({
    mutationFn: ({ source, to }: { source: Source; to: Place }) => api("/at/transfers", { method: "POST", json: { from: { machine, path: source.path }, to, ...(project && !whole && { skip_rebuilt: true }) } }),
    onSuccess: (_, { source }) => { show(`「${source.name}」を写し始めました`); void shellClient.invalidateQueries({ queryKey: key }); },
    onError: (error) => show(error instanceof Error ? error.message : "写せませんでした", "error"),
  });
  const pick = (to: Place) => { if (from) start.mutate({ source: from, to }); setFrom(null); };
  const root = useProjectRoot("", project && !!from && machine !== HERE);
  const label = others.length === 0 ? "" : machine !== HERE ? "この機械へ写す" : others.length === 1 ? `${others[0].name} へ写す` : "ほかの機械へ写す";
  const parts = project && (
    <label className="flex min-h-11 cursor-pointer items-center gap-3 text-sm">
      <input type="checkbox" checked={whole} onChange={(event) => setWhole(event.target.checked)} className="h-5 w-5 shrink-0 accent-accent-600" />
      作り直せる部品（node_modules・.venv など）も写す
    </label>
  );
  return {
    label, open,
    items: (entry: Source): MenuItem[] => (label ? [{ label, onSelect: () => open(entry) }] : []),
    sheet: from && (machine === HERE
      ? <MachinePicker mode="dir" project={project} title={(to) => `「${from.name}」を ${to.name} へ写す`} confirmLabel="このフォルダへ写す" top={parts} onPick={pick} onClose={() => setFrom(null)} />
      : root !== undefined && <FilePicker mode="dir" machine={HOME} initialPath={root || undefined} title={`「${from.name}」をこの機械へ写す`} confirmLabel="このフォルダへ写す" top={parts} onSelect={(path) => pick({ machine: HERE, path })} onClose={() => setFrom(null)} />),
  };
}

/** 届いた物を開く道。プロジェクトの置き場に入った物は Project Lab、ほかは Files。 */
function OpenCopied({ path, machine, project }: { path: string; machine: string; project: boolean }) {
  const on = machine === HERE ? "" : machine;
  const cut = path.lastIndexOf("/");
  const root = useProjectRoot(on, project);
  if (root === undefined) return null;
  const lab = project && !!root && root === path.slice(0, cut);
  return <Link to={machineOf(on).link(lab ? `/project-lab?project=${encodeURIComponent(path.slice(cut + 1))}` : `/files?path=${encodeURIComponent(path.slice(0, cut) || "/")}`)}
    className="inline-flex min-h-11 shrink-0 items-center rounded-lg px-2 font-medium text-accent-700 hover:bg-zinc-100 dark:text-accent-400 dark:hover:bg-zinc-800">開く</Link>;
}

/** 動いている写しの進みと、最近の結果。only を渡すと、その名前の物だけ。届いたら onDone（一覧の読み直し）。 */
export function MachineCopies({ only, onDone }: { only?: string; onDone?: () => void }) {
  const show = useToasts((s) => s.show);
  const machines = useOtherMachines();
  const [, redraw] = useState(0);
  const { data = [] } = useQuery({
    queryKey: key, queryFn: () => api<Transfer[]>("/jobs?kind=files.machine_copy&limit=10"), enabled: machines.length > 0,
    refetchInterval: (query) => (query.state.data?.some(running) ? 1000 : false),
  }, shellClient);
  const cancel = useMutation({
    mutationFn: (id: string) => api(`/jobs/${id}/cancel`, { method: "POST" }),
    onError: (error) => show(error instanceof Error ? error.message : "中止できませんでした", "error"),
    onSettled: () => shellClient.invalidateQueries({ queryKey: key }),
  });
  const told = useRef(new Set<string>());        // 届いた物ごとに 1 回だけ知らせる
  useEffect(() => {
    const fresh = data.filter((item) => item.status === "succeeded" && !told.current.has(item.id));
    fresh.forEach((item) => told.current.add(item.id));
    // 届いた先の一覧を読み直す（「開く」で、写した物がすぐ並ぶ）
    for (const on of new Set(fresh.flatMap((item) => item.result?.machine ?? []))) {
      for (const name of ["files", "project-lab", "opencode-projects"]) void clientOf(on === HERE ? "" : on).invalidateQueries({ queryKey: [name] });
    }
    if (fresh.length > 0) onDone?.();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  const items = data.filter((item) => (only === undefined || item.title.startsWith(`${only} を`))
    && (running(item) || (!gone(item) && !closed.has(item.id) && Date.now() / 1000 - (item.finished_at ?? 0) < SHOW_S)));
  if (items.length === 0) return null;
  return (
    <ul aria-label="機械の間の写し" className="my-2 max-h-[45dvh] shrink-0 divide-y divide-zinc-100 overflow-y-auto rounded-xl border border-zinc-200 bg-white text-xs dark:divide-zinc-800 dark:border-zinc-800 dark:bg-zinc-900">
      {items.map((item) => {
        const { completed = 0, total = 0, status = "" } = item.progress ?? {};
        const percent = total ? Math.min(100, Math.round((completed / total) * 100)) : null;
        const left = item.result?.skipped_count ?? 0;
        return (
          <li key={item.id} data-status={item.status} className="flex items-start gap-2 px-3 py-1">
            <div className="min-w-0 flex-1 py-2" role={running(item) ? undefined : "status"}>
              <p className="truncate text-sm">{item.title}</p>
              {running(item) ? <>
                <p className="num mt-0.5 text-zinc-500 dark:text-zinc-400">{item.status === "queued" ? "順番を待っています（同時に 2 件まで）" : status || "つないでいます"}{total ? ` ${formatBytes(completed)} / ${formatBytes(total)}` : ""}</p>
                {percent !== null && (
                  <div role="progressbar" aria-label="写した量" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100} className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
                    <div className="h-full bg-accent-500 transition-[width]" style={{ width: `${percent}%` }} />
                  </div>
                )}
              </> : item.status === "succeeded" ? <>
                <p className="mt-0.5 break-all text-zinc-500 dark:text-zinc-400">写しました: {item.result?.path}</p>
                {(item.result?.rebuilt?.length ?? 0) > 0 && <p className="mt-0.5 break-all text-zinc-500 dark:text-zinc-400">{item.result?.rebuilt?.join("・")} は入れていません。写した先で作り直せます</p>}
                {left > 0 && (
                  <details className="mt-0.5 text-amber-700 dark:text-amber-300">
                    <summary className="cursor-pointer py-1">写さなかった物が {left.toLocaleString()} 個あります</summary>
                    <ul className="space-y-0.5 pb-1">
                      {item.result?.skipped?.map((row) => <li key={row.path} className="break-all">{row.path}（{row.why}）</li>)}
                      {left > (item.result?.skipped?.length ?? 0) && <li>ほか {(left - (item.result?.skipped?.length ?? 0)).toLocaleString()} 個</li>}
                    </ul>
                  </details>
                )}
              </> : <p className="mt-0.5 break-words text-red-600 dark:text-red-400">{item.error.replace(/^\w+: /, "") || "写せませんでした"}</p>}
            </div>
            {item.status === "succeeded" && item.result?.machine && <OpenCopied path={item.result.path} machine={item.result.machine} project={only !== undefined} />}
            {running(item)
              ? <button type="button" onClick={() => cancel.mutate(item.id)} disabled={cancel.isPending} className="min-h-11 shrink-0 rounded-lg px-2 text-zinc-600 hover:bg-zinc-100 disabled:opacity-40 dark:text-zinc-300 dark:hover:bg-zinc-800">中止</button>
              : <button type="button" onClick={() => { closed.add(item.id); redraw((n) => n + 1); }} className="min-h-11 shrink-0 rounded-lg px-2 text-zinc-500 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-800">閉じる</button>}
          </li>
        );
      })}
    </ul>
  );
}
