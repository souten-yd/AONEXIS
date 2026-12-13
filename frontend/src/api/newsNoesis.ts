/** News の画面が Noesis の中身を読む API（backend/app/news/noesis_view.py と対）。読むだけ・公開の区分だけ。
 *  読めないとき（つながっていない・届かない・古い Noesis）は例外でなく `{ ok: false, reason, message }` が返る（画面は手元の記事で動き続ける）。 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { api } from "./client";

export type NoesisState = "off" | "unverified" | "ok" | "lagging" | "slow" | "down";
export interface NoesisLinkRow { id: string; name: string; url: string; role: string; machine: string; is_primary: boolean; is_local: boolean; reachable: boolean | null; lag: number | null; slow: boolean; last_ms: number | null; reads_first: boolean }
export interface NoesisStatus { state: NoesisState; linked: boolean; label: string; detail: string; links: NoesisLinkRow[]; read_from?: string; read_role?: string; open_url: string; last_sync_at?: string; sync_error?: string }
export type Failed = { ok: false; reason: "not_linked" | "unreachable" | "denied" | "unsupported" | "error"; message: string };
export type Guarded<T> = ({ ok: true } & T) | Failed;

export type ThingType = "model" | "software" | "org" | "person" | "tech" | "product" | "game" | "policy" | "place" | "other";
export interface ThingTag { id: number; name: string; type: string }
export interface TodayCard { key: string; headline: string; summary: string; date: string; last_at: string; n_sources: number; n_articles: number; event_id: number | null; has_primary: boolean; watched: boolean; source: string; article_id: number | null; things: ThingTag[] }
export interface TodayField { id: string; name: string; color: string; flow: string; cards: TodayCard[]; generated_at: string; fallback: boolean }
export interface NoesisToday { week: string; fields: TodayField[]; running: boolean }

export interface ChangeLine { kind: "point" | "metric" | "version" | "claim" | "relation" | "event"; text: string; at: string; direction?: string; doc?: number | null; event_id?: number; grounded?: boolean }
export interface ConflictGroup { metric: string; n: number; last_at: string; entries: { value: string; at: string; title: string; text: string; doc: number | null }[] }
export interface WatchThing { id: number; name: string; type: string; since: string; quiet: boolean; lines: ChangeLine[]; conflicts: ConflictGroup[]; n_conflicts: number }
export interface NoesisWatch { things: WatchThing[]; n_things: number; n_changed: number; n_conflicts: number; conflicts_supported: boolean; generated_at: string }

export interface NoesisArticle { id: number; title: string; title_ja: string; url: string; source: string; kind: string; published_at: string; lang: string; summary: string; summary_ja: string; gist: string; body: string; truncated: boolean;
  topics: string[]; entities: ThingTag[]; events: { id: number; title: string }[]; claims: { id: number; text: string }[] }
export interface NoesisThing { id: number; name: string; type: string; status: string; definition: string; aliases: string[]; updated: string; source_count: number; relations: { group: string; id: number | null; name: string; type: string }[];
  facts: string[]; metrics: string[]; change_points: string[]; open_questions: string[]; timeline: { id: number; title: string; source: string; published_at: string }[] }
export interface SearchRow { kind: "article" | "thing" | "event"; id: number; title: string; source: string; date: string; point: string; origin: string; link: string; score: number }

/** 地図（Noesis の GET /things/map/overview の応答のまま。点・線は間引かない）。 */
export interface MapNode { id: number; name: string; type: string; article_count: number; degree: number; recent: number; community: number; x?: number; y?: number; importance?: number; mx?: number; my?: number; mimportance?: number }
export interface MapEdge { id: number; source: number; target: number; type: string; directed: boolean; confidence: number; status: string; evidence_count: number; last_at: string }
export interface MapOverview { nodes: MapNode[]; edges: MapEdge[]; isolated: MapNode[]; communities: { id: number; name: string; size: number }[]; truncated: boolean; totals?: { with_relations: number; edges: number; shown_nodes: number; shown_edges: number } }

/** 話題のランキング（Noesis の GET /events/ranking。LLM なし）。並べ方・分野・期間を選ぶと上位 20 件が並び直る。 */
export type RankSort = "recommend" | "size" | "sources" | "surge" | "recent";
export type RankDays = 1 | 7 | 30;
export interface RankField { id: string; name: string; color: string }
export interface RankRow { id: number; rep_id: number; title: string; title_original: string; summary: string; n_articles: number; n_sources: number; has_primary: boolean; first_at: string; last_at: string;
  url: string; source: string; field: RankField | null; entities: string[]; n_24h: number | null; n_prev_24h: number | null; why?: string; section?: "you" | "big" }
export interface RankPage { items: RankRow[]; fields: RankField[]; sort: RankSort; days: RankDays; field: string; has_more: boolean; offset: number; interest?: { text: boolean; reads: number; negatives?: number; embedding: boolean }; counts?: { you: number; big: number } }
export interface EventArticles { event: { id: number; title: string; summary: string; n_articles: number; n_sources: number; first_at: string; last_at: string;
  articles: { id: number; title: string; source: string; published_at: string; url: string; is_rep: boolean; origin_label: string }[] } }

const key = ["news", "noesis"] as const;
const usable = (s?: NoesisStatus) => !!s && s.state !== "off" && s.state !== "unverified";

/** 見出しの札。30 秒ごとに読み直す（通信はしない API。つながりが戻った・切れたを画面が自分で気づく）。 */
export const useNoesisStatus = () => useQuery({ queryKey: [...key, "status"], queryFn: () => api<NoesisStatus>("/news/noesis/status"), staleTime: 15_000, refetchInterval: 30_000 });
export const noesisUsable = usable;
export const useNoesisToday = (on: boolean) => useQuery({ queryKey: [...key, "today"], queryFn: () => api<Guarded<NoesisToday>>("/news/noesis/today"), enabled: on, staleTime: 120_000, retry: false });
export const useNoesisWatch = (on: boolean) => useQuery({ queryKey: [...key, "watch"], queryFn: () => api<Guarded<NoesisWatch>>("/news/noesis/watch"), enabled: on, staleTime: 60_000, retry: false });
export const useNoesisArticle = (id: number | null) => useQuery({ queryKey: [...key, "item", id], queryFn: () => api<Guarded<{ item: NoesisArticle }>>(`/news/noesis/items/${id}`), enabled: id !== null, staleTime: 300_000, retry: false });
export const useNoesisThing = (id: number | null) => useQuery({ queryKey: [...key, "thing", id], queryFn: () => api<Guarded<{ thing: NoesisThing }>>(`/news/noesis/things/${id}`), enabled: id !== null, staleTime: 300_000, retry: false });
export const useNoesisSearch = (q: string, on: boolean) => useQuery({ queryKey: [...key, "search", q.trim()], enabled: on && q.trim() !== "", staleTime: 60_000, retry: false,
  queryFn: () => api<Guarded<{ rows: SearchRow[]; sources: string[] }>>(`/news/noesis/search?${new URLSearchParams({ q: q.trim(), limit: "24" })}`) });
/** 地図は大きい（点 1 万で 1.4MB 前後・gzip で 1/4 ほど）。ブラウザが ETag で聞き直す（同じなら 304＝本文なし）ので、ここでは 5 分は聞き直さない。 */
export const useNoesisMap = (on: boolean) => useQuery({ queryKey: [...key, "map"], queryFn: () => api<MapOverview | Failed>("/news/noesis/map"), enabled: on, staleTime: 300_000, gcTime: 600_000, retry: false });

/** 同じ記事・物・出来事を Noesis の画面で開く URL（Noesis の画面の道: /entities/:id・/events/:id・/map?focus=・/find?q=・/watch）。 */
export const noesisUrl = (base: string, kind: "thing" | "event" | "find" | "map" | "watch" | "home", id?: number | null, q = "") => {
  if (!base) return "";
  const root = base.replace(/\/+$/, "");
  if (kind === "thing") return `${root}/entities/${id}`;
  if (kind === "event") return `${root}/events/${id}`;
  if (kind === "find") return `${root}/find?q=${encodeURIComponent(q.slice(0, 100))}`;      // Noesis の画面に記事 1 件の道は無いので、題で探した結果を開く
  if (kind === "map") return `${root}/map${id ? `?focus=${id}` : ""}`;
  if (kind === "watch") return `${root}/watch`;
  return `${root}/`;
};

export const THING_LABEL: Record<string, string> = { model: "モデル", software: "ソフト", org: "組織", person: "人", tech: "技術", product: "製品", game: "ゲーム", policy: "制度", place: "場所", other: "その他" };
/** 種類の色（Noesis の api/news.ts の ENTITY_TYPE_COLOR と同じ値。地図の「星座」と物の札で使う）。 */
export const THING_COLOR_DARK: Record<string, string> = { model: "#7aa2f7", software: "#4fd1c5", org: "#e0a458", person: "#f28fb8", tech: "#b79cff", product: "#5ec8e0", game: "#a3d977", policy: "#f08080", place: "#9ca3af", other: "#8b93a7" };
export const THING_COLOR: Record<string, string> = { model: "#3b64d9", software: "#0f8f84", org: "#b0741f", person: "#c2477f", tech: "#6d4fd1", product: "#0c8aa6", game: "#5a9a1f", policy: "#cc4a4a", place: "#5b6170", other: "#6b7285" };
/** 関係の型の色（Noesis の api/kg.ts の REL_COLOR と同じ値）。 */
export const REL_COLOR: Record<string, string> = { uses: "#2563eb", supports: "#0d9488", replaces: "#d97706", competes: "#dc2626", part_of: "#7c3aed", implements: "#0891b2", cites: "#65a30d",
  contradicts: "#be185d", made_by: "#b45309", develops: "#4d7c0f", co_occurs: "#71717a", other: "#a1a1aa" };
export const REL_LABEL: Record<string, string> = { uses: "使う", supports: "対応する", replaces: "置き換える", competes: "競う", part_of: "一部", implements: "実装する", cites: "引用する",
  contradicts: "矛盾する", made_by: "作った組織", develops: "開発する", co_occurs: "一緒に出る", other: "その他の関係" };

export const RANK_PAGE = 20;
export const useNoesisRanking = (sort: RankSort, field: string, days: RankDays, on: boolean) => useInfiniteQuery({
  queryKey: [...key, "ranking", sort, field, days], enabled: on, staleTime: 60_000, retry: false, initialPageParam: 0,
  queryFn: ({ pageParam }) => api<Guarded<RankPage>>(`/news/noesis/ranking?${new URLSearchParams({ sort, days: String(days), offset: String(pageParam), ...(field ? { field } : {}) })}`),
  getNextPageParam: (last, all) => (last.ok && last.has_more ? all.length * RANK_PAGE : undefined),
});
export const useNoesisEvent = (id: number | null) => useQuery({ queryKey: [...key, "event", id], queryFn: () => api<Guarded<EventArticles>>(`/news/noesis/events/${id}`), enabled: id !== null, staleTime: 300_000, retry: false });

/** 話題の画面で表示した・開いたの記録（Noesis の news_actions へ。送るのは出来事・記事の id と印だけ。open の text は手元の関心の計算にだけ使う）。失敗しても画面は止めない。 */
export type SeenItem = { event_id?: number; article_id?: number; action: "view" | "open"; text?: string };
export const recordSeen = (items: SeenItem[]) => { if (items.length > 0) void api("/news/noesis/seen", { method: "POST", json: { items: items.slice(0, 100) } }).catch(() => undefined); };
