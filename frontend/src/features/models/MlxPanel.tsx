/** MLX（Apple シリコンの Mac。mlx-vlm のサーバー）のモデル登録と個別設定。
 *
 *  目録・フォルダからの登録・設定は共通部品（RuntimeCatalog / RuntimeRegisterFromFile / RuntimeSettings）に任せる。
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { BottomSheet } from "../../components/ui";
import { useExpert } from "../commander/TeamRoles";
import { DisplayNameField } from "./DisplayNameField";
import { CopyText, FileName, ModelStatusSummary, SettingsGroup, secondaryButton } from "./formControls";
import { RuntimeCatalog } from "./RuntimeCatalog";
import { RuntimeRegisterFromFile } from "./RuntimeRegisterFromFile";
import { RuntimeSettings } from "./RuntimeSettings";
import { applyInspectValues, nextPort, type SettingValues } from "./runtimeSettingValues";

interface MlxInstance {
  alias: string; model_path: string; port: number; context: number; max_num_seqs: number;
  on_demand_start: boolean; idle_exclude: boolean; auto_start: boolean; loaded?: boolean;
}
interface MlxState {
  runtime: { installed: boolean; version: string; warning: string };
  instances: MlxInstance[];
}

const useMlxState = () => useQuery({
  queryKey: ["mlx-instances"], refetchInterval: 5000, queryFn: () => api<MlxState>("/models/mlx/instances"),
});

export function MlxRegisterPanel({ onDone, initial, running = false }: {
  onDone: () => void; initial?: MlxInstance; running?: boolean;
}) {
  const expert = useExpert();
  const { data: state } = useMlxState();
  const [values, setValues] = useState<SettingValues>({});
  const port = nextPort(8100, (state?.instances ?? []).map((item) => item.port));
  const chosen = initial || values.model_path;

  if (!initial && state && !state.runtime.installed) {
    return <div className="space-y-3">
      <div className="space-y-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
        <p>MLX はまだ入っていません。導入すると、下の目録から取得して使えます。</p>
        <Link to="/settings/features" onClick={onDone} className={`${secondaryButton} inline-flex items-center`}>機能と拡張で導入する</Link>
      </div>
      <RuntimeCatalog runtime="mlx" expert={expert} />
    </div>;
  }

  const modelSlot = initial ? undefined : <div className="space-y-3">
    <SettingsGroup title="目録から取得" description="止めても続きから再開できます" collapsible defaultOpen>
      <RuntimeCatalog runtime="mlx" expert={expert} onRegister={(path, entry) =>
        setValues((current) => ({ ...current, model_path: path, alias: entry.id.replace(/^mlx-/, ""), port }))} />
    </SettingsGroup>
    <SettingsGroup title="手元のフォルダから登録" description="MLX 形式（config.json と safetensors）のフォルダを選びます" collapsible defaultOpen={false}>
      <RuntimeRegisterFromFile runtime="mlx" mode="dir" disabled={running} expert={expert}
        onRegistered={(info, alias) =>
          setValues((current) => ({ ...applyInspectValues(current, info.metadata, "mlx"), model_path: info.path, alias, port }))} />
    </SettingsGroup>
  </div>;

  return <div className="space-y-3">
    {!chosen ? modelSlot : <RuntimeSettings runtime="mlx" expert={expert} disabled={running}
      initial={initial ? { ...initial } : undefined} values={values} onValuesChange={setValues} onDone={onDone}
      save={initial ? async (body) => {
        await api(`/models/mlx/instances/${encodeURIComponent(initial.alias)}`, { method: "PUT", json: { ...body, alias: initial.alias } });
      } : undefined}
      note={running
        ? <p className="text-[11px] text-amber-700 dark:text-amber-300">稼働中は設定を変更できません。モデルを停止してから変更してください。</p>
        : initial ? undefined
          : <button type="button" onClick={() => setValues({})} className="min-h-11 text-xs text-zinc-500 underline">モデルを選び直す</button>} />}
  </div>;
}

export function MlxDetailSheet({ alias, onClose }: { alias: string; onClose: () => void }) {
  const { data } = useMlxState();
  const item = data?.instances.find((model) => model.alias === alias);
  const [showLog, setShowLog] = useState(false);
  const { data: log } = useQuery({
    queryKey: ["mlx-log", alias], enabled: showLog, refetchInterval: showLog ? 5000 : false,
    queryFn: () => api<{ log: string }>(`/models/mlx/instances/${encodeURIComponent(alias)}/log`),
  });
  return <BottomSheet title={`${alias} · 個別設定`} onClose={onClose} wide>
    {item ? <div className="space-y-3">
      <DisplayNameField runtime="mlx" alias={alias} />
      <ModelStatusSummary running={!!item.loaded}
        lockedNote={item.loaded ? "稼働中は設定を変更できません。アンロードしてから変更してください。" : undefined}
        rows={[
          ["ランタイム", `MLX（mlx-vlm ${data?.runtime.version ?? ""}）`],
          ["モデル", <FileName path={item.model_path} />],
          ["ゲートウェイでの名前", <CopyText text={item.alias} />],
        ]}
        action={<button type="button" onClick={() => setShowLog((v) => !v)}
          className="rounded-md border border-zinc-300 px-2 py-1 text-[11px] dark:border-zinc-600">{showLog ? "ログを閉じる" : "ログ"}</button>} />
      {showLog && <pre className="max-h-56 overflow-auto rounded-xl bg-zinc-950 p-3 text-[11px] leading-relaxed text-zinc-200">{log?.log || "（まだありません）"}</pre>}
      <MlxRegisterPanel key={alias} initial={item} running={!!item.loaded} onDone={onClose} />
    </div> : <p className="text-sm text-zinc-500">モデルを読み込み中です</p>}
  </BottomSheet>;
}
