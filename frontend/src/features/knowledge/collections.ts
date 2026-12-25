/** 置き場所（コレクション）の型と一覧の取得。入れる・資料の一覧・Web から集めるが同じ問い合わせ（["knowledge"]）を使い回す。 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";

export interface Collection {
  collection: string;
  shard?: string;
  label?: string;
  category?: string;
  fixed?: boolean;
  updated?: number | null;
  chunks: number;
  documents: number;
  strategy: string;
  search_mode: string;
  embed_model: string;
  description: string;
}

export interface RagConfig {
  embed_base_url: string;
  embed_model: string;
  strategy: string;
  size: number;
  overlap: number;
  parent_mode: string;
  parent_size: number;
  search_mode: string;
  hybrid_weight: number;
  description: string;
}

export interface Defaults {
  config: RagConfig;
  strategies: { value: string; label: string }[];
  search_modes: string[];
}

export const useCollections = () => useQuery({ queryKey: ["knowledge"], queryFn: () => api<Collection[]>("/knowledge/collections"), staleTime: 15_000 });
/** 内部の名前 → 画面に出す名前（表示名が無ければ名前のまま＝利用者が付けた名前）。 */
export function collectionLabels(cols: Collection[] | undefined): Record<string, string> {
  return Object.fromEntries((cols ?? []).map((c) => [c.collection, c.label || c.collection]));
}
