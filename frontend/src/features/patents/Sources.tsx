/** 公開データの取得先（EPO・USPTO・OpenAlex・RSS・GDELT）。1 回だけ取得するシート。鍵は設定の「API キー」で入れる。
 *  検索語は外部の検索サービスへ送られる。送る直前にサーバーが案件の未公開の文章との重なりを自動で検査する
 *  （2026-11-21 R3-2。backend/app/knowledge/sources.py と patents/router.py「公開データの取得・ウォッチ」）。 */
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { patentsApi, type PatentSource } from "../../api/patents";
import { useToasts } from "../../stores";
import { BottomSheet, Skeleton, primaryButtonClass } from "../../components/ui";
import { blockedOf, errorText, input, type BlockedQuery } from "./shared";

export function useSources() {
  return useQuery({ queryKey: ["patent-sources"], queryFn: patentsApi.sources, staleTime: 30_000 });
}

/** 外部へ送ることの 1 行の説明（確認の操作は要らない。検査はサーバーが自動でする）。 */
export function OutboundNote() {
  return <p className="text-xs leading-relaxed text-zinc-500">検索語は外部の検索サービスへ送られます。案件の未公開の文章と重なる語は、自動で止めます</p>;
}

/** 止められたときの理由と、ワンタップの言い換え（キーワードに分けた形に置き換えて、そのまま送る）。 */
export function BlockedNotice({ blocked, busy, onUse }: { blocked: BlockedQuery; busy: boolean; onUse: (query: string) => void }) {
  return (
    <div role="alert" className="space-y-2 rounded-xl bg-amber-50 p-3 text-sm leading-relaxed text-amber-900 dark:bg-amber-900/20 dark:text-amber-100">
      <p className="break-words">{blocked.message}</p>
      {blocked.suggestion && (
        <>
          <p className="break-words rounded-lg bg-white/70 px-2 py-1 text-xs dark:bg-zinc-900/60">言い換えの案: {blocked.suggestion}</p>
          <button type="button" className={`${primaryButtonClass} w-full`} disabled={busy} onClick={() => onUse(blocked.suggestion!)}>この言い換えで送る</button>
        </>
      )}
    </div>
  );
}

/** 取得先の選択。鍵の無いものは選べない。 */
export function SourceSelect({ sources, value, onChange }: { sources: PatentSource[]; value: string; onChange: (v: string) => void }) {
  return (
    <select className={input} value={value} onChange={(e) => onChange(e.target.value)}>
      {sources.map((s) => (
        <option key={s.id} value={s.id} disabled={!s.ready}>{s.label}{s.ready ? "" : "（鍵が未設定）"}</option>
      ))}
    </select>
  );
}

export function firstReady(sources: PatentSource[] | undefined) {
  return sources?.find((s) => s.ready)?.id ?? "";
}

export function FetchSheet({ onClose, initialQuery = "" }: { onClose: () => void; /** 先に入れておく検索語（番号など） */ initialQuery?: string }) {
  const show = useToasts((s) => s.show);
  const { data } = useSources();
  const sources = data?.sources ?? [];
  const [source, setSource] = useState("");
  const [query, setQuery] = useState(initialQuery);
  const [limit, setLimit] = useState(25);
  const [blocked, setBlocked] = useState<BlockedQuery | null>(null);
  const chosen = sources.find((s) => s.id === (source || firstReady(sources)));
  const fetch = useMutation({
    mutationFn: (q: string) => patentsApi.fetchSource(chosen!.id, { query: q.trim(), limit }),
    onSuccess: () => { show("取得を始めました（Jobs で進み具合を見られます）"); onClose(); },
    onError: (e) => {
      const b = blockedOf(e);
      if (b) setBlocked(b); else show(errorText(e), "error");
    },
  });
  const ok = Boolean(chosen?.ready && query.trim() && limit >= 1 && limit <= 100);
  return (
    <BottomSheet title="公開データを取得" onClose={onClose}>
      {!data ? <Skeleton className="h-40" /> : (
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (ok) { setBlocked(null); fetch.mutate(query); } }}>
          <label className="block text-xs font-medium text-zinc-500">取得先
            <div className="mt-1"><SourceSelect sources={sources} value={chosen?.id ?? ""} onChange={setSource} /></div>
          </label>
          <label className="block text-xs font-medium text-zinc-500">検索語
            <input className={`${input} mt-1`} value={query} maxLength={500} placeholder={chosen?.hint} onChange={(e) => setQuery(e.target.value)} />
          </label>
          <label className="block text-xs font-medium text-zinc-500">件数（最大 100）
            <input className={`${input} mt-1 w-28`} type="number" min={1} max={100} inputMode="numeric" value={limit}
              onChange={(e) => setLimit(Number(e.target.value))} />
          </label>
          <OutboundNote />
          {blocked && <BlockedNotice blocked={blocked} busy={fetch.isPending}
            onUse={(q) => { setQuery(q); setBlocked(null); fetch.mutate(q); }} />}
          <button className={`${primaryButtonClass} w-full`} disabled={!ok || fetch.isPending}>取得する</button>
          <p className="text-xs text-zinc-500">取得した公報・論文は「公報」と分析に入ります。</p>
        </form>
      )}
    </BottomSheet>
  );
}
