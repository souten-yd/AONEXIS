/** Maya の「拒否の除去（refusal ablation）」のモデルごとの既定の入／切。
 *  エンジンが対応するモデルだけで押せる。方向のファイルが無ければ入にする際に取得する。系列が対応しないモデルでは何も出さない。
 *  保存はすぐ効く（再起動なし。要求ごとの入／切は AI チャットの会話の設定で上書きできる）。既定は切。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useToasts } from "../../stores";
import { SettingsGroup, Toggle } from "./formControls";

export interface MayaAblateState { alias: string; available: boolean; supported: boolean; default: boolean; why: string; can_fetch?: boolean; running?: boolean }

export function MayaAblateSwitch({ alias, title }: { alias: string; title: string }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const url = `/features/maya-s/models/${encodeURIComponent(alias)}/ablate`;
  const { data } = useQuery({ queryKey: ["maya-ablate", alias], queryFn: () => api<MayaAblateState>(url) });
  const change = useMutation({
    mutationFn: (on: boolean) => api<MayaAblateState>(url, { method: "PUT", json: { on } }),
    onSuccess: async (result, on) => {
      qc.setQueryData(["maya-ablate", alias], result);
      await Promise.all([qc.invalidateQueries({ queryKey: ["models"] }), qc.invalidateQueries({ queryKey: ["maya-ablate", alias] })]);
      show(on ? `${title} の拒否の除去を入にしました` : `${title} の拒否の除去を切にしました`);
    },
    onError: (e) => show(e instanceof Error ? e.message : "切り替えられませんでした", "error"),
  });
  if (!data || !data.supported) return null;
  const fetching = change.isPending && !data.available;
  const canChange = data.available || (data.can_fetch === true && !data.running);
  return <SettingsGroup title="拒否の除去" description="モデルの拒否の方向を取り除いて答えさせます（既定は切）。会話ごと・要求ごとの指定がこの既定より優先されます">
    <div data-maya-ablate={alias}>
      <Toggle label={`${title} 拒否の除去`} value={data.default} disabled={!canChange || change.isPending} onChange={(v) => change.mutate(v)}
        hint={fetching ? "方向ファイルを取得・確認しています…" : data.available ? "入にした既定は、要求が指定しないときに使います" : data.running && data.can_fetch ? "初回取得はモデルを停止してから行ってください" : data.why} />
    </div>
  </SettingsGroup>;
}
