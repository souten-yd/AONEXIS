import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useCastApi, type CastPersonView, type LineRow } from "../../../api/projectCast";
import { ErrorLine, More, PlayButton, inputClass, secondaryButtonClass } from "./castParts";

/** 聞こえた文の、誤読の所（「正→聞」の正の部分）を太字にする。 */
function Heard({ row }: { row: LineRow }) {
  const wrong = (row.misread ?? []).map((m) => m.split("→")[1] ?? "").filter(Boolean);
  if (!row.heard) return null;
  const parts = wrong.length ? row.heard.split(new RegExp(`(${wrong.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`)) : [row.heard];
  return (
    <p className="text-xs text-zinc-500" data-testid="line-heard">
      聞こえた: {parts.map((t, i) => (wrong.includes(t) ? <strong key={i} className="text-orange-700 dark:text-orange-300">{t}</strong> : <span key={i}>{t}</span>))}
    </p>
  );
}

function Row({ project, row, busy, onReread, onAccept, onUndo }: {
  project: string; row: LineRow; busy: boolean; onReread?: () => void; onAccept?: () => void; onUndo?: () => void;
}) {
  const castApi = useCastApi();
  return (
    <li className="flex items-start gap-2" data-testid="line-row">
      {row.file ? <PlayButton src={castApi.fileUrl(project, row.file)} label="この行を聞く" /> : <span className="h-11 w-11 shrink-0" />}
      <div className="min-w-0 flex-1 space-y-1 pt-1">
        <p className="text-sm text-zinc-800 dark:text-zinc-100">{row.text}</p>
        {row.status === "review" && <p className="text-xs text-amber-700 dark:text-amber-300">{row.reason ?? "要確認"}</p>}
        {row.status !== "skipped" && <Heard row={row} />}
        {row.status === "skipped" && <p className="text-xs text-zinc-500">{row.reason}</p>}
        {row.accepted && (
          <p className="flex flex-wrap items-center gap-2 text-xs text-emerald-700 dark:text-emerald-300" data-testid="line-accepted">
            <span className="rounded-full bg-emerald-50 px-2 py-0.5 dark:bg-emerald-500/10">人が OK</span>
            {onUndo && <button type="button" className="min-h-11 rounded-xl px-3 text-xs text-zinc-600 underline dark:text-zinc-300" disabled={busy} onClick={onUndo}>取り消す</button>}
          </p>
        )}
        {(onAccept || onReread) && (
          <div className="flex flex-wrap gap-2">
            {onAccept && <button type="button" className={secondaryButtonClass} disabled={busy} data-testid="line-accept" onClick={onAccept}>これでよい</button>}
            {onReread && <button type="button" className={secondaryButtonClass} disabled={busy} onClick={onReread}>読み直す</button>}
          </div>
        )}
      </div>
    </li>
  );
}

/** 台詞の節（畳む節の中身）。要確認を 1 行ずつ聞いて読み直す。全部の台詞を作り直す操作は「全部の台詞」の一番下。 */
export function LinesBody({ project, view, busy, run }: {
  project: string; view: CastPersonView; busy: boolean; run: (fn: () => Promise<unknown>) => void;
}) {
  const castApi = useCastApi();
  const id = view.person.id;
  const summary = view.lines_summary;
  const [readings, setReadings] = useState("");
  const names = readings.split(/[,、\s]+/).filter(Boolean);
  const key = [summary?.at, summary?.job?.state, summary?.progress?.done].join("|");
  const report = useQuery({
    queryKey: ["project-cast-lines", project, id, key],
    queryFn: () => castApi.lines(project, id),
    enabled: !!summary && summary.total > 0,
  });
  const rows = report.data?.report?.rows ?? [];
  const review = rows.filter((r) => r.status === "review");
  const skipped = rows.filter((r) => r.status === "skipped");
  // 聞いて決める行: 要確認・音のある読み飛ばし・人が OK にした行（取り消せるよう残す）
  const decide = rows.filter((r) => r.status === "review" || r.accepted || (r.status === "skipped" && r.file));
  const job = summary?.job;
  const progress = summary?.progress;
  const stale = Boolean(view.lines_stale);
  return (
    <div className="space-y-3">
      {stale && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-500/10 dark:text-amber-200" data-testid="lines-stale">
          <span className="min-w-0 flex-1">台詞は前の声のままです。</span>
          {!job && <button type="button" className={secondaryButtonClass} disabled={busy} onClick={() => run(() => castApi.linesRebuild(project, id))}>この人の台詞だけ今すぐ作る</button>}
        </div>
      )}
      {job && (
        <div className="flex items-center justify-between gap-2 rounded-xl bg-indigo-50 px-3 py-2 text-sm text-indigo-700 dark:bg-indigo-500/10 dark:text-indigo-300" role="status">
          <span>{job.state === "running" ? "台詞を作っています" : "順番待ち"}{progress && progress.total > 0 ? ` ${progress.done}/${progress.total}` : ""}</span>
          <button type="button" className="min-h-11 rounded-xl px-3 text-sm font-medium" disabled={busy} onClick={() => run(() => castApi.linesCancel(project, id))}>止める</button>
        </div>
      )}
      <ErrorLine error={summary?.error} busy={busy} onRetry={() => run(() => castApi.retry(project, id, "lines"))} />
      {summary && summary.total > 0 && !summary.complete && !job && <p className="text-xs text-amber-700 dark:text-amber-300">途中で止まっています（読んだ分は残っています）。</p>}
      {decide.length > 0 && (
        <ul className="space-y-3" aria-label="要確認の台詞">
          {decide.map((r) => (
            <Row key={r.id} project={project} row={r} busy={busy || !!job}
              onAccept={!r.accepted && r.file ? () => run(() => castApi.linesAccept(project, id, r.stem)) : undefined}
              onUndo={r.accepted ? () => run(() => castApi.linesAcceptUndo(project, id, r.stem)) : undefined}
              onReread={r.accepted ? undefined : () => run(() => castApi.linesRebuild(project, id, { only: [r.id], readings: names }))} />
          ))}
        </ul>
      )}
      {review.length === 0 && summary && summary.total > 0 && <p className="text-xs text-zinc-500">要確認の台詞はありません。</p>}
      {(decide.length > 0 || rows.length > 0) && (
        <More summary="読みの辞書を足す">
          <label className="block text-xs text-zinc-500">読みの辞書（足して読み直すとき。複数は , で区切る）
            <input className={inputClass} value={readings} onChange={(e) => setReadings(e.target.value)} placeholder="例: names-ja" />
          </label>
        </More>
      )}
      {rows.length > 0 && (
        <More summary={`全部の台詞（${rows.length}）`}>
          <ul className="space-y-3">
            {rows.filter((r) => !decide.includes(r)).slice(0, 200).map((r) => <Row key={r.id} project={project} row={r} busy />)}
          </ul>
          {skipped.length > 0 && <p className="text-xs text-zinc-500">外した行 {skipped.length}（独白・鳴き声は読ませません）</p>}
          {!job && <button type="button" className={secondaryButtonClass} disabled={busy} onClick={() => run(() => castApi.linesRebuild(project, id))}>この人の全台詞を作り直す</button>}
        </More>
      )}
    </div>
  );
}
