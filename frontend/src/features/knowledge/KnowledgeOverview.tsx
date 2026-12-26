/** 書庫の今（PC だけ）: 手元の資料の件数・種類ごとの内訳・新しく入った資料・守りの決まり・次の一手。
 *  - variant="side": 「探す」の脇の列（作業の机の文脈の列）。
 *  - variant="detail": 「資料」で何も選んでいないときの右（一覧＋詳細の「まとめ」）。右を空のままにしない。
 *  値は「探す」の入口と同じ問い合わせ（knowledge-search-overview）を使い回す。新しい取得は増やさない。 */
import { useQuery } from "@tanstack/react-query";
import type { LibraryCategory } from "../../api/knowledge";
import { searchApi } from "../../api/searchApi";
import { IconChevronRight } from "../../components/icons";
import { Skeleton } from "../../components/ui";
import { FlowEntry } from "./FlowEntry";
import { CATEGORIES, CategoryBadge } from "./library/parts";

export function KnowledgeOverview({ variant, onBrowse, onOpen, onAdd }: {
  variant: "side" | "detail";
  onBrowse: (category: LibraryCategory) => void;
  /** 手元の資料を開く（variant="detail" で、新しく入った資料から） */
  onOpen?: (ref: string) => void;
  onAdd: () => void;
}) {
  const overview = useQuery({ queryKey: ["knowledge-search-overview"], queryFn: () => searchApi.overview(8), staleTime: 60_000,
    refetchInterval: (q) => (q.state.data?.remote === "loading" ? 3_000 : false) });
  const data = overview.data;
  const kinds = CATEGORIES.filter(([id]) => (data?.counts[id] ?? 0) > 0);
  const top = Math.max(1, ...kinds.map(([id]) => data?.counts[id] ?? 0));
  const detail = variant === "detail";
  const newest = (data?.recent ?? []).filter((hit) => hit.localRef).slice(0, detail ? 6 : 0);
  return (
    <div data-testid="knowledge-overview" data-variant={variant} className={`lx-enter ${detail ? "grid gap-10 pt-2 min-[1700px]:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] min-[1700px]:gap-16" : "space-y-8"}`}>
      <div className="space-y-8">
        <section aria-label="書庫の今">
          <p className="lx-eyebrow">書庫の今</p>
          <div className="lx-stat mt-3" data-size={detail ? "lg" : undefined}>
            <span className="v">{data ? data.total.toLocaleString() : "—"}<small>件の資料</small></span>
          </div>
          {detail && <p className="mt-4 max-w-md text-[13.5px] leading-7 text-zinc-600 dark:text-zinc-400">左の一覧から選ぶと、ここに本文・概要・要点が並びます。種類を選ぶと、その種類の列と絞り込みに変わります。</p>}
        </section>

        <section aria-label="種類ごとの内訳" className="lx-section">
          <div className="lx-section-h"><h2>種類</h2></div>
          {!data ? <Skeleton className="h-28" /> : kinds.length === 0 ? (
            <div className="lx-empty !py-2">
              <p className="lx-empty-d">まだ資料がありません。入れると、種類ごとにここへ並びます。</p>
              <div className="lx-empty-acts"><button type="button" className="lx-btn" data-primary="" onClick={onAdd}>資料を入れる</button></div>
            </div>
          ) : (
            <ul className="grid gap-1">
              {kinds.map(([id, label]) => (
                <li key={id}>
                  <button type="button" onClick={() => onBrowse(id)} aria-label={`${label} ${data.counts[id] ?? 0} 件の一覧を開く`} data-kind={id}
                    className="group grid w-full grid-cols-[5.5rem_minmax(0,1fr)_auto_auto] items-center gap-3 rounded-lg px-2 py-2 text-left text-[13px] transition-colors hover:bg-zinc-900/[0.05] dark:hover:bg-white/[0.05]">
                    <span className="truncate text-zinc-700 dark:text-zinc-200">{label}</span>
                    <span className="lx-bar" aria-hidden><i style={{ "--p": ((data.counts[id] ?? 0) / top).toFixed(3) } as React.CSSProperties} /></span>
                    <span className="num w-10 text-right font-medium">{(data.counts[id] ?? 0).toLocaleString()}</span>
                    <IconChevronRight aria-hidden className="text-zinc-400 transition-transform group-hover:translate-x-0.5" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section aria-label="守りの決まり" className="lx-section">
          <div className="lx-section-h"><h2>守り</h2></div>
          <ul className="grid gap-2.5 text-xs leading-relaxed text-zinc-600 dark:text-zinc-400">
            <li className="flex items-baseline gap-2.5"><span className="lx-tag shrink-0" data-tone="lock">守る資料</span><span>手元の AI だけが読みます。クラウドの AI へは出しません。</span></li>
            <li className="flex items-baseline gap-2.5"><span className="lx-tag shrink-0" data-tone="metal">Noesis</span><span>姉妹アプリから届いた資料です。出どころの印が付きます。</span></li>
          </ul>
        </section>
      </div>

      <div className="space-y-8">
        {newest.length > 0 && onOpen && (
          <section aria-label="新しく入った資料（まとめ）" className="lx-section">
            <div className="lx-section-h"><h2>新しく入った資料</h2></div>
            <ul className="grid gap-0.5">
              {newest.map((hit) => (
                <li key={hit.ref}>
                  <button type="button" className="lx-row" onClick={() => onOpen(hit.localRef)}>
                    <span className="flex min-w-0 items-center gap-2 text-xs text-zinc-500"><CategoryBadge category={hit.kind} />{hit.number && <span className="num truncate font-mono">{hit.number}</span>}</span>
                    <span className="mt-1 block truncate text-sm font-medium">{hit.titleJa || hit.title || "（題名なし）"}</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}
        <section aria-label="次の一手" className="lx-section">
          <div className="lx-section-h"><h2>次の一手</h2></div>
          <div className="grid grid-cols-[minmax(0,1fr)] gap-2">
            <FlowEntry compact />
            <button type="button" onClick={onAdd} className="group flex min-h-11 items-center gap-2 rounded-xl border border-zinc-200 px-3 text-left text-xs text-zinc-600 transition-colors hover:border-zinc-400 dark:border-zinc-800 dark:text-zinc-300 dark:hover:border-zinc-600">
              <span className="min-w-0 flex-1 truncate"><span className="font-medium text-zinc-800 dark:text-zinc-100">資料を入れる</span>　貼る・落とす・選ぶ・Web から集める</span>
              <IconChevronRight aria-hidden className="shrink-0 text-zinc-400 transition-transform group-hover:translate-x-0.5" />
            </button>
          </div>
          {detail && <p className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-500"><span><kbd className="lx-kbd">Esc</kbd> 詳細を閉じる</span><span><kbd className="lx-kbd">Ctrl K</kbd> どこへでも</span></p>}
        </section>
      </div>
    </div>
  );
}
