import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useCastApi, type BulkAction, type CastSummary } from "../../../api/projectCast";
import { BottomSheet } from "../../../components/ui";
import { useToasts } from "../../../stores";
import { AddonNotice, More, bigPrimaryClass, secondaryButtonClass } from "./castParts";
import { bigButton, duration } from "./castState";

const TITLE: Record<BulkAction, string> = {
  todo: "台詞を作り直す", review: "要確認の行だけ読み直す", rebuild: "全員の台詞を作り直す", asr: "今の音を評価し直す",
};
const WHY_HEAD: Record<string, string> = { stale: "声を変えた人", missing: "台詞がまだ無い人", incomplete: "途中で止まった人" };

/** 一覧の大きなボタン 1 本。対象は画面が決める（summary.lines.todo）。押すと確認の 1 枚。 */
export function LinesButton({ project, summary, canRun, onOpen, onChanged }: {
  project: string; summary: CastSummary | undefined; canRun: boolean; onOpen: (action: BulkAction) => void; onChanged: () => void;
}) {
  const castApi = useCastApi();
  const show = useToasts((s) => s.show);
  const [stopping, setStopping] = useState(false);
  const cancel = useMutation({
    mutationFn: () => castApi.bulkCancel(project),
    onSuccess: () => { setStopping(true); onChanged(); },
    onError: (e) => show(e instanceof Error ? e.message : "止められません", "error"),
  });
  const b = bigButton(summary, canRun);
  if (b.kind === "none") return null;
  if (b.kind === "running") {
    return (
      <div className="space-y-1.5 rounded-2xl bg-indigo-50 p-3 text-indigo-800 dark:bg-indigo-500/10 dark:text-indigo-200" role="status" data-testid="lines-running">
        <div className="flex items-center justify-between gap-2">
          <p className="min-w-0 truncate text-sm font-semibold">{b.title}</p>
          <button type="button" disabled={cancel.isPending || stopping} onClick={() => cancel.mutate()} className="min-h-11 shrink-0 rounded-xl px-3 text-sm font-medium hover:bg-indigo-100 dark:hover:bg-indigo-500/20">止める</button>
        </div>
        <p className="truncate text-xs">{stopping ? "止めています（いまの 20 行の後）" : b.detail}</p>
        <div className="h-1.5 overflow-hidden rounded-full bg-indigo-200 dark:bg-indigo-500/30"><div className="h-full bg-indigo-600" style={{ width: `${Math.round(b.fraction * 100)}%` }} /></div>
      </div>
    );
  }
  if (b.kind === "action") {
    return (
      <button type="button" data-testid="lines-button" onClick={() => onOpen(b.action)}
        className="flex min-h-[60px] w-full flex-col items-start justify-center rounded-2xl bg-accent-600 px-4 py-2 text-left text-white hover:bg-accent-700">
        <span className="text-base font-semibold">{b.title}</span>
        <span className="text-xs opacity-90">{b.detail}</span>
      </button>
    );
  }
  if (b.kind === "no_permission") return <p className="rounded-xl bg-zinc-100 px-3 py-2 text-sm text-zinc-500 dark:bg-zinc-800">実行の権限がありません</p>;
  if (b.kind === "no_sonic") return <AddonNotice addon="sonic" state={b.state} />;
  if (b.kind === "no_voice") return <p className="rounded-xl bg-zinc-100 px-3 py-2 text-sm text-zinc-500 dark:bg-zinc-800">声を採用すると、ここからまとめて台詞を作れます</p>;
  return (
    <p className="flex flex-wrap items-center gap-x-3 rounded-xl bg-emerald-50 px-3 py-2 text-sm text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-200" data-testid="lines-ready">
      <span>✓ 台詞は今の声でそろっています</span>
      {b.reviewRows > 0 && <button type="button" onClick={() => onOpen("review")} className="min-h-11 font-semibold underline" data-testid="see-review">要確認 {b.reviewRows} 行を見る</button>}
    </p>
  );
}

/** 確認の 1 枚。人数・行数・時間・名前（理由ごと）を見せ、「作り始める」で 1 回だけ bulk を呼ぶ。 */
export function BulkSheet({ project, action, firstTime, allIds, onClose, onStarted }: {
  project: string; action: BulkAction; firstTime: boolean; allIds: string[]; onClose: () => void; onStarted: () => void;
}) {
  const castApi = useCastApi();
  const show = useToasts((s) => s.show);
  const ids = action === "rebuild" ? allIds : null;
  const plan = useQuery({ queryKey: ["project-cast-plan", project, action], queryFn: () => castApi.bulkPlan(project, action, ids), gcTime: 0, staleTime: 0 });
  const start = useMutation({
    mutationFn: () => castApi.bulkStart(project, action, ids),
    onSuccess: () => { onStarted(); onClose(); },
    onError: (e) => show(e instanceof Error ? e.message : "作り始められません", "error"),
  });
  const data = plan.data;
  const title = action === "todo" ? (firstTime ? "全員の台詞を作る" : TITLE.todo) : TITLE[action];
  const groups: [string, string[]][] = [];
  if (data) {
    if (action === "todo") {
      for (const why of ["stale", "missing", "incomplete"]) {
        const names = data.people.filter((p) => p.why === why).map((p) => `${p.name}\t${p.rows}`);
        if (names.length) groups.push([`${WHY_HEAD[why]}（${names.length}）`, names]);
      }
    } else if (data.people.length) groups.push([`対象（${data.people.length}）`, data.people.map((p) => `${p.name}\t${p.rows}`)]);
  }
  return (
    <BottomSheet title={title} onClose={onClose}>
      <div className="space-y-3 pb-3" data-testid="bulk-sheet">
        {plan.isLoading && <p className="text-sm text-zinc-500">見積もっています…</p>}
        {plan.error && <p className="text-sm text-red-600">{plan.error instanceof Error ? plan.error.message : "見積もれません"}</p>}
        {data && data.people.length === 0 && (
          <>
            <p className="text-base font-semibold">作り直す台詞はありません</p>
            <button type="button" className={secondaryButtonClass} onClick={onClose}>閉じる</button>
          </>
        )}
        {data && data.people.length > 0 && (
          <>
            <p className="text-xl font-bold tabular-nums" data-testid="bulk-numbers">{data.people.length} 人 ・ {data.rows.toLocaleString("ja-JP")} 行 ・ {duration(data.seconds)}</p>
            {groups.map(([head, rows]) => (
              <div key={head}>
                <p className="text-xs font-semibold text-zinc-500">{head}</p>
                <ul className="mt-1 space-y-0.5 text-sm" data-testid="bulk-names">
                  {rows.slice(0, 10).map((r) => { const [n, c] = r.split("\t"); return <li key={r} className="flex justify-between gap-2"><span className="min-w-0 truncate">{n}</span><span className="shrink-0 tabular-nums text-zinc-500">{c} 行</span></li>; })}
                </ul>
                {rows.length > 10 && (
                  <More summary={`ほか ${rows.length - 10} 人`}>
                    <ul className="space-y-0.5 text-sm">{rows.slice(10).map((r) => { const [n, c] = r.split("\t"); return <li key={r} className="flex justify-between gap-2"><span className="min-w-0 truncate">{n}</span><span className="tabular-nums text-zinc-500">{c} 行</span></li>; })}</ul>
                  </More>
                )}
              </div>
            ))}
            {data.excluded.length > 0 && (
              <More summary={`対象にならない ${data.excluded.length} 人`}>
                <ul className="space-y-0.5 text-xs text-zinc-600 dark:text-zinc-300">{data.excluded.map((x) => <li key={x.id}>{x.name}: {x.reason}</li>)}</ul>
              </More>
            )}
            <p className="text-xs leading-relaxed text-zinc-500">
              {action === "rebuild" && <strong className="mb-1 block text-red-600 dark:text-red-400">今の声で合っている台詞も、全部作り直します。</strong>}
              1 人ずつ順に作ります。途中で止めても、作った分は残ります。作っている間、ほかの人の候補作りは順番待ちになります。
            </p>
            <button type="button" data-testid="bulk-start" className={bigPrimaryClass} disabled={start.isPending} onClick={() => start.mutate()}>作り始める</button>
            <button type="button" className="min-h-11 w-full rounded-xl text-sm text-zinc-500" onClick={onClose}>やめる</button>
          </>
        )}
      </div>
    </BottomSheet>
  );
}
