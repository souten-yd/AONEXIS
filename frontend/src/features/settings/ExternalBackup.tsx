/** 外付けのディスクへの、暗号化した毎日の写し（backend/app/database/backup.py）。
 *
 * 2026-12-28 の決定: 合言葉を決めるまで作らない（初めは切）。合言葉は決めた時に 1 回だけ見せ、忘れたら写しは開けない。
 * 平文の写しは外付けへ出さない。作る・世代・戻す練習はサーバーがする。ここは決める・様子を見る・今すぐ流す、だけ。 */
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { writeClipboard } from "../../lib/clipboard";
import { useToasts } from "../../stores";
import { ConfirmDialog } from "../../components/ui";

interface BackupState {
  enabled: boolean;
  drive: string;
  problem: string;
  copies: string[];
  running: boolean;
  last: { ok?: boolean; at?: number; good_at?: number; error?: string; bytes?: number; new_bytes?: number; files?: number };
  drill: { ok?: boolean; at?: number; error?: string; databases?: number };
  keep: { daily: number; weekly: number };
  phrase?: string;
}

const when = (seconds?: number) => seconds
  ? new Date(seconds * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })
  : "";
const size = (bytes?: number) => bytes === undefined ? "" : bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${(bytes / 1e6).toFixed(1)} MB`;
const button = "min-h-11 rounded-xl px-4 text-sm font-medium disabled:opacity-40";

export function ExternalBackup() {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const [phrase, setPhrase] = useState("");
  const [own, setOwn] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmOff, setConfirmOff] = useState(false);
  const { data } = useQuery({
    queryKey: ["system-backups"],
    queryFn: () => api<BackupState>("/system/backups"),
    refetchInterval: (q) => (jobId || q.state.data?.running ? 2000 : 60_000),
  });
  const { data: job } = useQuery({
    queryKey: ["system-backups-job", jobId],
    queryFn: () => api<{ status: string; error?: string; progress?: { status?: string } }>(`/jobs/${jobId}`),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && !["queued", "running"].includes(q.state.data.status) ? false : 1500),
  });
  useEffect(() => {
    if (!jobId || !job || ["queued", "running"].includes(job.status)) return;
    setJobId(null);
    qc.invalidateQueries({ queryKey: ["system-backups"] });
    if (job.status === "succeeded") show("終わりました");
    else show(job.error || "失敗しました", "error");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status]);

  const call = async (path: string, init: RequestInit & { json?: unknown }, done?: (next: BackupState & { job_id?: string }) => void) => {
    setBusy(true);
    try {
      const next = await api<BackupState & { job_id?: string }>(path, init);
      done?.(next);
    } catch (e) {
      show(e instanceof Error ? e.message : "失敗しました", "error");
    } finally {
      setBusy(false);
    }
  };
  const start = () => call("/system/backups/phrase", { method: "POST", json: { phrase: own.trim() || null } }, (next) => {
    const { phrase: made, ...state } = next;
    setPhrase(made ?? "");
    setOwn("");
    qc.setQueryData(["system-backups"], state);
  });
  const run = (what: "run" | "drill") => call(`/system/backups/${what}`, { method: "POST" }, (next) => setJobId(next.job_id ?? null));

  if (!data) return null;
  const working = busy || jobId !== null || data.running;
  return (
    <section data-testid="external-backup" className="rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900">
      <h3 className="text-sm font-semibold">外付けディスクへの毎日のバックアップ</h3>
      <p className="mt-1 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
        データベース・設定・添付・鍵を、暗号化して外付けのディスクへ毎日写します（毎日 {data.keep.daily} 日分と、毎週 {data.keep.weekly} 週分）。
        月に 1 回、戻せるかを自動で確かめます。内蔵のディスクには作りません。
      </p>

      {phrase && (
        <div data-testid="backup-phrase" role="alert" className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm dark:border-amber-700 dark:bg-amber-950">
          <p className="font-medium">合言葉（ここでしか見られません）</p>
          <p className="mt-2 break-all font-mono text-base">{phrase}</p>
          <p className="mt-2 text-xs leading-relaxed">
            紙に書くか、パスワード管理のアプリに入れてください。この機械には残しません。<strong>忘れると、写しは開けません。</strong>
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button onClick={async () => { await writeClipboard(phrase); show("コピーしました"); }} className={`${button} border border-zinc-300 dark:border-zinc-700`}>コピー</button>
            <button onClick={() => setPhrase("")} className={`${button} bg-accent-600 text-white hover:bg-accent-700`}>控えました</button>
          </div>
        </div>
      )}

      {!data.enabled ? (
        <div className="mt-3">
          <p className="text-sm">いまは切です。合言葉を決めると始まります。</p>
          <label className="mt-2 block text-xs text-zinc-500 dark:text-zinc-400">
            自分で決める合言葉（12 字以上。空なら、こちらで作ります）
            <input type="password" autoComplete="new-password" value={own} onChange={(e) => setOwn(e.target.value)}
              className="mt-1 block min-h-11 w-full max-w-md rounded-xl border border-zinc-300 bg-white px-3 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-100" />
          </label>
          {!data.drive && <p className="mt-2 text-xs text-amber-700 dark:text-amber-400">外付けのディスクを選んでいません（設定 › まかせ方 › くわしく › 別の機械 › 受け取った成果物の置き場）。選ぶまで、写しは作りません。</p>}
          <button onClick={start} disabled={working} className={`${button} mt-3 bg-accent-600 text-white hover:bg-accent-700`}>合言葉を決めて始める</button>
        </div>
      ) : (
        <div className="mt-3 text-sm">
          {data.problem && <p data-testid="backup-problem" className="text-amber-700 dark:text-amber-400">{data.problem}</p>}
          <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-zinc-500 dark:text-zinc-400">最後の写し</dt>
            <dd data-testid="backup-last">{data.last.good_at ? `${when(data.last.good_at)}（${size(data.last.bytes)}・新しく書いた分 ${size(data.last.new_bytes)}）` : "まだありません"}
              {data.last.ok === false && <span className="block text-red-600 dark:text-red-400">{when(data.last.at)} に失敗: {data.last.error}</span>}</dd>
            <dt className="text-zinc-500 dark:text-zinc-400">戻す練習</dt>
            <dd data-testid="backup-drill">{data.drill.at ? `${when(data.drill.at)} ${data.drill.ok ? "合格" : `失敗: ${data.drill.error ?? ""}`}` : "まだしていません"}</dd>
            <dt className="text-zinc-500 dark:text-zinc-400">残っている写し</dt>
            <dd>{data.copies.length} 件</dd>
          </dl>
          <div className="mt-3 flex flex-wrap gap-2">
            <button onClick={() => run("run")} disabled={working} className={`${button} bg-accent-600 text-white hover:bg-accent-700`}>
              {jobId ? job?.progress?.status || "動いています…" : "今すぐ作る"}</button>
            <button onClick={() => run("drill")} disabled={working || !data.last.good_at} className={`${button} border border-zinc-300 dark:border-zinc-700`}>戻す練習をする</button>
            <button onClick={() => setConfirmOff(true)} disabled={working} className={`${button} border border-zinc-300 dark:border-zinc-700`}>やめる</button>
          </div>
          <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">戻し方は、説明書（docs/setup-and-operations.md）の「バックアップから戻す」にあります。合言葉が要ります。</p>
        </div>
      )}
      {confirmOff && <ConfirmDialog title="バックアップをやめますか" confirmLabel="やめる"
        message="この機械は鍵を忘れ、新しい写しを作らなくなります。外付けにある写しは残り、合言葉があれば開けます。もう一度始めるときは、新しい合言葉になります。"
        onClose={() => setConfirmOff(false)}
        onConfirm={() => { setConfirmOff(false); void call("/system/backups", { method: "DELETE" }, (next) => qc.setQueryData(["system-backups"], next)); }} />}
    </section>
  );
}
