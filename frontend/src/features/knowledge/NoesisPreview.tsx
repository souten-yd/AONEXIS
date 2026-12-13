/** Noesis だけにある資料をその場で見る小さなシート（探すの結果・資料の一覧の講座・参照コード・ベンチマークが同じ開き方を使う）。 */
import { Link } from "react-router-dom";
import { useNoesisArticle, useNoesisThing } from "../../api/newsNoesis";
import type { SearchHit } from "../../api/searchApi";
import { BottomSheet, Skeleton, secondaryButtonClass } from "../../components/ui";

/** Noesis だけにある結果を、その場で見る。記事と物は Noesis の読む API で中身を引く。出来事・公開の文書は検索が返した要点だけ。 */
export type NoesisPreviewHit = Pick<SearchHit, "noesisRef" | "title" | "titleJa" | "media" | "date" | "url" | "excerpt" | "summary"> & {
  /** 資料の種類の名前（講座・参照コード・ベンチマーク）・識別子・守る資料の印（資料の一覧から開くとき） */
  kindLabel?: string; ident?: string; localOnly?: boolean;
};

export function NoesisPreview({ hit, onClose }: { hit: NoesisPreviewHit; onClose: () => void }) {
  const bare = hit.noesisRef.includes(":") && !hit.noesisRef.startsWith("k:") ? hit.noesisRef.slice(hit.noesisRef.indexOf(":") + 1) : hit.noesisRef;
  const m = /^([dt])(\d+)$/.exec(bare);
  const article = useNoesisArticle(m?.[1] === "d" ? Number(m[2]) : null);
  const thing = useNoesisThing(m?.[1] === "t" ? Number(m[2]) : null);
  const item = article.data?.ok ? article.data.item : null;
  const th = thing.data?.ok ? thing.data.thing : null;
  const url = item?.url || hit.url;
  const loading = article.isLoading || thing.isLoading;
  const body = item ? item.summary_ja || item.gist || item.summary || item.body : th ? th.definition : "";
  return (
    <BottomSheet title={item?.title_ja || hit.titleJa || hit.title || "Noesis の資料"} onClose={onClose} wide>
      <div className="space-y-3 pb-2" data-testid="noesis-preview">
        <p className="flex flex-wrap items-center gap-2 text-xs text-zinc-500">
          <span className="rounded-md border border-teal-300 px-1.5 py-px text-[10px] font-medium text-teal-700 dark:border-teal-700 dark:text-teal-300">Noesis</span>
          {hit.kindLabel && <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-[11px] font-medium text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200">{hit.kindLabel}</span>}
          {hit.localOnly && <span className="rounded-md border border-amber-300 bg-amber-50 px-1.5 py-px text-[10px] font-medium text-amber-800 dark:border-amber-700 dark:bg-amber-500/10 dark:text-amber-200" title="クラウドの AI へ出しません（手元の AI だけ）">守る資料</span>}
          {hit.media && <span>{hit.media}</span>}{hit.date && <span className="num">{hit.date}</span>}
        </p>
        {hit.ident && <p className="num break-all font-mono text-[11px] text-zinc-500">{hit.ident}</p>}
        {(item?.title_ja || hit.titleJa) && (item?.title || hit.title) && <p className="text-xs text-zinc-500 [overflow-wrap:anywhere]">{item?.title || hit.title}</p>}
        {loading ? <Skeleton className="h-24" /> : (
          <p className="whitespace-pre-wrap text-sm leading-relaxed [overflow-wrap:anywhere]">{body || hit.excerpt || hit.summary || "この結果は題名だけです。"}</p>
        )}
        <p className="text-[11px] leading-relaxed text-zinc-500">この資料は Noesis（第二の脳）にあり、手元の Knowledge には入っていません。</p>
        <div className="flex flex-wrap gap-2">
          {url && <a className={secondaryButtonClass} href={url} target="_blank" rel="noreferrer">元のページを開く</a>}
          <Link className={secondaryButtonClass} to={th ? `/news?tab=map&thing=${th.id}` : "/news"} onClick={onClose}>News で見る</Link>
        </div>
      </div>
    </BottomSheet>
  );
}
