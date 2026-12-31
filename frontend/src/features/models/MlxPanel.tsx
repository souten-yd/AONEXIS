/** MLX（Apple シリコンの Mac。mlx-vlm のサーバー）のモデル登録と個別設定。
 *
 *  目録・フォルダからの登録・設定は共通部品（RuntimeCatalog / RuntimeRegisterFromFile / RuntimeSettings）に任せる。
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useExpert } from "../commander/TeamRoles";
import { FileName, SettingsGroup, secondaryButton } from "./formControls";
import { ProcessModelSheet, useProcessState, type ProcessInstance } from "./ProcessModelSheet";
import { RuntimeCatalog } from "./RuntimeCatalog";
import { RuntimeRegisterFromFile } from "./RuntimeRegisterFromFile";
import { RuntimeSettings } from "./RuntimeSettings";
import { applyInspectValues, nextPort, type SettingValues } from "./runtimeSettingValues";

interface MlxInstance extends ProcessInstance { model_path: string }

export function MlxRegisterPanel({ onDone }: { onDone: () => void }) {
  const expert = useExpert();
  const { data: state } = useProcessState("mlx");
  const [values, setValues] = useState<SettingValues>({});
  const port = nextPort(8100, (state?.instances ?? []).map((item) => item.port));

  if (state && !state.runtime.installed) {
    return <div className="space-y-3">
      <div className="space-y-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
        <p>MLX はまだ入っていません。導入すると、下の目録から取得して使えます。</p>
        <Link to="/settings/features" onClick={onDone} className={`${secondaryButton} inline-flex items-center`}>機能と拡張で導入する</Link>
      </div>
      <RuntimeCatalog runtime="mlx" expert={expert} />
    </div>;
  }

  const modelSlot = <div className="space-y-3">
    <SettingsGroup title="目録から取得" description="止めても続きから再開できます" collapsible defaultOpen>
      <RuntimeCatalog runtime="mlx" expert={expert} onRegister={(path, entry) =>
        setValues((current) => ({ ...current, model_path: path, alias: entry.id.replace(/^mlx-/, ""), port }))} />
    </SettingsGroup>
    <SettingsGroup title="手元のフォルダから登録" description="MLX 形式（config.json と safetensors）のフォルダを選びます" collapsible defaultOpen={false}>
      <RuntimeRegisterFromFile runtime="mlx" mode="dir" expert={expert}
        onRegistered={(info, alias) =>
          setValues((current) => ({ ...applyInspectValues(current, info.metadata, "mlx"), model_path: info.path, alias, port }))} />
    </SettingsGroup>
  </div>;

  return <div className="space-y-3">
    {!values.model_path ? modelSlot : <RuntimeSettings runtime="mlx" expert={expert} values={values} onValuesChange={setValues} onDone={onDone}
      note={<button type="button" onClick={() => setValues({})} className="min-h-11 text-xs text-zinc-500 underline">モデルを選び直す</button>} />}
  </div>;
}

export function MlxDetailSheet({ alias, onClose }: { alias: string; onClose: () => void }) {
  return <ProcessModelSheet<MlxInstance> runtime="mlx" alias={alias} label={(version) => `MLX（mlx-vlm ${version}）`}
    rows={(item) => [["モデル", <FileName path={item.model_path} />]]} onClose={onClose} />;
}
