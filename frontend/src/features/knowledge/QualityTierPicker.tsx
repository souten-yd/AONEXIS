/** 取り込み品質の段の選択（速い・標準・高品質・最高）。説明と時間の目安つき。値は backend/app/knowledge/reader/tiers.py と対。
 *  value が空（"" ）のときは設定の既定を使う。段で変わるのは画像モデル（VLM）を使う範囲・回数・検証の厳しさだけ。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { knowledgeApi, type QualityTier } from "../../api/knowledge";
import { useToasts } from "../../stores";

export function useQualityTiers() {
  return useQuery({ queryKey: ["knowledge-ingest-quality"], queryFn: knowledgeApi.ingestQuality, staleTime: 30_000 });
}

export function QualityTierPicker({ value, onChange, legend = "取り込み品質", disabled }: { value: QualityTier["name"] | ""; onChange: (v: QualityTier["name"]) => void; legend?: string; disabled?: boolean }) {
  const { data } = useQualityTiers();
  if (!data) return null;
  const current = value || data.default;
  return (
    <fieldset className="space-y-1.5" data-testid="quality-tier-picker" disabled={disabled}>
      <legend className="mb-1 text-xs font-medium text-zinc-500">{legend}</legend>
      {data.tiers.map((t) => (
        <label key={t.name} className={`flex min-h-11 cursor-pointer items-start gap-3 rounded-xl border px-3 py-2 text-sm ${current === t.name ? "border-accent-600 bg-accent-600/5" : "border-zinc-200 dark:border-zinc-800"}`}>
          <input type="radio" name="ingest-quality" className="mt-1 h-4 w-4 shrink-0 accent-accent-600" checked={current === t.name} onChange={() => onChange(t.name)} />
          <span className="min-w-0">
            <span className="font-medium">{t.label}{t.name === data.default ? "（既定）" : ""}</span>
            <span className="block text-xs text-zinc-600 dark:text-zinc-300">{t.summary}</span>
            <span className="block text-xs text-zinc-500">目安: {t.eta}</span>
          </span>
        </label>
      ))}
      <p className="text-xs text-zinc-500">画像モデルはこの PC のものだけを使います（クラウドへは送りません）。購入した規格は画像モデルに渡しません。</p>
    </fieldset>
  );
}

/** PDF の取り込み品質の既定（全コレクション共通。取り込み・作り直しのときに選び直せる）。 */
export function QualityDefault({ disabled }: { disabled?: boolean }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const { data } = useQualityTiers();
  const set = useMutation({
    mutationFn: (v: string) => knowledgeApi.setIngestQuality(v),
    onSuccess: () => { show("PDF の取り込み品質の既定を保存しました"); qc.invalidateQueries({ queryKey: ["knowledge-ingest-quality"] }); },
    onError: (e) => show(e instanceof Error ? e.message : "保存に失敗しました", "error"),
  });
  if (!data) return null;
  return (
    <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-testid="quality-default">
      <QualityTierPicker legend="PDF の取り込み品質の既定（全コレクション共通）" value={data.default} onChange={(v) => set.mutate(v)} disabled={disabled} />
    </div>
  );
}
