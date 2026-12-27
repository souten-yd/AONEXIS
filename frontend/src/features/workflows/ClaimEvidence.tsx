/** DeepResearch 段 4: 主張ごとの根拠の箇所。主張の印（✓・△・↺・？）を押すと、根拠の抜粋・出典の番号・出典の中の位置が出る（PC は中央の窓・スマホは下からのシート）。
 *  データは research.verification.citation_stage.claims（サーバーが照合の結果から作る。画面は読むだけ）。無ければ何も出さない。 */
import { useState } from "react";
import { webUrl } from "../../api/machine";
import { BottomSheet } from "../../components/ui";
import type { SourceItem } from "./chatState";

export interface ClaimRow {
  id: string; text: string; verdict: string; action?: string | null; cited?: number[];
  evidence?: { n: number; quote: string; at: number; ok: boolean } | null;
}

const MARK: Record<string, { s: string; label: string; cls: string }> = {
  reattached: { s: "↺", label: "別の出典へ付け直した", cls: "bg-accent-100 text-accent-700 dark:bg-accent-950/60 dark:text-accent-300" },
  weakened: { s: "？", label: "根拠が確認できず弱めた", cls: "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200" },
  unsupported: { s: "？", label: "根拠を確認できず（本文は変えず一覧に記録）", cls: "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200" },
  aligned: { s: "≈", label: "文言を根拠に合わせた", cls: "bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-200" },
  partial: { s: "△", label: "一部だけ支持", cls: "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200" },
  supported: { s: "✓", label: "根拠を確認した", cls: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200" },
  removed: { s: "×", label: "根拠と合わないため本文から外した", cls: "bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-200" },
  missing: { s: "？", label: "根拠が見当たらない、または食い違う", cls: "bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-200" },
  open: { s: "—", label: "まだ確かめていない", cls: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300" },
};
const OF_VERDICT: Record<string, keyof typeof MARK> = {
  supported: "supported", derived: "supported", contradicted: "missing", not_found: "missing", not_checked: "open", unverifiable: "open",
};
const markOf = (c: ClaimRow) => MARK[c.action ?? ""] ?? MARK[OF_VERDICT[c.verdict] ?? "partial"];

export function ClaimEvidence({ claims, sources }: { claims?: ClaimRow[]; sources?: SourceItem[] }) {
  const [open, setOpen] = useState<ClaimRow | null>(null);
  if (!claims || claims.length === 0) return null;
  const src = open?.evidence ? sources?.[open.evidence.n - 1] : undefined;
  return (
    <details data-testid="claim-evidence" className="rounded-xl border border-zinc-200 bg-white px-2.5 py-2 dark:border-zinc-700 dark:bg-zinc-900">
      <summary className="cursor-pointer text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">主張ごとの根拠（{claims.length} 件・印を押すと抜粋）</summary>
      <ul className="mt-2 space-y-1.5">
        {claims.map((c) => {
          const m = markOf(c);
          return (
            <li key={c.id} className="flex min-w-0 items-start gap-2 text-xs leading-relaxed">
              <button type="button" data-testid="claim-mark" aria-label={`${m.label}: 根拠を見る`} onClick={() => setOpen(c)}
                className={`mt-0.5 inline-flex h-7 min-w-7 shrink-0 items-center justify-center rounded-full text-[12px] font-semibold ${m.cls}`}>{m.s}</button>
              <span className="min-w-0 [overflow-wrap:anywhere]">{c.text}</span>
            </li>
          );
        })}
      </ul>
      {open && (
        <BottomSheet title="この主張の根拠" onClose={() => setOpen(null)}>
          <div className="space-y-3 pb-3 text-sm" data-testid="claim-sheet">
            <p className="leading-relaxed [overflow-wrap:anywhere]">{open.text}</p>
            <p className="text-xs text-zinc-500">{markOf(open).label}</p>
            {open.evidence ? (
              <section className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
                <p className="font-medium [overflow-wrap:anywhere]">出典 [{open.evidence.n}] {src?.title ?? ""}</p>
                <blockquote data-testid="claim-quote" className="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap border-l-2 border-zinc-300 pl-2 text-xs leading-relaxed [overflow-wrap:anywhere] dark:border-zinc-600">{open.evidence.quote}</blockquote>
                <p className="mt-1 text-[11px] text-zinc-500">{open.evidence.at >= 0 ? `出典の本文の ${open.evidence.at} 文字目` : "出典の本文の中の位置は特定できません"}{open.evidence.ok ? "" : "（抜粋が本文に見当たらない）"}</p>
                {src && webUrl(src.url) && <a href={webUrl(src.url)} target="_blank" rel="noopener noreferrer" className="mt-2 inline-flex min-h-11 items-center text-xs text-accent-700 underline dark:text-accent-300">出典を開く</a>}
              </section>
            ) : <p className="text-xs text-zinc-500">この主張には、確認できた根拠の箇所がありません。</p>}
          </div>
        </BottomSheet>
      )}
    </details>
  );
}
