/** Web 収集（サイトの巡回・読み取りの設定）API の型と取得。backend/app/web_collector/router.py と対になる。
 *  約束は docs/PLAN-knowledge-patent-refresh.md §4（巡回してよいかの確認・サイトごとの設定・くり返し・Knowledge へ入れる）。
 *  古いサーバーが返さない項目は ? にしてあり、画面は無いものを出さない。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "./client";

export type CrawlState = "active" | "paused" | "finished" | "cancelled";
export type CrawlScope = "path" | "site";
/** くり返しの間隔（時間）。0＝1 回だけ */
export type RepeatHours = 0 | 24 | 168 | 720;
/** サイトごとの設定。default＝robots.txt に従う / allow＝断られていても取る / deny＝いつも取らない。
 *  巡回・1 ページの読み取り・保存の全部に効き、下の WebReading（全体の設定）より優先する。 */
export type SiteMode = "default" | "allow" | "deny";

export interface Crawl {
  id: string; root: string; state: CrawlState; running: boolean; note: string; job_id: string;
  created_at: number; updated_at: number; blocked_until: number;
  limits: { max_pages: number; max_depth: number; interval: number };
  usage: { requests: number; bytes: number; elapsed: number };
  counts: Record<string, number>; total: number; done: number; saved: number;
  scope?: CrawlScope; repeat_hours?: RepeatHours; next_run_at?: number | null; collection?: string; mode?: SiteMode;
  changes?: { new: number; changed: number; same: number; gone?: number };
  /** 何回目の巡回か（1 回目は、前の回との違いが無い） */
  run_no?: number;
  /** まだ Knowledge に入れていない・入れた後に変わった数 */
  to_import?: number;
  /** PDF の数 */
  files?: number;
  /** Knowledge に入れた数 */
  imported?: number;
  /** 取れなかった・対象外の理由ごとの件数 */
  skipped?: Record<string, number>;
}
export interface CrawlPage {
  url: string; title: string; sha256: string; http_status: number; fetched_at: number; chars: number;
  kind?: "page" | "pdf"; change?: "new" | "changed" | "same" | "gone"; knowledge_ref?: string;
  /** Knowledge に入れた後に、サイトの中身が変わった */
  stale?: boolean;
}
export interface CrawlSkipped { url: string; status: string; http_status: number }
export interface CrawlStart {
  url: string; max_pages?: number; max_depth?: number; interval?: number; use_sitemap?: boolean;
  scope?: CrawlScope; repeat_hours?: RepeatHours; collection?: string;
}
export interface SiteCheck {
  url: string; host: string; allowed: boolean; robots: "allowed" | "denied" | "unknown"; reason: string;
  crawl_delay: number | null; mode: SiteMode;
}
export interface SiteRule { host: string; mode: Exclude<SiteMode, "default">; updated_at: number; by: string }

const key = ["web-crawls"];
const sitesKey = ["web-crawl-sites"];

/** 動いている巡回があるあいだだけ 3 秒ごとに読み直す。 */
export const useCrawls = () =>
  useQuery({
    queryKey: key, queryFn: () => api<Crawl[]>("/web-collector/crawls"),
    refetchInterval: (q) => (q.state.data?.some((c) => c.running) ? 3000 : false),
  });
export const useCrawlPages = (id: string, enabled: boolean) =>
  useQuery({ queryKey: [...key, id, "pages"], queryFn: () => api<CrawlPage[]>(`/web-collector/crawls/${id}/pages`), enabled });
export const useCrawlSkipped = (id: string, enabled: boolean) =>
  useQuery({ queryKey: [...key, id, "skipped"], queryFn: () => api<CrawlSkipped[]>(`/web-collector/crawls/${id}/skipped`), enabled });

/** 始める前に、巡回してよいかを見る（https:// を省いた形も受ける。戻りの url がそろえた形）。 */
export const useSiteCheck = (url: string) =>
  useQuery({
    queryKey: ["web-crawl-check", url], queryFn: () => api<SiteCheck>(`/web-collector/check?url=${encodeURIComponent(url)}`),
    enabled: Boolean(url), staleTime: 60_000, retry: false,
  });
/** 既定と違う設定にしたサイトの一覧。 */
export const useSiteRules = () => useQuery({ queryKey: sitesKey, queryFn: () => api<SiteRule[]>("/web-collector/sites"), staleTime: 30_000, retry: false });

/** 始めようとしたサイトが bot を断っていたとき（409 robots_denied）の中身。そうでなければ null。 */
export function robotsDenied(e: unknown): { host: string; message: string } | null {
  const d = e instanceof ApiError ? (e.detail as { code?: string; host?: string; message?: string } | undefined) : undefined;
  return d && typeof d === "object" && d.code === "robots_denied" ? { host: String(d.host ?? ""), message: String(d.message ?? "") } : null;
}

export function useCrawlActions() {
  const qc = useQueryClient();
  const done = () => qc.invalidateQueries({ queryKey: key });
  const post = (path: string, json?: unknown) => api<{ ok?: boolean; crawl_id?: string }>(`/web-collector/crawls${path}`, { method: "POST", json });
  return {
    start: useMutation({ mutationFn: (b: CrawlStart) => post("", b), onSuccess: done }),
    stop: useMutation({ mutationFn: (id: string) => post(`/${id}/stop`), onSuccess: done }),
    resume: useMutation({ mutationFn: (id: string) => post(`/${id}/resume`), onSuccess: done }),
    cancel: useMutation({ mutationFn: (id: string) => post(`/${id}/cancel`), onSuccess: done }),
    /** くり返し・自動で入れる置き場所を変える */
    patch: useMutation({
      mutationFn: ({ id, ...body }: { id: string; repeat_hours?: RepeatHours; collection?: string }) =>
        api<Crawl>(`/web-collector/crawls/${id}`, { method: "PATCH", json: body }),
      onSuccess: done,
    }),
    /** 記録と本文を消す（Knowledge に入れた物は残る） */
    remove: useMutation({ mutationFn: (id: string) => api(`/web-collector/crawls/${id}`, { method: "DELETE" }), onSuccess: done }),
    /** 集めた物を Knowledge に入れる。urls を省くと、まだ入れていない物の全部 */
    importTo: useMutation({
      mutationFn: ({ id, collection, urls }: { id: string; collection: string; urls?: string[] }) =>
        api<{ job_id: string }>(`/web-collector/crawls/${id}/import`, { method: "POST", json: urls ? { collection, urls } : { collection } }),
    }),
    /** サイトごとの設定を変える（settings.manage。サーバーが監査に残す） */
    setSite: useMutation({
      mutationFn: ({ host, mode }: { host: string; mode: SiteMode }) =>
        api<unknown>(`/web-collector/sites/${encodeURIComponent(host)}`, { method: "PUT", json: { mode } }),
      onSuccess: () => { void qc.invalidateQueries({ queryKey: sitesKey }); void qc.invalidateQueries({ queryKey: ["web-crawl-check"] }); },
    }),
  };
}

/** 機械での読み取りを断っているサイト（robots.txt）も、1 ページずつなら読む・保存するか。既定は切。巡回には効かない。 */
export interface WebReading { read_disallowed: boolean }

export function useWebReading() {
  const qc = useQueryClient();
  const queryKey = ["web-reading"];
  return {
    settings: useQuery({ queryKey, queryFn: () => api<WebReading>("/web-collector/settings") }),
    save: useMutation({
      mutationFn: (read_disallowed: boolean) => api<WebReading>("/web-collector/settings", { method: "PUT", json: { read_disallowed } }),
      onSuccess: (value) => qc.setQueryData(queryKey, value),
    }),
  };
}
