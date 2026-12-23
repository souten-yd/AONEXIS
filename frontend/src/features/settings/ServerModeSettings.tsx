/** サーバーモード（推論 PC。デスクトップを止めて RAM を極限まで空ける）と、試験の残りのプロセスの片付け。
 *
 * 2026-12-03 利用者「推論 PC の場合、サーバーモードに変更する機能をつけて。RAM 消費を極限まで減らしたい」。
 * 判断と操作はサーバー（backend/app/server_mode/service.py）。入にするとデスクトップの端末・Chrome が閉じるので、
 * 押したあとの確かめの小窓で必ず注意を見せる。止まる常駐の一覧・RAM の上位はエキスパートの中。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { ConfirmDialog } from "../../components/ui";
import { useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";

interface Ram { at: number; total_mb: number; available_mb: number; top: { name: string; rss_mb: number; processes: number }[] }
interface Leftovers { count: number; rss_mb: number; age_minutes: number; items: { pid: number; kind: string; workspace: string; age_seconds: number; rss_mb: number }[] }
interface ServerModeStatus {
  supported: boolean; enabled: boolean; display_on: boolean; default_target: string; helper_ready: boolean; setup_message: string; linger: boolean;
  can_enable: boolean; can_disable: boolean; blocked_reason: string; warning: string; idle_minutes: number;
  units: { id: string; label: string; scope: string; running: boolean }[]; dropins: string[]; ram: Ram;
  last_switch: { enabled: boolean; at: number; before: Ram; after: Ram } | null; leftovers: Leftovers; isolated: boolean;
}
interface SwitchResult { state: "ok" | "skipped" | "needs_setup" | "blocked" | "error"; message: string; status: ServerModeStatus }

const gb = (mb: number) => (mb / 1024).toFixed(1) + " GB";
const KEY = ["server-mode"];

export function ServerModeSettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const [confirm, setConfirm] = useState<"on" | "off" | "cleanup" | null>(null);
  const { data } = useQuery({ queryKey: KEY, queryFn: () => api<ServerModeStatus>("/settings/server-mode"), refetchInterval: 15000 });
  const save = useMutation({
    mutationFn: (enabled: boolean) => api<SwitchResult>("/settings/server-mode", { method: "PUT", json: { enabled } }),
    onSuccess: (r) => {
      qc.setQueryData(KEY, r.status);
      qc.invalidateQueries({ queryKey: ["home-summary"] });
      if (r.state === "ok" || r.state === "skipped") show(r.status.enabled ? "サーバーモードを入にしました" : "サーバーモードを切りました");
      else show(r.message || "切り替えられませんでした", "error");
    },
    onError: (e) => show(e instanceof Error ? e.message : "切り替えに失敗しました", "error"),
    onSettled: () => setConfirm(null),
  });
  const cleanup = useMutation({
    mutationFn: () => api<{ killed: number; remaining: number; rss_mb: number; leftovers: Leftovers }>("/settings/server-mode/leftovers/cleanup", { method: "POST" }),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: KEY });
      show(r.remaining ? `${r.killed} 個を終えました（${r.remaining} 個は残っています）` : `${r.killed} 個を片付けました（約 ${r.rss_mb} MB）`, r.remaining ? "error" : undefined);
    },
    onError: (e) => show(e instanceof Error ? e.message : "片付けに失敗しました", "error"),
    onSettled: () => setConfirm(null),
  });
  const on = data?.enabled ?? false;
  const canSwitch = data ? (on ? data.can_disable : data.can_enable) : false;
  const sw = data?.last_switch;
  if (data?.supported === false) return null;   // デスクトップだけを終える仕組みが無い OS（Mac）
  return (
    <section className="mb-4 rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5" data-server-mode>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold">サーバーモード（RAM を極限まで空ける）</h2>
          <p className="mt-1 text-xs leading-relaxed text-zinc-500">
            推論 PC 用。入にすると、デスクトップ（gdm・gnome-shell・Chrome）とデスクトップだけの常駐を止め、使っていないモデルを
            {data ? ` ${data.idle_minutes} ` : " 10 "}分で降ろします（呼ばれたらロードします）。再起動のあとも入のままです。
            SSH・Tailscale・AONEXIS・ゲートウェイ・Noesis は止まらず、Mac・スマホから今までどおり使えます。
          </p>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-label="サーバーモードを入にする"
          disabled={!data || !canSwitch || save.isPending} onClick={() => setConfirm(on ? "off" : "on")}
          className="grid min-h-11 min-w-14 shrink-0 place-items-center disabled:opacity-40">
          <span className={"relative h-7 w-12 rounded-full transition-colors " + (on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-700")}>
            <span className={"absolute top-0.5 h-6 w-6 rounded-full bg-white shadow transition-[left] " + (on ? "left-[22px]" : "left-0.5")} />
          </span>
        </button>
      </div>
      {data && (
        <dl className="mt-3 grid grid-cols-1 gap-x-4 gap-y-1 text-xs sm:grid-cols-2" data-server-mode-ram>
          <div className="flex justify-between gap-2"><dt className="text-zinc-500">空き RAM（いま）</dt>
            <dd className="font-mono">{gb(data.ram.available_mb)} / {gb(data.ram.total_mb)}</dd></div>
          {sw && (
            <div className="flex justify-between gap-2" data-server-mode-delta>
              <dt className="text-zinc-500">{sw.enabled ? "入にした前後" : "切にした前後"}の空き RAM</dt>
              <dd className="font-mono">{gb(sw.before.available_mb)} → {gb(sw.after.available_mb)}</dd></div>
          )}
        </dl>
      )}
      {data && !data.helper_ready && (
        <p role="alert" data-server-mode-setup
          className="mt-3 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
          一度だけの設定が要ります。本番の置き場で、この PC のターミナルから <code className="break-all font-mono">sudo ./deck.sh service</code> を
          1 回実行してください（サーバーモードの 3 つの命令だけをパスワードなしで許す設定が入ります）。それまでこのスイッチは押せません。
        </p>
      )}
      {data && data.helper_ready && !on && data.blocked_reason && (
        <p role="alert" data-server-mode-blocked
          className="mt-3 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
          {data.blocked_reason}
        </p>
      )}
      {data && data.leftovers.count > 0 && (
        <div role="status" data-server-mode-leftovers
          className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
          <span>試験の残りのプロセスが {data.leftovers.count} 個（約 {data.leftovers.rss_mb} MB）あります。</span>
          <button type="button" onClick={() => setConfirm("cleanup")} disabled={cleanup.isPending}
            className="min-h-11 rounded-lg bg-amber-600 px-3 font-medium text-white disabled:opacity-50">片付ける</button>
        </div>
      )}
      {expert && data && (
        <div className="mt-3 space-y-2 text-xs" data-server-mode-detail>
          <p className="text-zinc-500">既定の target: <span className="font-mono">{data.default_target || "—"}</span> ／ デスクトップ: {data.display_on ? "動作中" : "停止中"}
            ／ メモリ設定（MALLOC）の drop-in: {data.dropins.length ? data.dropins.join("・") : "なし"}（AONEXIS・Noesis は次の再起動から効きます）</p>
          <ul className="grid gap-x-4 sm:grid-cols-2">
            {data.units.map((u) => (
              <li key={u.id} className="flex justify-between gap-2"><span className="text-zinc-500">{u.label}</span>
                <span className="font-mono">{u.running ? "動作中" : "停止中"}</span></li>
            ))}
          </ul>
          <ul className="grid gap-x-4 sm:grid-cols-2">
            {data.ram.top.map((p) => (
              <li key={p.name} className="flex justify-between gap-2"><span className="text-zinc-500">{p.name}（{p.processes}）</span>
                <span className="font-mono">{p.rss_mb} MB</span></li>
            ))}
          </ul>
        </div>
      )}
      {confirm === "on" && data && (
        <ConfirmDialog title="サーバーモードを入にしますか？" message={data.warning} confirmLabel="入にする" busy={save.isPending}
          onConfirm={() => save.mutate(true)} onClose={() => setConfirm(null)}>
          <p className="mt-3 text-xs text-zinc-500" data-server-mode-before>いまの空き RAM: {gb(data.ram.available_mb)} / {gb(data.ram.total_mb)}。入にした後の空きがこの画面に残ります。</p>
        </ConfirmDialog>
      )}
      {confirm === "off" && (
        <ConfirmDialog title="サーバーモードを切りますか？" message="デスクトップ（gdm）と止めていた常駐が戻り、使っていなかったモデルの自動解放の設定も元に戻ります。" confirmLabel="切にする"
          danger={false} busy={save.isPending} onConfirm={() => save.mutate(false)} onClose={() => setConfirm(null)} />
      )}
      {confirm === "cleanup" && data && (
        <ConfirmDialog title="試験の残りのプロセスを片付けますか？"
          message={`作業場（wt-*）の中で、起動から ${data.leftovers.age_minutes} 分より古い試験のプロセス ${data.leftovers.count} 個（約 ${data.leftovers.rss_mb} MB）を終わらせます。本番の Noesis は対象外です。`}
          confirmLabel="片付ける" busy={cleanup.isPending} onConfirm={() => cleanup.mutate()} onClose={() => setConfirm(null)}>
          <ul className="mt-2 max-h-32 overflow-y-auto text-xs text-zinc-500">
            {data.leftovers.items.slice(0, 8).map((i) => <li key={i.pid} className="font-mono">{i.workspace} · {i.kind} · {i.rss_mb} MB</li>)}
          </ul>
        </ConfirmDialog>
      )}
    </section>
  );
}
