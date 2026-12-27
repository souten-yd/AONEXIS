/** ノードのモデルの保存と取得（2026-12-20 利用者「推論 PC の LLM フォルダを共有し、読み取りのみ」「容量が一定以内なら保存」）。
 *  普段: 取得中の進み具合の 1 行だけ（NodeFetchLine）。エキスパート: 保存しているモデル・上限・自動で消す・固定・共有から取る（NodeCachePanel）。
 *  重い読みは開いたときだけ。共有の一覧は「共有から選ぶ」を押したときだけ取る。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ConfirmDialog } from "../../components/ui";
import { useToasts } from "../../stores";
import {
  type InferenceNode, type NodeFetchStatus, type NodeShareUnit,
  fetchNodeCache, fetchNodeCacheRemote, nodeCacheKey, nodeCacheOp, nodeCacheRemoteKey, nodesKey, patchNode, pushNodeShareUrl,
} from "../../api/inferenceNodes";
import { SwitchRow, settingsHintClass, settingsInputClass } from "./primitives";

const btn = "min-h-10 whitespace-nowrap rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";
const chip = "rounded-full px-2 py-0.5 text-[11px] font-normal tabular-nums";
const errMsg = (e: unknown) => (e instanceof Error ? e.message : "操作できませんでした");
export const gbText = (bytes?: number | null) => (typeof bytes === "number" ? `${(bytes / 1e9).toFixed(bytes >= 1e10 ? 0 : 1)} GB` : "-");
const PAUSE: Record<string, string> = { gaming: "ゲーム中", streaming: "配信中", power: "電源の操作中", manual: "手動で停止中", inference: "推論の依頼が走っている", core_silent: "代理が応答しません", no_core: "代理が応答しません" };

export function fetchPercent(f?: { bytes_done?: number | null; bytes_total?: number | null } | null): number | null {
  if (!f || !f.bytes_total) return null;
  return Math.max(0, Math.min(100, Math.floor(((f.bytes_done ?? 0) / f.bytes_total) * 100)));
}

export const agoText = (t?: number | null) => {
  if (!t) return "未使用";
  const s = Math.max(0, Date.now() / 1000 - t);
  return s < 3600 ? `${Math.max(1, Math.round(s / 60))} 分前` : s < 172800 ? `${Math.round(s / 3600)} 時間前` : `${Math.round(s / 86400)} 日前`;
};

/** 普段の表示: 取得中だけ 1 行（モデル名・進み・一時停止の理由）。 */
export function NodeFetchLine({ fetch }: { fetch?: NodeFetchStatus | null }) {
  if (!fetch) return null;
  const pct = fetchPercent(fetch);
  const paused = fetch.state === "paused" || (!fetch.running && fetch.queued > 0);
  return (
    <p className="mt-1 text-xs text-sky-700 dark:text-sky-300" data-testid="node-fetch-line">
      モデルを取得中{fetch.target ? `（${fetch.target.split("/").pop()}）` : ""} {pct === null ? "準備中" : `${pct}%`}
      {paused && <span className="ml-1 text-amber-700 dark:text-amber-300">・一時停止{fetch.paused_reason ? `（${PAUSE[fetch.paused_reason] ?? fetch.paused_reason}）` : ""}</span>}
      {fetch.queued > 1 && <span className="ml-1 text-zinc-500">・順番待ち {fetch.queued - 1} 件</span>}
    </p>
  );
}

export function NodeCachePanel({ node }: { node: InferenceNode }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const q = useQuery({ queryKey: nodeCacheKey(node.id), queryFn: () => fetchNodeCache(node.id), refetchInterval: (query) => (query.state.data?.job?.state === "running" || (query.state.data?.queue.length ?? 0) > 0 ? 3000 : 20000) });
  const [pick, setPick] = useState(false);
  const [del, setDel] = useState<string | null>(null);
  const [maxGb, setMaxGb] = useState<string | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const remote = useQuery({ queryKey: nodeCacheRemoteKey(node.id), queryFn: () => fetchNodeCacheRemote(node.id), enabled: pick, retry: false, staleTime: 60000 });
  const refresh = () => { qc.invalidateQueries({ queryKey: nodeCacheKey(node.id) }); qc.invalidateQueries({ queryKey: nodesKey }); };
  const op = useMutation({
    mutationFn: (v: { action: "settings" | "fetch" | "cancel" | "pin" | "remove"; body: Record<string, unknown>; done?: string }) => nodeCacheOp(node.id, v.action, v.body),
    onSuccess: (_d, v) => { setDel(null); refresh(); if (v.done) show(v.done); },
    onError: (e) => { setDel(null); show(errMsg(e), "error"); },
  });
  const auto = useMutation({ mutationFn: (on: boolean) => patchNode(node.id, { auto_fetch: on }), onSuccess: refresh, onError: (e) => show(errMsg(e), "error") });
  const push = useMutation({
    mutationFn: () => pushNodeShareUrl(node.id),
    onSuccess: (r) => { refresh(); show(r.ok ? "共有の住所を送りました" : `送れませんでした: ${r.problems.join("、")}`, r.ok ? "success" : "error"); },
    onError: (e) => show(errMsg(e), "error"),
  });
  if (q.isError) return <p className="text-xs text-red-600">{errMsg(q.error)}（代理が 0.7.0 より古い場合は更新してください）</p>;
  if (!q.data) return <p className={settingsHintClass}>読み込み中…</p>;
  const d = q.data;
  const pct = fetchPercent(d.job);
  const busy = op.isPending;
  const noUrl = !d.settings.share_url;
  return (
    <div className="space-y-3 text-xs" data-testid={`node-cache-${node.id}`}>
      <p className="tabular-nums text-zinc-500">
        共有から取った分 {gbText(d.managed_bytes)} / 上限 {gbText(d.limit_bytes)}（{d.limit_source === "auto" ? "自動" : "指定"}）
        {d.disk && <>・ディスクの空き {gbText(d.disk.free_bytes)}</>}
      </p>
      {(d.job?.state === "running" || d.queue.length > 0) && (
        <div className="space-y-1 rounded-lg border border-sky-200 p-2 dark:border-sky-900" data-testid="cache-progress">
          <p>{d.job?.state === "paused" ? `一時停止（${PAUSE[d.job.paused_reason ?? ""] ?? d.job.paused_reason ?? ""}）` : "取得中"}・{d.job?.target?.split("/").pop() ?? ""} {pct === null ? "" : `${pct}%`}・順番待ち {d.queue.length} 件</p>
          {pct !== null && <div className="h-1.5 rounded bg-zinc-200 dark:bg-zinc-700"><div className="h-1.5 rounded bg-sky-500" style={{ width: `${pct}%` }} /></div>}
          {d.job?.message && <p className="text-zinc-500">{d.job.message}</p>}
          <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={busy} onClick={() => op.mutate({ action: "cancel", body: {}, done: "取得を取り消しました" })}>取り消す</button>
        </div>
      )}
      {d.job?.state === "error" && <p className="text-red-600">前回の取得は失敗しました: {d.job.error?.message ?? d.job.message}</p>}
      <ul className="space-y-1.5">
        {d.items.map((it) => (
          <li key={it.id} className="rounded-lg border border-zinc-100 p-2 dark:border-zinc-800">
            <p className="break-all font-mono text-[11px]">{it.name}
              {it.loaded && <span className={`${chip} ml-1 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300`}>使用中</span>}
              {it.pinned && <span className={`${chip} ml-1 bg-zinc-500/15`}>{it.origin === "manual" ? "手で置いた" : "固定"}</span>}
              {it.in_use && <span className={`${chip} ml-1 bg-sky-500/15 text-sky-700 dark:text-sky-300`}>設定が使っています</span>}
              {it.verified === false && <span className={`${chip} ml-1 bg-amber-500/15 text-amber-700 dark:text-amber-300`}>照合なし</span>}
            </p>
            <p className="tabular-nums text-zinc-500">{gbText(it.size)}・最後に使った {agoText(it.last_used_at)}</p>
            {it.origin === "share" && d.can_manage && (
              <div className="mt-1 flex flex-wrap gap-2">
                <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={busy} onClick={() => op.mutate({ action: "pin", body: { id: it.id, pinned: !it.pinned } })}>{it.pinned ? "固定を外す" : "固定する"}</button>
                {!it.loaded && !it.in_use && <button type="button" className={`${btn} bg-zinc-100 text-red-600 dark:bg-zinc-800`} disabled={busy} onClick={() => setDel(it.id)}>消す</button>}
              </div>
            )}
          </li>
        ))}
        {d.items.length === 0 && <li className="text-zinc-500">保存しているモデルはありません。</li>}
      </ul>
      {d.can_manage && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-zinc-500" htmlFor={`maxgb-${node.id}`}>保存の上限（GB・0 は自動）</label>
            <input id={`maxgb-${node.id}`} className={`${settingsInputClass} w-24`} inputMode="decimal" value={maxGb ?? String(d.settings.max_gb)} onChange={(e) => setMaxGb(e.target.value)} />
            <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={busy || maxGb === null || Number.isNaN(Number(maxGb))}
              onClick={() => op.mutate({ action: "settings", body: { max_gb: Number(maxGb) }, done: "上限を保存しました（超えていれば古い物から消します）" }, { onSuccess: () => setMaxGb(null) })}>保存</button>
          </div>
          <SwitchRow label="上限を超えたら古い物から自動で消す" hint="固定・使用中・手で置いたモデルは消しません。" checked={d.settings.auto_evict} disabled={busy}
            onChange={(v) => op.mutate({ action: "settings", body: { auto_evict: v } })} ariaLabel="自動で消す" />
          <SwitchRow label="ゲーム中も取る（帯域を絞る）" hint="切ならゲーム中・配信中は取得を止めます（既定）。" checked={d.settings.fetch_while_gaming} disabled={busy}
            onChange={(v) => op.mutate({ action: "settings", body: { fetch_while_gaming: v } })} ariaLabel="ゲーム中も取る" />
          <SwitchRow label="使いたいモデルが無いとき、必要なら共有から取る" hint="切（既定）なら、持っているノードが無いとき今までどおり 503 を返します。" checked={!!d.auto_fetch} disabled={auto.isPending}
            onChange={(v) => auto.mutate(v)} ariaLabel="必要なら取る" />
          <div className="space-y-1">
            <p className="text-zinc-500">共有（model-share）の住所: <span className="break-all font-mono">{d.settings.share_url || "未設定"}</span></p>
            {d.expected_share_url && d.expected_share_url !== d.settings.share_url && <p className="text-amber-700 dark:text-amber-300">AONEXIS が決めた住所は {d.expected_share_url} です。</p>}
            {d.problems.map((p) => <p key={p} className="text-amber-700 dark:text-amber-300">{p}</p>)}
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={push.isPending || !d.expected_share_url} onClick={() => push.mutate()}>住所を送り直す</button>
              <input aria-label="共有の住所を手で変える" className={`${settingsInputClass} min-w-0 flex-1`} placeholder="192.168.68.10:8789" value={url ?? ""} onChange={(e) => setUrl(e.target.value)} />
              <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={busy || !url?.trim()} onClick={() => op.mutate({ action: "settings", body: { share_url: url!.trim() }, done: "住所を変えました" })}>変える</button>
            </div>
          </div>
          <button type="button" className={`${btn} bg-sky-600 text-white`} disabled={noUrl} onClick={() => setPick((v) => !v)} aria-expanded={pick}>{pick ? "選ぶのを閉じる" : "共有から選ぶ"}</button>
          {noUrl && <p className="text-zinc-500">共有の住所が未設定です。「住所を送り直す」を押してください。</p>}
          {pick && (
            <ul className="space-y-1" data-testid="cache-remote-units">
              {remote.isLoading && <li className={settingsHintClass}>共有の一覧を読んでいます…</li>}
              {remote.isError && <li className="text-red-600">{errMsg(remote.error)}</li>}
              {remote.data?.units.map((u: NodeShareUnit) => (
                <li key={`${u.root}/${u.kind}/${u.label}`} className="flex items-center justify-between gap-2 rounded-lg border border-zinc-100 p-2 dark:border-zinc-800">
                  <span className="min-w-0 break-all">{u.label}<span className="ml-1 text-zinc-500">{gbText(u.size)}{u.kind === "folder" ? "・フォルダ" : u.kind === "file" ? "・1 ファイル（共通の物つき）" : ""}</span></span>
                  <button type="button" className={`${btn} shrink-0 bg-zinc-100 dark:bg-zinc-800`} disabled={busy}
                    onClick={() => op.mutate({ action: "fetch", body: u.kind === "folder" ? { root: u.root, dir: u.dir } : { root: u.root, paths: u.paths }, done: `${u.label} の取得を頼みました` })}>取る</button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {del && <ConfirmDialog title="消しますか" message={`${del} を代理の保存から消します。必要になれば共有からまた取れます。`} confirmLabel="消す" busy={busy}
        onConfirm={() => op.mutate({ action: "remove", body: { id: del }, done: "消しました" })} onClose={() => setDel(null)} />}
    </div>
  );
}
