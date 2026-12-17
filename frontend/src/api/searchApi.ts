/** Knowledge の「探す」が使う検索の呼び出し口（ここ 1 か所）。画面はこの形（SearchHit・SearchResult・SearchOverview）だけを知る。
 *
 *  2026-12-13 の整理: 探すの入口は すべて・資料・ニュース の 3 つ（エキスパートだけ「要点」を足す）。資料の種類は 1 本のチップで選ぶ
 *  （特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査。語彙は materialKinds.ts の 1 か所。読み替えの表は持たない）。
 *
 *  中身は串刺し検索 GET /api/v1/search（backend/app/knowledge/unified_search.py。2026-12-04 に POST /knowledge/find から替えた）:
 *  - 手元の資料（特許・規格・論文・本・一般・調査・ニュース）と、Noesis（記事・物・出来事・公開の特許と規格）を 1 回の問いで混ぜる。
 *    守る資料が結果の上位か範囲にあるときは、サーバーが Noesis へ問わない（query.noesis = guarded）。
 *  - 1 件ごとに出どころ（origin: 手元・Noesis・両方）と守る資料の印（protected）が付く。
 *  - 続きはページで取る（page。続きがあるかは more）。種類のタブの件数は「すべて」の 1 ページ目の facets.types。
 *  知識（承認済みの知識エッセンス）は POST /knowledge/essences/search を同じ言葉で引く。 */
import { api } from "./client";
import { knowledgeApi, ESSENCE_KINDS, type CrossItem, type CrossSearchResult, type LibraryCategory, type LibraryItem } from "./knowledge";
import { MATERIAL_IDS, NEWS_LABEL, NEWS_TYPES, NOESIS_ONLY, isMaterial, type MaterialKind } from "./materialKinds";

/** 文書の結果の種類（札と要点の出し分け）。資料の種類（materialKinds）と、ニュース・Noesis の物・出来事。 */
export type SearchKind = MaterialKind | "news" | "thing" | "event";
/** 入口。資料の種類は scope ではなくチップ（kinds）で選ぶ。「要点」は文書から抜き出した 1 件ずつ（普段は出さない。エキスパートだけ）。 */
export type SearchScope = "all" | "materials" | "news" | "essence";
export const SEARCH_SCOPES: ReadonlyArray<readonly [Exclude<SearchScope, "essence">, string]> = [["all", "すべて"], ["materials", "文書"], ["news", NEWS_LABEL]];
export const ESSENCE_SCOPE_LABEL = "要点";
/** 出どころ: 手元（この ControlDeck の DB）・Noesis（第二の脳）・両方にある */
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
  /** 当たった件数。all＝すべて・materials＝資料・news＝ニュース・essence＝要点（要点を探したときだけ）。kinds は資料の種類ごと（チップに出す。0 のチップは隠す） */
  counts: { all: number; materials: number; news: number; essence: number; kinds: Record<MaterialKind, number> };
  /** 当たった要点（scope が essence のときだけ。最初の 1 回分）。essenceNext: 続きの位置（無ければ null） */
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
  /** Noesis にだけある資料の件数の状態（loading のあいだは画面が数秒おきに取り直す） */
  remote: "ready" | "loading" | "unavailable";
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

/** 画面の入口と資料の種類の選びから、API の types（カンマ区切り）。資料の種類を選ばなければ資料の全部。 */
function typesFor(scope: Exclude<SearchScope, "essence">, kinds: readonly MaterialKind[]): string {
  return scope === "all" ? "" : scope === "news" ? NEWS_TYPES.join(",") : (kinds.length ? kinds : MATERIAL_IDS).join(",");
}
const FIELD_LABEL: Record<string, string> = {
  title: "題名", abstract: "要約", claims: "請求項", problem: "課題", solution: "解決手段", effects: "効果", body: "本文", scope: "適用範囲", number: "番号",
};
const SHARD_KIND: Record<string, "patent" | "standard" | "news"> = { patents: "patent", standards: "standard", news: "news" };
const API_TYPES: readonly string[] = [...MATERIAL_IDS, ...NEWS_TYPES];
export const SEARCH_PER_PAGE = 20;
const ESSENCE_LIMIT = 50;

function fromLibrary(item: LibraryItem): SearchHit {
  return {
    ref: item.ref, localRef: item.ref, noesisRef: "", origin: "local", protected: item.sensitivity !== "public" || item.ai_use !== "allowed",
    kind: SHARD_KIND[item.ref.split(":")[0]] ?? (item.category === "paper" || item.category === "book" || item.category === "research" ? item.category : "general"),
    title: item.title, titleJa: item.title_ja, number: item.number, date: item.date,
    exact: Boolean(item.hit?.exact), relation: item.hit?.exact ? "exact" : "match",
    excerpt: item.hit && !item.hit.exact && item.hit.field !== "題名" ? item.hit.text : "", excerptField: item.hit?.field ?? "", page: item.hit?.page ?? null,
    summary: item.summary_line, summaryLabel: "要約", assignees: item.assignees ?? [], authors: item.authors ?? [], publisher: item.publisher ?? "", revision: item.revision ?? "",
    status: item.status ?? "", media: item.source && item.source !== item.title ? item.source : "", url: "", collection: item.collection,
  };
}

function fromApi(it: ApiItem): SearchHit {
  const d = it.detail ?? {};
  const kind = (API_TYPES.includes(it.type) ? it.type : "general") as SearchKind;
  const field = (it.matched_fields ?? []).find((f) => FIELD_LABEL[f]);
  const plain = it.exact || field === "title" || field === "number" || it.excerpt.trim() === it.title.trim();
  const summary = kind === "patent" ? d.problem ?? "" : kind === "standard" ? d.scope ?? "" : "";
  return {
    ref: it.local_ref || (it.noesis_ref ? `noesis:${it.noesis_ref}` : it.ref), localRef: it.local_ref, noesisRef: it.noesis_ref,
    origin: it.origin.local && it.origin.noesis ? "both" : it.origin.noesis ? "noesis" : "local", protected: Boolean(it.protected),
    kind, title: it.title, titleJa: it.title_ja, number: d.number || d.isbn || d.doi || "", date: it.date,
    exact: it.exact, relation: it.relation ?? (it.exact ? "exact" : "match"),
    // 題名・番号に当たっただけのときは抜粋を出さない（題名の繰り返しになる）
    excerpt: it.excerpt && it.excerpt !== summary && !plain ? it.excerpt : "", marks: it.excerpt_marks?.length && !plain ? it.excerpt_marks : undefined,
    excerptField: field && !plain ? FIELD_LABEL[field] : "", page: null,
    summary, summaryLabel: kind === "patent" ? "課題" : kind === "standard" ? "適用範囲" : "要約",
    assignees: d.assignees ?? [], authors: d.authors ?? [], publisher: d.publisher ?? "", revision: d.revision ?? "", status: d.status ?? "",
    media: d.media || (it.origin.local ? "" : it.origin.acquired_from) || "", url: d.url ?? "", collection: it.collection,
  };
}

function fetchTypes(q: string, types: string, page: number, perPage = SEARCH_PER_PAGE): Promise<ApiResult> {
  const params = new URLSearchParams({ q, page: String(page), per_page: String(perPage), drop_superseded: "true" });
  if (types) params.set("types", types);
  if (page > 1) params.set("cumulative", "true");   // 続きは深く探し直して順位が動く。先頭から受け取り、画面が持っていない物だけを足す（切れ目で抜けない）
  if (page === 1 && perPage === SEARCH_PER_PAGE) params.set("related", "true");   // 上位の文書の書誌の関係（引用する・引用される・別の版）を 1 段だけ添える
  return api<ApiResult>(`/search?${params}`);
}

/* 同じ言葉の「すべて」の 1 ページ目（件数の元）と、Noesis だけにある種類（講座・参照コード・ベンチマーク）の件数は、入口・チップを切り替える間は使い回す。
   Noesis だけの種類は「すべて」の浅い問いでは拾えないので、資料の入口で別に深く数える（0 件のチップを誤って隠さないため）。 */
let shared: { query: string; all: Promise<ApiResult>; noesis?: Promise<ApiResult | null> } | null = null;
function sharedFor(query: string) {
  if (shared?.query === query) return shared;
  const all = fetchTypes(query, "", 1);
  const entry: NonNullable<typeof shared> = { query, all };
  shared = entry;
  all.catch(() => { if (shared === entry) shared = null; });   // 失敗は覚えない（「もう一度」で問い直す）
  return entry;
}
function noesisCounts(entry: NonNullable<typeof shared>): Promise<ApiResult | null> {
  entry.noesis ??= fetchTypes(entry.query, NOESIS_ONLY.join(","), 1, 1).catch(() => null);   // 添えもの。読めなくても結果は出す
  return entry.noesis;
}

/** 資料を単位に探した 1 件（Patent の「公報」・Flow の「資料」が使う。手元の資料だけ） */
export interface FoundDocument { ref: string; title: string; relation: string; passages: { text: string }[] }

export const searchApi = {
  /** 手元の資料を探す（串刺し検索 GET /search の手元だけ。規格の旧版は除き、上位の書誌の関係を添える）。types は資料の種類（空なら全部）。2026-12-13 に POST /knowledge/find から替えた。 */
  async findDocuments(query: string, types: readonly string[] = [], limit = 12): Promise<FoundDocument[]> {
    const params = new URLSearchParams({ q: query.trim(), per_page: String(limit), source: "local", drop_superseded: "true", related: "true" });
    if (types.length) params.set("types", types.join(","));
    const r = await api<ApiResult>(`/search?${params}`);
    return [...r.items, ...(r.related ?? [])].filter((i) => i.local_ref)
      .map((i) => ({ ref: i.local_ref, title: i.title, relation: i.relation ?? (i.exact ? "exact" : "match"), passages: i.excerpt ? [{ text: i.excerpt }] : [] }));
  },
  /** 言葉・番号で探す。scope は入口（すべて・資料・ニュース。要点はエキスパートだけ）。kinds は資料の種類のチップ（空＝資料の全部）。essenceKind は要点の種類（scope が essence のときだけ効く）。page は文書の結果のページ（続きの読み込み）。 */
  async search(query: string, scope: SearchScope = "all", kinds: readonly MaterialKind[] = [], essenceKind = "", page = 1, fresh = false): Promise<SearchResult> {
    const q = query.trim();
    if (fresh && shared?.query === q) shared = null;
    const entry = sharedFor(q);
    const all = await entry.all;
    const byKind = Object.fromEntries(MATERIAL_IDS.map((k) => [k, 0])) as Record<MaterialKind, number>;
    let news = 0;
    for (const [type, n] of Object.entries(all.facets?.types ?? {})) { if (isMaterial(type)) byKind[type] += n; else if ((NEWS_TYPES as readonly string[]).includes(type)) news += n; }
    let got: ApiResult | null = all;
    let essences: CrossSearchResult | null = null;
    if (scope === "essence") {
      got = null;
      essences = await knowledgeApi.searchEssences(q, essenceKind, 0, ESSENCE_LIMIT).catch(() => ({ items: [], next_cursor: null, limit: ESSENCE_LIMIT, kinds: ESSENCE_KINDS }) as CrossSearchResult);
    } else if (scope === "materials") {
      const [deep, tech] = await Promise.all([fetchTypes(q, typesFor(scope, kinds), page), noesisCounts(entry)]);
      got = deep;
      for (const k of NOESIS_ONLY) byKind[k] = Math.max(byKind[k], tech?.facets?.types?.[k] ?? 0);
      if (kinds.length === 1) byKind[kinds[0]] = Math.max(byKind[kinds[0]], deep.total);   // その種類だけで探すと、「すべて」の上位に入らなかった分も出る
    } else if (scope === "news") {
      got = await fetchTypes(q, typesFor(scope, kinds), page);
      news = Math.max(news, got.total);
    } else if (page > 1) {
      got = await fetchTypes(q, "", page);
    }
    const materials = MATERIAL_IDS.reduce((sum, k) => sum + byKind[k], 0);
    const items = got ? [...got.items, ...(got.related ?? [])].map(fromApi) : [];
    return {
      query: q, scope, items, counts: { all: all.total, materials, news, essence: essences?.items.length ?? 0, kinds: byKind },
      essenceKinds: essences?.kinds ?? ESSENCE_KINDS, essenceNext: essences?.next_cursor ?? null, essences: essences?.items ?? [],
      page, more: got ? (got.more ?? got.page < got.pages) : false, noesis: got?.query.noesis ?? (got?.query.noesis_used ? "used" : "none"),
      notes: got?.notes ?? [], tookMs: got?.took_ms ?? 0,
    };
  },
  /** 要点の続き（「もっと見る」）。 */
  async moreEssences(query: string, essenceKind: string, cursor: number): Promise<{ items: CrossItem[]; next: number | null }> {
    const r = await knowledgeApi.searchEssences(query.trim(), essenceKind, cursor, ESSENCE_LIMIT);
    return { items: r.items, next: r.next_cursor };
  },
  /** 要点を比べる（別の文献 2〜3 件の、承認済みの要点を種類ごとに並べる）。 */
  compare: (refs: string[]) => knowledgeApi.compareEssences(refs),
  /** 入口: 分類ごとの件数と、新しく入った資料の数件。 */
  async overview(recent = 5): Promise<SearchOverview> {
    const page = await knowledgeApi.library({ category: "all", sort: "newest", per_page: recent });
    return { counts: page.counts, total: Object.values(page.counts).reduce((a, b) => a + b, 0), recent: page.items.map(fromLibrary), remote: page.remote ?? "ready" };
  },
};
