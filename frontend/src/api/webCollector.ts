/** Web 収集（サイトの巡回・読み取りの設定）API の型と取得。backend/app/web_collector/router.py と対になる。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type CrawlState = "active" | "paused" | "finished" | "cancelled";
export interface Crawl {
  id: string; root: string; state: CrawlState; running: boolean; note: string; job_id: string;
  created_at: number; updated_at: number; blocked_until: number;
  limits: { max_pages: number; max_depth: number; interval: number };
  usage: { requests: number; bytes: number; elapsed: number };
  counts: Record<string, number>; total: number; done: number; saved: number;
}
export interface CrawlPage { url: string; title: string; sha256: string; http_status: number; fetched_at: number; chars: number }
export interface CrawlStart { url: string; max_pages?: number; max_depth?: number; interval?: number; use_sitemap?: boolean }

const key = ["web-crawls"];

/** 動いている巡回があるあいだだけ 3 秒ごとに読み直す。 */
export const useCrawls = () =>
  useQuery({
    queryKey: key, queryFn: () => api<Crawl[]>("/web-collector/crawls"),
    refetchInterval: (q) => (q.state.data?.some((c) => c.running) ? 3000 : false),
  });
export const useCrawlPages = (id: string, enabled: boolean) =>
  useQuery({ queryKey: [...key, id, "pages"], queryFn: () => api<CrawlPage[]>(`/web-collector/crawls/${id}/pages`), enabled });

export function useCrawlActions() {
  const qc = useQueryClient();
  const done = () => qc.invalidateQueries({ queryKey: key });
  const post = (path: string, json?: unknown) => api<{ ok?: boolean; crawl_id?: string }>(`/web-collector/crawls${path}`, { method: "POST", json });
  return {
    start: useMutation({ mutationFn: (b: CrawlStart) => post("", b), onSuccess: done }),
    stop: useMutation({ mutationFn: (id: string) => post(`/${id}/stop`), onSuccess: done }),
    resume: useMutation({ mutationFn: (id: string) => post(`/${id}/resume`), onSuccess: done }),
    cancel: useMutation({ mutationFn: (id: string) => post(`/${id}/cancel`), onSuccess: done }),
  };
}

/** 機械での読み取りを断っているサイト（robots.txt）も読むか。既定は切。 */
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
