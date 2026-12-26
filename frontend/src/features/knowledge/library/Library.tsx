/** 資料: 種類（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査）ごとに、取り込んだ文書を一覧して絞り込む。最初に開くのは特許の一覧。
 *
 *  - 2026-12-13 の整理: 種類は「探す」の資料のチップと同じ表・同じ名前・同じ並び（api/materialKinds.ts）。複数選べて、全部外すと資料の全部。件数 0 の種類は隠す。
 *    講座・参照コード・ベンチマークは手元に文書が無く、Noesis の一覧を同じ表に並べる（題・種類・出どころ・守る資料の印。開くと Noesis の小さなシート）。
 *    1 つだけ選んだときは種類ごとの列と絞り込み（大分類・発行元など）、複数のときは共通の列。
 *
 *  - 上の欄は一覧の絞り込み（打つと下の一覧がすぐ絞られ、分類のタブに「その言葉が当たる件数」が出る）。
 *    言葉で探す窓（結果の抜粋・知識・ニュース）は「探す」だけ。ここからは「すべての種類から探す」で移る（2026-12-02 の整理）。
 *  - 規格の登録（ライセンスの判定つき）は、規格の分類の ＋。
 *  - 同じ公報の文書（公開のページと手元の PDF）は 1 行にまとめて出る（「手元の PDF あり」の印。出どころは詳細で）。
 *  - 特許は大分類（A〜H）・出願人・公開年、規格は発行元・状態で絞る。並べ替えは新しい順と関連順。
 *  - 消す（2026-12-02）: 「選ぶ」か行の長押しで選択に入り、「消す（n 件）」→ 確かめの小窓。消した資料は 30 日間ごみ箱（エキスパート）に入り戻せる。
 *    分類ごとに「この分類を全部選ぶ」（ページに関係なく、いまの絞り込みに当たる全部）。同じ公報のまとめの行は、どの写しを消すかを選べる。
 *  - 1 ページ 50 件のページ送り（1 万件でも画面に置く行は 50 行）。細かい情報（置き場所など）はエキスパートの中。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { knowledgeApi, AI_USE_LABEL, type LibraryCategory, type LibraryItem, type LibraryPage } from "../../../api/knowledge";
import { MATERIAL_LABEL, toggleMaterial } from "../../../api/materialKinds";
import { NoesisPreview, type NoesisPreviewHit } from "../NoesisPreview";
import { useExpert } from "../../../components/ExpertSwitch";
import { IconPlus, IconSearch, IconTrash, IconX } from "../../../components/icons";
import { Skeleton, secondaryButtonClass } from "../../../components/ui";
import { useAuth } from "../../../stores";
import { AddStandardSheet } from "./AddStandardSheet";
import { AddBookSheet } from "./AddBookSheet";
import { AutoSaveToggle } from "./ResearchView";
import { DeleteConfirm, TrashSheet, groupOf } from "./DeleteDocs";
import { collectionLabels, useCollections } from "../collections";
import { CATEGORIES, CATEGORY_LABEL, CategoryBadge, Highlight, SECTION_NAME, SectionBadge, StatusBadge } from "./parts";

const PER_PAGE = 50;
const selectClass = "min-h-11 min-w-0 rounded-xl border border-zinc-300 bg-white px-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
const EMPTY_FILTERS = { section: "", assignee: "", year: "", publisher: "", status: "" };
const COLUMNS: Record<LibraryCategory, string> = {
  patent: "@2xl:grid-cols-[10.5rem_minmax(0,1fr)_11rem_6rem]",
  standard: "@2xl:grid-cols-[13rem_minmax(0,1fr)_5rem_5.5rem]",
  paper: "@2xl:grid-cols-[minmax(0,1fr)_10rem_6rem]",
  book: "@2xl:grid-cols-[minmax(0,1fr)_12rem_5rem_4.5rem]",
  general: "@2xl:grid-cols-[minmax(0,1fr)_10rem_6rem]",
  research: "@2xl:grid-cols-[minmax(0,1fr)_9rem_6rem]",
  lecture: "@2xl:grid-cols-[minmax(0,1fr)_10rem_6rem]",
  code_ref: "@2xl:grid-cols-[minmax(0,1fr)_10rem_6rem]",
  benchmark: "@2xl:grid-cols-[minmax(0,1fr)_10rem_6rem]",
};
const MIXED_COLUMNS = "@2xl:grid-cols-[13rem_minmax(0,1fr)_10rem_6rem]";   // 複数の種類を選んだとき（種類の札・題名・出どころ・日付）
const MIXED_HEAD = ["種類・番号", "題名・要約", "置き場所・出どころ", "日付"];
const HEAD: Record<LibraryCategory, string[]> = {
  patent: ["公報番号", "題名・要約", "出願人", "公開日"],
  standard: ["発行元・番号", "題名・要約", "版", "状態"],
  paper: ["題名・要約", "置き場所", "取り込み"],
  book: ["題名・要約", "著者・出版社", "年", "章"],
  general: ["題名・要約", "置き場所", "取り込み"],
  research: ["問い・答え", "根拠・主張", "調べた日"],
  lecture: ["題名", "出どころ", "日付"],
  code_ref: ["題名", "出どころ", "日付"],
  benchmark: ["題名", "出どころ", "日付"],
};
const EMPTY_TEXT: Record<LibraryCategory, string> = {
  patent: "特許公報はまだありません。Patent の「公報」で取得するか、「入れる」から入れると、ここに並びます。",
  standard: "規格はまだありません。番号と入手のしかたを入れると、本文を保存できるか・AI に使えるかを判定して登録します。",
  paper: "論文はまだありません。「入れる」から PDF を入れると、ここに並びます。",
  book: "本はまだありません。「本を入れる」から DRM の無い PDF・EPUB を入れると、章ごとに読み取ってここに並びます。",
  general: "一般の資料はまだありません。「入れる」から入れると、ここに並びます。",
  research: "調査はまだありません。AI アシスタントで Web 調査などをすると、答えと根拠の資料がここに入ります。",
  lecture: "講座はまだありません。Noesis とつながると、Noesis の技術の分野にある講座がここに並びます。",
  code_ref: "参照コードはまだありません。Noesis とつながると、Noesis のソフトウェアの分野にある参照コードがここに並びます。",
  benchmark: "ベンチマークはまだありません。Noesis とつながると、Noesis のソフトウェアの分野にあるベンチマークがここに並びます。",
};

function useDebounced<T>(value: T, ms: number): T {
  const [out, setOut] = useState(value);
  useEffect(() => { const t = setTimeout(() => setOut(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return out;
}

export function Library({ categories, onCategories, onOpen, onManage, onSearchAll, fixed = false, actions, emptyText, currentRef = null }: {
  /** 右に開いている資料（PC の一覧＋詳細）。その行に印を付ける */
  currentRef?: string | null;
  /** 選んでいる種類（空＝資料の全部） */
  categories: LibraryCategory[];
  onCategories: (categories: LibraryCategory[]) => void;
  onOpen: (ref: string) => void;
  onManage: () => void;
  /** 絞り込みの言葉を持って「探す」へ移る */
  onSearchAll: (q: string) => void;
  /** 種類を固定して出す（Patent の「公報」＝特許だけ）。種類のチップを出さない */
  fixed?: boolean;
  /** 絞り込みの欄の右に置く操作（Patent の「公報を入れる」） */
  actions?: React.ReactNode;
  /** 空のときの案内（種類を固定したとき） */
  emptyText?: string;
}) {
  const place = collectionLabels(useCollections().data);
  const can = useAuth((s) => s.can);
  const single: LibraryCategory | null = categories.length === 1 ? categories[0] : null;   // 1 つだけ選んだとき: 種類ごとの列と絞り込み
  const category = categories.join(",");
  const [remote, setRemote] = useState<NoesisPreviewHit | null>(null);   // Noesis にだけある資料（講座など）の小さなシート
  const [adding, setAdding] = useState(false);
  const addStandard = categories.includes("standard") && can("workflows.edit");      // 規格・本の登録は、その種類を選んでいるとき（複数のうちの 1 つでも）
  const addBook = categories.includes("book") && can("workflows.edit");
  const [addingBook, setAddingBook] = useState(false);
  const [text, setText] = useState("");
  const q = useDebounced(text.trim(), 220);
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [sort, setSort] = useState("");
  const [broad, setBroad] = useState(false);
  const [page, setPage] = useState(1);
  const top = useRef<HTMLDivElement | null>(null);
  const expert = useExpert();
  const canDelete = can("workflows.edit");
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());   // 個々の文書の ref（同じ公報の写しも別に持つ）
  const [confirm, setConfirm] = useState(false);
  const [trashOpen, setTrashOpen] = useState(false);
  const [picking, setPicking] = useState(false);
  const stopSelecting = () => { setSelecting(false); setSelected(new Set()); };
  // 言葉・分類・絞り込みが変わったら 1 ページ目へ。分類を変えたら、その分類に無い絞り込みは外す
  useEffect(() => setPage(1), [q, category, filters, sort, broad]);
  useEffect(() => { setFilters(EMPTY_FILTERS); setSelected(new Set()); }, [category]);
  useEffect(() => { if (!q) { setBroad(false); setSort(""); } }, [q]);
  const query = { category: category || "all", q, ...filters, sort, match: broad ? "broad" : "strict", page, per_page: PER_PAGE };
  const { data, isFetching, isError, refetch } = useQuery({
    queryKey: ["knowledge-library", query], queryFn: () => knowledgeApi.library(query), placeholderData: keepPreviousData, staleTime: 15_000,
  });
  const filtered = Object.values(filters).some(Boolean);
  const set = (patch: Partial<typeof EMPTY_FILTERS>) => setFilters((f) => ({ ...f, ...patch }));
  const go = (n: number) => { setPage(n); top.current?.scrollIntoView({ block: "start" }); };
  const rowRefs = (item: LibraryItem) => [item.ref, ...(item.copies ?? []).map((c) => c.ref)];
  const toggleRow = (item: LibraryItem) => setSelected((cur) => {
    const next = new Set(cur);
    const on = next.has(item.ref);
    for (const r of rowRefs(item)) { if (on) next.delete(r); else next.add(r); }
    return next;
  });
  const visibleRefs = useMemo(() => new Set((data?.items ?? []).flatMap(rowRefs)), [data]);   // eslint-disable-line react-hooks/exhaustive-deps
  const groups = (data?.items ?? []).filter((i) => selected.has(i.ref)).map((i) => ({ ...groupOf(i), refs: groupOf(i).refs.filter((r) => selected.has(r.ref)) }));
  const extraRefs = [...selected].filter((r) => !visibleRefs.has(r));
  const selectAll = async () => {
    setPicking(true);
    try { const out = await knowledgeApi.libraryRefs(query); setSelected(new Set(out.refs)); } finally { setPicking(false); }
  };
  // 長押しで選択へ入る（指を離すまで 0.5 秒。動いたらやめる）。長押しのあとに続く click は開かない
  const press = useRef<{ timer: number; x: number; y: number; fired: boolean }>({ timer: 0, x: 0, y: 0, fired: false });
  const clearPress = () => window.clearTimeout(press.current.timer);
  const pressProps = (item: LibraryItem) => ({
    onClick: () => {
      if (press.current.fired) { press.current.fired = false; return; }
      if (item.origin === "noesis") setRemote({ noesisRef: item.ref, title: item.title, titleJa: "", media: item.source ?? "", date: item.date, url: "", excerpt: "", summary: "", kindLabel: MATERIAL_LABEL[item.category], ident: item.ident, localOnly: item.local_only });
      else if (selecting) toggleRow(item); else onOpen(item.ref);
    },
    ...(canDelete && item.origin !== "noesis" ? {
      onPointerDown: (e: React.PointerEvent) => {
        press.current.fired = false; press.current.x = e.clientX; press.current.y = e.clientY; clearPress();
        press.current.timer = window.setTimeout(() => { press.current.fired = true; setSelecting(true); setSelected((cur) => new Set([...cur, ...rowRefs(item)])); }, 500);
      },
      onPointerMove: (e: React.PointerEvent) => { if (Math.abs(e.clientX - press.current.x) + Math.abs(e.clientY - press.current.y) > 10) clearPress(); },
      onPointerUp: clearPress, onPointerCancel: clearPress, onPointerLeave: clearPress,
      onContextMenu: (e: React.MouseEvent) => e.preventDefault(),
    } : {}),
  });
  // 件数 0 の種類は隠す（選んでいるもの・全部 0 のときは隠さない）
  const shownKinds = !data || CATEGORIES.every(([id]) => !data.counts[id]) ? CATEGORIES : CATEGORIES.filter(([id]) => data.counts[id] > 0 || categories.includes(id));
  const typing = text.trim() !== q || (isFetching && Boolean(q));
  return (
    <div data-testid="library" className="space-y-3">
      <div className="flex items-center gap-2">
        <div className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-xl border border-zinc-300 bg-white px-3 focus-within:border-accent-500 focus-within:ring-2 focus-within:ring-accent-500/20 dark:border-zinc-700 dark:bg-zinc-900">
          <span aria-hidden className={`shrink-0 text-base text-zinc-400 ${typing ? "animate-pulse" : ""}`}><IconSearch /></span>
          <input type="search" aria-label="一覧を絞り込む" value={text} onChange={(e) => setText(e.target.value)} enterKeyHint="search" autoComplete="off"
            placeholder="一覧を絞り込む（言葉・番号・出願人）"
            className="min-w-0 flex-1 bg-transparent py-2 text-sm outline-none placeholder:text-zinc-400 [&::-webkit-search-cancel-button]:hidden" />
          {text && (
            <button type="button" aria-label="絞り込みの言葉を消す" onClick={() => setText("")}
              className="-mr-2 grid h-9 w-9 shrink-0 place-items-center rounded-full text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"><IconX /></button>
          )}
        </div>
        {addBook && (
          <button type="button" aria-label="本を入れる" title="本を入れる" onClick={() => setAddingBook(true)}
            className="inline-flex h-11 shrink-0 items-center gap-1 rounded-xl bg-accent-600 px-3 text-sm font-medium text-white hover:bg-accent-700"><IconPlus aria-hidden />本を入れる</button>
        )}
        {actions}
        {addStandard && (
          <button type="button" aria-label="規格を登録" title="規格を登録" onClick={() => setAdding(true)}
            className="inline-flex h-11 shrink-0 items-center gap-1 rounded-xl bg-accent-600 px-3 text-sm font-medium text-white hover:bg-accent-700"><IconPlus aria-hidden />登録</button>
        )}
      </div>
      <div ref={top} className="scroll-mt-16">
        {!fixed && <div role="group" aria-label="資料の種類" data-testid="library-kinds" className="flex flex-wrap gap-1.5">
          {shownKinds.map(([id, label]) => (
            <button key={id} type="button" aria-pressed={categories.includes(id)} data-kind={id} onClick={() => onCategories(toggleMaterial(categories, id))}
              className={`inline-flex min-h-11 items-center gap-1.5 whitespace-nowrap rounded-full border px-3 text-sm transition md:min-h-9 ${categories.includes(id)
                ? "border-accent-500 bg-accent-50 font-medium text-accent-800 dark:border-accent-400 dark:bg-accent-500/15 dark:text-accent-200"
                : "border-zinc-200 bg-white text-zinc-700 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:border-zinc-500"}`}>
              {label}{data && <>{" "}<span className="num text-[11px] font-normal text-zinc-500 dark:text-zinc-400">{(data.counts[id] ?? 0).toLocaleString()}</span></>}
            </button>
          ))}
        </div>}
      </div>
      {single === "book" && (
        <p data-testid="book-policy" className="text-xs text-zinc-500">本は機密として保存し、手元の LLM だけで使います（クラウドへは渡しません）。</p>
      )}
      {single === "research" && <AutoSaveToggle canEdit={can("workflows.edit")} />}
      {data && single && <Filters data={data} category={single} filters={filters} set={set} />}
      <div className="flex min-h-9 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-zinc-500">
        <p className="num" aria-live="polite" data-testid="library-total">
          {data ? `${data.total.toLocaleString()} 件${q ? `（「${q}」）` : ""}` : " "}
        </p>
        {filtered && Boolean(data?.items.length) && <button type="button" className="text-accent-700 underline-offset-2 hover:underline dark:text-accent-300" onClick={() => setFilters(EMPTY_FILTERS)}>絞り込みを外す</button>}
        {q && <button type="button" className="min-h-9 text-accent-700 underline-offset-2 hover:underline dark:text-accent-300" onClick={() => onSearchAll(q)}>すべての種類から探す ›</button>}
        <span className="flex-1" />
        {canDelete && !selecting && Boolean(data?.items.length) && (
          <button type="button" className="min-h-9 text-accent-700 underline-offset-2 hover:underline dark:text-accent-300" onClick={() => setSelecting(true)}>選ぶ</button>
        )}
        {canDelete && expert && (
          <button type="button" className="min-h-9 text-accent-700 underline-offset-2 hover:underline dark:text-accent-300" onClick={() => setTrashOpen(true)}>ごみ箱</button>
        )}
        {q && (
          <label className="flex min-h-9 items-center gap-1.5">
            <input type="checkbox" className="h-4 w-4 accent-accent-600" checked={broad} onChange={(e) => setBroad(e.target.checked)} />意味の近い文書も
          </label>
        )}
        {q && (
          <select aria-label="並べ替え" className={`${selectClass} !min-h-9 text-xs`} value={sort || data?.sort || "relevance"} onChange={(e) => setSort(e.target.value)}>
            <option value="relevance">関連順</option>
            <option value="newest">新しい順</option>
          </select>
        )}
      </div>
      {isError && !data ? (
        <Notice>一覧を読めませんでした。<button type="button" className={secondaryButtonClass} onClick={() => refetch()}>もう一度</button></Notice>
      ) : !data ? (
        <div className="space-y-2">{[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-16" />)}</div>
      ) : data.items.length === 0 ? (
        <Empty data={data} categories={categories} q={q} filtered={filtered} broad={broad} fixed={fixed} emptyText={emptyText}
          onBroad={() => setBroad(true)} onClear={() => setFilters(EMPTY_FILTERS)} onCategories={onCategories} onManage={onManage}
          onAddStandard={addStandard ? () => setAdding(true) : undefined} onAddBook={addBook ? () => setAddingBook(true) : undefined} />
      ) : (
        <div className={`@container overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-sm transition-opacity dark:border-zinc-800 dark:bg-zinc-900 ${isFetching ? "opacity-70" : ""}`}>
          <div aria-hidden className={`hidden gap-3 border-b border-zinc-200 bg-zinc-50 px-4 py-2 text-[11px] font-medium text-zinc-500 @2xl:grid dark:border-zinc-800 dark:bg-zinc-900/60 ${single ? COLUMNS[single] : MIXED_COLUMNS}`}>
            {(single ? HEAD[single] : MIXED_HEAD).map((h) => <span key={h}>{h}</span>)}
          </div>
          <ul data-testid="library-list" className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {data.items.map((item) => (
              <li key={item.ref} data-current={item.ref === currentRef ? "" : undefined} className="relative flex items-stretch [content-visibility:auto] [contain-intrinsic-size:auto_5rem] data-[current]:bg-accent-500/[0.07] data-[current]:before:absolute data-[current]:before:inset-y-2.5 data-[current]:before:left-0 data-[current]:before:w-[3px] data-[current]:before:rounded-r data-[current]:before:bg-accent-500">
                {selecting && item.origin === "noesis" && <span aria-hidden className="w-11 shrink-0" />}
                {selecting && item.origin !== "noesis" && (
                  <label className="grid w-11 shrink-0 cursor-pointer place-items-center">
                    <input type="checkbox" className="h-5 w-5 accent-accent-600" checked={selected.has(item.ref)} onChange={() => toggleRow(item)}
                      aria-label={`選ぶ: ${item.number} ${item.title_ja || item.title}`.trim()} />
                  </label>
                )}
                <button type="button" {...pressProps(item)} aria-current={item.ref === currentRef ? "true" : undefined} aria-label={`${item.number} ${item.title_ja || item.title}`.trim()}
                  className={`grid min-w-0 flex-1 w-full grid-cols-1 gap-x-3 gap-y-1 px-4 py-3 text-left hover:bg-zinc-50 focus-visible:bg-zinc-50 @2xl:items-start dark:hover:bg-zinc-800/50 dark:focus-visible:bg-zinc-800/50 ${single ? COLUMNS[single] : MIXED_COLUMNS}`}>
                  {single ? <Row item={item} q={q} expert={expert} place={place} /> : <MixedRow item={item} q={q} expert={expert} place={place} />}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {data && data.pages > 1 && (
        <nav aria-label="ページ送り" className="flex items-center justify-center gap-2 pt-1 text-sm">
          <button type="button" className={secondaryButtonClass} disabled={data.page <= 1} onClick={() => go(data.page - 1)}>‹ 前へ</button>
          <span className="num px-2 text-xs text-zinc-500">{data.page} / {data.pages.toLocaleString()} ページ</span>
          <button type="button" className={secondaryButtonClass} disabled={data.page >= data.pages} onClick={() => go(data.page + 1)}>次へ ›</button>
        </nav>
      )}
      {selecting && (
        <div data-testid="select-bar" className="sticky bottom-3 z-20 flex flex-wrap items-center gap-2 rounded-2xl border border-zinc-200 bg-white/95 p-2 shadow-lg backdrop-blur dark:border-zinc-700 dark:bg-zinc-900/95">
          <button type="button" disabled={selected.size === 0}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-xl bg-red-600 px-4 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-40" onClick={() => setConfirm(true)}>
            <IconTrash aria-hidden />消す（{selected.size.toLocaleString()} 件）</button>
          <button type="button" className={secondaryButtonClass} disabled={picking} onClick={selectAll}>この分類を全部選ぶ</button>
          <span className="flex-1" />
          <button type="button" className={secondaryButtonClass} onClick={stopSelecting}>やめる</button>
        </div>
      )}
      {confirm && <DeleteConfirm groups={groups} extraRefs={extraRefs} onClose={() => setConfirm(false)} onDone={() => { setConfirm(false); stopSelecting(); }} />}
      {trashOpen && <TrashSheet onClose={() => setTrashOpen(false)} />}
      {adding && <AddStandardSheet onClose={() => setAdding(false)} />}
      {addingBook && <AddBookSheet onClose={() => setAddingBook(false)} />}
      {remote && <NoesisPreview hit={remote} onClose={() => setRemote(null)} />}
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return <div className="flex flex-col items-center gap-3 rounded-2xl border border-dashed border-zinc-300 px-4 py-10 text-center text-sm text-zinc-500 dark:border-zinc-700">{children}</div>;
}

function Filters({ data, category, filters, set }: {
  data: LibraryPage; category: LibraryCategory; filters: typeof EMPTY_FILTERS; set: (patch: Partial<typeof EMPTY_FILTERS>) => void;
}) {
  const chip = (on: boolean, muted = false) => `inline-flex min-h-11 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-3 text-xs font-medium transition md:min-h-9 ${
    on ? "border-accent-600 bg-accent-600/10 text-accent-700 dark:text-accent-300" : "border-zinc-200 bg-white text-zinc-600 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300"} ${muted && !on ? "opacity-45" : ""}`;
  const row = "-mx-4 flex gap-1.5 overflow-x-auto overscroll-x-contain px-4 pb-1 [scrollbar-width:none] md:mx-0 md:flex-wrap md:overflow-visible md:px-0 [&::-webkit-scrollbar]:hidden";
  if (category === "patent") {
    return (
      <div className="space-y-2">
        {/* 0 件の大分類は並べない（選んでいる物は外せるよう残す）。分類が 1 つも付いていなければ、この行ごと出さない */}
        {(filters.section || Object.keys(SECTION_NAME).some((s) => (data.facets.sections[s] ?? 0) > 0)) && <div role="group" aria-label="大分類" className={row}>
          <button type="button" aria-pressed={!filters.section} className={chip(!filters.section)} onClick={() => set({ section: "" })}>すべて</button>
          {Object.keys(SECTION_NAME).map((s) => {
            const count = data.facets.sections[s] ?? 0;
            if (count === 0 && filters.section !== s) return null;
            return (
              <button key={s} type="button" aria-pressed={filters.section === s} aria-label={`${s} ${SECTION_NAME[s]} ${count} 件`}
                className={chip(filters.section === s, count === 0)} onClick={() => set({ section: filters.section === s ? "" : s })}>
                <SectionBadge section={s} />{data.sections[s] ?? SECTION_NAME[s]}<span className="num text-zinc-400">{count.toLocaleString()}</span>
              </button>
            );
          })}
        </div>}
        {(data.facets.assignees.length > 0 || data.facets.years.length > 0) && (
          <div className="grid grid-cols-2 gap-2 md:flex">
            <select aria-label="出願人" className={`${selectClass} md:max-w-64`} value={filters.assignee} onChange={(e) => set({ assignee: e.target.value })}>
              <option value="">出願人: すべて</option>
              {data.facets.assignees.map((a) => <option key={a.name} value={a.name}>{a.name}（{a.count}）</option>)}
            </select>
            <select aria-label="公開年" className={selectClass} value={filters.year} onChange={(e) => set({ year: e.target.value })}>
              <option value="">公開年: すべて</option>
              {data.facets.years.map((y) => <option key={y.name} value={y.name}>{y.name} 年（{y.count}）</option>)}
            </select>
          </div>
        )}
      </div>
    );
  }
  if ((category === "standard" || category === "book") && data.facets.publishers.length > 0) {
    return (
      <div className="space-y-2">
        <div role="group" aria-label="発行元" className={row}>
          <button type="button" aria-pressed={!filters.publisher} className={chip(!filters.publisher)} onClick={() => set({ publisher: "" })}>すべて</button>
          {data.facets.publishers.map((p) => (
            <button key={p.name} type="button" aria-pressed={filters.publisher === p.name} className={chip(filters.publisher === p.name)}
              onClick={() => set({ publisher: filters.publisher === p.name ? "" : p.name })}>
              {p.name}<span className="num text-zinc-400">{p.count.toLocaleString()}</span>
            </button>
          ))}
        </div>
        {category === "book" && data.facets.years.length > 1 && (
          <select aria-label="出版年" className={selectClass} value={filters.year} onChange={(e) => set({ year: e.target.value })}>
            <option value="">出版年: すべて</option>
            {data.facets.years.map((y) => <option key={y.name} value={y.name}>{y.name} 年（{y.count}）</option>)}
          </select>
        )}
        {category === "standard" && data.facets.statuses.length > 1 && (
          <select aria-label="状態" className={selectClass} value={filters.status} onChange={(e) => set({ status: e.target.value })}>
            <option value="">状態: すべて</option>
            {data.facets.statuses.map((s) => <option key={s.name} value={s.name}>{statusName(s.name)}（{s.count}）</option>)}
          </select>
        )}
      </div>
    );
  }
  return null;
}

function statusName(status: string) {
  return ({ current: "現行", superseded: "旧版", withdrawn: "廃止", cancelled: "廃止", unknown: "状態不明" } as Record<string, string>)[status] ?? status;
}

function Body({ item, q }: { item: LibraryItem; q: string }) {
  const title = item.title_ja || item.title || "（題名なし）";
  return (
    <span className="min-w-0">
      <span className="block text-sm font-semibold leading-snug [overflow-wrap:anywhere]">{q ? <Highlight text={title} query={q} /> : title}</span>
      {item.title_ja && item.title && item.title !== item.title_ja && <span className="block truncate text-xs text-zinc-500">{item.title}</span>}
      {item.hit && !item.hit.exact && item.hit.field !== "題名" && item.hit.text ? (
        <span className="mt-1 block text-xs leading-relaxed text-zinc-600 [overflow-wrap:anywhere] dark:text-zinc-400" data-testid="library-hit">
          <span className="mr-1.5 rounded bg-zinc-100 px-1 py-px text-[10px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{item.hit.field}{item.hit.page ? ` p.${item.hit.page}` : ""}</span>
          <Highlight text={item.hit.text} query={q} />
        </span>
      ) : item.summary_line ? (
        <span className="mt-1 block truncate text-xs text-zinc-600 dark:text-zinc-400">{item.summary_line}</span>
      ) : null}
      {item.hit?.exact && <span className="mt-1 block text-xs font-medium text-accent-700 dark:text-accent-300">番号が一致</span>}
      {Boolean(item.copies?.length) && (
        <span data-testid="library-copies" className="mt-1 inline-flex items-center gap-1 rounded-md bg-zinc-100 px-1.5 py-0.5 text-[11px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
          {item.local_pdf ? `手元の PDF あり${item.local_pdf_protected ? "（守る資料）" : ""}` : `同じ公報の文書 ほか ${item.copies!.length} 件`}
        </span>
      )}
      {item.category === "standard" && item.ai_use && item.ai_use !== "allowed" && (
        <span className="mt-1 block text-[11px] text-amber-700 dark:text-amber-300">{AI_USE_LABEL[item.ai_use] ?? item.ai_use}</span>
      )}
    </span>
  );
}

/** Noesis にだけある資料（講座・参照コード・ベンチマーク）の行: 題・出どころ・日付と、守る資料の印。 */
function NoesisBody({ item, q }: { item: LibraryItem; q: string }) {
  return (
    <span className="min-w-0">
      <span className="block text-sm font-semibold leading-snug [overflow-wrap:anywhere]">{q ? <Highlight text={item.title || "（題名なし）"} query={q} /> : item.title || "（題名なし）"}</span>
      <span className="mt-1 flex flex-wrap items-center gap-1.5" data-testid="library-noesis-marks">
        <span className="inline-flex items-center rounded-md border border-teal-300 px-1.5 py-px text-[10px] font-medium text-teal-700 dark:border-teal-700 dark:text-teal-300">Noesis</span>
        {item.local_only && <span className="inline-flex items-center rounded-md border border-amber-300 bg-amber-50 px-1.5 py-px text-[10px] font-medium text-amber-800 dark:border-amber-700 dark:bg-amber-500/10 dark:text-amber-200" title="クラウドの AI へ出しません（手元の AI だけ）">守る資料</span>}
      </span>
    </span>
  );
}

/** 複数の種類を選んだとき（または全部）の共通の行: 種類の札と番号・題名・置き場所か出どころ・日付。 */
function MixedRow({ item, q, expert, place }: { item: LibraryItem; q: string; expert: boolean; place: Record<string, string> }) {
  const dash = <span className="text-zinc-300 dark:text-zinc-600">—</span>;
  const date = item.date || (item.created ? new Date(item.created * 1000).toLocaleDateString("ja-JP") : "");
  return (
    <>
      <span className="flex min-w-0 items-center gap-2">
        <CategoryBadge category={item.category} />
        <span className="num min-w-0 font-mono text-xs text-zinc-700 [overflow-wrap:anywhere] dark:text-zinc-200">{item.number}</span>
        <span className="num ml-auto shrink-0 text-xs text-zinc-500 @2xl:hidden">{date}</span>
      </span>
      {item.origin === "noesis" ? <NoesisBody item={item} q={q} /> : <Body item={item} q={q} />}
      <span className="min-w-0 truncate text-xs text-zinc-500">{item.origin === "noesis" ? item.source || dash : expert ? item.collection : item.source && item.source !== item.title ? item.source : place[item.collection] ?? item.collection}</span>
      <span className="num hidden text-xs text-zinc-500 @2xl:block">{date || dash}</span>
    </>
  );
}

function Row({ item, q, expert, place }: { item: LibraryItem; q: string; expert: boolean; place: Record<string, string> }) {
  const dash = <span className="text-zinc-300 dark:text-zinc-600">—</span>;
  if (item.origin === "noesis") {
    return (
      <>
        <NoesisBody item={item} q={q} />
        <span className="min-w-0 truncate text-xs text-zinc-500">{item.source || dash}</span>
        <span className="num text-xs text-zinc-500">{item.date || dash}</span>
      </>
    );
  }
  if (item.category === "patent") {
    return (
      <>
        <span className="flex min-w-0 items-center gap-2">
          <SectionBadge section={item.section} />
          <span className="num min-w-0 font-mono text-xs text-zinc-700 [overflow-wrap:anywhere] dark:text-zinc-200">{item.number || "番号なし"}</span>
          <span className="num ml-auto shrink-0 text-xs text-zinc-500 @2xl:hidden">{item.date}</span>
        </span>
        <Body item={item} q={q} />
        <span className="min-w-0 truncate text-xs text-zinc-600 @2xl:whitespace-normal @2xl:[overflow-wrap:anywhere] dark:text-zinc-400">
          {item.assignees?.length ? <>{item.assignees[0]}{item.assignees.length > 1 && <span className="text-zinc-400"> ほか {item.assignees.length - 1}</span>}</> : <span className="hidden @2xl:inline">{dash}</span>}
        </span>
        <span className="num hidden text-xs text-zinc-500 @2xl:block">{item.date || dash}</span>
      </>
    );
  }
  if (item.category === "standard") {
    return (
      <>
        <span className="flex min-w-0 items-center gap-2">
          {item.publisher && <span className="shrink-0 rounded-md bg-sky-100 px-1.5 py-0.5 text-[11px] font-bold text-sky-800 dark:bg-sky-500/20 dark:text-sky-200">{item.publisher}</span>}
          <span className="num min-w-0 font-mono text-xs text-zinc-700 [overflow-wrap:anywhere] dark:text-zinc-200">{item.number || "番号なし"}</span>
          <span className="ml-auto flex shrink-0 items-center gap-2 @2xl:hidden">
            {item.revision && <span className="num text-xs text-zinc-500">版 {item.revision}</span>}<StatusBadge status={item.status} />
          </span>
        </span>
        <Body item={item} q={q} />
        <span className="num hidden text-xs text-zinc-600 @2xl:block dark:text-zinc-400">{item.revision || dash}</span>
        <span className="hidden @2xl:block"><StatusBadge status={item.status} /></span>
      </>
    );
  }
  if (item.category === "book") {
    const by = [item.authors?.join("、"), item.publisher].filter(Boolean).join(" / ");
    return (
      <>
        <Body item={item} q={q} />
        <span className="min-w-0 truncate text-xs text-zinc-600 @2xl:whitespace-normal @2xl:[overflow-wrap:anywhere] dark:text-zinc-400">{by || <span className="hidden @2xl:inline">{dash}</span>}</span>
        <span className="num text-xs text-zinc-500">{item.year ?? dash}</span>
        <span className="num text-xs text-zinc-500">{item.chapters ? `${item.chapters} 章` : dash}</span>
      </>
    );
  }
  if (item.category === "research") {
    return (
      <>
        <Body item={item} q={q} />
        <span className="num min-w-0 truncate text-xs text-zinc-500">根拠 {item.evidence_count ?? 0} 件 · 主張 {item.claims_count ?? 0}</span>
        <span className="num text-xs text-zinc-500">{item.date}</span>
      </>
    );
  }
  const added = item.created ? new Date(item.created * 1000).toLocaleDateString("ja-JP") : "";
  return (
    <>
      <Body item={item} q={q} />
      <span className="min-w-0 truncate text-xs text-zinc-500">{expert ? item.collection : item.source && item.source !== item.title ? item.source : <span className="hidden @2xl:inline">{place[item.collection] ?? item.collection}</span>}</span>
      <span className="num text-xs text-zinc-500">{added}</span>
    </>
  );
}

function Empty({ data, categories, q, filtered, broad, fixed, emptyText, onBroad, onClear, onCategories, onManage, onAddStandard, onAddBook }: {
  data: LibraryPage; categories: LibraryCategory[]; q: string; filtered: boolean; broad: boolean; fixed: boolean; emptyText?: string;
  onBroad: () => void; onClear: () => void; onCategories: (c: LibraryCategory[]) => void; onManage: () => void; onAddStandard?: () => void; onAddBook?: () => void;
}) {
  const category = categories.length === 1 ? categories[0] : null;
  const label = categories.length ? categories.map((c) => CATEGORY_LABEL[c]).join("・") : "資料";
  const others = fixed ? [] : CATEGORIES.filter(([id]) => !categories.includes(id) && data.counts[id] > 0);
  if (!q && !filtered) {
    return (
      <Notice>
        <span className="grid h-12 w-12 place-items-center rounded-2xl bg-accent-600/10 text-2xl" aria-hidden>📚</span>
        <p className="max-w-md leading-relaxed">{emptyText ?? (category ? EMPTY_TEXT[category] : "資料はまだありません。「入れる」から入れると、ここに並びます。")}</p>
        {category === "book" && <p className="max-w-md text-xs text-zinc-500">機密として保存し、手元の LLM だけで使います（クラウドへは渡しません）。</p>}
        {category === "standard" ? (onAddStandard && <button type="button" className={secondaryButtonClass} onClick={onAddStandard}>規格を登録</button>)
          : category === "book" && onAddBook ? <button type="button" className={secondaryButtonClass} onClick={onAddBook}>本を入れる</button>
          : <button type="button" className={secondaryButtonClass} onClick={onManage}>{fixed && category === "patent" ? "公報を入れる" : "資料を入れる"}</button>}
      </Notice>
    );
  }
  return (
    <Notice>
      <p>{q ? `「${q}」に当たる${label}は${filtered ? "、この絞り込みでは" : ""}ありません。` : `この絞り込みに当たる${label}はありません。`}</p>
      <div className="flex flex-wrap justify-center gap-2">
        {filtered && <button type="button" className={secondaryButtonClass} onClick={onClear}>絞り込みを外す</button>}
        {q && others.map(([id, label]) => (
          <button key={id} type="button" className={secondaryButtonClass} onClick={() => onCategories([id])}>{label}に {(data.counts[id] ?? 0).toLocaleString()} 件</button>
        ))}
        {q && !broad && <button type="button" className={secondaryButtonClass} onClick={onBroad}>意味の近い文書も探す</button>}
      </div>
    </Notice>
  );
}
