/** Splash（Apple シリコン用の推論サーバー）の個別設定。モデルの登録と起動の引数は Mac 側の常駐が持つので、
 *  ここで変えられるのは「Mac の起動と一緒に動かすか」だけ。ほかは今の状態を見せる。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { BottomSheet } from "../../components/ui";
import { useAuth, useToasts } from "../../stores";
import { CopyText, ModelStatusSummary, SettingsGroup, Toggle } from "./formControls";

interface SplashDetail {
  alias: string; name: string; quantization: string; port: number; slots: number;
  loaded: boolean; registered: boolean; controllable: boolean; autostart: boolean; selected: boolean;
  status: { context?: number; memory_bytes?: number; memory_limit_bytes?: number; idle_release_seconds?: number; released?: boolean };
}

const gb = (bytes?: number) => (bytes ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : "—");

export function SplashDetailSheet({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const can = useAuth((s) => s.can);
  const { data } = useQuery({ queryKey: ["splash"], queryFn: () => api<SplashDetail | null>("/models/splash"), refetchInterval: 5000 });
  const save = useMutation({
    mutationFn: (autostart: boolean) => api<SplashDetail | null>("/models/splash", { method: "PUT", json: { autostart } }),
    onSuccess: (next) => { qc.setQueryData(["splash"], next); show(next?.autostart ? "自動で起動します" : "自動では起動しません"); },
    onError: (e) => show(e instanceof Error ? e.message : "変更できませんでした", "error"),
  });
  const status = data?.status ?? {};
  return <BottomSheet title={`${data?.name ?? "Splash"} · 個別設定`} onClose={onClose} wide>
    {data ? <div className="space-y-3">
      <ModelStatusSummary running={data.loaded} rows={[
        ["ランタイム", `Splash（この Mac）${data.selected ? " · 既定" : ""}`],
        ["量子化", data.quantization || "—"],
        ["文脈の上限", status.context ? `${Math.round(status.context / 1024)}k` : "—"],
        ["同時に答える数", String(data.slots)],
        ["メモリ", status.released ? "使っていないので解放中（次の会話で読み直します）" : `${gb(status.memory_bytes)} / 上限 ${gb(status.memory_limit_bytes)}`],
        ["ゲートウェイでの名前", <CopyText text={data.alias} />],
      ]} />
      <SettingsGroup title="起動と停止" description={status.idle_release_seconds
        ? `${Math.round(status.idle_release_seconds / 60)} 分使わないと、動かしたままメモリだけを空けます` : undefined}>
        {data.registered
          ? <Toggle label="Mac の起動と一緒に動かす" hint="ログインしたときに自動で起動します。切にしても、今動いているものは止まりません"
            value={data.autostart} disabled={save.isPending || !can("workflows.edit")} onChange={(v) => save.mutate(v)} />
          : <p className="text-[11px] text-zinc-500">この Splash は自動起動に登録されていません。</p>}
        {data.controllable && <p className="text-[11px] text-zinc-500">アンロードしても、次に使うと起動します。</p>}
        {!data.controllable && <p className="text-[11px] text-zinc-500">今の AONEXIS の動かし方では、ここからロード・アンロードできません。</p>}
      </SettingsGroup>
    </div> : <p className="text-sm text-zinc-500">読み込み中です</p>}
  </BottomSheet>;
}
