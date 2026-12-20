/** Nexarch の RunPod のタイル（コンソールの並びと同じ見た目）。endpoint と Pod ごとに、状態・モデル・worker・今日の使用額・起動／停止。
 *  鍵が未設定なら何も出さない（設定はその他メニューの「RunPod の設定」）。 */
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";
import { RunpodCostBlock } from "../settings/RunpodCost";
import { useToasts } from "../../stores";
import { fetchRunpodOverview, runpodOverviewKey, runpodPodAction, runpodTouchPod, type RunpodEndpoint, type RunpodPod } from "../../api/runpod";

const STATE: Record<string, { label: string; dot: string; text: string }> = {
  idle: { label: "待機", dot: "bg-zinc-400", text: "text-zinc-500 dark:text-zinc-400" },
  warming: { label: "起動中…", dot: "bg-amber-500 animate-pulse", text: "text-amber-700 dark:text-amber-400" },
  running: { label: "稼働中", dot: "bg-emerald-500", text: "text-emerald-700 dark:text-emerald-400" },
  down: { label: "応答なし", dot: "bg-red-500", text: "text-red-600 dark:text-red-400" },
  disabled: { label: "無効", dot: "bg-zinc-300", text: "text-zinc-500" },
  RUNNING: { label: "稼働中", dot: "bg-emerald-500", text: "text-emerald-700 dark:text-emerald-400" },
  STARTING: { label: "起動中…", dot: "bg-amber-500 animate-pulse", text: "text-amber-700 dark:text-amber-400" },
  PROVISIONING: { label: "起動中…", dot: "bg-amber-500 animate-pulse", text: "text-amber-700 dark:text-amber-400" },
  EXITED: { label: "停止", dot: "bg-zinc-400", text: "text-zinc-500 dark:text-zinc-400" },
  ERROR: { label: "エラー", dot: "bg-red-500", text: "text-red-600 dark:text-red-400" },
};
const usd = (v: number | null | undefined) => (v == null ? "-" : `$${v.toFixed(2)}`);
const tileClass = "flex min-w-0 flex-col overflow-hidden rounded-2xl border border-zinc-200 bg-white p-3 shadow-sm dark:border-zinc-800 dark:bg-zinc-900";
const smallBtn = "min-h-11 rounded-xl bg-zinc-100 px-3 text-xs font-semibold disabled:opacity-40 dark:bg-zinc-800";

function Header({ name, state, badge }: { name: string; state: string; badge: string }) {
  const s = STATE[state] ?? { label: state, dot: "bg-zinc-400", text: "text-zinc-500" };
  return (
    <div className="flex min-w-0 items-center gap-2">
      <span aria-hidden className={`h-2.5 w-2.5 shrink-0 rounded-full ${s.dot}`} />
      <strong className="min-w-0 flex-1 truncate text-sm">{name}</strong>
      <span className="shrink-0 rounded-full bg-violet-100 px-2 py-0.5 text-[10px] font-semibold text-violet-800 dark:bg-violet-900/40 dark:text-violet-200">{badge}</span>
      <span data-runpod-state={state} className={`shrink-0 text-[11px] font-semibold ${s.text}`}>{s.label}</span>
    </div>
  );
}

function EndpointTile({ ep }: { ep: RunpodEndpoint }) {
  const w = ep.workers;
  return (
    <li data-runpod-tile="endpoint" className={tileClass}>
      <Header name={ep.name} state={ep.state} badge="RunPod・Serverless" />
      <p className="mt-1 min-w-0 truncate text-[11px] text-zinc-500 dark:text-zinc-400" title={ep.models.join(", ")}>
        {ep.models.length ? ep.models.join(", ") : "モデル未確認"}
      </p>
      <p className="mt-0.5 text-[11px] text-zinc-500 dark:text-zinc-400">
        {ep.state === "idle" ? "worker 0（課金なし）" : `worker 稼働 ${w.running ?? 0}・待機 ${w.idle ?? 0}・起動中 ${w.initializing ?? 0}`}・待ち {ep.in_queue}・今日 {usd(ep.spend_today)}
      </p>
      {ep.state === "warming" && <p className="mt-1 text-[11px] text-amber-700 dark:text-amber-400">冷えた起動を待っています（要求は待って流れます）</p>}
      {!ep.registered && <p className="mt-1 text-[11px] text-zinc-500">まだ推論ノードに登録されていません（設定で同期します）</p>}
    </li>
  );
}

function PodTile({ pod, onChanged, blocked }: { pod: RunpodPod; onChanged: () => void; blocked: boolean }) {
  const show = useToasts((s) => s.show);
  const running = pod.status === "RUNNING" || pod.status === "STARTING" || pod.status === "PROVISIONING";
  const act = useMutation({
    mutationFn: (action: "start" | "stop") => runpodPodAction(pod.id, action),
    onSuccess: (_r, action) => { show(action === "start" ? "Pod を起動しました" : "Pod を止めました"); onChanged(); },
    onError: (e) => show(e instanceof Error ? e.message : "操作できませんでした", "error"),
  });
  const touch = useMutation({ mutationFn: () => runpodTouchPod(pod.id), onSuccess: () => { show("自動停止の時計を戻しました"); onChanged(); } });
  const left = pod.auto_stop_at ? Math.max(0, Math.round((pod.auto_stop_at * 1000 - Date.now()) / 60000)) : null;
  return (
    <li data-runpod-tile="pod" className={tileClass}>
      <Header name={pod.name} state={pod.status} badge="RunPod・Pod" />
      <p className="mt-1 min-w-0 truncate text-[11px] text-zinc-500 dark:text-zinc-400">{pod.gpu || "GPU 不明"}・{pod.cost_per_hr != null ? `${usd(pod.cost_per_hr)}/時` : "単価不明"}・今日 {usd(pod.spend_today)}</p>
      {left !== null && running && <p className="mt-0.5 text-[11px] text-zinc-500">あと約 {left} 分で自動停止</p>}
      {!pod.managed && running && <p className="mt-0.5 text-[11px] text-amber-700 dark:text-amber-400">AONEXIS の管理外（自動停止しません）</p>}
      <div className="mt-2 flex flex-wrap gap-2">
        {running ? (
          <>
            <button type="button" className={`${smallBtn} text-red-600`} disabled={act.isPending} onClick={() => act.mutate("stop")}>停止</button>
            {pod.managed && <button type="button" className={smallBtn} onClick={() => touch.mutate()}>延長</button>}
          </>
        ) : (
          <button type="button" className={smallBtn} disabled={act.isPending || blocked} onClick={() => act.mutate("start")}>起動</button>
        )}
      </div>
    </li>
  );
}

export function RunpodSection({ onSettings }: { onSettings: () => void }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: runpodOverviewKey, queryFn: fetchRunpodOverview, refetchInterval: 20_000, refetchIntervalInBackground: false });
  if (!data || !data.configured) return null;
  const changed = () => qc.invalidateQueries({ queryKey: runpodOverviewKey });
  const tiles = data.endpoints.length + data.pods.length;
  return (
    <section data-runpod-section aria-label="RunPod" className="mt-5 min-w-0">
      <div className="mb-2 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="text-sm font-semibold">RunPod</h2>
        <span className="text-xs tabular-nums text-zinc-500 dark:text-zinc-400">
          今日 {usd(data.spend_today)}{data.settings.daily_limit_usd ? ` / 上限 ${usd(data.settings.daily_limit_usd)}` : ""}・残高 {usd(data.balance_usd)}
        </span>
        <button type="button" onClick={onSettings} className="ml-auto min-h-11 rounded-xl px-3 text-xs font-semibold text-accent-700 dark:text-accent-400">設定</button>
      </div>
      <div className="mb-2 rounded-2xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-zinc-900"><RunpodCostBlock cost={data.cost} compact /></div>
      {data.blocked && (
        <p data-runpod-block className="mb-2 rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          {data.block_reason}{!data.settings.daily_limit_usd && <button type="button" className="ml-2 underline" onClick={onSettings}>上限を決める</button>}
        </p>
      )}
      {data.warnings.map((w) => <p key={w} className="mb-1 break-words text-[11px] text-red-600">{w}</p>)}
      {tiles === 0 ? (
        <p className="text-xs text-zinc-500">endpoint も Pod もありません（RunPod の画面で作ると、ここに並びます）。</p>
      ) : (
        <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {data.endpoints.map((e) => <EndpointTile key={e.id} ep={e} />)}
          {data.pods.map((p) => <PodTile key={p.id} pod={p} onChanged={changed} blocked={data.blocked} />)}
        </ul>
      )}
    </section>
  );
}
