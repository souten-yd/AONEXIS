/** Models のメイン画面の「ダウンロード中」。走っている・止めているモデルの取得をまとめて出す。
 *
 *  2026-11-28 利用者「ダウンロード中のものはまとめてメインのところに表示できるように。ダウンロード速度、容量の
 *  最大と今の量、ファイルがあるなら何分の何か、が分かるように」。各カードは AcquireJobCard（今の量 / 全体・速度・
 *  残り時間・何個目のファイルか・止める・再開・取り消し）。画面を閉じても取得はサーバーで続く。
 */
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { listModelJobs, type ModelJob } from "../../api/models";
import { AcquireJobCard } from "./RuntimeCatalog";

/** モデルの取得の Job（HF の共通取得・Maya のダウンロードして登録） */
export const DOWNLOAD_KINDS = ["model.hf_download", "model.maya-s.download"];

const active = (job: ModelJob) =>
  DOWNLOAD_KINDS.includes(job.kind)
  && (job.status === "running" || job.status === "queued" || (job.status === "interrupted" && !!job.can_resume));

/** 直近 24 時間に失敗した取得・登録（2026-11-29: Hy4 の「ダウンロードして登録」が登録の段で失敗したのに、
 *  この欄から黙って消え、利用者は失敗に気づけなかった）。閉じたものはこの端末で覚えて出さない。 */
const FAILED_WINDOW_S = 24 * 3600;
const DISMISS_KEY = "cd.model-downloads.dismissed";
const readDismissed = (): string[] => {
  try { return JSON.parse(localStorage.getItem(DISMISS_KEY) || "[]") as string[]; } catch { return []; }
};

const recentFailure = (job: ModelJob, dismissed: string[]) =>
  DOWNLOAD_KINDS.includes(job.kind) && job.status === "failed" && !dismissed.includes(job.id)
  && !!job.finished_at && Date.now() / 1000 - job.finished_at < FAILED_WINDOW_S;

/** 同じ取得かどうかの鍵。再起動のあと続きから再開した Job は題が「hy4-flash-maya-l（再起動のあと続きから）」になり、
 *  最初の「Hy4-Flash · Maya-L」と書き方が違うので、記号・空白・大小を落として比べる（2026-11-29 利用者の画面で同じ失敗が 3 枚出た）。 */
export const downloadKey = (job: ModelJob) =>
  `${job.kind}:${job.title.replace(/（再起動のあと続きから）$/, "").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "")}`;

/** 出す失敗: 同じ取得は最新の 1 件だけ。あとで同じものを取り直した（走っている・終わった）なら出さない。 */
export function failuresToShow(jobs: ModelJob[], dismissed: string[]): ModelJob[] {
  const latest = new Map<string, ModelJob>();
  for (const job of jobs) {
    if (!DOWNLOAD_KINDS.includes(job.kind)) continue;
    const key = downloadKey(job);
    const prev = latest.get(key);
    const at = (j: ModelJob) => j.finished_at ?? Number.MAX_SAFE_INTEGER;    // 走っているものは最新
    if (!prev || at(job) >= at(prev)) latest.set(key, job);
  }
  return [...latest.values()].filter((job) => recentFailure(job, dismissed));
}

export function DownloadsPanel() {
  const qc = useQueryClient();
  const { data } = useQuery({
    queryKey: ["model-downloads"], queryFn: () => listModelJobs("model."),
    refetchInterval: 3000, retry: false,
  });
  const [dismissed, setDismissed] = useState<string[]>(readDismissed);
  const jobs = (data ?? []).filter(active);
  const failed = failuresToShow(data ?? [], dismissed);
  if (!jobs.length && !failed.length) return null;
  const refresh = () => void qc.invalidateQueries({ queryKey: ["model-downloads"] });
  const dismiss = (id: string) => {
    // 同じ取得の古い失敗もまとめて閉じる（あとから出てこないように）
    const target = (data ?? []).find((job) => job.id === id);
    const same = target ? (data ?? []).filter((job) => downloadKey(job) === downloadKey(target)).map((job) => job.id) : [id];
    const next = [...new Set([...dismissed, ...same])].slice(-100);
    setDismissed(next);
    try { localStorage.setItem(DISMISS_KEY, JSON.stringify(next)); } catch { /* 覚えられなくても閉じる */ }
  };
  return (
    <>
    {failed.map((job) => (
      <section key={job.id} role="alert" data-model-download-failed={job.id}
        className="mb-3 rounded-2xl border border-red-200 bg-red-50 p-3 text-sm dark:border-red-900 dark:bg-red-950/30">
        <div className="flex items-start justify-between gap-2">
          <p className="min-w-0 font-semibold text-red-800 dark:text-red-200">{job.title.replace(/（再起動のあと続きから）$/, "")} は失敗しました</p>
          <button type="button" onClick={() => dismiss(job.id)} aria-label="この知らせを閉じる"
            className="shrink-0 text-xs font-semibold text-red-700 underline dark:text-red-300">閉じる</button>
        </div>
        <p className="mt-1 break-words text-xs text-red-700 dark:text-red-300">{job.error.replace(/^\w+Error: /, "") || "理由が記録されていません"}</p>
        <p className="mt-1 text-xs text-zinc-600 dark:text-zinc-400">取れたファイルは残っています。直したら、もう一度押すと続きから進みます。</p>
      </section>
    ))}
    {jobs.length > 0 && <section className="mb-3 space-y-2 rounded-2xl border border-accent-200 bg-accent-50/40 p-3 dark:border-accent-900 dark:bg-accent-950/20"
      aria-label="ダウンロード中" data-model-downloads>
      <p className="flex items-center gap-2 text-sm font-semibold">
        <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-accent-500" aria-hidden />
        ダウンロード中 <span className="text-xs font-normal text-zinc-500">{jobs.length} 件</span>
      </p>
      {jobs.map((job) => (
        <AcquireJobCard key={job.id} jobId={job.id} title={job.title} restored
          onFinished={refresh} onResumed={refresh} onDismiss={refresh} />
      ))}
    </section>}
    </>
  );
}
