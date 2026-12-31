/** Mac で常駐として動くモデル（MLX・Splash）の個別設定。状態・ログ・設定の欄を、どちらも同じ形で出す。 */
import { type ReactNode, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { BottomSheet } from "../../components/ui";
import { useExpert } from "../commander/TeamRoles";
import { DisplayNameField } from "./DisplayNameField";
import { CopyText, ModelStatusSummary } from "./formControls";
import { RuntimeSettings } from "./RuntimeSettings";
import type { SettingValues } from "./runtimeSettingValues";

export type ProcessRuntime = "mlx" | "splash";
export interface ProcessInstance { alias: string; port: number; loaded?: boolean }
export interface ProcessState<T extends ProcessInstance> {
  runtime: { installed: boolean; version: string; warning: string };
  instances: T[];
}

export const useProcessState = <S extends ProcessState<ProcessInstance>>(runtime: ProcessRuntime) => useQuery({
  queryKey: [`${runtime}-instances`], refetchInterval: 5000, queryFn: () => api<S>(`/models/${runtime}/instances`),
});

export function ProcessModelSheet<T extends ProcessInstance>({ runtime, alias, label, rows, onClose }: {
  runtime: ProcessRuntime; alias: string; label: (version: string) => string; rows: (item: T) => Array<[string, ReactNode]>; onClose: () => void;
}) {
  const expert = useExpert();
  const { data, isLoading } = useProcessState<ProcessState<T>>(runtime);
  const item = data?.instances.find((model) => model.alias === alias);
  const running = !!item?.loaded;
  const [showLog, setShowLog] = useState(false);
  const path = `/models/${runtime}/instances/${encodeURIComponent(alias)}`;
  const { data: log } = useQuery({
    queryKey: [`${runtime}-log`, alias], enabled: showLog, refetchInterval: showLog ? 5000 : false,
    queryFn: () => api<{ log: string }>(`${path}/log`),
  });
  return <BottomSheet title={`${alias} · 個別設定`} onClose={onClose} wide>
    {item ? <div className="space-y-3">
      <DisplayNameField runtime={runtime} alias={alias} />
      <ModelStatusSummary running={running}
        lockedNote={running ? "稼働中は設定を変更できません。アンロードしてから変更してください。" : undefined}
        rows={[["ランタイム", label(data?.runtime.version ?? "")], ...rows(item), ["ゲートウェイでの名前", <CopyText text={item.alias} />]]}
        action={<button type="button" onClick={() => setShowLog((v) => !v)}
          className="rounded-md border border-zinc-300 px-2 py-1 text-[11px] dark:border-zinc-600">{showLog ? "ログを閉じる" : "ログ"}</button>} />
      {showLog && <pre className="max-h-56 overflow-auto rounded-xl bg-zinc-950 p-3 text-[11px] leading-relaxed text-zinc-200">{log?.log || "（まだありません）"}</pre>}
      <RuntimeSettings key={alias} runtime={runtime} expert={expert} disabled={running} initial={{ ...item } as SettingValues} onDone={onClose}
        save={async (body) => { await api(path, { method: "PUT", json: { ...body, alias } }); }} />
    </div> : <p className="text-sm text-zinc-500">{isLoading ? "モデルを読み込み中です" : "このモデルの登録はもうありません。一覧を開き直してください"}</p>}
  </BottomSheet>;
}
