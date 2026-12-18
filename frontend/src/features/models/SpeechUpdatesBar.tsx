/** Models の「TTS / ASR」タブの更新。新しい版の確認・更新と、自動更新の設定。
 *
 * 2026-12-18 利用者「Models にある ASR と TTS の更新機能と自動更新機能を追加して」。判断と更新はサーバー
 * （backend/app/speech/updates.py）。普段は「更新を確認」「自動更新」と、新しい版があるときの「更新」だけを出し、
 * 部品ごとの版・大きさ・元に戻す・前回の結果はエキスパートで開く。 */
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import {
  activateSpeechVersion, checkSpeechUpdates, deleteSpeechVersion, getSpeechUpdates, rollbackSpeechUpdate, runSpeechUpdates, saveSpeechAutoUpdate,
  type SpeechUpdates,
} from "../../api/speech";
import { useExpert } from "../../components/ExpertSwitch";
import { ConfirmDialog } from "../../components/ui";
import { useToasts } from "../../stores";

const mb = (bytes: number) => (bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(2)} GB` : `${Math.max(1, Math.round(bytes / 1024 ** 2))} MB`);
const when = (seconds?: number | null) => seconds
  ? new Date(seconds * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
const btn = "min-h-10 rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";
const quiet = `${btn} border border-zinc-200 text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800`;

export function SpeechUpdatesBar({ canManage }: { canManage: boolean }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const expert = useExpert();
  const [jobId, setJobId] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [time, setTime] = useState("");
  const { data } = useQuery({
    queryKey: ["speech-updates"], queryFn: getSpeechUpdates,
    refetchInterval: (q) => (jobId || q.state.data?.auto.running ? 2000 : 60_000),
  });
  useEffect(() => { if (data && !time) setTime(data.auto.time); }, [data, time]);
  const { data: job } = useQuery({
    queryKey: ["speech-update-job", jobId],
    queryFn: () => api<{ status: string; error: string; progress?: { status?: string } }>(`/jobs/${jobId}`),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && !["queued", "running"].includes(q.state.data.status) ? false : 1500),
  });
  useEffect(() => {
    if (!jobId || !job || ["queued", "running"].includes(job.status)) return;
    setJobId(null);
    void qc.invalidateQueries({ queryKey: ["speech-updates"] });
    void qc.invalidateQueries({ queryKey: ["speech-engines"] });
    if (job.status !== "succeeded") show(job.error || "更新に失敗しました", "error");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status]);

  if (!data) return null;
  const set = (next: SpeechUpdates) => { qc.setQueryData(["speech-updates"], next); void qc.invalidateQueries({ queryKey: ["speech-engines"] }); };
  const available = data.components.filter((c) => c.available);
  const appliable = available.filter((c) => c.apply_supported);
  const bytes = appliable.reduce((sum, c) => sum + c.bytes, 0);
  const running = jobId !== null || data.auto.running;
  const results = data.auto.last?.results ?? [];
  const failed = results.filter((r) => r.status === "failed");
  // 手元の評価に落ちて入れていない新しい版（理由つき。普段の画面にも出す）
  // 新しい世代（別のリポジトリ）。形式が違う物は自動では入れないので、印と理由だけ出す
  const successors = data.components.filter((c) => c.installed && c.successor);
  const rejected = data.components.filter((c) => c.available && c.evaluation && !c.evaluation.ok && c.evaluation.version === c.latest);

  const check = async () => {
    setChecking(true);
    try {
      set(await checkSpeechUpdates());
    } catch (e) { show(e instanceof Error ? e.message : "確認できませんでした", "error"); }
    finally { setChecking(false); }
  };
  const run = async () => {
    setConfirming(false);
    try { setJobId((await runSpeechUpdates()).job_id); }
    catch (e) { show(e instanceof Error ? e.message : "更新を始められませんでした", "error"); }
  };
  const auto = async (patch: { enabled?: boolean; time?: string }) => {
    try {
      const next = await saveSpeechAutoUpdate(patch);
      set(next);
      show(next.auto.enabled ? `毎日 ${next.auto.time} から、使われていないときに自動で更新します` : "自動更新を止めました");
    } catch (e) { show(e instanceof Error ? e.message : "保存できませんでした", "error"); }
  };
  const activate = async (id: string, key: string) => {
    try { set(await activateSpeechVersion(id, key)); show("選んだ版へ切り替えました"); }
    catch (e) { show(e instanceof Error ? e.message : "切り替えられませんでした", "error"); }
  };
  const removeVersion = async (id: string, key: string) => {
    try { set(await deleteSpeechVersion(id, key)); show("旧版を消しました"); }
    catch (e) { show(e instanceof Error ? e.message : "消せませんでした", "error"); }
  };
  const rollback = async (id: string) => {
    try { set(await rollbackSpeechUpdate(id)); show("前の版へ戻しました"); }
    catch (e) { show(e instanceof Error ? e.message : "戻せませんでした", "error"); }
  };

  return (
    <section className="rounded-2xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-zinc-900" data-speech-updates>
      {confirming && (
        <ConfirmDialog title="新しい版へ更新しますか？" danger={false} confirmLabel="更新する"
          message={`${appliable.map((c) => c.label).join("、")} を更新します（取得 約 ${mb(bytes)}）。取得が済んでから、現行と新しい版を同じ入力で比べる評価を行い、合格したときだけ入れ替えます（落ちたら入れず、動かなければ元の版へ戻します）。音声入力・読み上げは止めません。`}
          onConfirm={() => void run()} onClose={() => setConfirming(false)} />
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <p className="min-w-0 flex-1 basis-48 text-xs text-zinc-600 dark:text-zinc-300">
          {available.length === 0
            ? <>モデルは最新です{data.checked_at ? <span className="text-zinc-400">（{when(data.checked_at)} に確認）</span> : "（未確認）"}</>
            : <span className="font-medium text-amber-700 dark:text-amber-300">新しい版があります: {available.map((c) => c.label).join("、")}</span>}
        </p>
        {canManage && (
          <>
            <button type="button" className={quiet} disabled={checking || running} onClick={() => void check()}>{checking ? "確認中…" : "更新を確認"}</button>
            {appliable.length > 0 && (
              <button type="button" disabled={running} onClick={() => setConfirming(true)}
                className={`${btn} bg-accent-600 text-white hover:bg-accent-700`}>{running ? "更新中…" : `更新（${mb(bytes)}）`}</button>
            )}
            <label className="flex min-h-10 items-center gap-2 text-xs font-medium">
              <input type="checkbox" className="h-5 w-5 accent-current" checked={data.auto.enabled}
                onChange={(e) => void auto({ enabled: e.target.checked })} aria-label="音声モデルを自動で更新する" />
              自動更新
            </label>
          </>
        )}
      </div>
      {running && <p className="mt-2 animate-pulse text-[11px] text-zinc-400">{job?.progress?.status || "更新中"} — サーバー側で実行中。この画面を閉じても継続します</p>}
      {rejected.length > 0 && !running && (
        <p className="mt-2 break-words text-[11px] text-amber-700 dark:text-amber-300" data-speech-update-rejected>
          新しい版は手元の評価に落ちたので入れていません（元の版で動いています）:{" "}
          {rejected.map((c) => `${c.label}（${c.evaluation!.reasons.join("、")}）`).join("、")}
        </p>
      )}
      {successors.length > 0 && (
        <ul className="mt-2 space-y-0.5 text-[11px] text-zinc-600 dark:text-zinc-300" data-speech-successors>
          {successors.map((c) => (
            <li key={c.id} className="break-words"><span className="font-medium">{c.label}</span>: {c.successor!.text}</li>
          ))}
        </ul>
      )}
      {failed.length > 0 && !running && (
        <p className="mt-2 break-words text-[11px] text-amber-700 dark:text-amber-300">
          前回の更新に失敗しました（元の版で動いています）: {failed.map((r) => `${r.name}（${r.message}）`).join("、")}
        </p>
      )}
      {expert && (
        <div className="mt-3 space-y-2 border-t border-zinc-100 pt-3 text-[11px] text-zinc-500 dark:border-zinc-800" data-speech-updates-expert>
          {canManage && (
            <label className="flex flex-wrap items-center gap-1.5">
              自動更新の時刻（サーバーの時計。使われている間は待つ）
              <input type="time" value={time} aria-label="自動更新の時刻" onChange={(e) => setTime(e.target.value)}
                onBlur={() => { if (time && time !== data.auto.time) void auto({ time }); }}
                className="min-h-10 rounded-lg border border-zinc-200 bg-white px-2 text-sm dark:border-zinc-700 dark:bg-zinc-900" />
            </label>
          )}
          <ul className="space-y-1">
            {data.components.filter((c) => c.installed).map((c) => (
              <li key={c.id} className="flex flex-wrap items-center gap-x-2">
                <span className="font-medium text-zinc-700 dark:text-zinc-300">{c.label}</span>
                <span className="num">{c.current || "?"}{c.latest && c.latest !== c.current ? ` → ${c.latest}` : ""}</span>
                <span>（{c.source}{c.available && c.bytes ? `・${mb(c.bytes)}` : ""}{!c.apply_supported && c.available ? "・確認のみ" : ""}）</span>
                {c.error && <span className="text-amber-700 dark:text-amber-300">確認できません: {c.error}</span>}
                {c.note && <span className="break-words">{c.note}</span>}
                {c.evaluation && c.evaluation.ok && <span className="text-emerald-700 dark:text-emerald-400">評価に合格（{c.evaluation.version}・{when(c.evaluation.at)}）</span>}
                {c.successor && expert && <span className="break-all">新しい世代: {c.successor.newest.repo}（{c.successor.newest.reason}）</span>}
                {c.versions.length > 1 && (
                  <ul className="basis-full space-y-1 pl-3" data-speech-versions={c.id}>
                    {c.versions.map((v) => (
                      <li key={v.key || "current"} className="flex flex-wrap items-center gap-x-2">
                        <span className="break-all font-mono">{v.repo}@{v.revision}</span>
                        {v.default && <span className="rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] dark:bg-zinc-800">既定</span>}
                        {v.active && <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300">使用中</span>}
                        {v.evaluation && <span>{v.evaluation.ok ? "評価に合格" : "評価に落ちた"}</span>}
                        {v.bytes > 0 && <span>{mb(v.bytes)}</span>}
                        {canManage && !running && v.key && !v.active && (
                          <>
                            <button type="button" className="min-h-10 px-2 text-xs text-accent-700 hover:underline dark:text-accent-300" onClick={() => void activate(c.id, v.key)}>この版を使う</button>
                            <button type="button" className="min-h-10 px-2 text-xs text-red-600 hover:underline" onClick={() => void removeVersion(c.id, v.key)}>この版を消す</button>
                          </>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
                {canManage && c.can_rollback && !running && (
                  <button type="button" className="min-h-10 px-2 text-xs text-red-600 hover:underline" onClick={() => void rollback(c.id)}>前の版へ戻す</button>
                )}
              </li>
            ))}
          </ul>
          {data.auto.last?.finished_at && (
            <p>前回 {when(data.auto.last.finished_at)}（{data.auto.last.trigger === "schedule" ? "自動" : "手動"}）:{" "}
              {results.length === 0 ? "更新するものはありませんでした"
                : results.map((r) => `${r.name} ${r.status === "updated" ? `${r.before} → ${r.after}` : r.status === "current" ? "最新" : r.status === "rejected" ? "評価に落ちて見送り" : "失敗"}`).join("、")}</p>
          )}
        </div>
      )}
    </section>
  );
}
