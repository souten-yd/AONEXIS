/** ナレッジ（横断検索・文書・規格・PDF の取り込み）API の型。backend/app/knowledge/router.py と対になる。 */
import { api, uploadFile } from "./client";
import type { MaterialKind } from "./materialKinds";

/** 端末から送ったファイル（POST /knowledge/uploads の戻り）。kind は中身で確かめた種類。 */
export interface UploadedFile { upload_id: string; name: string; bytes: number; kind: "pdf" | "epub" | "text" }
/** 取り込む元: 端末から送ったファイル（既定）か、サーバーのパス（エキスパート） */
export type FileSource = { upload_id: string } | { path: string };

export interface DocumentAsset { sha256: string; role: string; ord: number; mime: string; bytes: number; url: string; meta: Record<string, unknown> }
export interface DocRanges { sections: { label: string; start: number; end: number; kind: string }[]; english: boolean; allowed: boolean; chars: number }
export interface DocSummary { text: string; model: string; at: string; cached: boolean; start: number; end: number }
export interface TranslateRow { i?: number; n?: number; src?: string; ja?: string; cached?: boolean; model?: string; at?: string; done?: boolean; chunks?: number; error?: string }
export interface DocumentDetail {
  ref: string; title: string; collection: string; collection_kind: string; source: string; url: string;
  sensitivity: string; basis: string; ai_use: string; text: string; text_chars?: number; figure_assets?: number; text_truncated: boolean; chunk_count: number;
  meta: Record<string, unknown>;
  identifiers: { scheme: string; value: string; edition: string; raw: string }[];
  references: { scheme: string; value: string; edition: string; raw: string }[];
  assets: DocumentAsset[];
  annotations: { id: number; kind: string; basis: string; review_status: string; content: string; stale?: boolean }[];
  analysis_kinds?: Record<string, string>;
  related: { ref: string; relation: string; via: string; title: string; collection: string }[];
}
/** 知識エッセンス（K1）: ローカル専用の AI が文献から抜き出した知識。引用は原文の [start, end) と一致するものだけ。 */
export interface EssenceReview {
  decision: string; note: string; reviewer: string; at: number; stale: boolean;
}
export interface EssenceItem {
  kind: string; summary: string; quote: string; start: number; end: number;
  basis: string; review_status: string; review: EssenceReview | null;
}
export interface EssenceRow {
  id: number; doc_id: number; source_revision: string; items: EssenceItem[]; dropped: number;
  status: string; error: string; job_id: string; created: number; updated: number;
  basis: string; stale: boolean; shard: string;
}
/** 知識の横断（K2）: 承認済みのエッセンスを文献ごとに横断して探した結果の 1 件。 */
export interface CrossItem {
  essence_ref: string; item_index: number;
  doc_ref: string; doc_title: string;
  kind: string; summary: string; quote: string; reviewed_at: number | null;
}
/** 比較の表のセルの中身（文献は列の見出しで分かるので、セルに文献の情報は入らない）。 */
export type CrossCompareCell = Omit<CrossItem, "doc_ref" | "doc_title">;
export interface CrossSearchResult {
  items: CrossItem[]; next_cursor: number | null; limit: number; kinds: Record<string, string>;
}
export interface CrossCompareResult {
  documents: { ref: string; title: string }[];
  rows: { kind: string; label: string; cells: CrossCompareCell[][] }[];
  kinds: Record<string, string>;
}
/** 知識マップ（K3）: 1 つの文献を中心に 1〜2 hop の文献と承認済みの知識を結んだ部分グラフ。 */
export interface MapNode {
  id: string; kind: "document" | "essence";
  ref?: string; title?: string; relation?: string; depth?: number; via?: string;
  essence_ref?: string; item_index?: number; doc_ref?: string;
  essence_kind?: string; summary?: string; reviewed_at?: number | null;
}
export interface MapEdge { source: string; target: string; relation: string }
export interface KnowledgeMapResult {
  nodes: MapNode[]; edges: MapEdge[]; hops: number; truncated: boolean;
  limits: { nodes: number; edges: number };
  kinds: Record<string, string>; relations: Record<string, string>;
}
/** 技術仮説のリンク（K3）: 承認済みの知識どうしを利用者が明示して結んだもの（inferred 固定・未確認から確かめる）。 */
export interface LinkSide {
  doc_ref: string; doc_title: string; essence_ref: string; item_index: number;
  kind: string; summary: string; reviewed_at?: number | null; epoch?: number;
}
export interface KnowledgeLink {
  link_ref: string; basis: string;
  source: LinkSide | null; target: LinkSide | null;
  note: string; created: number; stale: boolean;
  review: { decision: string; note: string; reviewer: string; at: number; stale: boolean } | null;
  review_status: string;
}
export interface LinkCreateResult {
  link_ref: string; basis: string; review_status: string;
  source: LinkSide; target: LinkSide; note: string;
}
/** 種類の 8 種（backend/app/knowledge/essence.py の KINDS と同じ。初回検索前に絞り込みを選べるように固定で持つ）。 */
export const ESSENCE_KINDS: Record<string, string> = {
  problem: "課題", cause: "原因", principle: "原理", mechanism: "作用機構",
  implementation: "実装", effect: "効果", constraint: "制約", application: "応用",
};
export interface LicenseDecision {
  storage: string; ai_use: string; operations: string[]; needs_review: boolean; reasons: string[]; publisher: string | null;
}
export interface StandardRow {
  ref: string; designation: string; title: string; edition: string; status: string; storage: string; ai_use: string;
  needs_review: boolean; reasons: string[]; chunks: number;
}
export interface StandardInput {
  designation: string; title: string; edition: string; instrument: string; text: string; pdf_path: string; pdf_upload_id?: string;
  permission_ref: string; reviewer: string; reviewed_on: string;
  granted_storage: string | null; granted_ai_use: string | null;
}

export interface TableRefinePlan { todo: number; done: number; blocked: number; not_pdf: number; rules: number }
/** 取り込み品質の段（backend/app/knowledge/reader/tiers.py）。 */
export interface QualityTier { name: "fast" | "standard" | "high" | "max"; label: string; summary: string; eta: string; vlm_scope: string; rank: number }
export interface IngestTuning { default: QualityTier["name"]; vlm_concurrency: number; exclusive_concurrency: number; render_workers: number; table_vlm: boolean; exclusive_max_seconds: number }
export interface QualityTiers { default: QualityTier["name"]; tiers: QualityTier[]; settings?: IngestTuning }
export interface BlockGiveup { reason: string; label: string; context?: string; url: string | null }
/** 読み直しの段ごとの件数（backend/app/knowledge/reader/refresh.py の stage_counts）。docs は refs で 1 冊に絞ったときだけ。 */
export interface ReaderStageInfo { label: string; version: number; stale: number; vlm: boolean; tables: number; pages: number; eta_seconds?: number | null; docs?: string[] }
export interface ReaderRefreshPlan { todo: number; done: number; blocked: number; not_pdf: number; stages: string[]; versions: Record<string, number>; by_stage?: Record<string, ReaderStageInfo> }
export const READER_STAGES = ["text", "layout", "chunks", "tables", "graphs"] as const;
export interface RebuildPlan { retag_ai_answers: number; reembed: number; reingest_pdf: number; describe_figures?: number }

/** 文書の構造（軽い部品）: ページごとの表・図の数。取り出していなければ layout は null。 */
export interface LayoutSummary {
  engine: string; page_count: number; vlm_ok?: boolean;
  pages: { n: number; w: number; h: number; method: string; tables: number; figures: number }[];
}
/** 資料の一覧（分類ごとの閲覧）。backend/app/knowledge/library.py と対になる。まだ meta に無い項目は空で届く。 */
export type LibraryCategory = MaterialKind;      // 資料の種類の語彙は materialKinds.ts（backend の表から生成）の 1 か所
export interface LibraryHit { field: string; text: string; page?: number | null; exact?: boolean }
/** 同じ公報の、別の文書（公開のページと手元の PDF など）。一覧は 1 件にまとめて見せ、詳細で出どころを並べる。 */
export interface LibraryCopy {
  ref: string; number: string; title: string; collection: string; sensitivity: string; ai_use: string; has_original: boolean; protected: boolean;
}
/** 調査と根拠（backend/app/knowledge/research.py）。claims は答えの文ごとの根拠への結び付き。 */
export interface ResearchEvidence {
  id: string; type: "web" | "doc" | "noesis" | "patent" | "standard"; label: string; title: string; url: string; fetched_at: string;
  excerpt: string; doc_ref: string; noesis_ref: string; number: string; available?: boolean; protected?: boolean;
}
export type ClaimVerdictLabel = "supported" | "partially_supported" | "contradicted" | "derived" | "inferred" | "not_found" | "unverifiable" | "not_checked";
/** 主張ごとの判定の入れ物（label が null＝未判定）。scores は支持度・出典の信頼性・技術的正確性・適用可能性を別々に持つ（0〜1）。 */
export interface ClaimVerdict { label: ClaimVerdictLabel | null; scores: Partial<Record<"support" | "source_reliability" | "technical_accuracy" | "applicability", number>>; note: string; by: string; at: string }
export interface ResearchClaim { id?: string; text: string; evidence: { id: string; quote: string; at: number }[]; verdict?: ClaimVerdict }
export interface ResearchDetail {
  ref: string; question: string; answer: string; points: string[]; created_by: string; created: string; conversation: string;
  bound: boolean; claims: ResearchClaim[]; evidence: ResearchEvidence[]; sensitivity: string; ai_use: string;
}
export interface CitedResearch { ref: string; question: string; created: number; claims: number; protected: boolean }
export interface LibraryItem {
  /** まとめた行だけ: ほかの文書・手元の PDF（原本）の有無・それが守る資料か */
  copies?: LibraryCopy[]; local_pdf?: boolean; local_pdf_protected?: boolean;
  ref: string; category: LibraryCategory; collection: string; sensitivity: string; ai_use: string; created: number;
  has_original: boolean; has_summary: boolean; summary_line: string;
  number: string; title: string; title_ja: string; date: string; year: number | null;
  assignees?: string[]; inventors?: string[]; section?: string; sections?: string[]; cpc?: string[]; country?: string; legal_status?: string;
  publisher?: string; revision?: string; status?: string; source?: string;
  /** 本: 著者・章の数（番号は ISBN） */
  authors?: string[]; chapters?: number;
  created_by?: string; evidence_count?: number; claims_count?: number;
  /** Noesis にだけある資料（講座・参照コード・ベンチマーク）: 手元に文書が無い。ref は k:<分野>/<id>。local_only は家の中だけの印 */
  origin?: "noesis"; ident?: string; local_only?: boolean;
  hit?: LibraryHit;
}
export interface TrashItem {
  ref: string; category: LibraryCategory; number: string; title: string; sensitivity: string; from: string;
  deleted_at: number; purge_at: number; days_left: number;
}
export interface TrashedCollection { collection: string; count: number; deleted_at: number; purge_at: number; days_left: number }
export interface CollectionDeletePreview {
  collection: string; documents: number; chunks: number; protected: number; books: number; standards: number;
  fixed: boolean; keeps_collection: boolean; retention_days: number; legacy?: boolean;
}
export interface LibraryFacet { name: string; count: number }
export interface LibraryPage {
  items: LibraryItem[]; total: number; page: number; per_page: number; pages: number;
  category: string; categories: LibraryCategory[]; sort: "newest" | "relevance"; match: "strict" | "broad"; q: string;
  counts: Record<LibraryCategory, number>;
  /** Noesis にだけある資料（講座など）の件数の状態。loading＝裏で読み込み中（件数は後から出る）・unavailable＝読めない（件数は「—」） */
  remote?: "ready" | "loading" | "unavailable";
  facets: { sections: Record<string, number>; assignees: LibraryFacet[]; years: LibraryFacet[]; publishers: LibraryFacet[]; statuses: LibraryFacet[] };
  sections: Record<string, string>; top: LibraryItem[];
}
export interface LibraryQuery {
  /** 資料の種類（複数はカンマ区切り。空か all は資料の全部） */
  category: string; q?: string; section?: string; assignee?: string; publisher?: string; year?: string;
  status?: string; sort?: string; match?: string; page?: number; per_page?: number;
}
export interface DocumentFigure { id: string; page: number; kind: string; caption: string; axis_text: string; bbox: number[]; url: string | null }
export interface DocumentTable { id: string; page: number; bbox: number[]; rows: unknown[][]; giveup?: BlockGiveup; compare?: { status: string; agreement: number; mismatch_count: number | null }; methods?: BlockSummary["methods"]; classification?: BlockClassification; not_table?: boolean }
/** 図表 1 つ単位の読み直し（読み取りハーネス。backend/app/knowledge/reader/blocks.py）。 */
export interface BlockVersion { id: string; method: string; at: number; score: number | null; reason?: string; scores?: Record<string, number | null> }
export interface BlockSummary {
  block_id: string; kind: "table" | "graph" | "page"; current: string | null; flagged: string[];
  methods: { chosen?: string | null; reason?: string; score?: number; confirmed?: boolean; methods?: Record<string, { score: number | null; seconds: number; reason: string }> };
  versions: BlockVersion[];
}
export interface BlockClassification { kind: string; reason: string; by?: string }
export interface BlockShape {
  rows?: unknown[][]; curves?: { name: string; markdown: string }[] | null; title?: string; method?: string; score?: number; unconfirmed?: number | boolean;
  classification?: BlockClassification; tables?: unknown[][][] | null; description?: string | null;
}
export interface BlockPreview extends BlockSummary { classification?: BlockClassification | null; not_table?: boolean; page: number; shown: BlockShape | null; original_rows: unknown[][] | null; candidate: BlockShape | null; giveup?: BlockGiveup | null; compare?: { status: string; agreement: number; mismatch_count: number | null } | null }
export interface DocumentGraph { id: string; page: number; title: string; method?: string; score?: number; unconfirmed?: boolean; warnings: string[]; giveup?: BlockGiveup; curves: { name: string; points: number; markdown: string }[] }
export interface RebuiltPage { page: number; mode: "layout" | "flow"; html: string; css: string }
const blockBase = (ref: string, id: string) => `/knowledge/documents/${encodeURIComponent(ref)}/blocks/${encodeURIComponent(id)}`;
/** 全文の翻訳キューの 1 件（backend/app/knowledge/translate_queue.py の _view） */
export type TranslateState = "queued" | "running" | "paused" | "yielded" | "stopped" | "done" | "failed";
export interface TranslateItem {
  id: string; ref: string; title: string; start: number; end: number; state: TranslateState; state_label: string;
  priority: number; seq: number; model: string; last_model: string; error: string; wait_reason: string; note: string;
  chunks_total: number; chunks_done: number; chunks_todo: number; eta_seconds: number | null; created_at: string; updated_at: string;
}
export interface TranslateQueueStatus { others_active: number; quiet_seconds: number | null; settings: { yield_enabled: boolean; idle_seconds: number; default_model: string } }
export interface TranslateInfo { allowed: boolean; reason: string | null; english: boolean; chars: number; chunks?: number; translated?: number; items: TranslateItem[] }
export interface TranslationChunk { i: number; src: string; ja: string | null; model: string; at: string; english: boolean; prev?: { ja: string; model: string; at: string } | null }
export interface TranslationView { start: number; end: number; n: number; translated: number; offset: number; chunks: TranslationChunk[] }

/** 本の章（backend/app/knowledge/chapters.py）。first・last はページ（EPUB は null）、start・end は本文の文字位置（翻訳の範囲）。 */
export interface BookChapter { i: number; title: string; level: number; first: number | null; last: number | null; start: number; end: number; chars: number }
export interface BookChapters { chapters: BookChapter[]; page_count: number; format: "pdf" | "epub" | "" }

const TQ = "/knowledge/translate-queue";
export const translateQueueApi = {
  list: () => api<{ items: TranslateItem[]; status: TranslateQueueStatus }>(TQ),
  models: () => api<{ models: { alias: string; runtime: string }[] }>(`${TQ}/models`),
  add: (ref: string, opts: { model?: string; priority?: number; start?: number; end?: number } = {}) => api<TranslateItem>(TQ, { method: "POST", json: { ref, ...opts } }),
  op: (id: string, op: "pause" | "resume" | "stop") => api<TranslateItem>(`${TQ}/${id}/${op}`, { method: "POST" }),
  move: (id: string, direction: "up" | "down" | "top") => api<TranslateItem>(`${TQ}/${id}/move`, { method: "POST", json: { direction } }),
  priority: (id: string, priority: number) => api<TranslateItem>(`${TQ}/${id}/priority`, { method: "POST", json: { priority } }),
  retranslate: (id: string, chunks: number[] | null, model: string | null) =>
    api<TranslateItem>(`${TQ}/${id}/retranslate`, { method: "POST", json: { chunks, model } }),
  remove: (id: string) => api(`${TQ}/${id}`, { method: "DELETE" }),
  settings: (patch: Partial<TranslateQueueStatus["settings"]>) => api("/knowledge/translate-queue-settings", { method: "PUT", json: patch }),
  info: (ref: string) => api<TranslateInfo>(`/knowledge/documents/${encodeURIComponent(ref)}/translate-info`),
  view: (ref: string, offset: number, limit = 20, range?: { start: number; end: number }) =>
    api<TranslationView>(`/knowledge/documents/${encodeURIComponent(ref)}/translation?offset=${offset}&limit=${limit}${range ? `&start=${range.start}&end=${range.end}` : ""}`),
};

export interface ListPaging { offset?: number; limit?: number; page_from?: number; page_to?: number }
const pagingQuery = (p?: ListPaging) => {
  const q = Object.entries(p ?? {}).filter(([, v]) => v != null).map(([k, v]) => `${k}=${v}`).join("&");
  return q ? `?${q}` : "";
};

/** 調査の自動保存: deep=Deep Research などだけ（既定）・all=普通の会話の検索も・off=自動では残さない。 */
export type ResearchAutoSaveMode = "deep" | "all" | "off";

export const knowledgeApi = {
  layout: (ref: string) => api<{ layout: LayoutSummary | null }>(`/knowledge/documents/${encodeURIComponent(ref)}/layout`),
  buildLayout: (ref: string) => api<Record<string, unknown>>(`/knowledge/documents/${encodeURIComponent(ref)}/layout`, { method: "POST" }),
  rebuiltPage: (ref: string, page: number, mode: "layout" | "flow") =>
    api<RebuiltPage>(`/knowledge/documents/${encodeURIComponent(ref)}/pages/${page}/rebuilt?mode=${mode}`),
  originalPageUrl: (ref: string, page: number) => `/api/v1/knowledge/documents/${encodeURIComponent(ref)}/pages/${page}/original.webp`,
  library: (query: LibraryQuery) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) if (value !== undefined && value !== "") params.set(key, String(value));
    return api<LibraryPage>(`/knowledge/documents?${params}`);
  },
  research: (ref: string) => api<ResearchDetail>(`/knowledge/research/${encodeURIComponent(ref)}`),
  citedBy: (ref: string) => api<{ research: CitedResearch[] }>(`/knowledge/documents/${encodeURIComponent(ref)}/cited-by`),
  researchSettings: () => api<{ auto_save_mode: ResearchAutoSaveMode }>("/knowledge/research/settings"),
  setResearchSettings: (auto_save_mode: ResearchAutoSaveMode) => api<{ auto_save_mode: ResearchAutoSaveMode }>("/knowledge/research/settings", { method: "PUT", json: { auto_save_mode } }),
  /** 「この分類を全部選ぶ」: 絞り込みに当たる全部の文書の ref（同じ公報の写しも含む。ページに関係なく） */
  libraryRefs: (query: LibraryQuery) => {
    const params = new URLSearchParams({ refs_only: "true" });
    for (const [key, value] of Object.entries(query)) if (value !== undefined && value !== "" && key !== "page" && key !== "per_page") params.set(key, String(value));
    return api<{ refs: string[]; rows: number }>(`/knowledge/documents?${params}`);
  },
  /** 資料を消す（ごみ箱へ。30 日間は戻せる）。500 件ずつに分けて送る。 */
  deleteDocuments: async (refs: string[]) => {
    const trashed: string[] = [];
    for (let i = 0; i < refs.length; i += 500) {
      const out = await api<{ trashed: string[] }>("/knowledge/documents/delete", { method: "POST", json: { refs: refs.slice(i, i + 500) } });
      trashed.push(...out.trashed);
    }
    return trashed;
  },
  restoreDocuments: async (refs: string[]) => {
    const restored: string[] = [];
    const conflicts: string[] = [];
    for (let i = 0; i < refs.length; i += 500) {
      const out = await api<{ restored: string[]; conflicts: string[] }>("/knowledge/documents/restore", { method: "POST", json: { refs: refs.slice(i, i + 500) } });
      restored.push(...out.restored);
      conflicts.push(...out.conflicts);
    }
    return { restored, conflicts };
  },
  trash: () => api<{ items: TrashItem[]; collections: TrashedCollection[]; retention_days: number }>("/knowledge/trash"),
  /** 置き場を消すと何がごみ箱へ入るか（読むだけ） */
  collectionDeletePreview: (name: string) => api<CollectionDeletePreview>(`/knowledge/collections/${encodeURIComponent(name)}/delete-preview`),
  /** 置き場を消す = 中身をごみ箱へ（決まった置き場は置き場を残す） */
  deleteCollection: (name: string) => api<CollectionDeletePreview & { trashed: number; collection_removed: boolean }>(`/knowledge/collections/${encodeURIComponent(name)}`, { method: "DELETE" }),
  restoreCollection: (name: string) => api<{ restored: string[]; conflicts: string[] }>(`/knowledge/collections/${encodeURIComponent(name)}/restore`, { method: "POST" }),
  copies: (ref: string) => api<{ copies: LibraryCopy[] }>(`/knowledge/documents/${encodeURIComponent(ref)}/copies`),
  /** 図・表・グラフの一覧。paging を渡すとページ送り（offset・limit）とページの範囲（章）。渡さなければ全部（total は全件）。 */
  figures: (ref: string, paging?: ListPaging) => api<{ figures: DocumentFigure[]; total?: number }>(`/knowledge/documents/${encodeURIComponent(ref)}/figures${pagingQuery(paging)}`),
  tables: (ref: string, paging?: ListPaging) => api<{ tables: DocumentTable[]; total?: number }>(`/knowledge/documents/${encodeURIComponent(ref)}/tables${pagingQuery(paging)}`),
  graphs: (ref: string, paging?: ListPaging) => api<{ graphs: DocumentGraph[]; total?: number }>(`/knowledge/documents/${encodeURIComponent(ref)}/graphs${pagingQuery(paging)}`),
  /** 本文の範囲（文字位置。1 回 60,000 字まで）。詳細は冒頭しか載せないので、続き・章の本文はここで取る。 */
  textRange: (ref: string, start: number, end?: number) =>
    api<{ start: number; end: number; text: string; chars: number; next: number | null }>(`/knowledge/documents/${encodeURIComponent(ref)}/text?start=${start}${end != null ? `&end=${end}` : ""}`),
  blockVersions: (ref: string, id: string) => api<BlockSummary>(`${blockBase(ref, id)}/versions`),
  blockPreview: (ref: string, id: string, version?: string) => api<BlockPreview>(`${blockBase(ref, id)}/preview${version ? `?version=${encodeURIComponent(version)}` : ""}`),
  blockReextract: (ref: string, id: string, method = "auto") => api<{ job_id: string }>(`${blockBase(ref, id)}/reextract`, { method: "POST", json: { method } }),
  blockAdopt: (ref: string, id: string, version: string) => api<BlockSummary>(`${blockBase(ref, id)}/adopt`, { method: "POST", json: { version } }),
  blockRevert: (ref: string, id: string) => api<BlockSummary>(`${blockBase(ref, id)}/revert`, { method: "POST" }),
  blockFlag: (ref: string, id: string, method: string) => api<BlockSummary>(`${blockBase(ref, id)}/flag`, { method: "POST", json: { method } }),
  tableCsvUrl: (ref: string, id: string) => `/api/v1/knowledge/documents/${encodeURIComponent(ref)}/tables/${encodeURIComponent(id)}?format=csv`,
  rebuildPlan: () => api<RebuildPlan>("/knowledge/rebuild"),
  rebuild: (describe_figures: boolean, quality?: string, exclusive?: boolean) => api<{ job_id: string }>("/knowledge/rebuild", { method: "POST", json: { describe_figures, quality, exclusive: exclusive || undefined } }),
  ingestQuality: () => api<QualityTiers>("/knowledge/ingest/quality"),
  setIngestQuality: (value: string) => api<{ default: string }>("/knowledge/ingest/quality", { method: "PUT", json: { default: value } }),
  tableRefinePlan: () => api<TableRefinePlan>("/knowledge/tables/refine"),
  tableRefine: (force: boolean) => api<{ job_id: string }>("/knowledge/tables/refine", { method: "POST", json: { force } }),
  readerRefreshPlan: (quality?: string, opts: { stages?: string[]; refs?: string[] } = {}) => {
    const q = new URLSearchParams();
    if (quality) q.set("quality", quality);
    if (opts.stages?.length) q.set("stages", opts.stages.join(","));
    if (opts.refs?.length) q.set("refs", opts.refs.join(","));
    return api<ReaderRefreshPlan>(`/knowledge/reader/refresh${q.size ? `?${q}` : ""}`);
  },
  /** stages 省略は表とグラフだけ（従来）。refs で冊を絞る。force は版が最新でもやり直す。 */
  readerRefresh: (force: boolean, quality?: string, exclusive?: boolean, opts: { stages?: string[]; refs?: string[] } = {}) =>
    api<{ job_id: string }>("/knowledge/reader/refresh", { method: "POST", json: { force, quality, exclusive: exclusive || undefined, stages: opts.stages, refs: opts.refs } }),
  chapters: (ref: string) => api<BookChapters>(`/knowledge/documents/${encodeURIComponent(ref)}/chapters`),
  bookFront: (refs: string[], force = false) => api<{ job_id: string }>("/knowledge/books/front", { method: "POST", json: { refs, force } }),
  /** textLimit: 載せる本文の長さ（既定は冒頭 20,000 字）。全文が要るとき（本文の中の探索）だけ大きくする。 */
  renameBook: (ref: string, title: string) => api<{ ref: string; title: string }>(`/knowledge/books/${encodeURIComponent(ref)}/title`, { method: "PATCH", json: { title } }),
  document: (ref: string, textLimit?: number) => api<DocumentDetail>(`/knowledge/documents/${encodeURIComponent(ref)}${textLimit ? `?text_limit=${textLimit}` : ""}`),
  /** 端末で選んだファイルを送る（進み具合つき）。戻りの upload_id を、下の取り込みの path の代わりに渡す。 */
  upload: (file: File, onProgress: (ratio: number) => void) => uploadFile<UploadedFile>("/knowledge/uploads", file, onProgress),
  /** source は端末から送った（upload_id）かサーバーのパス（path。エキスパート）のどちらか 1 つ */
  addPdf: (collection: string, source: FileSource, title: string, quality?: string, exclusive?: boolean) =>
    api<{ job_id: string }>(`/knowledge/collections/${encodeURIComponent(collection)}/pdf-jobs`, { method: "POST", json: { ...source, title, quality, exclusive: exclusive || undefined } }),
  /** 本（PDF・EPUB）を本の資料集へ入れる（機密・手元の LLM だけ。資料集は無ければ作られる） */
  addBook: (source: FileSource, title: string, quality?: string, exclusive?: boolean) =>
    api<{ job_id: string }>("/knowledge/books/pdf-jobs", { method: "POST", json: { ...source, title, quality, exclusive: exclusive || undefined } }),
  addText: (collection: string, source: FileSource & { source?: string }) =>
    api<{ job_id: string }>(`/knowledge/collections/${encodeURIComponent(collection)}/ingest-jobs`, { method: "POST", json: source }),
  ranges: (ref: string) =>
    api<DocRanges>(`/knowledge/documents/${encodeURIComponent(ref)}/ranges`),
  summarize: (ref: string, start: number, end: number | null, force = false) =>
    api<DocSummary>(`/knowledge/documents/${encodeURIComponent(ref)}/summarize`, { method: "POST", json: { start, end, force } }),
  /** 範囲を手元の LLM で訳す。塊ごとの 1 行 JSON（NDJSON）をできた所から onRow へ渡す（覚えがある塊は即）。 */
  translate: async (ref: string, start: number, end: number | null, onRow: (row: TranslateRow) => void, signal?: AbortSignal) => {
    const res = await fetch(`/api/v1/knowledge/documents/${encodeURIComponent(ref)}/translate`, {
      method: "POST", credentials: "same-origin", signal, headers: { "X-Requested-With": "ControlDeck", "Content-Type": "application/json" },
      body: JSON.stringify({ start, end }),
    });
    if (!res.ok || !res.body) {
      let detail = `エラー (${res.status})`;
      try { const b = await res.json(); if (typeof b.detail === "string") detail = b.detail; } catch { /* 本文が JSON でない */ }
      throw new Error(detail);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      buf += decoder.decode(value, { stream: !done });
      let at: number;
      while ((at = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, at).trim();
        buf = buf.slice(at + 1);
        if (line) onRow(JSON.parse(line) as TranslateRow);
      }
      if (done) break;
    }
    if (buf.trim()) onRow(JSON.parse(buf) as TranslateRow);
  },
  analyze: (ref: string, kind: string) =>
    api<{ job_id: string }>(`/knowledge/documents/${encodeURIComponent(ref)}/analyses`, { method: "POST", json: { kind } }),
  reviewAnnotation: (ref: string, id: number, review_status: string) =>
    api(`/knowledge/documents/${encodeURIComponent(ref)}/annotations/${id}/review`, { method: "POST", json: { review_status } }),
  removeAnnotation: (ref: string, id: number) =>
    api(`/knowledge/documents/${encodeURIComponent(ref)}/annotations/${id}`, { method: "DELETE" }),
  essences: (ref: string) =>
    api<{ essences: EssenceRow[]; kinds: Record<string, string> }>(`/knowledge/documents/${encodeURIComponent(ref)}/essences`),
  extractEssences: (ref: string) =>
    api<{ job_id: string; essence_id: number; essence_ref: string }>(`/knowledge/documents/${encodeURIComponent(ref)}/essences`, { method: "POST" }),
  reviewEssence: (essenceRef: string, index: number, decision: string, note = "") =>
    api<{ essence_id: number; item_index: number; decision: string; reviewer: string }>(
      `/knowledge/essences/${encodeURIComponent(essenceRef)}/items/${index}/review`, { method: "POST", json: { decision, note } }),
  searchEssences: (q: string, kind = "", cursor = 0, limit = 50) =>
    api<CrossSearchResult>("/knowledge/essences/search", { method: "POST", json: { q, kind, cursor, limit } }),
  compareEssences: (refs: string[]) =>
    api<CrossCompareResult>("/knowledge/essences/compare", { method: "POST", json: { refs } }),
  knowledgeMap: (ref: string, hops: 1 | 2) =>
    api<KnowledgeMapResult>(`/knowledge/documents/${encodeURIComponent(ref)}/map?hops=${hops}`),
  documentLinks: (ref: string) =>
    api<{ links: KnowledgeLink[] }>(`/knowledge/documents/${encodeURIComponent(ref)}/links`),
  createLink: (sourceEssenceRef: string, sourceItem: number, targetEssenceRef: string, targetItem: number, note: string) =>
    api<LinkCreateResult>(`/knowledge/essences/${encodeURIComponent(sourceEssenceRef)}/items/${sourceItem}/links`,
      { method: "POST", json: { target_essence_ref: targetEssenceRef, target_item: targetItem, note } }),
  reviewLink: (linkRef: string, decision: string, note = "") =>
    api<{ link_ref: string; decision: string; reviewer: string }>(
      `/knowledge/links/${encodeURIComponent(linkRef)}/review`, { method: "POST", json: { decision, note } }),
  standards: () => api<{ standards: StandardRow[]; instruments: Record<string, string> }>("/knowledge/standards"),
  decide: (body: Partial<StandardInput>) => api<LicenseDecision>("/knowledge/standards/decide", { method: "POST", json: body }),
  addStandard: (body: StandardInput) => api<{ job_id: string }>("/knowledge/standards", { method: "POST", json: body }),
  removeStandard: (ref: string) => api(`/knowledge/standards/${encodeURIComponent(ref)}`, { method: "DELETE" }),
};

/** 利用者向けの言葉（内部の値をそのまま見せない） */
export const RELATION_LABEL: Record<string, string> = {
  exact: "番号が一致", cites: "上の文書が参照", cited_by: "上の文書を参照", version: "別の版", match: "",
};
export const AI_USE_LABEL: Record<string, string> = {
  allowed: "AI に使える", local_only: "ローカルの AI だけ", prohibited: "AI には使わない",
};
export const STORAGE_LABEL: Record<string, string> = {
  shared_server: "本文を保存", personal_copy: "番号と題名だけ（本文は手元の 1 部で読む）", metadata_only: "番号と題名だけ",
};
export const STATUS_LABEL: Record<string, string> = { current: "現行", superseded: "旧版", withdrawn: "廃止", cancelled: "廃止", unknown: "状態不明" };
/** エッセンスのレビューの判断（backend/app/knowledge/essence.py の DECISIONS）。 */
export const ESSENCE_DECISION_LABEL: Record<string, string> = { approved: "承認", rejected: "却下", returned: "差し戻し" };

/** 資料の区分の表（GET /knowledge/access-rules）。資料がどの区分に当たるかのカテゴリの行と、当てはまる件数。判定は backend/app/knowledge/access_gate.py の 1 か所。 */
export type AccessClass = "public" | "protected" | "patent_idea" | "license_prohibited";
export type AccessWhenValue = string | boolean | (string | boolean)[] | { not: string | boolean | (string | boolean)[] };
export type AccessAction = "allow" | "allow_and_lock" | "require_lock" | "deny";
export type NoesisSync = "no" | "auto" | "public" | "vault";
/** 取得の処理（区分の雛形を項目ごとに上書きする）。 */
export interface AccessProcessing {
  store_fulltext?: boolean; fts?: boolean; embed?: boolean; local_vlm?: boolean; noesis_sync?: NoesisSync; noesis_query?: boolean;
}
/** 保護の方針（用途 → 呼び手 → 扱い。区分の表を項目ごとに上書きする）。 */
export type AccessProtection = Record<string, Record<string, AccessAction>>;
export interface AccessCategory {
  id: string; label: string; when: Record<string, AccessWhenValue>; class: AccessClass; processing: AccessProcessing; protection: AccessProtection;
  why: string; basis: string;
}
export interface AccessRulesReport {
  classes: { id: AccessClass; label: string; hint: string }[];
  tiers: string[];
  facts: { shard: string[]; kind: string[]; sensitivity: string[]; ai_use: string[] };
  categories: (AccessCategory & { count: number; custom: boolean })[];
  default_categories: AccessCategory[];
  presets: Record<AccessClass, { processing: Required<AccessProcessing>; protection: Record<string, Record<string, AccessAction>> }>;
  processing_keys: { id: keyof AccessProcessing; label: string; kind: "bool" | "sync" }[];
  noesis_sync_values: NoesisSync[]; purposes: string[]; actions: AccessAction[];
  total: number;
  override: boolean;
  problems: string[];
}
export const accessRulesKey = ["knowledge", "access-rules"] as const;
export const fetchAccessRules = () => api<AccessRulesReport>("/knowledge/access-rules");
export const saveAccessRules = (categories: AccessCategory[], confirm_license_downgrade = false) =>
  api<AccessRulesReport>("/knowledge/access-rules", { method: "PUT", json: { categories, confirm_license_downgrade } });
export const resetAccessRules = () => api<AccessRulesReport>("/knowledge/access-rules", { method: "DELETE" });
