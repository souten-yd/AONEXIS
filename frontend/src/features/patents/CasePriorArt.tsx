/** 案件の「先行文献」: 先行文献を探して登録する仕事を 1 つの流れにまとめた（2026-12-26 の刷新。docs/design-knowledge-ux.md §7）。
 *
 *  前は同じ仕事が 3 つの区画に分かれていた: 「文献」（登録した文献・ナレッジの検索・番号で足す）、「ウォッチ」（公開データの新着の候補）、
 *  「分析」（請求項に近い公報）。分類（X/Y/A）の選択も 3 つあった。
 *    ① 登録した文献 → ② 候補（ウォッチの新着と、請求項に近い公報を 1 つの一覧に。登録／対象外）
 *    → ③ 自分で探す・番号で足す（窓は 1 つ）→ ④ 新着を見張る（ウォッチの設定と処理済み）
 *  ウォッチの検索語は外部へ送られるので、保存の時と実行のたびにサーバーが自動で検査する（2026-11-21 R3-2。backend/app/patents/watch.py）。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { patentsApi, type ExpandedTerm, type SearchHit, type SimilarHit, type Watch, type WatchHit } from "../../api/patents";
import { RELATION_LABEL } from "../../api/knowledge";
import { useToasts } from "../../stores";
import { BottomSheet, ConfirmDialog, DropdownMenu, IconButton, Skeleton, primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { IconDots, IconSearch, IconTrash } from "../../components/icons";
import { DocumentSheet } from "../knowledge/DocumentSheet";
import type { TabProps } from "./CaseSections";
import { BlockedNotice, OutboundNote, SourceSelect, firstReady, useSources } from "./Sources";
import { blockedOf, errorText, input, inputBase, subheading, textLink, type BlockedQuery } from "./shared";

const INTERVALS: [number, string][] = [[6, "6 時間"], [24, "1 日"], [168, "1 週間"], [720, "30 日"]];
const intervalLabel = (h: number) => INTERVALS.find(([v]) => v === h)?.[1] ?? `${h} 時間`;
const HIT_LABEL: Record<string, string> = { new: "新着", relevant: "関連", registered: "登録済み", excluded: "対象外" };
const HIT_KIND: Record<string, string> = { patent: "公報", paper: "論文", standard: "規格", book: "本", general: "資料" };
const FIRST = 6;      // 候補を最初に出す数（残りは「もっと見る」）

function when(t: number | null) {
  return t ? new Date(t * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
}
/** 未処理の候補（ウォッチの新着・関連）。案件の頭の「いま」のカードも同じ数え方をする。 */
export const pendingHits = (hits: WatchHit[] | undefined) => (hits ?? []).filter((h) => h.status === "new" || h.status === "relevant");
export const watchesKey = (caseId: number) => ["patent-watches", caseId];

type Candidate =
  | { from: "watch"; key: string; ref: string; title: string; facts: string; snippet: string; hit: WatchHit }
  | { from: "similar"; key: string; ref: string; title: string; facts: string; snippet: string; hit: SimilarHit };

export function PriorArtSection({ c, meta, editable, onSaved, onError }: TabProps) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [category, setCategory] = useState("A");
  const [openDoc, setOpenDoc] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  // ③ 自分で探す・番号で足す
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [expanded, setExpanded] = useState<ExpandedTerm[]>([]);
  const [excluded, setExcluded] = useState<string[]>([]);
  const [wide, setWide] = useState(false);      // ほかの資料（規格・本・一般）も探す
  // ④ ウォッチ
  const [form, setForm] = useState<Watch | "new" | null>(null);
  const [deleting, setDeleting] = useState<Watch | null>(null);
  const [showDone, setShowDone] = useState(false);

  const version = c.claims[0]?.version ?? 0;
  const similar = useQuery({ queryKey: ["patent-similar", c.id, version], queryFn: () => patentsApi.similar(c.id), staleTime: 60_000 });
  const watches = useQuery({ queryKey: watchesKey(c.id), queryFn: () => patentsApi.watches(c.id) });
  const refreshWatches = () => qc.invalidateQueries({ queryKey: watchesKey(c.id) });

  const add = useMutation({
    mutationFn: (body: { ref?: string; doc_ref?: string; relevance?: string }) => patentsApi.addRef(c.id, { ...body, category }),
    onSuccess: (next) => { onSaved(next); void qc.invalidateQueries({ queryKey: ["patent-similar", c.id] }); },
    onError,
  });
  const removeRef = useMutation({ mutationFn: (refId: number) => patentsApi.removeRef(c.id, refId), onSuccess: onSaved, onError });
  const search = useMutation({
    mutationFn: ({ exclude, all }: { exclude: string[]; all: boolean }) => patentsApi.search(query, exclude, all ? "all" : "patent"),
    onSuccess: (r) => { setHits(r.results); setExpanded(r.expanded ?? []); },
    onError,
  });
  const decide = useMutation({
    mutationFn: ({ hit, status }: { hit: WatchHit; status: string }) =>
      patentsApi.decideHit(c.id, hit.id, status === "registered" ? { status, category } : { status }),
    onSuccess: (_, { status }) => {
      void refreshWatches();
      if (status === "registered") { void qc.invalidateQueries({ queryKey: ["patent", c.id] }); show("先行文献に登録しました"); }
    },
    onError,
  });
  const run = useMutation({ mutationFn: (w: Watch) => patentsApi.runWatch(c.id, w.id), onSuccess: () => show("取得を始めました"), onError });
  const toggle = useMutation({
    mutationFn: (w: Watch) => patentsApi.updateWatch(c.id, w.id, { source: w.source, query: w.query, interval_hours: w.interval_hours, enabled: !w.enabled }),
    onSuccess: refreshWatches, onError,
  });
  const removeWatch = useMutation({
    mutationFn: (w: Watch) => patentsApi.removeWatch(c.id, w.id),
    onSuccess: () => { setDeleting(null); show("削除しました"); void refreshWatches(); }, onError,
  });

  const registered = new Set(c.refs.map((r) => r.doc_ref).filter(Boolean));
  const pending = pendingHits(watches.data?.hits).sort((a, b) => Number(b.status === "new") - Number(a.status === "new") || b.created - a.created);
  const done = (watches.data?.hits ?? []).filter((h) => h.status === "registered" || h.status === "excluded");
  const fromWatch = new Set(pending.map((h) => h.doc_ref));
  const near = (similar.data?.results ?? []).filter((h) => !h.registered && !registered.has(h.ref) && !fromWatch.has(h.ref));
  const candidates: Candidate[] = [
    ...pending.map((h): Candidate => ({ from: "watch", key: `w${h.id}`, ref: h.doc_ref, title: h.title, facts: when(h.created), snippet: "", hit: h })),
    ...near.map((h): Candidate => ({
      from: "similar", key: `s${h.ref}`, ref: h.ref, title: h.title_ja || h.title, snippet: h.snippet, hit: h,
      facts: [h.kind === "paper" ? "論文" : "", h.number ?? "", h.applicants.length ? h.applicants[0] + (h.applicants.length > 1 ? ` ほか ${h.applicants.length - 1}` : "") : "", h.ipc.slice(0, 2).join("・"), h.date].filter(Boolean).join(" · "),
    })),
  ];
  const shown = all ? candidates : candidates.slice(0, FIRST);
  const applicants = new Map<string, number>();
  for (const h of similar.data?.results ?? []) for (const a of h.applicants.slice(0, 1)) applicants.set(a, (applicants.get(a) ?? 0) + 1);
  const topApplicants = [...applicants.entries()].sort((a, b) => b[1] - a[1]).slice(0, 5);
  const loadingCandidates = similar.isLoading || watches.isLoading;
  const typed = query.trim();

  return (
    <div className="space-y-6" data-testid="prior-art">
      {/* ① 登録した文献 */}
      <section aria-labelledby="prior-registered">
        <h3 id="prior-registered" className={`${subheading} mb-2`}>登録した文献{c.refs.length > 0 && <span className="num ml-1 font-normal">{c.refs.length}</span>}</h3>
        {c.refs.length === 0 ? <p className="text-sm text-zinc-500">まだありません。下の候補から登録するか、自分で探して足します。</p> : (
          <ul className="space-y-1" data-testid="prior-registered-list">
            {c.refs.map((r) => (
              <li key={r.id} className="flex items-start gap-2 text-sm">
                <span className="mt-2.5 grid h-6 w-6 shrink-0 place-items-center rounded-md bg-accent-600/15 text-xs font-bold text-accent-700 dark:text-accent-300"
                  title={meta.ref_categories[r.category]} aria-label={`分類 ${r.category}: ${meta.ref_categories[r.category] ?? ""}`}>{r.category}</span>
                <button type="button" disabled={!r.doc_ref} onClick={() => r.doc_ref && setOpenDoc(r.doc_ref)}
                  className="min-h-11 min-w-0 flex-1 rounded-lg py-1 text-left enabled:hover:text-accent-700 dark:enabled:hover:text-accent-300">
                  <span className="block [overflow-wrap:anywhere]">{r.ref || "（番号なし）"}</span>
                  {r.relevance && <span className="line-clamp-2 block text-xs text-zinc-500">{r.relevance}</span>}</button>
                {editable && <IconButton label="削除" onClick={() => removeRef.mutate(r.id)}><IconTrash /></IconButton>}
              </li>
            ))}
          </ul>
        )}
      </section>

      {editable && (
        <label className="flex flex-wrap items-center gap-2 text-xs text-zinc-500">登録するときの分類
          <select className={`${inputBase} min-h-11 min-w-0 max-w-full flex-1 basis-48`} value={category} onChange={(e) => setCategory(e.target.value)} data-testid="prior-category">
            {Object.entries(meta.ref_categories).map(([k, label]) => <option key={k} value={k}>{k}: {label}</option>)}
          </select>
        </label>
      )}

      {/* ② 候補（ウォッチの新着 + 請求項に近い公報） */}
      <section aria-labelledby="prior-candidates">
        <h3 id="prior-candidates" className={`${subheading} mb-1`}>候補{candidates.length > 0 && <span className="num ml-1 font-normal">{candidates.length}</span>}</h3>
        {loadingCandidates ? <Skeleton className="h-24" /> : candidates.length === 0 ? (
          <p className="text-sm leading-relaxed text-zinc-500" data-testid="prior-candidates-none">
            候補はまだありません。<Link to="/patents?tab=docs" className="text-accent-700 underline-offset-2 hover:underline dark:text-accent-300">公報を入れる</Link>と{c.claims.length ? "請求項" : "課題と解決手段"}に近い公報が、下でウォッチを足すと新着が、ここに出ます。
            {similar.isError && <button type="button" className={`${textLink} ml-1`} onClick={() => void similar.refetch()}>近い公報をもう一度探す</button>}
          </p>
        ) : (
          <>
            <p className="mb-2 text-xs text-zinc-500">新着（ウォッチ）と、{c.claims.length ? "最新の請求項" : "課題と解決手段"}に近い公報です。開いて確かめてから登録します。</p>
            <ul className="space-y-2" data-testid="prior-candidate-list">
              {shown.map((cand) => (
                <li key={cand.key} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-from={cand.from}>
                  <button type="button" className="block w-full min-w-0 rounded-lg text-left hover:text-accent-700 dark:hover:text-accent-300" onClick={() => setOpenDoc(cand.ref)}>
                    <span className="flex items-start gap-2">
                      <span className={`mt-0.5 shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${cand.from === "watch" ? "bg-accent-600/15 text-accent-700 dark:text-accent-300" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"}`}>
                        {cand.from === "watch" ? (HIT_LABEL[cand.hit.status] ?? "新着") : "近い"}</span>
                      <span className="min-w-0 flex-1 text-sm font-medium [overflow-wrap:anywhere]">{cand.title || "（題名なし）"}</span>
                    </span>
                    {cand.facts && <span className="num mt-0.5 block truncate text-xs text-zinc-500">{cand.facts}</span>}
                    {cand.snippet && <span className="mt-1 line-clamp-2 block text-xs text-zinc-600 dark:text-zinc-400">{cand.snippet}</span>}
                  </button>
                  {editable && (
                    <div className="mt-2 flex flex-wrap gap-2">
                      <button type="button" className={`${secondaryButtonClass} !px-3`} disabled={add.isPending || decide.isPending} aria-label={`先行文献に登録（${category}）: ${cand.title}`}
                        onClick={() => (cand.from === "watch" ? decide.mutate({ hit: cand.hit, status: "registered" })
                          : add.mutate({ doc_ref: cand.ref, ref: cand.title, relevance: cand.snippet.slice(0, 200) }))}>{category} で登録</button>
                      {cand.from === "watch" && (
                        <button type="button" className={`${textLink} px-2 !text-sm !text-zinc-600 dark:!text-zinc-300`} disabled={decide.isPending} aria-label={`対象外: ${cand.title}`}
                          onClick={() => decide.mutate({ hit: cand.hit, status: "excluded" })}>対象外</button>
                      )}
                    </div>
                  )}
                </li>
              ))}
            </ul>
            {candidates.length > FIRST && (
              <button type="button" className={textLink} aria-expanded={all} onClick={() => setAll(!all)}>{all ? "たたむ" : `残りの ${candidates.length - FIRST} 件も見る`}</button>
            )}
            {(topApplicants.length > 0 || similar.data?.query) && (
              <details className="mt-1 text-xs text-zinc-500">
                <summary className="inline-flex min-h-9 cursor-pointer items-center">詳細</summary>
                {topApplicants.length > 0 && (
                  <p className="mt-1 flex flex-wrap items-center gap-1.5">よく出てくる出願人:
                    {topApplicants.map(([name, n]) => (
                      <span key={name} className="rounded-full bg-zinc-100 px-2.5 py-1 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">{name} <span className="num text-zinc-500">{n}</span></span>
                    ))}
                  </p>
                )}
                {similar.data?.query && <p className="mt-1 [overflow-wrap:anywhere]">探した言葉: {similar.data.query}</p>}
              </details>
            )}
          </>
        )}
      </section>

      {/* ③ 自分で探す・番号で足す（窓は 1 つ） */}
      <section aria-labelledby="prior-search">
        <h3 id="prior-search" className={`${subheading} mb-2`}>自分で探す・番号で足す</h3>
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (typed) { setExcluded([]); search.mutate({ exclude: [], all: wide }); } }}>
          <input className={input} placeholder="言葉で探す、または文献番号（例: 特開2026-116114）" aria-label="先行文献を探す・番号を入れる" value={query}
            onChange={(e) => setQuery(e.target.value)} data-testid="prior-query" />
          <IconButton label="探す" variant="primary" type="submit" disabled={!typed || search.isPending}><IconSearch /></IconButton>
        </form>
        {editable && typed && typed.length <= 80 && (
          <button type="button" className={`${textLink} !text-sm`} disabled={add.isPending} data-testid="prior-add-number"
            onClick={() => add.mutate({ ref: typed }, { onSuccess: () => { setQuery(""); setHits(null); } })}>「{typed}」を番号のまま登録（{category}）</button>
        )}
        <label className="mt-1 flex min-h-11 w-fit items-center gap-2 text-sm text-zinc-600 dark:text-zinc-300">
          <input type="checkbox" checked={wide} data-testid="prior-scope-all"
            onChange={(e) => { setWide(e.target.checked); if (typed && hits) search.mutate({ exclude: excluded, all: e.target.checked }); }} />
          ほかの資料も探す（規格・本・一般の資料）
        </label>
        {expanded.length > 0 && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs" data-testid="patent-expanded-terms">
            <span className="text-zinc-500">広げた語（ハブの関係・概要）:</span>
            {expanded.map((t) => (
              <span key={t.term} title={t.reason} className="inline-flex min-h-8 items-center gap-1 rounded-full bg-accent-600/10 pl-2.5 text-accent-700 dark:text-accent-300">
                {t.term}
                <button type="button" aria-label={`${t.term} を外す`} className="grid h-8 w-8 place-items-center rounded-full hover:bg-accent-600/20"
                  onClick={() => { const next = [...excluded, t.term]; setExcluded(next); search.mutate({ exclude: next, all: wide }); }}>×</button>
              </span>
            ))}
          </div>
        )}
        {hits && (hits.length === 0 ? <p className="mt-2 text-sm text-zinc-500">見つかりませんでした。番号が分かっていれば、上の「番号のまま登録」で足せます。</p> : (
          <ul className="mt-3 space-y-2" data-testid="prior-hits">
            {hits.map((h) => (
              <li key={h.chunk_ref} className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-800">
                <div className="flex items-start gap-2">
                  <button type="button" className="min-h-11 min-w-0 flex-1 text-left" onClick={() => setOpenDoc(h.doc_ref)}>
                    <span className="block text-sm font-medium [overflow-wrap:anywhere]">{h.title_ja || h.title || "（題名なし）"}</span>
                    <span className="num flex flex-wrap gap-x-2 text-zinc-500">
                      {h.kind && <span data-testid="prior-hit-kind">{HIT_KIND[h.kind] ?? h.kind}</span>}
                      {h.number && <span className="font-mono">{h.number}</span>}{h.date && <span>{h.date}</span>}
                      {h.assignees?.length ? <span>{h.assignees.slice(0, 2).join("、")}</span> : null}
                      {h.relation && RELATION_LABEL[h.relation] && <span>{RELATION_LABEL[h.relation]}</span>}
                    </span>
                  </button>
                  {registered.has(h.doc_ref) ? (
                    <span className="shrink-0 rounded-full bg-accent-600/15 px-2.5 py-1 text-xs font-medium text-accent-700 dark:text-accent-300">登録済み</span>
                  ) : editable && (
                    <button type="button" className="min-h-11 shrink-0 rounded-xl px-3 text-sm text-accent-700 hover:bg-accent-600/10 disabled:opacity-40 dark:text-accent-300" disabled={add.isPending}
                      onClick={() => add.mutate({ doc_ref: h.doc_ref, ref: h.title, relevance: h.snippet.slice(0, 200) })}>{category} で登録</button>
                  )}
                </div>
                <p className="mt-1 line-clamp-3 text-zinc-600 dark:text-zinc-400">{h.snippet}</p>
              </li>
            ))}
          </ul>
        ))}
      </section>

      {/* ④ 新着を見張る（ウォッチ） */}
      <section aria-labelledby="prior-watch">
        <div className="mb-1 flex items-center gap-2">
          <h3 id="prior-watch" className={`${subheading} flex-1`}>新着を見張る（ウォッチ）</h3>
          {editable && <button type="button" className={`${secondaryButtonClass} !px-3`} onClick={() => setForm("new")}>ウォッチを追加</button>}
        </div>
        {watches.isLoading ? <Skeleton className="h-12" /> : watches.isError || !watches.data ? (
          <p className="text-sm text-zinc-500">ウォッチを読み込めませんでした。<button type="button" className={`${textLink} ml-1`} onClick={() => void watches.refetch()}>もう一度読み込む</button></p>
        ) : watches.data.watches.length === 0 ? (
          <p className="text-sm text-zinc-500">公開データを決まった間隔で検索し、新しく見つかった公報を上の候補に出します。まだありません。</p>
        ) : (
          <ul className="space-y-2" data-testid="prior-watches">
            {watches.data.watches.map((w) => (
              <li key={w.id} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
                <div className="flex items-start gap-2">
                  <div className="min-w-0 flex-1">
                    <p className="break-words text-sm font-medium">{w.query}</p>
                    <p className="mt-0.5 text-xs text-zinc-500">{w.source_label} · {intervalLabel(w.interval_hours)}ごと</p>
                    <p className="mt-1 flex flex-wrap gap-1.5 text-xs">
                      {!w.enabled && <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">止めています</span>}
                      <span className="num min-w-0 break-words text-zinc-500">{w.last_run ? `前回 ${when(w.last_run)}${w.last_status ? ` · ${w.last_status}` : ""}` : "まだ動いていません"}</span>
                    </p>
                  </div>
                  {editable && (
                    <DropdownMenu ariaLabel="ウォッチの操作" trigger={<IconDots />} items={[
                      { label: "いま取得", onSelect: () => run.mutate(w) },
                      { label: "直す", onSelect: () => setForm(w) },
                      { label: w.enabled ? "止める" : "再開する", onSelect: () => toggle.mutate(w) },
                      { label: "削除", danger: true, separated: true, onSelect: () => setDeleting(w) },
                    ]} />
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
        {done.length > 0 && (
          <div className="mt-1">
            <button type="button" className="min-h-11 text-xs text-zinc-500 hover:underline" aria-expanded={showDone} onClick={() => setShowDone(!showDone)}>
              {showDone ? "処理済みを閉じる" : `処理済み（${done.length}）`}
            </button>
            {showDone && (
              <ul className="space-y-1">
                {done.map((h) => (
                  <li key={h.id}>
                    <button type="button" className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2 text-left text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800" onClick={() => setOpenDoc(h.doc_ref)}>
                      <span className="min-w-0 flex-1 truncate">{h.title || "（題名なし）"}</span>
                      <span className="shrink-0 text-xs text-zinc-500">{HIT_LABEL[h.status] ?? h.status}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>

      {form && <WatchForm caseId={c.id} watch={form === "new" ? null : form} onClose={() => setForm(null)} onSaved={() => { setForm(null); void refreshWatches(); }} onError={onError} />}
      {deleting && (
        <ConfirmDialog title="ウォッチを削除しますか？" message="このウォッチの定期の取得をやめます。取り込んだ公報と、先行文献に登録したものは残ります。"
          confirmLabel="削除する" busy={removeWatch.isPending} onConfirm={() => removeWatch.mutate(deleting)} onClose={() => setDeleting(null)} />
      )}
      {openDoc && <DocumentSheet docRef={openDoc} onClose={() => setOpenDoc(null)} />}
    </div>
  );
}

/** ウォッチの追加・直す。外へ送る検索語は保存の時と実行のたびにサーバーが自動で検査する。 */
function WatchForm({ caseId, watch, onClose, onSaved, onError }: {
  caseId: number; watch: Watch | null; onClose: () => void; onSaved: () => void; onError: (e: unknown) => void;
}) {
  const show = useToasts((s) => s.show);
  const { data } = useSources();
  const sources = data?.sources ?? [];
  const [source, setSource] = useState(watch?.source ?? "");
  const [query, setQuery] = useState(watch?.query ?? "");
  const [hours, setHours] = useState(watch?.interval_hours ?? 168);
  const [blocked, setBlocked] = useState<BlockedQuery | null>(null);
  const chosenId = source || firstReady(sources);
  const chosen = sources.find((s) => s.id === chosenId);
  const save = useMutation({
    mutationFn: (q: string) => {
      const body = { source: chosenId, query: q.trim(), interval_hours: hours, enabled: watch?.enabled ?? true };
      return watch ? patentsApi.updateWatch(caseId, watch.id, body) : patentsApi.createWatch(caseId, body);
    },
    onSuccess: () => { show(watch ? "保存しました" : "ウォッチを追加しました"); onSaved(); },
    onError: (e) => {
      const b = blockedOf(e);
      if (b) setBlocked(b); else onError(new Error(errorText(e)));
    },
  });
  const ok = Boolean(chosen && (chosen.ready || chosen.id === watch?.source) && query.trim());
  return (
    <BottomSheet title={watch ? "ウォッチを直す" : "ウォッチを追加"} onClose={onClose}>
      {!data ? <Skeleton className="h-40" /> : (
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (ok) { setBlocked(null); save.mutate(query); } }}>
          <label className="block text-xs font-medium text-zinc-500">取得先
            <div className="mt-1"><SourceSelect sources={sources} value={chosenId} onChange={setSource} /></div>
          </label>
          <label className="block text-xs font-medium text-zinc-500">検索語
            <input className={`${input} mt-1`} value={query} maxLength={500} placeholder={chosen?.hint} onChange={(e) => setQuery(e.target.value)} />
          </label>
          <label className="block text-xs font-medium text-zinc-500">間隔
            <select className={`${input} mt-1`} value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              {INTERVALS.map(([v, label]) => <option key={v} value={v}>{label}ごと</option>)}
            </select>
          </label>
          <OutboundNote />
          {blocked && <BlockedNotice blocked={blocked} busy={save.isPending}
            onUse={(q) => { setQuery(q); setBlocked(null); save.mutate(q); }} />}
          <button className={`${primaryButtonClass} w-full`} disabled={!ok || save.isPending}>{watch ? "保存" : "追加"}</button>
        </form>
      )}
    </BottomSheet>
  );
}
