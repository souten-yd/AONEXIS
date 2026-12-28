/** AONEXIS 本体の自動適用の入切と条件（settings.manage）。変える場所は「自動の予定」の 1 つで、
 *  「更新とバックアップ」には値と行き先（AppAutoUpdateSummary）を出す。
 *  正式 Release は、使われていない時間に自動で適用する（L1、docs/POLICY-autonomous-development.md）。 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { useToasts } from "../../stores";
import { SettingsCard, switchClass } from "./primitives";

export interface ControlDeckUpdateStatus {
  channel: "main";
  current_sha: string;
  remote_sha: string;
  update_available: boolean;
  can_update: boolean;
  release_tag?: string;
  /** いまの版の Release 名（Release のコミットでなければ空） */
  current_release_tag?: string;
  error: string;
  job?: { phase?: string; step?: string; error?: string; old_sha?: string; new_sha?: string };
}

/** Release の名前を短く（ControlDeck_v0.96 → v0.96）。名前が無ければコミットの短い形 */
export const versionName = (tag: string | undefined, sha: string | undefined) =>
  tag ? tag.replace(/^ControlDeck_/, "") : sha ? `コミット ${sha.slice(0, 7)}` : "不明";
interface AutoUpdateSettings { enabled: boolean; idle_minutes: number; check_interval_minutes: number; force: boolean; busy: string[]; gave_up?: string; stopped?: string; last_check?: { at: number; note: string } | null }

const useAutoUpdate = () => useQuery({
  queryKey: ["control-deck-auto-update"],
  queryFn: () => api<AutoUpdateSettings>("/system/control-deck-update/auto"),
  refetchInterval: 60000,
  retry: false,
});

export function AppAutoUpdateSummary() {
  const auto = useAutoUpdate().data;
  if (!auto) return null;
  const value = !auto.enabled ? "切（手動で更新）" : auto.force ? "入（見つけたらすぐ）" : `入（使われていない状態が ${auto.idle_minutes} 分続いたら）`;
  return (
    <Link to="/settings/schedule" data-testid="app-update-summary" className="mt-3 flex min-h-11 flex-wrap items-center gap-x-2 rounded-xl bg-zinc-50 px-3 text-xs dark:bg-zinc-800/40">
      <span className="min-w-0 flex-1 basis-40">自動で適用: {value}
        {auto.enabled && auto.stopped && <span className="block text-amber-600">{auto.stopped}</span>}</span>
      <span className="text-accent-700 dark:text-accent-300">自動の予定で変える ›</span>
    </Link>
  );
}

export function AppAutoUpdate() {
  const show = useToasts((state) => state.show);
  const qc = useQueryClient();
  const auto = useAutoUpdate();
  const { data } = useQuery({
    queryKey: ["control-deck-update"],
    queryFn: () => api<ControlDeckUpdateStatus>("/system/control-deck-update"),
    refetchInterval: (q) => ["scheduled", "running"].includes(q.state.data?.job?.phase ?? "") ? 10000 : 300000,
    retry: false,
  });
  const saveAuto = async (patch: Partial<AutoUpdateSettings>) => {
    try {
      await api("/system/control-deck-update/auto", { method: "PUT", json: patch });
      void qc.invalidateQueries({ queryKey: ["control-deck-auto-update"] });
      show(patch.enabled === false ? "自動適用を止めました。更新は手動で行います" : "保存しました");
    } catch (error) {
      show(error instanceof Error ? error.message : "保存できませんでした", "error");
    }
  };
  if (!auto.data) return null;
  return (
    <SettingsCard title="AONEXIS 本体の自動更新" testId="schedule-app-update">
      <div className="space-y-2">
          <label className="flex min-h-11 items-center justify-between gap-3">
            <span className="text-xs">使われていない時間に自動で適用する
              <span className="block text-[11px] text-zinc-500">LLM の推論・OpenCode のセッション・Job・Add-on の生成が無い状態が続いたら適用します。結果は「更新とバックアップ」の履歴と、次に開いた画面の知らせに出ます</span>
            </span>
            <input type="checkbox" checked={auto.data.enabled} onChange={(e) => void saveAuto({ enabled: e.target.checked })}
              aria-label="自動で適用する" className={switchClass} />
          </label>
          {auto.data.enabled && (
            <label className="flex min-h-11 items-center justify-between gap-3">
              <span className="text-xs">使われているときでも更新する
                <span className="block text-[11px] text-zinc-500">新しい Release を見つけたら、待たずにすぐ適用します。走っている AI チーム・Job・OpenCode は再起動で中断されます</span>
              </span>
              <input type="checkbox" checked={auto.data.force} onChange={(e) => void saveAuto({ force: e.target.checked })}
                aria-label="使われているときでも更新する" data-auto-update-force className={switchClass} />
            </label>
          )}
          {auto.data.enabled && !auto.data.force && (
            <label className="block text-xs">使われていない時間がこれだけ続いたら
              <select value={auto.data.idle_minutes} onChange={(e) => void saveAuto({ idle_minutes: Number(e.target.value) })}
                className="mt-1 min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900">
                {[5, 10, 30, 60, 120].map((m) => <option key={m} value={m}>{m} 分</option>)}
              </select>
            </label>
          )}
          {auto.data.enabled && auto.data.stopped && <p className="text-[11px] text-amber-600" data-auto-update-stopped>{auto.data.stopped}</p>}
          {auto.data.enabled && !auto.data.stopped && (
            <p className="text-[11px] text-zinc-500" data-auto-update-last>
              {auto.data.last_check
                ? `最後に確かめた時刻: ${new Date(auto.data.last_check.at * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}（${auto.data.last_check.note}）`
                : "起動してから、まだ確かめていません"}
            </p>
          )}
          {auto.data.enabled && !auto.data.stopped && (
            <p className="text-[11px] text-zinc-500" data-auto-update-wait>
              {auto.data.gave_up && auto.data.gave_up === data?.remote_sha
                ? `${versionName(data.release_tag, data.remote_sha)} は続けて失敗したため、自動では更新しません。次の Release から再開します。「本体を更新」で今すぐ試せます`
                : auto.data.force
                ? `新しい Release は ${auto.data.check_interval_minutes} 分ごとに確認し、見つけたらすぐ適用します`
                : !data?.update_available
                ? `新しい Release は ${auto.data.check_interval_minutes} 分ごとに確認します。見つけたら、使われていない状態が ${auto.data.idle_minutes} 分続いた時点で適用します`
                : auto.data.busy.length ? `${versionName(data.release_tag, data.remote_sha)} の適用を待っています: ${auto.data.busy.join("、")}`
                : `${versionName(data.release_tag, data.remote_sha)} は、使われていない状態が ${auto.data.idle_minutes} 分続けば適用します`}
            </p>
          )}
        </div>
    </SettingsCard>
  );
}
