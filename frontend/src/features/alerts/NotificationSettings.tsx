/** 通知の種類ごとの有効・無効（利用者本人の設定）。お休みの時間帯は「自動の予定」（QuietHours.tsx）で変える。
 *
 * 2026-11-23 利用者の依頼。通知の種類を増やし、種類ごとに切れるようにする。お休みモードの間（既定は 22:00〜07:00）は
 * 通知を出さない。サーバーの入口（backend/app/alerts/events.py）が判断するので、ここは設定の読み書きだけ。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Link } from "react-router-dom";
import { useToasts } from "../../stores";
import { Toggle, card, type NotificationPatch, type NotificationView } from "./QuietHours";

export function NotificationSettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const view = useQuery({ queryKey: ["notification-settings"], queryFn: () => api<NotificationView>("/notification-settings") });
  const save = useMutation({
    mutationFn: (patch: NotificationPatch) => api<NotificationView>("/notification-settings", { method: "PUT", json: patch }),
    onSuccess: (next) => qc.setQueryData(["notification-settings"], next),
    onError: (error) => show(error instanceof Error ? error.message : "保存できませんでした", "error"),
  });
  const data = view.data;
  if (!data) return null;
  const { quiet, quiet_now: now } = data;
  return (
    <>
      <Link to="/settings/schedule" data-testid="notify-quiet-summary" className={`${card} flex min-h-11 flex-wrap items-center gap-x-2 text-sm`}>
        <span className="min-w-0 flex-1 basis-40">通知のお休み: <span className="tabular-nums">{quiet.enabled ? `${quiet.start}〜${quiet.end}` : "なし"}</span>
          {now.active && <span className="ml-2 text-xs font-medium text-amber-700 dark:text-amber-300">今はお休み中（{now.until} まで）</span>}</span>
        <span className="text-xs text-accent-700 dark:text-accent-300">自動の予定で変える ›</span>
      </Link>
      <section data-notification-kinds className={card}>
        <h2 className="text-sm font-semibold text-zinc-500">通知の種類</h2>
        <p className="mt-1 text-xs text-zinc-500">受け取りたい通知だけを有効にします。通知のお休みの間は、有効でも届きません。</p>
        {data.groups.map((group) => (
          <div key={group.id} className="mt-4">
            <h3 className="text-xs font-semibold">{group.label}</h3>
            <ul className="mt-1 divide-y divide-zinc-100 dark:divide-zinc-800">
              {data.kinds.filter((k) => k.group === group.id).map((k) => (
                <li key={k.id} className="flex items-start gap-3 py-2" data-kind={k.id}>
                  <span className="min-w-0 flex-1 text-sm">{k.label}
                    <span className="block break-words text-xs text-zinc-500">{k.note}</span></span>
                  <Toggle on={k.enabled} label={k.label} data-kind-toggle={k.id} onChange={(enabled) => save.mutate({ kinds: { [k.id]: enabled } })} />
                </li>
              ))}
            </ul>
          </div>
        ))}
      </section>
    </>
  );
}
