/** 資料 → 知識 → アイデアの 3 段の画面（K5。docs/HANDOFF-knowledge-platform.md §6）。
 *
 *  - 上の帯（FlowRail）: 3 つの段を線でつなぎ、いまの段から次の段への線が流れる（動きを減らす設定では止まった破線）。
 *  - PC（1024px〜）は 2 列: 左に「資料」か「知識」、右に「アイデア」を出したまま。iPhone は 1 列で、段を切り替える。
 *  - 引用元へ行って戻る: 知識の「引用元を見る」で、その場が資料の本文に替わり、引用した所に印が付く。
 *    「知識へ戻る」（ブラウザの戻るでも同じ）で、押した知識のカードへ戻る（位置とフォーカス）。
 *  - 3 層を混ぜない: 資料は原文、知識は AI が抜き出して人が承認したもの（承認済みだけ根拠にできる）、アイデアは利用者の言葉。
 *  backend は変えていない。資料の検索は串刺し検索 GET /search、知識は /knowledge/essences/search と文献ごとの essences、
 *  アイデアは Patent の案件（FlowIdea.tsx）。画面の状態（段・検索語・選んだ資料・見ている引用）は URL に持つ。 */
import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { knowledgeApi, ESSENCE_KINDS, RELATION_LABEL } from "../../api/knowledge";
import { searchApi } from "../../api/searchApi";
import { EmptyState, IconButton, Skeleton, primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { IconBookOpen, IconCheck, IconChevronLeft, IconChevronRight, IconSearch } from "../../components/icons";
import { useToasts } from "../../stores";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import "./flow-desk.css";
import { card, input, subheading, textLink } from "../patents/shared";
import { DocumentSheet } from "./DocumentSheet";
import { FLOW_STAGES, type FlowStage } from "./FlowEntry";
import { EMPTY_DRAFT, IdeaPanel, KindChip, MAX_EVIDENCE, type Evidence, type IdeaDraft } from "./FlowIdea";

/** 知識の 1 件。approved でないものは見えるが、根拠にはできない。 */
interface Entry extends Evidence { approved: boolean }
const keyOf = (essenceRef: string, index: number) => `${essenceRef}#${index}`;
const cardId = (key: string) => `flow-k-${key.replace(/[^A-Za-z0-9]/g, "-")}`;

export function FlowBoard() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const navigate = useNavigate();
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const stage: FlowStage = FLOW_STAGES.find((s) => s.id === params.get("stage"))?.id ?? "source";
  const q = params.get("q") ?? "";
  const doc = params.get("doc") ?? "";
  const cite = params.get("cite") ?? "";
  const [text, setText] = useState(q);
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [draft, setDraft] = useState<IdeaDraft>(EMPTY_DRAFT);
  const [sheet, setSheet] = useState<string | null>(null);
  useEffect(() => setText(q), [q]);

  const patch = (next: Record<string, string>, opts: { push?: boolean } = {}) => {
    const merged = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) { if (v) merged.set(k, v); else merged.delete(k); }
    setParams(merged, opts.push ? { state: { flowCite: true } } : { replace: true });
  };

  const found = useQuery({ queryKey: ["flow-find", q], queryFn: () => searchApi.findDocuments(q), enabled: Boolean(q), staleTime: 60_000 });
  const cross = useQuery({ queryKey: ["flow-cross", q], queryFn: () => knowledgeApi.searchEssences(q), enabled: Boolean(q) && !doc, staleTime: 60_000 });
  const docEssences = useQuery({ queryKey: ["knowledge-essences", doc], queryFn: () => knowledgeApi.essences(doc), enabled: Boolean(doc) });
  const docDetail = useQuery({ queryKey: ["knowledge-doc", doc], queryFn: () => knowledgeApi.document(doc), enabled: Boolean(doc) });
  const docs = found.data ?? [];
  const docTitle = docs.find((d) => d.ref === doc)?.title || docDetail.data?.title || "選んだ資料";
  const kinds = docEssences.data?.kinds ?? cross.data?.kinds ?? ESSENCE_KINDS;

  let entries: Entry[] = [];
  if (doc) {
    // その資料の、いちばん新しい「できあがった」抜き出し。原文が変わった（stale）ものは承認が効かない
    const row = docEssences.data?.essences.find((r) => r.status === "succeeded");
    entries = (row?.items ?? []).map((item, index) => {
      const essence_ref = `${row!.shard}:${row!.id}`;
      return { key: keyOf(essence_ref, index), essence_ref, item_index: index, doc_ref: doc, doc_title: docTitle, kind: item.kind,
        summary: item.summary, quote: item.quote, start: item.start, end: item.end, approved: item.review_status === "approved" && !row!.stale };
    });
  } else {
    entries = (cross.data?.items ?? []).map((i) => ({ ...i, key: keyOf(i.essence_ref, i.item_index), approved: true }));
  }
  const loadingKnowledge = doc ? docEssences.isLoading : cross.isLoading;
  const cited = cite ? [...entries, ...evidence].find((e) => e.key === cite) : undefined;

  const picked = (key: string) => evidence.some((e) => e.key === key);
  const toggle = (e: Entry) => {
    if (picked(e.key)) { setEvidence(evidence.filter((x) => x.key !== e.key)); return; }
    if (evidence.length >= MAX_EVIDENCE) { show(`根拠は ${MAX_EVIDENCE} 件までです。外すものを選んでください`); return; }
    setEvidence([...evidence, e]);
  };

  // 引用元から戻ったら、押した知識のカードへ戻す（位置とフォーカス）
  const lastCite = useRef("");
  useEffect(() => {
    if (cite) { lastCite.current = cite; return; }
    if (!lastCite.current) return;
    const el = document.getElementById(cardId(lastCite.current))?.querySelector<HTMLElement>("[data-cite]");
    lastCite.current = "";
    el?.scrollIntoView({ block: "center" });
    el?.focus({ preventScroll: true });
  }, [cite]);
  const openCite = (e: Evidence) => patch({ cite: e.key, stage: stage === "idea" ? "knowledge" : stage }, { push: true });
  const closeCite = () => {
    if ((location.state as { flowCite?: boolean } | null)?.flowCite) navigate(-1);
    else patch({ cite: "" });
  };

  const counts: Record<FlowStage, number> = { source: docs.length, knowledge: entries.length, idea: evidence.length };
  const left: FlowStage = stage === "idea" ? "knowledge" : stage;

  // PC の姿（docs/design-lux-desktop.md 4.3・幅 1360px〜）: 3 つの段を横に並べた机。資料・知識・アイデアが同時に見える。それより狭い幅は前のまま。
  const wide = useMediaQuery("(min-width: 1360px)");
  const searchForm = (
              <form role="search" className="mb-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (text.trim()) patch({ q: text.trim(), doc: "", stage: left === "source" ? "" : left }); }}>
                <input className={input} value={text} onChange={(e) => setText(e.target.value)} aria-label="資料と知識を探す"
                  placeholder="言葉・公報番号で探す（例: ゲート駆動 損失）" />
                <IconButton label="探す" variant="primary" type="submit" disabled={!text.trim() || found.isFetching}><IconSearch /></IconButton>
              </form>
  );
  const sourceSection = (
                <section aria-labelledby="flow-source-title" key="source" className="nx-enter">
                  <h2 id="flow-source-title" className={`${subheading} mb-2`}>資料</h2>
                  {!q ? (
                    <EmptyState>調べたい言葉を入れると、取り込んだ公報・論文・規格から資料を探します。資料を選ぶと、そこから抜き出した知識へ進みます。</EmptyState>
                  ) : found.isLoading ? <Skeleton className="h-32" /> : found.isError ? (
                    <EmptyState actions={<button className={secondaryButtonClass} onClick={() => void found.refetch()}>もう一度探す</button>}>資料を探せませんでした。</EmptyState>
                  ) : docs.length === 0 ? (
                    <EmptyState>見つかりませんでした。言葉を変えるか、Patent の「公報」・Knowledge の「資料」で取り込んでください。</EmptyState>
                  ) : (
                    <>
                      <ul className="space-y-2">
                        {docs.map((d) => (
                          <li key={d.ref} className={`${card} flex items-center gap-1 !p-0`}>
                            <button type="button" onClick={() => patch({ doc: d.ref, stage: "knowledge" })} aria-label={`${d.title || "題名なし"} の知識を見る`}
                              className="group flex min-h-16 min-w-0 flex-1 items-center gap-2 rounded-2xl p-3 text-left">
                              <span className="min-w-0 flex-1">
                                <span className="flex items-center gap-2">
                                  <span className="min-w-0 truncate text-sm font-semibold group-hover:text-accent-700 dark:group-hover:text-accent-300">{d.title || "（題名なし）"}</span>
                                  {RELATION_LABEL[d.relation] && <span className="shrink-0 rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{RELATION_LABEL[d.relation]}</span>}
                                </span>
                                {d.passages[0] && <span className="mt-1 line-clamp-2 text-xs text-zinc-600 dark:text-zinc-400">{d.passages[0].text}</span>}
                              </span>
                              <span className="flex shrink-0 items-center text-xs font-medium text-accent-700 dark:text-accent-300">知識<IconChevronRight aria-hidden className="transition-transform group-hover:translate-x-0.5" /></span>
                            </button>
                            <IconButton variant="ghost" label={`${d.title || "資料"} を開く`} className="mr-1" onClick={() => setSheet(d.ref)}><IconBookOpen /></IconButton>
                          </li>
                        ))}
                      </ul>
                      <button type="button" className={`${textLink} mt-1`} onClick={() => patch({ doc: "", stage: "knowledge" })}>見つかった資料すべての知識を見る</button>
                    </>
                  )}
                </section>
  );
  const knowledgeSection = (
                <section aria-labelledby="flow-knowledge-title" key={`knowledge-${doc}`} className="nx-enter">
                  <div className="mb-2 flex flex-wrap items-center gap-x-2">
                    <h2 id="flow-knowledge-title" className={`${subheading} min-w-0 flex-1 truncate`}>
                      {doc ? <>知識 — {docTitle}</> : q ? <>知識 — 「{q}」に近い資料の承認済み</> : "知識"}
                    </h2>
                    {doc && q && <button type="button" className={textLink} onClick={() => patch({ doc: "" })}>すべての資料の知識</button>}
                  </div>
                  {!q && !doc ? (
                    <EmptyState actions={<button className={secondaryButtonClass} onClick={() => patch({ stage: "" })}>資料を探す</button>}>
                      まず資料を探してください。資料から抜き出して承認した知識が、ここに並びます。
                    </EmptyState>
                  ) : loadingKnowledge ? <Skeleton className="h-32" /> : entries.length === 0 ? (
                    <EmptyState actions={doc
                      ? <button className={secondaryButtonClass} onClick={() => setSheet(doc)}>資料を開く</button>
                      : <button className={secondaryButtonClass} onClick={() => patch({ stage: "" })}>資料を選ぶ</button>}>
                      {doc
                        ? "この資料からは、まだ知識を抜き出していません。資料を開いて知識を抽出し、承認すると、根拠に使えます。"
                        : "承認済みの知識は見つかりませんでした。資料を選んで開き、知識を抽出して承認してください。"}
                    </EmptyState>
                  ) : (
                    <ul className="space-y-2">
                      {entries.map((e) => (
                        <KnowledgeCard key={e.key} entry={e} kinds={kinds} showDoc={!doc} picked={picked(e.key)}
                          onToggle={() => toggle(e)} onCite={() => openCite(e)} onOpenDoc={() => setSheet(e.doc_ref)} />
                      ))}
                    </ul>
                  )}
                </section>
  );
  const ideaPanel = (
    <IdeaPanel evidence={evidence} draft={draft} onDraft={setDraft} onCite={openCite}
      onRemove={(key) => setEvidence(evidence.filter((e) => e.key !== key))} onPick={() => patch({ stage: "knowledge" })} />
  );
  const sheetEl = sheet && (
    <DocumentSheet docRef={sheet} onClose={() => {
      // 資料の画面で抽出・承認したかもしれないので、知識を読み直す
      qc.invalidateQueries({ queryKey: ["knowledge-essences", sheet] });
      qc.invalidateQueries({ queryKey: ["flow-cross"] });
      setSheet(null);
    }} />
  );
  if (wide) {
    const cols: [FlowStage, JSX.Element][] = [
      ["source", <>{searchForm}{sourceSection}</>],
      ["knowledge", cited ? <CitationView entry={cited} onBack={closeCite} /> : knowledgeSection],
      ["idea", ideaPanel],
    ];
    return (
      <div className="kf-desk" data-testid="flow-desk">
        <div className="kf-rail"><FlowRail stage={stage} counts={counts} onStage={(s) => patch({ stage: s === "source" ? "" : s, cite: "" })} /></div>
        <div className="kf-cols">
          {cols.map(([id, body], i) => (
            <div key={id} className="kf-col" data-stage={id} data-active={stage === id || undefined} data-testid={`flow-col-${id}`}>
              <p className="kf-col-h"><span className="num">{String(i + 1).padStart(2, "0")}</span>{FLOW_STAGES[i].label}<small>{FLOW_STAGES[i].hint}</small></p>
              {body}
            </div>
          ))}
        </div>
        {sheetEl}
      </div>
    );
  }

  return (
    <div>
      <FlowRail stage={stage} counts={counts} onStage={(s) => patch({ stage: s === "source" ? "" : s, cite: "" })} />
      <div className="items-start lg:grid lg:grid-cols-[minmax(0,1fr)_22rem] lg:gap-6">
        <div className={stage === "idea" && !cited ? "hidden lg:block" : ""}>
          {cited ? <CitationView entry={cited} onBack={closeCite} /> : (
            <>
              {searchForm}
              {left === "source" ? sourceSection : knowledgeSection}
            </>
          )}
        </div>
        <div className={`lg:sticky lg:top-4 ${stage === "idea" && !cited ? "nx-enter" : "hidden lg:block"}`}>
          {ideaPanel}
        </div>
      </div>

      {/* iPhone: 根拠を選んだら、次の段へ進む帯を下に出す（選んだ数が分かり、戻らずに進める） */}
      {evidence.length > 0 && stage !== "idea" && !cited && (
        <div className="nx-enter sticky bottom-3 z-10 mt-4 lg:hidden">
          <button type="button" className={`${primaryButtonClass} w-full shadow-lg`} onClick={() => patch({ stage: "idea" })}>
            根拠 <span className="num">{evidence.length}/{MAX_EVIDENCE}</span> 件でアイデアへ進む<IconChevronRight aria-hidden />
          </button>
        </div>
      )}
      {sheetEl}
    </div>
  );
}

/** 3 つの段と、その間の線。いまの段から次の段への線だけが流れる（次に進む先を示す）。済んだ段までの線は実線。 */
function FlowRail({ stage, counts, onStage }: { stage: FlowStage; counts: Record<FlowStage, number>; onStage: (s: FlowStage) => void }) {
  const at = FLOW_STAGES.findIndex((s) => s.id === stage);
  return (
    <nav aria-label="進め方" className="mb-4">
      <ol className="flex items-start">
        {FLOW_STAGES.map(({ id, label, hint, Icon }, i) => {
          const active = i === at;
          const done = i < at;
          return (
            <li key={id} className={`flex min-w-0 items-start ${i < FLOW_STAGES.length - 1 ? "flex-1" : ""}`}>
              <button type="button" aria-current={active ? "step" : undefined} onClick={() => onStage(id)}
                aria-label={`${i + 1}. ${label}${counts[id] ? `（${counts[id]} 件）` : ""}`}
                className="group flex min-h-11 shrink-0 flex-col items-center gap-1 rounded-xl px-1 text-center sm:flex-row sm:gap-2.5 sm:text-left">
                <span className={`relative grid h-10 w-10 place-items-center rounded-full text-lg transition-colors ${active
                  ? "bg-accent-600 text-white shadow-md shadow-accent-600/30"
                  : done ? "bg-accent-600/15 text-accent-700 dark:text-accent-300"
                    : "bg-zinc-100 text-zinc-500 group-hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-400 dark:group-hover:bg-zinc-700"}`}>
                  <Icon aria-hidden />
                  {counts[id] > 0 && (
                    <span key={counts[id]} aria-hidden className="nx-pop num absolute -right-1.5 -top-1.5 grid h-5 min-w-5 place-items-center rounded-full bg-white px-1 text-[10px] font-bold text-accent-700 shadow ring-1 ring-accent-600/30 dark:bg-zinc-900 dark:text-accent-300">{counts[id]}</span>
                  )}
                </span>
                <span className="min-w-0">
                  <span className={`block text-xs font-semibold ${active ? "text-zinc-900 dark:text-zinc-50" : "text-zinc-500"}`}>{label}</span>
                  <span className="hidden text-[11px] leading-tight text-zinc-500 md:block">{hint}</span>
                </span>
              </button>
              {i < FLOW_STAGES.length - 1 && (
                <svg aria-hidden className="mx-1 mt-[18px] h-1 min-w-4 flex-1 text-accent-600 dark:text-accent-400" width="100%" height="4">
                  <line x1="0" y1="2" x2="100%" y2="2" stroke="currentColor" strokeWidth="2" strokeLinecap="round"
                    className={done ? "" : active ? "nx-edge-flow" : "opacity-30"} strokeDasharray={done ? undefined : "5 5"} />
                </svg>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

function KnowledgeCard({ entry, kinds, showDoc, picked, onToggle, onCite, onOpenDoc }: {
  entry: Entry; kinds: Record<string, string>; showDoc: boolean; picked: boolean; onToggle: () => void; onCite: () => void; onOpenDoc: () => void;
}) {
  return (
    <li id={cardId(entry.key)} className={`${card} !p-3 transition-colors ${picked ? "!border-accent-600 ring-1 ring-accent-600/40" : ""}`}>
      <div className="flex items-center gap-2">
        <KindChip kind={entry.kind} kinds={kinds} />
        {showDoc && <span className="min-w-0 flex-1 truncate text-xs text-zinc-500">{entry.doc_title}</span>}
        {!entry.approved && <span className="ml-auto shrink-0 rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">未承認</span>}
      </div>
      <p className="mt-2 break-words text-sm font-medium leading-relaxed">{entry.summary}</p>
      <blockquote className="mt-1.5 line-clamp-3 break-words border-l-2 border-zinc-300 pl-2 text-xs leading-relaxed text-zinc-600 dark:border-zinc-700 dark:text-zinc-400">{entry.quote}</blockquote>
      <div className="mt-2 flex flex-wrap gap-2">
        <button type="button" data-cite className={`${secondaryButtonClass} flex-1`} onClick={onCite}>引用元を見る</button>
        {entry.approved ? (
          <button type="button" aria-pressed={picked} onClick={onToggle}
            className={picked ? "inline-flex min-h-11 flex-1 items-center justify-center gap-1.5 rounded-xl bg-accent-600/10 px-4 text-sm font-medium text-accent-700 dark:text-accent-300" : `${primaryButtonClass} flex-1`}>
            {picked ? <><IconCheck aria-hidden />根拠にした（外す）</> : "根拠にする"}
          </button>
        ) : (
          <button type="button" className={`${secondaryButtonClass} flex-1`} onClick={onOpenDoc}>資料を開いて承認する</button>
        )}
      </div>
    </li>
  );
}

const CONTEXT_CHARS = 1500;
/** 引用元: 資料の本文の、引用した所に印を付けて見せる。位置は保存された [start, end) を使い、本文と合わなければ本文から探す。
 *  本文が長いときは前後だけ（全体は「資料を開く」で）。見つからないとき（本文が保存されていない・途中までしか読めない）は引用だけ出す。 */
function CitationView({ entry, onBack }: { entry: Evidence; onBack: () => void }) {
  const { data: doc, isLoading } = useQuery({ queryKey: ["knowledge-doc", entry.doc_ref], queryFn: () => knowledgeApi.document(entry.doc_ref) });
  const [sheet, setSheet] = useState(false);
  const mark = useRef<HTMLElement | null>(null);
  const back = useRef<HTMLButtonElement | null>(null);
  const body = doc?.text ?? "";
  let start = -1;
  if (body && entry.quote) {
    start = entry.start !== undefined && entry.end !== undefined && body.slice(entry.start, entry.end) === entry.quote ? entry.start : body.indexOf(entry.quote);
  }
  const end = start + entry.quote.length;
  const from = Math.max(0, start - CONTEXT_CHARS);
  const to = Math.min(body.length, end + CONTEXT_CHARS);
  useEffect(() => { back.current?.focus({ preventScroll: true }); }, []);
  useEffect(() => { if (start >= 0) mark.current?.scrollIntoView({ block: "center" }); }, [start, doc?.ref]);
  return (
    <section aria-labelledby="flow-cite-title" className="nx-enter">
      <button ref={back} type="button" className={`${secondaryButtonClass} mb-3 pl-2`} onClick={onBack}><IconChevronLeft aria-hidden />知識へ戻る</button>
      <div className={card}>
        <p className={subheading}>引用元</p>
        <h2 id="flow-cite-title" className="mt-0.5 break-words text-base font-semibold">{doc?.title ?? entry.doc_title}</h2>
        <p className="mt-2 flex items-start gap-2 text-sm"><KindChip kind={entry.kind} /><span className="min-w-0 break-words">{entry.summary}</span></p>
        {isLoading ? <Skeleton className="mt-3 h-40" /> : start >= 0 ? (
          <div className="mt-3 max-h-[60vh] overflow-y-auto whitespace-pre-wrap break-words rounded-xl bg-zinc-50 p-3 text-sm leading-relaxed dark:bg-zinc-800/50" tabIndex={0} aria-label="資料の本文（引用した所に印）">
            {from > 0 && <span className="text-zinc-400">…</span>}
            {body.slice(from, start)}
            <mark ref={mark} className="rounded bg-amber-200 px-0.5 text-zinc-900 dark:bg-amber-400/80">{body.slice(start, end)}</mark>
            {body.slice(end, to)}
            {to < body.length && <span className="text-zinc-400">…</span>}
          </div>
        ) : (
          <>
            <blockquote className="mt-3 whitespace-pre-wrap break-words border-l-2 border-amber-400 pl-3 text-sm leading-relaxed">{entry.quote}</blockquote>
            <p className="mt-2 text-xs text-zinc-500">本文の中の位置を示せませんでした（本文を保存していない資料か、画面で読める範囲の外です）。資料を開いて確かめてください。</p>
          </>
        )}
        <button type="button" className={`${textLink} mt-1`} onClick={() => setSheet(true)}>資料を開く（全文・図・書誌）</button>
      </div>
      {sheet && <DocumentSheet docRef={entry.doc_ref} onClose={() => setSheet(false)} />}
    </section>
  );
}
