import { useQuery } from "@tanstack/react-query";
import { api } from "./client";

/** AI の早見表（GET /models/ai-map。backend/app/models_mgmt/ai_map.py・docs/design-ai-map.md の 5。権限は settings.manage）。今ある設定を読んで並べた物で、ここから値は変えない。 */
export type AiMapPlaceState = "ready" | "asleep" | "unreachable" | "no_key" | "login" | "off";
export interface AiMapPlace {
  id: string; name: string; type: "machine" | "cloud" | "cli" | "gpu_cloud"; state: AiMapPlaceState; note: string;
  /** 起こせる設定がある。 */
  can_wake: boolean;
  /** ホームの machines と同じ役（機械でない物は null）。絵と色を役で決める。 */
  role: "command" | "standby" | "gaming" | "node" | null;
}
export type AiMapWarnKind = "off" | "no_key" | "asleep" | "unreachable" | "no_model" | "login" | "other";
export interface AiMapTarget { model: string | null; place: string | null }
export interface AiMapRow {
  id: string; label: string; expert: boolean;
  enabled: boolean | null;
  /** rows がある親は null。 */
  mode: "auto" | "fixed" | "inherit" | null; inherit_from: string | null;
  chosen: AiMapTarget | null;
  /** ok: いま動くか。false＝動かせない、null＝まだ確かめていない。 */
  now: (AiMapTarget & { reason: string; ok?: boolean | null }) | null;
  /** 情報側がこの行を読めなかった時の文（無ければ読めた）。 */
  error?: string | null;
  fallback: { model: string | null; place: string; usable: boolean | null }[]      /* usable: true＝いま使える・false＝使えない・null＝まだ確かめていない */;
  details: { label: string; value: string }[];
  outside: "never" | "allowed" | "always"; limit: string | null;
  edit: { to: string; anchor: string | null; where: string };
  warn: { kind: AiMapWarnKind; text: string } | null;
  rows?: AiMapRow[];
}
/** errors: 読めなかった元の設定の名前（その分は、無い物として並んでいる）。 */
export interface AiMapView { errors?: string[]; places: AiMapPlace[]; groups: { id: string; label: string; rows: AiMapRow[]; error?: string | null }[]; warnings: number }

export const AI_MAP_KEY = ["models", "ai-map"] as const;
/** 開いた時と 30 秒ごと。画面が隠れている間は取りに行かない。 */
export const useAiMap = () => useQuery({
  queryKey: AI_MAP_KEY, queryFn: () => api<AiMapView>("/models/ai-map"),
  staleTime: 10_000, refetchInterval: 30_000, refetchIntervalInBackground: false, retry: 1,
});
