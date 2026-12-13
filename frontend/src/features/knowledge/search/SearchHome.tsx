/** Knowledge の「探す」: 文書（特許・規格・論文・一般）・知識（承認済みの知識エッセンス）・ニュースを 1 つの窓から探す。
 *  言葉で探す窓は Knowledge の中でここだけ（2026-12-02 の整理。「知識の横断」「規格」タブの検索と「資料」の検索窓をまとめた）。
 *
 *  - 知識の結果は「比べる台」にのせ（別の文献 2〜3 件）、種類ごとの表で比べる（旧「知識の横断」の比較）。
 *  - 結果を押すと文書のシート（本文・分析・知識マップ）。そこから「資料」の詳細へ行ける。
 *  - 何も探していないときは入口を出す（最近の検索・例の問い・分野ごとの件数・新しく入った資料）。「何も無い画面」にしない。
 *  - 探している間・結果・0 件・エラーは、それぞれ別の見せ方にする（どの状態か一目で分かるように）。
 *  - 種類のタブに当たった件数を出し、結果は種類ごとの要点（特許: 番号・出願人・課題／規格: 発行元・番号・版・適用範囲／
 *    ニュース: 媒体・日付・訳）と、当たった所の抜粋（強調つき）を出す。API が返さない項目は出さない（空欄を作らない）。
 *  - 探した言葉と種類は URL（q・kind）に持つ。戻るで入口へ戻れ、ほかのタブから戻っても結果が残る。
 *  - 検索の呼び出しは api/searchApi.ts の 1 か所（串刺し検索 GET /api/v1/search）。
 *  - 2026-12-04 の作り直し（docs/design-knowledge-ux.md）: 結果の 1 件ごとに出どころ（手元・Noesis）と守る資料の印を出す。
 *    Noesis に問うたか・問わなかった理由を 1 行で言う。結果は 20 件ずつ「続きを読み込む」（30 件で止まらない）。
 *    Noesis だけにある結果は、その場の小さなシート（題・要点・元のページ）で開く。
 *  見た目は「資料」（library/）と同じ部品・同じ言葉（検索窓・札・一覧の箱・破線の知らせ）。 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { ESSENCE_KINDS, RELATION_LABEL, type CrossItem, type LibraryCategory } from "../../../api/knowledge";
import { SEARCH_SCOPES, TECH_KINDS, TECH_LABEL, searchApi, type NoesisState, type SearchHit, type SearchScope, type TechKind } from "../../../api/searchApi";
import { useNoesisArticle, useNoesisThing } from "../../../api/newsNoesis";
import { useExpert } from "../../../components/ExpertSwitch";
import { IconChevronRight, IconSearch, IconX } from "../../../components/icons";
import { BottomSheet, Skeleton, secondaryButtonClass } from "../../../components/ui";
import { useToasts } from "../../../stores";
import { DocumentSheet } from "../DocumentSheet";
import { CompareTable, EssenceCard, MAX_COMPARE } from "../EssenceCompare";
import { FlowEntry } from "../FlowEntry";
import { CATEGORIES, CategoryBadge, Highlight, StatusBadge } from "../library/parts";
import { clearSearches, forgetSearch, rememberSearch, rememberTechKinds, rememberedTechKinds, useRecentSearches } from "./recentSearches";

const SCOPE_IDS = SEARCH_SCOPES.map(([id]) => id);
const SCOPE_LABEL: Record<string, string> = Object.fromEntries(SEARCH_SCOPES);
/** 例の問い。番号は、手元の資料に実在する番号（新しく入った資料）があればそれに差し替える。 */
const EXAMPLES: ReadonlyArray<{ kind: "patent" | "standard" | "word"; label: string; query: string }> = [
  { kind: "patent", label: "特許番号", query: "US6285999B1" },
  { kind: "standard", label: "規格番号", query: "AC 20-115D" },
  { kind: "word", label: "言葉", query: "静電気放電 試験レベル" },
  { kind: "word", label: "言葉", query: "ソフトウェア 開発保証" },
];
const heading = "text-xs font-medium text-zinc-500 dark:text-zinc-400";
const chip = "inline-flex min-h-11 max-w-full items-center gap-1.5 rounded-full border border-zinc-200 bg-white px-3 text-left text-sm text-zinc-700 transition hover:border-zinc-400 md:min-h-9 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-500";
const box = "overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-sm dark:border-zinc-800 dark:bg-zinc-900";

export function SearchHome({ onBrowse }: {
  /** 「資料」の分類の一覧を開く */
  onBrowse: (category: LibraryCategory) => void;
}) {
  const show = useToasts((st) => st.show);
  const [params, setParams] = useSearchParams();
  const q = (params.get("q") ?? "").trim();
  const scope: SearchScope = SCOPE_IDS.includes(params.get("kind") as SearchScope) ? params.get("kind") as SearchScope : "all";
  const essenceKind = scope === "essence" ? params.get("ek") ?? "" : "";
  // 技術の分野の細かい選択（講座・実装・ベンチマーク）。URL（tk）が優先、無ければ前回の選択。tk=all は「全部外した＝技術の全部」。
  const tkParam = params.get("tk");
  const techKinds = (tkParam === null ? rememberedTechKinds() : tkParam.split(",")).filter((k): k is TechKind => TECH_KINDS.some(([id]) => id === k));
  const techKey = scope === "tech" ? techKinds.join(",") : "";
  const scopeBar = useRef<HTMLDivElement>(null);
  useEffect(() => {      // 狭い幅で選んだ種類のタブが端で切れないよう、横に送って見せる（320px で「技術」が右端で切れていた）
    const bar = scopeBar.current;
    const active = bar?.querySelector<HTMLElement>('[aria-pressed="true"]');
    if (!bar || !active) return;
    if (active.offsetLeft < bar.scrollLeft || active.offsetLeft + active.offsetWidth > bar.scrollLeft + bar.clientWidth) {
      bar.scrollTo({ left: Math.max(0, active.offsetLeft - (bar.clientWidth - active.offsetWidth) / 2), behavior: "auto" });
    }
  }, [scope]);
  const [text, setText] = useState(q);
  const [open, setOpen] = useState<string | null>(null);
  const [remote, setRemote] = useState<SearchHit | null>(null);   // Noesis だけにある結果（手元の文書としては開けない）
  const openHit = (hit: SearchHit) => (hit.localRef ? setOpen(hit.localRef) : setRemote(hit));
  // 比べる台: 別の文献 2〜3 件（知識のカードからのせる）。言葉や種類を変えても残す
  const [tray, setTray] = useState<{ ref: string; title: string }[]>([]);
  const input = useRef<HTMLInputElement | null>(null);
  const table = useRef<HTMLDivElement | null>(null);
  useEffect(() => setText(q), [q]);   // 戻る・進むで言葉が変わったら窓も合わせる

  const patch = (next: { q?: string; kind?: SearchScope; ek?: string; tk?: string }, replace: boolean) => setParams((prev) => {
    const out = new URLSearchParams(prev);
    if (next.q !== undefined) { if (next.q) out.set("q", next.q); else out.delete("q"); }
    if (next.kind !== undefined) { if (next.kind !== "all") out.set("kind", next.kind); else out.delete("kind"); if (next.kind !== "essence") out.delete("ek"); }
    if (next.ek !== undefined) { if (next.ek) out.set("ek", next.ek); else out.delete("ek"); }
    if (next.tk !== undefined) out.set("tk", next.tk || "all");
    return out;
  }, { replace });
  const run = (query: string) => {
    const next = query.trim();
    if (!next) return;
    rememberSearch(next);
    setText(next);
    input.current?.blur();
    if (next === q) again(); else patch({ q: next }, Boolean(q));   // 入口から探したときだけ履歴を積む（戻るで入口へ）
  };
  const toggleTech = (id: TechKind) => {
    const next = techKinds.includes(id) ? techKinds.filter((k) => k !== id) : TECH_KINDS.map(([k]) => k).filter((k) => k === id || techKinds.includes(k));
    rememberTechKinds(next);
    patch({ tk: next.join(",") }, true);
  };
  const clear = () => { setText(""); if (q) patch({ q: "" }, true); input.current?.focus(); };

  const fresh = useRef(false);   // 「もう一度」: 使い回している「すべて」の結果を捨てて問い直す（Noesis が遅かったときの取り直し）
  const search = useInfiniteQuery({
    queryKey: ["knowledge-search", q, scope, essenceKind, techKey], initialPageParam: 1,
    queryFn: ({ pageParam }) => { const f = fresh.current && pageParam === 1; fresh.current = false; return searchApi.search(q, scope, essenceKind, pageParam, f, techKinds); },
    getNextPageParam: (last) => (last.more ? last.page + 1 : undefined),
    enabled: Boolean(q), staleTime: 30_000, retry: false,
    placeholderData: (prev) => (prev?.pages[0]?.query === q ? prev : undefined),   // 種類を切り替える間は、同じ言葉の前の結果を薄く残す
  });
  const again = () => { fresh.current = true; void search.refetch(); };
  const first = search.data?.pages[0];
  // ページを継ぎ足す（続きのページは深く探し直すので、前のページと同じ文書が入ることがある。参照で 1 件にする）
  const hits: SearchHit[] = [];
  const seenRefs = new Set<string>();
  for (const pg of search.data?.pages ?? []) for (const hit of pg.items) if (!seenRefs.has(hit.ref)) { seenRefs.add(hit.ref); hits.push(hit); }
  const result = first ? { ...first, items: hits } : undefined;
  // 知識の続き（「もっと見る」）。言葉か知識の種類が変わったら捨てる
  const moreKey = `${q}\n${essenceKind}`;
  const [extra, setExtra] = useState<{ key: string; items: CrossItem[]; next: number | null } | null>(null);
  const more = extra?.key === moreKey ? extra : null;
  const essences = result ? (scope === "essence" && more ? [...result.essences, ...more.items] : result.essences) : [];
  const essenceNext = scope === "essence" ? (more ? more.next : result?.essenceNext ?? null) : null;
  const loadMore = useMutation({
    mutationFn: (cursor: number) => searchApi.moreEssences(q, essenceKind, cursor),
    onSuccess: (r) => setExtra({ key: moreKey, items: [...(more?.items ?? []), ...r.items], next: r.next }),
    onError: (e) => show(e instanceof Error ? e.message : String(e), "error"),
  });
  const compare = useMutation({
    mutationFn: () => searchApi.compare(tray.map((t) => t.ref)),
    onSuccess: () => setTimeout(() => table.current?.scrollIntoView({ block: "start", behavior: "smooth" }), 50),
    onError: (e) => show(e instanceof Error ? e.message : String(e), "error"),
  });
  const toggleTray = (item: CrossItem) => {
    compare.reset();   // のせたものが変わったら、古い表は出さない
    if (tray.some((t) => t.ref === item.doc_ref)) return setTray(tray.filter((t) => t.ref !== item.doc_ref));
    if (tray.length >= MAX_COMPARE) return show(`比べる台は別の文献 ${MAX_COMPARE} 件までです。外すものを選んでください`);
    setTray([...tray, { ref: item.doc_ref, title: item.doc_title }]);
  };
  const essenceCards = (items: CrossItem[], kinds: Record<string, string>) => (
    <ul data-testid="search-essences" className="space-y-2">
      {items.map((item, i) => (
        <EssenceCard key={`${item.essence_ref}:${item.item_index}:${i}`} item={item} kinds={kinds}
          selected={tray.some((t) => t.ref === item.doc_ref)} onToggle={() => toggleTray(item)} onOpen={() => setOpen(item.doc_ref)} />
      ))}
    </ul>
  );
  const dim = search.isPlaceholderData || search.isFetching ? "opacity-70" : "";

  return (
    <div data-testid="knowledge-search" className="space-y-3">
      <form role="search" onSubmit={(e) => { e.preventDefault(); run(text); }}
        className="flex min-h-12 items-center gap-1 rounded-2xl border border-zinc-300 bg-white pl-3 pr-1.5 shadow-sm focus-within:border-accent-500 focus-within:ring-2 focus-within:ring-accent-500/20 dark:border-zinc-700 dark:bg-zinc-900">
        <span aria-hidden className="shrink-0 text-lg text-zinc-400"><IconSearch /></span>
        <input ref={input} type="search" aria-label="資料・知識・ニュースを探す" value={text} onChange={(e) => setText(e.target.value)}
          placeholder="言葉・公報番号・規格番号で探す" enterKeyHint="search" autoComplete="off"
          className="min-w-0 flex-1 bg-transparent px-1 py-2 text-sm outline-none placeholder:text-zinc-400 [&::-webkit-search-cancel-button]:hidden" />
        {text && (
          <button type="button" aria-label="検索語を消す" onClick={clear}
            className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"><IconX /></button>
        )}
        <button type="submit" disabled={!text.trim() || (search.isFetching && text.trim() === q)}
          className="h-9 shrink-0 rounded-xl bg-accent-600 px-3.5 text-sm font-medium text-white transition hover:bg-accent-700 disabled:bg-zinc-200 disabled:text-zinc-400 dark:disabled:bg-zinc-800 dark:disabled:text-zinc-500">探す</button>
      </form>

      <div ref={scopeBar} role="group" aria-label="種類" className="flex gap-1 overflow-x-auto overscroll-x-contain rounded-xl bg-zinc-100 p-1 [scrollbar-width:none] dark:bg-zinc-800/80 [&::-webkit-scrollbar]:hidden">
        {SEARCH_SCOPES.map(([id, label]) => {
          const count = (id === "tech") !== (scope === "tech") ? undefined : result?.counts[id];   // 技術は Noesis だけを探すので、技術の件数は技術のタブで・ほかの件数はほかのタブで探したときだけ分かる（0 と出して紛らわしくしない）
          return (
            <button key={id} type="button" aria-pressed={scope === id} onClick={() => patch({ kind: id }, true)}
              className={`flex min-h-9 flex-auto shrink-0 items-center justify-center gap-1 whitespace-nowrap rounded-lg px-2 text-xs font-medium transition ${
                scope === id ? "bg-white text-zinc-900 shadow-sm dark:bg-zinc-950 dark:text-white" : "text-zinc-500 hover:text-zinc-800 dark:text-zinc-400 dark:hover:text-zinc-200"} ${count === 0 && scope !== id ? "opacity-50" : ""}`}>
              {label}{count !== undefined && <span className="num text-[11px] font-normal text-zinc-500 dark:text-zinc-400">{count.toLocaleString()}</span>}
            </button>
          );
        })}
      </div>
      {scope === "tech" && (
        <div role="group" aria-label="技術の種類" data-testid="tech-kinds" className="flex flex-wrap gap-1.5">
          {TECH_KINDS.map(([id, label]) => (
            <button key={id} type="button" aria-pressed={techKinds.includes(id)} onClick={() => toggleTech(id)}
              className={`inline-flex min-h-11 items-center rounded-full border px-3 text-sm transition md:min-h-9 ${techKinds.includes(id)
                ? "border-accent-500 bg-accent-50 font-medium text-accent-800 dark:border-accent-400 dark:bg-accent-500/15 dark:text-accent-200"
                : "border-zinc-200 bg-white text-zinc-700 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-500"}`}>{label}</button>
          ))}
        </div>
      )}
      {scope === "essence" && (
        <select value={essenceKind} onChange={(e) => patch({ ek: e.target.value }, true)} aria-label="知識の種類"
          className="min-h-11 max-w-full rounded-xl border border-zinc-300 bg-white px-2 text-sm md:min-h-9 dark:border-zinc-700 dark:bg-zinc-900">
          <option value="">知識の種類: すべて</option>
          {Object.entries(result?.essenceKinds ?? ESSENCE_KINDS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      )}

      {!q ? (
        <Entry scope={scope} onRun={run} onOpen={openHit} onBrowse={onBrowse} />
      ) : search.isError ? (
        <Notice testid="search-error">
          <p className="font-medium text-zinc-700 dark:text-zinc-200">検索できませんでした</p>
          <p className="max-w-md text-xs leading-relaxed [overflow-wrap:anywhere]">{search.error instanceof Error ? search.error.message : String(search.error)}</p>
          <button type="button" className={secondaryButtonClass} onClick={again}>もう一度</button>
        </Notice>
      ) : !result ? (
        <div data-testid="search-loading" className="space-y-2">
          <p role="status" className="flex min-h-9 items-center gap-2 text-xs text-zinc-500">
            <span aria-hidden className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-zinc-300 border-t-accent-600 dark:border-zinc-700 dark:border-t-accent-400" />
            「{q}」を探しています…
          </p>
          {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-20" />)}
        </div>
      ) : result.items.length === 0 && essences.length === 0 ? (
        <Notice testid="search-empty">
          <p className="text-zinc-700 dark:text-zinc-200">「{q}」に当たる{scope === "all" ? "文書・知識" : SCOPE_LABEL[scope]}は見つかりませんでした。</p>
          <div className="flex flex-wrap justify-center gap-2">
            {SEARCH_SCOPES.filter(([id]) => id !== scope && id !== "all" && result.counts[id] > 0).map(([id, label]) => (
              <button key={id} type="button" className={secondaryButtonClass} onClick={() => patch({ kind: id }, true)}>{label}に {result.counts[id].toLocaleString()} 件</button>
            ))}
            {scope !== "all" && <button type="button" className={secondaryButtonClass} onClick={() => patch({ kind: "all" }, true)}>すべての種類で探す</button>}
            {essenceKind && <button type="button" className={secondaryButtonClass} onClick={() => patch({ ek: "" }, true)}>知識の種類を外す</button>}
          </div>
          <p className="max-w-md text-xs leading-relaxed">
            {scope === "essence" ? "知識は、文書の画面で抜き出して承認したものだけが出ます。まず文書を探して開き、「分析・知識マップ」で知識を承認してください。"
              : "言葉を短くするか、別の言い方を試してください。番号は区切り（空白・ハイフン）が違っても当たります。規格の旧版は出しません。"}
          </p>
        </Notice>
      ) : (
        <>
          <p className="num flex min-h-9 items-center text-xs text-zinc-500" aria-live="polite" data-testid="search-total">
            {(scope !== "essence" && search.hasNextPage ? Math.max(scope === "all" ? result.counts.all : result.counts[scope], result.items.length + essences.length)
              : result.items.length + (scope === "all" ? result.counts.essence : essences.length)).toLocaleString()} 件{essenceNext !== null && scope === "essence" || (scope !== "essence" && search.hasNextPage) ? "以上" : ""}（「{q}」{scope !== "all" ? ` · ${SCOPE_LABEL[scope]}` : ""}）
          </p>
          <SourceLine state={result.noesis} notes={result.notes} tookMs={result.tookMs} onAgain={again} noesisOnly={scope === "tech"} />
          {result.items.length > 0 && (
            <div className={`${box} transition-opacity ${dim}`}>
              <ul data-testid="search-results" className="divide-y divide-zinc-100 dark:divide-zinc-800">
                {result.items.map((hit) => (
                  <li key={hit.ref}>
                    <button type="button" onClick={() => openHit(hit)} aria-label={`${hit.number} ${hit.titleJa || hit.title}`.trim()}
                      className="block w-full px-4 py-3 text-left hover:bg-zinc-50 focus-visible:bg-zinc-50 dark:hover:bg-zinc-800/50 dark:focus-visible:bg-zinc-800/50">
                      <HitRow hit={hit} q={q} />
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {scope !== "essence" && search.hasNextPage && (
            <div className="flex flex-col items-center gap-1">
              <button type="button" data-testid="search-more" className={secondaryButtonClass} disabled={search.isFetchingNextPage} onClick={() => void search.fetchNextPage()}>
                {search.isFetchingNextPage ? "読み込み中…" : "続きを読み込む"}</button>
              <p className="num text-[11px] text-zinc-400">{result.items.length.toLocaleString()} 件を表示中</p>
            </div>
          )}
          {scope !== "essence" && !search.hasNextPage && (search.data?.pages.length ?? 0) > 1 && (
            <p className="text-center text-[11px] text-zinc-400" data-testid="search-end">ここまでです（{result.items.length.toLocaleString()} 件）</p>
          )}
          {essences.length > 0 && (
            <section aria-label="知識" className={`space-y-2 transition-opacity ${dim}`}>
              {scope === "all" && (
                <div className="flex items-center justify-between pt-1">
                  <h2 className={heading}>知識<span className="num ml-1.5 font-normal">{result.counts.essence.toLocaleString()} 件</span></h2>
                  {result.counts.essence > essences.length && (
                    <button type="button" className="-my-2 min-h-11 px-1 text-xs text-accent-700 underline-offset-2 hover:underline md:min-h-9 dark:text-accent-300" onClick={() => patch({ kind: "essence" }, true)}>知識をすべて見る</button>
                  )}
                </div>
              )}
              {essenceCards(essences, result.essenceKinds)}
            </section>
          )}
          {essenceNext !== null && (
            <div className="flex justify-center">
              <button type="button" className={secondaryButtonClass} disabled={loadMore.isPending} onClick={() => loadMore.mutate(essenceNext)}>{loadMore.isPending ? "読み込み中…" : "もっと見る"}</button>
            </div>
          )}
        </>
      )}

      {tray.length > 0 && (
        <div data-testid="compare-tray" className="sticky bottom-2 z-10 rounded-2xl border border-zinc-200 bg-white p-3 shadow-lg dark:border-zinc-700 dark:bg-zinc-900">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
            <p className="shrink-0 text-xs font-medium text-zinc-600 dark:text-zinc-300">比べる台 <span className="num">{tray.length}/{MAX_COMPARE}</span></p>
            <ul className="flex min-w-0 flex-1 flex-wrap gap-1">
              {tray.map((t) => (
                <li key={t.ref} className="max-w-full">
                  <button type="button" aria-label={`「${t.title}」を比べる台から外す`} onClick={() => { compare.reset(); setTray(tray.filter((x) => x.ref !== t.ref)); }}
                    className="flex min-h-9 max-w-full items-center gap-1 rounded-full bg-zinc-100 px-2.5 text-[11px] text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700">
                    <span className="max-w-40 truncate">{t.title}</span><IconX aria-hidden className="shrink-0 text-zinc-400" />
                  </button>
                </li>
              ))}
            </ul>
            <button type="button" className="h-9 shrink-0 rounded-xl bg-accent-600 px-3.5 text-sm font-medium text-white hover:bg-accent-700 disabled:bg-zinc-200 disabled:text-zinc-400 dark:disabled:bg-zinc-800 dark:disabled:text-zinc-500"
              disabled={tray.length < 2 || compare.isPending} onClick={() => compare.mutate()}>{compare.isPending ? "並べています…" : "比べる"}</button>
          </div>
          {tray.length < 2 && <p className="mt-1 text-[11px] text-zinc-500">別の文献をもう 1 件のせると比べられます。</p>}
        </div>
      )}
      {compare.data && tray.length >= 2 && <div ref={table} className="scroll-mt-16"><CompareTable result={compare.data} onOpen={setOpen} /></div>}
      {open && <DocumentSheet docRef={open} onClose={() => setOpen(null)} />}
      {remote && <NoesisPreview hit={remote} onClose={() => setRemote(null)} />}
    </div>
  );
}

function Notice({ children, testid }: { children: ReactNode; testid?: string }) {
  return <div data-testid={testid} className="flex flex-col items-center gap-3 rounded-2xl border border-dashed border-zinc-300 px-4 py-10 text-center text-sm text-zinc-500 dark:border-zinc-700">{children}</div>;
}

/** 抜粋の強調。サーバーが範囲（marks）を返せばそれを、無ければ検索語を強調する。 */
function Marked({ hit, q }: { hit: SearchHit; q: string }) {
  if (!hit.marks?.length) return <Highlight text={hit.excerpt} query={q} />;
  const out: ReactNode[] = [];
  let at = 0;
  for (const [start, end] of [...hit.marks].sort((a, b) => a[0] - b[0])) {
    if (start < at || end <= start) continue;
    out.push(hit.excerpt.slice(at, start), <mark key={start} className="rounded-sm bg-amber-200/70 px-0.5 text-inherit dark:bg-amber-400/30">{hit.excerpt.slice(start, end)}</mark>);
    at = end;
  }
  out.push(hit.excerpt.slice(at));
  return <>{out}</>;
}

/** 1 行目の要点（種類ごと）。特許: 番号・公開日／規格: 発行元・番号・版・状態／ニュース: 媒体・日付／資料: 置き場所。 */
function Lead({ hit }: { hit: SearchHit }) {
  const number = hit.number && <span className="num min-w-0 truncate font-mono text-xs text-zinc-700 dark:text-zinc-200">{hit.number}</span>;
  const date = hit.date && <span className="num ml-auto shrink-0 text-xs text-zinc-500">{hit.date}</span>;
  if (hit.kind === "standard") {
    return (
      <>
        {hit.publisher ? <span className="shrink-0 rounded-md bg-sky-100 px-1.5 py-0.5 text-[11px] font-bold text-sky-800 dark:bg-sky-500/20 dark:text-sky-200">{hit.publisher}</span> : <CategoryBadge category="standard" />}
        {number}
        <span className="ml-auto flex shrink-0 items-center gap-2">
          {hit.revision && <span className="num text-xs text-zinc-500">版 {hit.revision}</span>}
          {hit.status && hit.status !== "unknown" && <StatusBadge status={hit.status} />}
        </span>
      </>
    );
  }
  if (hit.kind === "news" || hit.kind === "thing" || hit.kind === "event") {
    return <><NewsBadge label={hit.kind === "thing" ? "物" : hit.kind === "event" ? "出来事" : "ニュース"} />{hit.media && <span className="min-w-0 truncate text-xs text-zinc-600 dark:text-zinc-300">{hit.media}</span>}{date}</>;
  }
  if (hit.kind === "patent") return <><CategoryBadge category="patent" />{number}{date}</>;
  return <>{hit.material ? <TechBadge label={TECH_LABEL[hit.material]} /> : <CategoryBadge category={hit.kind as LibraryCategory} />}{number}{!hit.number && hit.media && <span className="min-w-0 truncate text-xs text-zinc-500">{hit.media}</span>}{date}</>;
}

function TechBadge({ label }: { label: string }) {
  return <span data-testid="search-material" className="shrink-0 rounded-full bg-indigo-100 px-2 py-0.5 text-[11px] font-medium text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200">{label}</span>;
}

function NewsBadge({ label = "ニュース" }: { label?: string }) {
  return <span className="shrink-0 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800 dark:bg-amber-500/20 dark:text-amber-200">{label}</span>;
}

/** 出どころと扱いの印（1 件ごと）。手元 = この ControlDeck の DB。Noesis = 第二の脳（家の NAS の知識基盤）。守る資料は外へ出さない。 */
function OriginMarks({ hit }: { hit: SearchHit }) {
  const mark = "inline-flex items-center gap-1 rounded-md border px-1.5 py-px text-[10px] font-medium";
  return (
    <span className="flex flex-wrap items-center gap-1.5 pt-0.5" data-testid="search-origin" data-origin={hit.origin}>
      {hit.origin !== "noesis" && <span className={`${mark} border-zinc-200 text-zinc-600 dark:border-zinc-700 dark:text-zinc-300`}>手元</span>}
      {hit.origin !== "local" && <span className={`${mark} border-teal-300 text-teal-700 dark:border-teal-700 dark:text-teal-300`}>Noesis</span>}
      {hit.protected && <span className={`${mark} border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-700 dark:bg-amber-500/10 dark:text-amber-200`} title="クラウドの AI へ出しません">守る資料</span>}
    </span>
  );
}

/** どこを探したかの 1 行。Noesis に問わなかった・遅かったときは、その理由を言う（「Noesis のニュースも探しているのか」に画面で答える）。 */
function SourceLine({ state, notes, tookMs, onAgain, noesisOnly = false }: { state: NoesisState; notes: string[]; tookMs: number; onAgain: () => void; noesisOnly?: boolean }) {
  const expert = useExpert();
  const text: Record<NoesisState, string> = {
    used: noesisOnly ? "Noesis（第二の脳）の技術の分野から探しました。" : "手元の資料と Noesis（第二の脳）から探しました。",
    guarded: "守る資料が当たったため、Noesis には問い合わせていません（手元の資料だけ）。",
    late: "Noesis の答えが遅いため、手元の結果を先に出しています。",
    error: "Noesis が答えませんでした（手元の結果だけ）。",
    not_linked: "", none: "",
  };
  const line = text[state] || (expert && state === "not_linked" ? "Noesis とつないでいないため、手元の資料だけを探しました。" : "");
  if (!line && !(expert && notes.length)) return null;
  return (
    <div data-testid="search-sources" data-noesis={state} className="space-y-0.5 text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
      {line && (
        <p>{line}{(state === "late" || state === "error") && <button type="button" className="ml-1 min-h-9 px-1 text-accent-700 underline-offset-2 hover:underline dark:text-accent-300" onClick={onAgain}>もう一度探す</button>}</p>
      )}
      {expert && <p className="num text-zinc-400" data-testid="search-notes">{[`${Math.round(tookMs)} ms`, ...notes].join(" · ")}</p>}
    </div>
  );
}

/** Noesis だけにある結果を、その場で見る。記事と物は Noesis の読む API で中身を引く。出来事・公開の文書は検索が返した要点だけ。 */
function NoesisPreview({ hit, onClose }: { hit: SearchHit; onClose: () => void }) {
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
          {hit.media && <span>{hit.media}</span>}{hit.date && <span className="num">{hit.date}</span>}
        </p>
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

function HitRow({ hit, q }: { hit: SearchHit; q: string }) {
  const title = hit.titleJa || hit.title || "（題名なし）";
  const relation = RELATION_LABEL[hit.relation];
  return (
    <span className="block min-w-0 space-y-1" data-kind={hit.kind}>
      <span className="flex min-w-0 items-center gap-2"><Lead hit={hit} /></span>
      <span className="block text-sm font-semibold leading-snug [overflow-wrap:anywhere]"><Highlight text={title} query={q} /></span>
      {hit.titleJa && hit.title && hit.title !== hit.titleJa && <span className="block truncate text-xs text-zinc-500">{hit.title}</span>}
      {hit.kind === "patent" && hit.assignees.length > 0 && (
        <span className="block truncate text-xs text-zinc-600 dark:text-zinc-400">
          {hit.assignees[0]}{hit.assignees.length > 1 && <span className="text-zinc-400"> ほか {hit.assignees.length - 1}</span>}
        </span>
      )}
      {hit.kind === "book" && (hit.authors.length > 0 || hit.publisher) && (
        <span data-testid="search-book-meta" className="block truncate text-xs text-zinc-600 dark:text-zinc-400">
          {hit.authors.length > 0 && <>{hit.authors[0]}{hit.authors.length > 1 && <span className="text-zinc-400"> ほか {hit.authors.length - 1}</span>}</>}
          {hit.authors.length > 0 && hit.publisher && <span className="text-zinc-400"> ・ </span>}{hit.publisher}
        </span>
      )}
      {hit.summary && (
        <span className="line-clamp-2 block text-xs leading-relaxed text-zinc-600 dark:text-zinc-400">
          <Tag>{hit.summaryLabel}</Tag>{hit.summary}
        </span>
      )}
      {hit.excerpt && (
        <span data-testid="search-excerpt" className="line-clamp-3 block text-xs leading-relaxed text-zinc-600 [overflow-wrap:anywhere] dark:text-zinc-400">
          {hit.excerptField && <Tag>{hit.excerptField}{hit.page ? ` p.${hit.page}` : ""}</Tag>}<Marked hit={hit} q={q} />
        </span>
      )}
      {relation && <span className="block text-xs font-medium text-accent-700 dark:text-accent-300">{relation}</span>}
      <OriginMarks hit={hit} />
    </span>
  );
}

function Tag({ children }: { children: ReactNode }) {
  return <span className="mr-1.5 rounded bg-zinc-100 px-1 py-px text-[10px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{children}</span>;
}

/** 何も探していないときの入口。 */
function Entry({ scope, onRun, onOpen, onBrowse }: {
  scope: SearchScope; onRun: (query: string) => void; onOpen: (hit: SearchHit) => void; onBrowse: (category: LibraryCategory) => void;
}) {
  const expert = useExpert();
  const recent = useRecentSearches();
  const overview = useQuery({ queryKey: ["knowledge-search-overview"], queryFn: () => searchApi.overview(8), staleTime: 60_000 });
  const data = overview.data;
  // 例の番号は、手元に実在する番号へ差し替える（押して 0 件にならないように）
  const real = (kind: "patent" | "standard") => data?.recent.find((hit) => hit.kind === kind && hit.number)?.number;
  const examples = EXAMPLES.map((ex) => (ex.kind === "word" ? ex : { ...ex, query: real(ex.kind) ?? ex.query }))
    .filter((ex) => ex.kind === "word" || scope === "all" || scope === ex.kind);
  return (
    <div data-testid="search-entry" className="space-y-5 pt-1">
      <p data-testid="search-scope-note" className="-mt-1 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
        手元の資料（特許・規格・論文・本・メモ・ニュース）と、Noesis の公開の記事をまとめて探します。守る資料が当たるときは、手元だけを探します。
      </p>
      {recent.length > 0 && (
        <section aria-label="最近の検索" className="space-y-2">
          <div className="flex items-center justify-between">
            <h2 className={heading}>最近の検索</h2>
            <button type="button" className="-my-2 min-h-11 px-1 text-xs text-zinc-500 underline-offset-2 hover:underline md:min-h-9" onClick={clearSearches}>履歴を消す</button>
          </div>
          <ul className="flex flex-wrap gap-1.5">
            {recent.map((query) => (
              <li key={query} className={`${chip} !gap-0 !pr-0`}>
                <button type="button" className="min-h-11 min-w-0 truncate md:min-h-9" onClick={() => onRun(query)}>{query}</button>
                <button type="button" aria-label={`「${query}」を履歴から消す`} onClick={() => forgetSearch(query)}
                  className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"><IconX /></button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section aria-label="例の問い" className="space-y-2">
        <h2 className={heading}>こう探せます</h2>
        <ul className="flex flex-wrap gap-1.5">
          {examples.map((ex) => (
            <li key={ex.query} className="max-w-full">
              <button type="button" className={chip} onClick={() => onRun(ex.query)} aria-label={`例: ${ex.label} ${ex.query}`}>
                <span className="shrink-0 text-[11px] text-zinc-400">{ex.label}</span>
                <span className={`min-w-0 truncate ${ex.kind === "word" ? "" : "num font-mono text-[13px]"}`}>{ex.query}</span>
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section aria-label="分野ごとの件数" className="space-y-2">
        <h2 className={heading}>手元の資料{data ? <span className="num ml-1.5 font-normal">{data.total.toLocaleString()} 件</span> : null}</h2>
        {overview.isError && !data ? (
          <p className="flex flex-wrap items-center gap-2 text-xs text-zinc-500">件数を読めませんでした。
            <button type="button" className="min-h-11 px-1 text-accent-700 underline-offset-2 hover:underline md:min-h-9 dark:text-accent-300" onClick={() => overview.refetch()}>もう一度</button>
          </p>
        ) : (
          <ul className="grid grid-cols-2 gap-2 md:grid-cols-4">
            {CATEGORIES.map(([id, label]) => (
              <li key={id}>
                <button type="button" onClick={() => onBrowse(id)} aria-label={data ? `${label} ${data.counts[id]} 件の一覧を開く` : `${label}の一覧を開く`}
                  className={`flex min-h-12 w-full items-center gap-2 rounded-xl border border-zinc-200 bg-white px-3 text-left transition hover:border-zinc-400 dark:border-zinc-800 dark:bg-zinc-900 dark:hover:border-zinc-600 ${data && data.counts[id] === 0 ? "opacity-60" : ""}`}>
                  <span className="min-w-0 flex-1 truncate text-sm">{label}</span>
                  {data ? <span className="num text-base font-semibold">{data.counts[id].toLocaleString()}</span> : <Skeleton className="h-5 w-8" />}
                  <IconChevronRight aria-hidden className="shrink-0 text-zinc-400" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {data && data.total === 0 && (
        <Notice testid="search-no-documents">
          <p className="max-w-md leading-relaxed">まだ資料がありません。「入れる」で取り込むか、Patent の「公報」で取得すると、ここから探せます。</p>
          <button type="button" className={secondaryButtonClass} onClick={() => onBrowse("patent")}>資料を開く</button>
        </Notice>
      )}
      {data && data.recent.length > 0 && (
        <section aria-label="新しく入った資料" className="space-y-2">
          <h2 className={heading}>新しく入った資料</h2>
          <div className={box}>
            <ul data-testid="search-newest" className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {data.recent.slice(0, 5).map((hit) => (
                <li key={hit.ref}>
                  <button type="button" onClick={() => onOpen(hit)} aria-label={`${hit.number} ${hit.titleJa || hit.title}`.trim()}
                    className="block w-full space-y-1 px-4 py-2.5 text-left hover:bg-zinc-50 focus-visible:bg-zinc-50 dark:hover:bg-zinc-800/50 dark:focus-visible:bg-zinc-800/50">
                    <span className="flex min-w-0 items-center gap-2"><Lead hit={hit} /></span>
                    <span className="block truncate text-sm font-medium">{hit.titleJa || hit.title || "（題名なし）"}</span>
                    {expert && <span className="block truncate text-[11px] text-zinc-400">{hit.collection} · {hit.ref}</span>}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        </section>
      )}
      {!data && overview.isLoading && <div className="space-y-2"><Skeleton className="h-4 w-28" /><Skeleton className="h-40" /></div>}

      <FlowEntry compact />
    </div>
  );
}
