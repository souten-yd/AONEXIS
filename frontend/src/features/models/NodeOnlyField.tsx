/** モデルごとの設定「この PC では動かさない（別の機械のノードだけで使う）」。既定は切。
 *  入のモデルは、ゲートウェイがこの PC へ回さず、自動でも載せない。ノードがゲーム中・応答なしのときは「あとで再試行」を返す。
 *  2026-12-20 利用者「ゲーム PC 側へ委譲したい。メイン PC は別で使いたい」。細かい設定なのでエキスパートで開く（入のときは常に出す）。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";

export const NODE_ONLY_KEY = ["models", "node-only"];

export function useNodeOnlyAliases(): string[] {
  const { data } = useQuery({ queryKey: NODE_ONLY_KEY, queryFn: () => api<{ aliases: string[] }>("/models/node-only") });
  return data?.aliases ?? [];
}

export function NodeOnlyField({ alias }: { alias: string }) {
  const expert = useExpert();
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const on = useNodeOnlyAliases().includes(alias);
  const save = useMutation({
    mutationFn: (enabled: boolean) => api<{ enabled: boolean }>(`/models/node-only/${encodeURIComponent(alias)}`, { method: "PUT", json: { enabled } }),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: NODE_ONLY_KEY });
      show(r.enabled ? "この PC では動かさない設定にしました" : "この PC でも動かす設定に戻しました");
    },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  if (!expert && !on) return null;
  return (
    <div className="rounded-2xl border border-zinc-200 p-3 dark:border-zinc-800">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium">この機械では動かさない（別の機械だけで使う）</p>
          <p className="mt-1 text-[11px] text-zinc-500">
            入にすると、このモデルの依頼は登録した別の機械だけへ回し、この機械では自動で起動しません。
            別の機械がゲーム中のとき・応答が無いときは、この機械へ落とさず「あとで再試行」を返します。枠（並列数）が埋まっているあいだは、空くまで待ちます。
          </p>
          <p className="mt-1 text-[11px] text-zinc-500" data-testid="node-only-usage-hint">
            作業ごとに分けたいとき（例: 会話は 1 台、Add-on は別の 1 台）は、<Link to="/settings/placement" state={{ anchor: "[data-testid='usage-placement']" }} className="font-semibold text-accent-700 underline dark:text-accent-400">仕事の配り方</Link> で選びます。
          </p>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-label="この PC では動かさない" disabled={save.isPending}
          onClick={() => save.mutate(!on)}
          className={`relative mt-0.5 h-7 w-12 shrink-0 rounded-full transition-colors disabled:opacity-40 ${on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-700"}`}>
          <span className={`absolute top-0.5 h-6 w-6 rounded-full bg-white shadow transition-all ${on ? "left-[22px]" : "left-0.5"}`} />
        </button>
      </div>
    </div>
  );
}
