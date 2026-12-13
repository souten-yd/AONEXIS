/** Knowledge の「探す」が使う検索の呼び出し口（ここ 1 か所）。画面はこの形（SearchHit・SearchResult・SearchOverview）だけを知る。
 *
 *  中身は串刺し検索 GET /api/v1/search（backend/app/knowledge/unified_search.py。2026-12-04 に POST /knowledge/find から替えた）:
 *  - 手元の資料（特許・規格・論文・本・一般・調査・ニュース）と、Noesis（記事・物・出来事・公開の特許と規格）を 1 回の問いで混ぜる。
 *    守る資料が結果の上位か範囲にあるときは、サーバーが Noesis へ問わない（query.noesis = guarded）。
 *  - 1 件ごとに出どころ（origin: 手元・Noesis・両方）と守る資料の印（protected）が付く。
 *  - 続きはページで取る（page。続きがあるかは more）。種類のタブの件数は「すべて」の 1 ページ目の facets.types。
 *  知識（承認済みの知識エッセンス）は POST /knowledge/essences/search を同じ言葉で引く。 */
import { api } from "./client";
import { knowledgeApi, ESSENCE_KINDS, type CrossItem, type CrossSearchResult, type LibraryCategory, type LibraryItem } from "./knowledge";

/** 文書の結果の種類（札と要点の出し分け）。thing・event は Noesis の「物」「出来事」。 */
export type SearchKind = "patent" | "standard" | "paper" | "book" | "general" | "research" | "news" | "thing" | "event";
/** 種類のタブ。「知識」は承認済みの知識エッセンス（文書ではなく、文書から抜き出した 1 件ずつ）。 */
export type SearchScope = "all" | "patent" | "standard" | "paper" | "book" | "general" | "tech" | "essence" | "news";
export const SEARCH_SCOPES: ReadonlyArray<readonly [SearchScope, string]> = [
  ["all", "すべて"], ["patent", "特許"], ["standard", "規格"], ["paper", "論文"], ["book", "本"], ["general", "一般"], ["tech", "技術"], ["essence", "知識"], ["news", "ニュース"],
];
/** 技術の分野の細かい種類（backend の search_weights.material_kind。Noesis の技術の資料の ident で見分ける）。チップの順。 */
export type TechKind = "lecture" | "code_ref" | "benchmark";
export const TECH_KINDS: ReadonlyArray<readonly [TechKind, string]> = [["lecture", "講座"], ["code_ref", "実装"], ["benchmark", "ベンチマーク"]];
export const TECH_LABEL: Record<string, string> = Object.fromEntries(TECH_KINDS);
/** 出どころ: 手元（この ControlDeck の DB）・Noesis（ニュースのハブ）・両方にある */
export type SearchOrigin = "local" | "noesis" | "both";
/** Noesis に問うたか。guarded = 守る資料が結果か範囲にあるので問わなかった。late = 答えが遅く手元だけ先に返した */
export type NoesisState = "used" | "not_linked" | "guarded" | "late" | "error" | "none";

export interface SearchHit {
  /** 画面の鍵。手元にあれば手元の参照（patents:12）、無ければ noesis:<ref> */
  ref: string;
  /** 手元の文書として開ける参照（無ければ空。Noesis だけの結果） */
  localRef: string;
  noesisRef: string;
  origin: SearchOrigin;
  /** 守る資料（機密・ローカルの AI だけ・AI に渡さない） */
  protected: boolean;
  kind: SearchKind;
  /** 技術の資料の種類（講座・実装・ベンチマーク。それ以外は空） */
  material: TechKind | "";
  title: string;
  /** 訳した題名（あれば題名の代わりに大きく出し、元の題名を小さく添える） */
  titleJa: string;
  /** 公報番号・規格番号・DOI・ISBN */
  number: string;
  date: string;
  /** 番号がぴったり一致した */
  exact: boolean;
  /** 番号の一致・参照の関係（knowledge.ts の RELATION_LABEL の鍵） */
  relation: string;
  /** 当たった所の抜粋。marks（[開始, 終わり) の組）があればその範囲を、無ければ検索語を強調する */
  excerpt: string;
  marks?: [number, number][];
  /** 抜粋がどこの文か（題名・要約・請求項・本文など）。分からなければ空 */
  excerptField: string;
  page: number | null;
  /** 種類ごとの要点の 1 行と、その見出し（特許: 課題、規格: 適用範囲） */
  summary: string;
  summaryLabel: string;
  assignees: string[];
  /** 本の著者 */
  authors: string[];
  publisher: string;
  revision: string;
  status: string;
  /** ニュースの媒体・Noesis の出どころ */
  media: string;
  /** 元のページ（ニュース） */
  url: string;
  collection: string;
}
export interface SearchResult {
  query: string;
  scope: SearchScope;
  items: SearchHit[];
  /** 種類ごとの当たった件数（タブに出す）。all は文書と知識の合計 */
  counts: Record<SearchScope, number>;
  /** 当たった知識（scope が all のときは先頭の数件、essence のときは最初の 1 回分）。essenceNext: 続きの位置（無ければ null） */
  essences: CrossItem[];
  essenceNext: number | null;
  essenceKinds: Record<string, string>;
  /** 文書の結果のページと、続きがあるか */
  page: number;
  more: boolean;
  noesis: NoesisState;
  /** サーバーの知らせ（訳を使わなかった・意味の検索が間に合わなかったなど。エキスパートで出す） */
  notes: string[];
  tookMs: number;
}
/** 何も探していないときの入口に出すもの: 分類ごとの件数と、新しく入った資料。 */
export interface SearchOverview {
  counts: Record<LibraryCategory, number>;
  total: number;
  recent: SearchHit[];
}

/** GET /api/v1/search の 1 件（使う項目だけ） */
interface ApiItem {
  type: string; kind?: string; ref: string; local_ref: string; noesis_ref: string; title: string; title_ja: string; excerpt: string; excerpt_marks: [number, number][];
  collection: string; matched_fields?: string[]; date: string; exact: boolean; protected: boolean; relation?: string;
  origin: { local: boolean; noesis: boolean; acquired_from: string };
  detail: { number?: string; assignees?: string[]; problem?: string; publisher?: string; revision?: string; status?: string; scope?: string; media?: string; url?: string; doi?: string; authors?: string[]; isbn?: string };
}
interface ApiResult {
  items: ApiItem[]; related?: ApiItem[]; total: number; page: number; pages: number; more?: boolean; notes: string[]; took_ms: number;
  facets: { types: Record<string, number> }; query: { noesis?: NoesisState; noesis_used?: boolean };
}

const SCOPE_TYPES: Record<Exclude<SearchScope, "essence">, string> = {
  all: "", tech: "tech", patent: "patent", standard: "standard", paper: "paper", book: "book", general: "general,research", news: "news,thing,event",
};
const TYPE_SCOPE: Record<string, Exclude<SearchScope, "all" | "essence">> = {
  patent: "patent", standard: "standard", paper: "paper", book: "book", general: "general", research: "general", news: "news", thing: "news", event: "news",
};
const FIELD_LABEL: Record<string, string> = {
  title: "題名", abstract: "要約", claims: "請求項", problem: "課題", solution: "解決手段", effects: "効果", body: "本文", scope: "適用範囲", number: "番号",
};
const SHARD_KIND: Record<string, "patent" | "standard" | "news"> = { patents: "patent", standards: "standard", news: "news" };
export const SEARCH_PER_PAGE = 20;
const ESSENCE_LIMIT = 50;
const ESSENCE_PREVIEW = 3;   // 「すべて」に出す知識の数

function fromLibrary(item: LibraryItem): SearchHit {
  return {
    ref: item.ref, localRef: item.ref, noesisRef: "", origin: "local", protected: item.sensitivity !== "public" || item.ai_use !== "allowed",
    material: "", kind: SHARD_KIND[item.ref.split(":")[0]] ?? (item.category === "paper" || item.category === "book" || item.category === "research" ? item.category : "general"),
    title: item.title, titleJa: item.title_ja, number: item.number, date: item.date,
    exact: Boolean(item.hit?.exact), relation: item.hit?.exact ? "exact" : "match",
    excerpt: item.hit && !item.hit.exact && item.hit.field !== "題名" ? item.hit.text : "", excerptField: item.hit?.field ?? "", page: item.hit?.page ?? null,
    summary: item.summary_line, summaryLabel: "要約", assignees: item.assignees ?? [], authors: item.authors ?? [], publisher: item.publisher ?? "", revision: item.revision ?? "",
    status: item.status ?? "", media: item.source && item.source !== item.title ? item.source : "", url: "", collection: item.collection,
  };
}

function fromApi(it: ApiItem): SearchHit {
  const d = it.detail ?? {};
  const kind = (["patent", "standard", "paper", "book", "general", "research", "news", "thing", "event"].includes(it.type) ? it.type : "general") as SearchKind;
  const field = (it.matched_fields ?? []).find((f) => FIELD_LABEL[f]);
  const plain = it.exact || field === "title" || field === "number" || it.excerpt.trim() === it.title.trim();
  const summary = kind === "patent" ? d.problem ?? "" : kind === "standard" ? d.scope ?? "" : "";
  return {
    ref: it.local_ref || (it.noesis_ref ? `noesis:${it.noesis_ref}` : it.ref), localRef: it.local_ref, noesisRef: it.noesis_ref,
    origin: it.origin.local && it.origin.noesis ? "both" : it.origin.noesis ? "noesis" : "local", protected: Boolean(it.protected),
    kind, material: it.kind === "lecture" || it.kind === "code_ref" || it.kind === "benchmark" ? it.kind : "", title: it.title, titleJa: it.title_ja, number: d.number || d.isbn || d.doi || "", date: it.date,
    exact: it.exact, relation: it.relation ?? (it.exact ? "exact" : "match"),
    // 題名・番号に当たっただけのときは抜粋を出さない（題名の繰り返しになる）
    excerpt: it.excerpt && it.excerpt !== summary && !plain ? it.excerpt : "", marks: it.excerpt_marks?.length && !plain ? it.excerpt_marks : undefined,
    excerptField: field && !plain ? FIELD_LABEL[field] : "", page: null,
    summary, summaryLabel: kind === "patent" ? "課題" : kind === "standard" ? "適用範囲" : "要約",
    assignees: d.assignees ?? [], authors: d.authors ?? [], publisher: d.publisher ?? "", revision: d.revision ?? "", status: d.status ?? "",
    media: d.media || (it.origin.local ? "" : it.origin.acquired_from) || "", url: d.url ?? "", collection: it.collection,
  };
}

function fetchPage(q: string, scope: Exclude<SearchScope, "essence">, page: number, techKinds: TechKind[] = []): Promise<ApiResult> {
  const params = new URLSearchParams({ q, page: String(page), per_page: String(SEARCH_PER_PAGE), drop_superseded: "true" });
  if (SCOPE_TYPES[scope]) params.set("types", SCOPE_TYPES[scope]);
  if (scope === "tech" && techKinds.length) params.set("kinds", techKinds.join(","));   // 全部外す（空）は技術の全部
  if (page > 1) params.set("cumulative", "true");   // 続きは深く探し直して順位が動く。先頭から受け取り、画面が持っていない物だけを足す（切れ目で抜けない）
  if (page === 1) params.set("related", "true");   // 上位の文書の書誌の関係（引用する・引用される・別の版）を 1 段だけ添える
  return api<ApiResult>(`/search?${params}`);
}

/* 同じ言葉の「すべて」の 1 ページ目（件数の元）と知識は、種類のタブを切り替える間は使い回す。 */
const NO_ESSENCES: CrossSearchResult = { items: [], next_cursor: null, limit: ESSENCE_LIMIT, kinds: ESSENCE_KINDS };
let shared: { query: string; all: Promise<ApiResult>; essences: Promise<CrossSearchResult> } | null = null;
function sharedFor(query: string) {
  if (shared?.query === query) return shared;
  const all = fetchPage(query, "all", 1);
  const essences = knowledgeApi.searchEssences(query, "", 0, ESSENCE_LIMIT).catch(() => NO_ESSENCES);   // 知識の件数は添えもの。読めなくても文書の結果は出す
  const entry = { query, all, essences };
  shared = entry;
  all.catch(() => { if (shared === entry) shared = null; });   // 失敗は覚えない（「もう一度」で問い直す）
  return entry;
}

/** 資料を単位に探した 1 件（Patent の「公報」・Flow の「資料」が使う。手元の資料だけ） */
export interface FoundDocument { ref: string; title: string; relation: string; passages: { text: string }[] }

export const searchApi = {
  /** 手元の資料を探す（串刺し検索 GET /search の手元だけ。規格の旧版は除き、上位の書誌の関係を添える）。2026-12-13 に POST /knowledge/find から替えた。 */
  async findDocuments(query: string, scope: Exclude<SearchScope, "essence"> = "all", limit = 12): Promise<FoundDocument[]> {
    const params = new URLSearchParams({ q: query.trim(), per_page: String(limit), source: "local", drop_superseded: "true", related: "true" });
    if (SCOPE_TYPES[scope]) params.set("types", SCOPE_TYPES[scope]);
    const r = await api<ApiResult>(`/search?${params}`);
    return [...r.items, ...(r.related ?? [])].filter((i) => i.local_ref)
      .map((i) => ({ ref: i.local_ref, title: i.title, relation: i.relation ?? (i.exact ? "exact" : "match"), passages: i.excerpt ? [{ text: i.excerpt }] : [] }));
  },
  /** 言葉・番号で探す。scope は種類のタブ。essenceKind は知識の種類（scope が essence のときだけ効く）。page は文書の結果のページ（続きの読み込み）。 */
  async search(query: string, scope: SearchScope = "all", essenceKind = "", page = 1, fresh = false, techKinds: TechKind[] = []): Promise<SearchResult> {
    const q = query.trim();
    if (fresh && shared?.query === q) shared = null;
    const entry = sharedFor(q);
    const [all, essences] = await Promise.all([entry.all, entry.essences]);
    const counts: Record<SearchScope, number> = { all: 0, patent: 0, standard: 0, paper: 0, book: 0, general: 0, tech: 0, essence: essences.items.length, news: 0 };
    for (const [type, n] of Object.entries(all.facets?.types ?? {})) { const tab = TYPE_SCOPE[type]; if (tab) counts[tab] += n; }
    let shown = essences;
    let got: ApiResult | null = all;
    if (scope === "essence") {
      got = null;
      if (essenceKind) shown = await knowledgeApi.searchEssences(q, essenceKind, 0, ESSENCE_LIMIT);
    } else if (scope !== "all" || page > 1) {
      got = await fetchPage(q, scope, page, techKinds);
      if (scope !== "all") counts[scope] = Math.max(counts[scope], got.total);   // その種類だけで探すと、「すべて」の上位に入らなかった分も出る
    }
    counts.all = all.total + counts.essence;
    const items = got ? [...got.items, ...(got.related ?? [])].map(fromApi) : [];
    return {
      query: q, scope, items, counts, essenceKinds: shown.kinds ?? ESSENCE_KINDS, essenceNext: shown.next_cursor,
      essences: scope === "essence" ? shown.items : scope === "all" && page === 1 ? shown.items.slice(0, ESSENCE_PREVIEW) : [],
      page, more: got ? (got.more ?? got.page < got.pages) : false, noesis: got?.query.noesis ?? (got?.query.noesis_used ? "used" : "none"),
      notes: got?.notes ?? [], tookMs: got?.took_ms ?? 0,
    };
  },
  /** 知識の続き（「もっと見る」）。 */
  async moreEssences(query: string, essenceKind: string, cursor: number): Promise<{ items: CrossItem[]; next: number | null }> {
    const r = await knowledgeApi.searchEssences(query.trim(), essenceKind, cursor, ESSENCE_LIMIT);
    return { items: r.items, next: r.next_cursor };
  },
  /** 知識を比べる（別の文献 2〜3 件の、承認済みの知識を種類ごとに並べる）。 */
  compare: (refs: string[]) => knowledgeApi.compareEssences(refs),
  /** 入口: 分類ごとの件数と、新しく入った資料の数件。 */
  async overview(recent = 5): Promise<SearchOverview> {
    const page = await knowledgeApi.library({ category: "all", sort: "newest", per_page: recent });
    return { counts: page.counts, total: Object.values(page.counts).reduce((a, b) => a + b, 0), recent: page.items.map(fromLibrary) };
  },
};
