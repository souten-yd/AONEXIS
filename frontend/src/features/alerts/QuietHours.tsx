/** 通知のお休み（利用者本人の設定）。この間（既定は 22:00〜07:00）は通知を出さない。判断はサーバーの入口（backend/app/alerts/events.py）。
 *  変える場所は「自動の予定」の 1 つ。通知の面には、いまの値と行き先を出す。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { useAuth, useToasts } from "../../stores";

interface KindRow { id: string; group: string; label: string; note: string; default: boolean; enabled: boolean }
interface Quiet { enabled: boolean; start: string; end: string; urgent_alerts: boolean; judge: boolean }
export interface NotificationView {
  groups: { id: string; label: string }[]; kinds: KindRow[]; quiet: Quiet;
  quiet_now: { active: boolean; until: string | null };
}
interface JudgeStatus {
  outside: { ready: boolean; models: string[]; why: string };
  local: { ready: boolean; model: string; why: string };
  last: { at: number; wake: boolean; reason: string; by: "outside" | "local" | "rule"; model: string; machine: string } | null;
}
export type NotificationPatch = { kinds?: Record<string, boolean>; quiet?: Partial<Quiet> };

export const card = "rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5";

const URGENT_NOTE = {
  judge: "拡張機能の役目が止まったときだけ、AI が状況を見て決めます。AI が答えられないときや長引くときは起こします。",
  always: "アプリの停止・ヘルスチェック失敗・高温の警報と、拡張機能の停止を送ります。",
  never: "お休みが明けるまで、緊急の知らせも送りません。",
};

export function Toggle({ on, label, onChange, ...rest }: { on: boolean; label: string; onChange: (value: boolean) => void } & { [key in `data-${string}`]?: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} onClick={() => onChange(!on)} {...rest}
      className={`relative h-6 w-11 shrink-0 rounded-full transition-colors ${on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-700"}`}>
      <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${on ? "left-[22px]" : "left-0.5"}`} />
    </button>
  );
}

/** 判断に使う AI。使えるかはサーバーが送るときと同じ確かめ方で答える。最後の判断は、答えたモデルの記録だけを出す。 */
function JudgeModels() {
  const status = useQuery({ queryKey: ["night-judge"], queryFn: () => api<JudgeStatus>("/notification-settings/judge"), refetchOnMount: "always" });
  if (!status.data) return status.isError ? <p className="mt-2 text-xs text-zinc-500">判断に使う AI の様子を読めませんでした。</p> : null;
  const { outside, local, last } = status.data;
  const who = last && (last.by === "rule" ? "決まり（AI は使っていません）"
    : `${last.by === "outside" ? "外の AI" : "手元の AI"}${last.model ? ` ${last.model}` : "（モデル名は不明）"}${last.machine ? `・${last.machine}` : ""}`);
  const rows = [
    { id: "outside", name: "外の AI", value: outside.ready ? outside.models.join("、") : `使いません: ${outside.why}` },
    { id: "local", name: "手元の AI", value: local.ready ? (local.model ? `自動（いまは ${local.model}）` : "自動") : `使えません: ${local.why}` },
    ...(last ? [{ id: "last", name: "最後の判断", value: <>{new Date(last.at * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "numeric", minute: "2-digit" })}{" "}
      {last.wake ? "起こす" : "様子を見る"}（{last.reason}）<span className="block text-zinc-500">{who}</span></> }] : []),
  ];
  return (
    <div data-night-judge className="mt-2 max-w-xl rounded-xl border border-zinc-200 px-3 py-2.5 text-xs dark:border-zinc-800">
      <p className="text-zinc-500">{outside.ready ? "外の AI に先に聞き、だめなら手元の AI に聞きます。" : "手元の AI に聞きます。"}外の AI へ渡すのは、異常の種類と時間の長さなどの区分だけです。拡張機能の名前や文は渡しません。</p>
      <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5">
        {rows.map((row) => (
          <div key={row.id} className="contents" data-night-judge-row={row.id}>
            <dt className="text-zinc-500">{row.name}</dt><dd className="min-w-0 break-words font-medium">{row.value}</dd>
          </div>
        ))}
      </dl>
      <Link to="/settings/cloud" className="mt-1 inline-flex min-h-10 items-center text-accent-700 dark:text-accent-300">外の AI を使うかは「クラウドの AI」で変える ›</Link>
    </div>
  );
}

export function QuietHours() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const canManage = useAuth((s) => s.can)("settings.manage");      // 拡張機能の異常の知らせを受ける人
  const view = useQuery({ queryKey: ["notification-settings"], queryFn: () => api<NotificationView>("/notification-settings") });
  const save = useMutation({
    mutationFn: (patch: NotificationPatch) => api<NotificationView>("/notification-settings", { method: "PUT", json: patch }),
    onSuccess: (next) => qc.setQueryData(["notification-settings"], next),
    onError: (error) => show(error instanceof Error ? error.message : "保存できませんでした", "error"),
  });
  if (!view.data) return null;
  const { quiet, quiet_now: now } = view.data;
  const urgent = quiet.urgent_alerts ? "always" : quiet.judge ? "judge" : "never";
  return (
    <section data-quiet-hours className={card}>
      <div className="flex items-center gap-3">
        <h3 className="min-w-0 flex-1 text-sm font-semibold">通知のお休み</h3>
        <Toggle on={quiet.enabled} label="通知のお休み" data-quiet-toggle="1" onChange={(enabled) => save.mutate({ quiet: { enabled } })} />
      </div>
      <p className="mt-1 text-xs text-zinc-500">指定した時間のあいだは通知を出しません（その間の通知は届きません）。時刻はサーバーの地域の時刻です。</p>
      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
        <label className="flex items-center gap-2">開始
          <input type="time" value={quiet.start} disabled={!quiet.enabled} data-quiet-start
            onChange={(e) => e.target.value && save.mutate({ quiet: { start: e.target.value } })}
            className="min-h-10 rounded-lg border border-zinc-300 bg-white px-2 dark:border-zinc-700 dark:bg-zinc-950" />
        </label>
        <label className="flex items-center gap-2">終了
          <input type="time" value={quiet.end} disabled={!quiet.enabled} data-quiet-end
            onChange={(e) => e.target.value && save.mutate({ quiet: { end: e.target.value } })}
            className="min-h-10 rounded-lg border border-zinc-300 bg-white px-2 dark:border-zinc-700 dark:bg-zinc-950" />
        </label>
      </div>
      <label className="mt-3 block text-sm">お休み中の緊急の知らせ
        <select value={urgent} disabled={!quiet.enabled} data-quiet-urgent
          onChange={(e) => save.mutate({ quiet: { urgent_alerts: e.target.value === "always", judge: e.target.value === "judge" } })}
          className="mt-1 block min-h-10 w-full max-w-sm rounded-lg border border-zinc-300 bg-white px-2 dark:border-zinc-700 dark:bg-zinc-950">
          <option value="judge">AI が判断して、必要なら起こす</option>
          <option value="always">いつも送る</option>
          <option value="never">送らない（拡張機能の異常は朝に届きます）</option>
        </select>
        <span className="mt-1 block text-xs text-zinc-500">{URGENT_NOTE[urgent]}</span>
      </label>
      {quiet.enabled && urgent === "judge" && canManage && <JudgeModels />}
      <p data-quiet-state={now.active ? "active" : "idle"}
        className={`mt-3 text-xs font-medium ${now.active ? "text-amber-700 dark:text-amber-300" : "text-zinc-500"}`}>
        {!quiet.enabled ? "通知のお休みは切れています" : now.active ? `今はお休み中です（${now.until} まで）` : "今はお休みの時間ではありません"}
      </p>
    </section>
  );
}
