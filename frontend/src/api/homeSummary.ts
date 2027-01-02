/** ホームの要約 `GET /api/v1/home/summary`（ホームの作り直し 段 2・docs/design-home-redesign.md 5.3）。
 *
 * ホームの部品が別々に叩いていた API（capacity・apps・home-notices・alert-events・jobs・cloud-summary・news・overview…）を
 * この 1 本に置き換える。各部品は `useHomeSummary(select)` で自分の区画だけを読む（本文が変わらなければ参照も変わらず描き直さない）。
 * 間隔は待機 15 秒・`busy`（動いているモデル・ジョブ・呼び出しがある）のとき 5 秒。隠れている間は止まり、`?live=off` に従う。
 * 応答は ETag で、変化が無ければ 304（ブラウザが If-None-Match を自動で付ける）。
 *
 * 要約に無いもの（グラフの種 /system/metrics/history・メトリクスの WebSocket・
 * 承認の本文 /system/approvals・ニュースの設定/チャンネル/好み）は今までどおり。 */
import { useCallback, useEffect, useRef } from "react";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { liveInterval } from "../lib/debugFlags";
import { useUxPrefs } from "../stores/uxPrefs";
import type { AgentToolJob } from "./addonTools";
import type { CloudAccount, CloudSummary } from "./cloudModels";
import type { EndpointCapacity, FailedInstance, LastLocal, LlmPower } from "./models";
import type { Digest, NewsItem } from "./news";
import type { HomeMachines, HomeWorkSection } from "../features/home/board/model";

export type NoticeLevel = "error" | "warning" | "attention" | "info";
export interface HomeNotice { key: string; level: NoticeLevel; title: string; message: string; to: string; at: number }

export interface HomeApp {
  id: number; name: string; application_type: string; status: string; web_port: number | null; url: string | null;
  started_at: string | null; listening_ports: number[]; icon_path: string | null; updated_at: number;
}

export interface HomeSections {
  runtimes?: { endpoints: EndpointCapacity[]; failed?: FailedInstance[]; power?: LlmPower; last_local?: LastLocal | null };
  apps?: { total: number; running: number; failed: number; items: HomeApp[] };
  attention?: { items: HomeNotice[]; total: number };
  jobs?: { items: AgentToolJob[]; running: number };
  cloud?: CloudSummary & { account: CloudAccount | null };
  news?: { digests: { daily: Digest | null; weekly: Digest | null }; items: NewsItem[] };
  addons?: { revision: number; items: { id: string; name: string; state: string; pending: number }[] };
  host?: { boot_time: number; server_mode?: boolean };
  /** 機械の様子と、実行中の作業（docs/design-home-three-machines.md 4）。古い本体・権限の無い人には無い */
  machines?: HomeMachines;
  work?: HomeWorkSection;
}

/** stale = 間に合わず前の値を返した区画、errors = 読めずに抜けた区画、stale_at = 前の値を取った時刻（秒。あれば） */
export interface HomeSummary { busy: boolean; sections: HomeSections; errors?: string[]; stale?: string[]; stale_at?: Record<string, number> }

/** 要約の取得を待つ長さ */
export const SUMMARY_TIMEOUT_MS = 20_000;
export const HOME_SUMMARY_KEY = ["home-summary"] as const;

/** 要約を読み、`select` で自分の区画だけを取り出す。。 */
export function useHomeSummary<T>(select: (summary: HomeSummary) => T) {
  return useQuery({
    queryKey: HOME_SUMMARY_KEY,
    // 応答が返らないままだと次の取り直しが始まらないので、20 秒で切る（切れたら失敗として、次の間隔でまた読む）
    queryFn: async ({ signal }) => {
      const stop = new AbortController();
      const onAbort = () => stop.abort();
      signal.addEventListener("abort", onAbort, { once: true });
      const timer = window.setTimeout(() => stop.abort(), SUMMARY_TIMEOUT_MS);
      try { return await api<HomeSummary>("/home/summary", { signal: stop.signal }); }
      finally { window.clearTimeout(timer); signal.removeEventListener("abort", onAbort); }
    },
    select,
    staleTime: 2_000,                       // 部品が同時に付いても 1 回で済ませる
    refetchInterval: (q) => liveInterval(q.state.data?.busy ? 5_000 : 15_000),
    refetchIntervalInBackground: false,     // 隠れたら止める
    refetchOnWindowFocus: true,
  });
}

/** 承認・解除・再試行などの操作のあとに 1 回だけ取り直す。 */
export function refreshHomeSummary(qc: QueryClient) {
  return qc.invalidateQueries({ queryKey: HOME_SUMMARY_KEY });
}

// 部品ごとの区画の取り出し（関数の参照を固定して、select の結果を毎回作り直さない）
/** 試験の失敗の行（key が `tests:`）をホームに出さない設定（設定 → 表示と操作）のとき外した要対応。件数も合わせる。 */
export function filterAttention(a: HomeSections["attention"], showTests: boolean): HomeSections["attention"] {
  if (!a || showTests) return a;
  const items = a.items.filter((i) => !i.key.startsWith("tests:"));
  return { items, total: a.total - (a.items.length - items.length) };
}
/** 設定に従って試験の行を外した要対応の取り出し（useHomeSummary の select へ渡す。設定が変わると選び直す）。 */
export function useAttentionSelect() {
  const show = useUxPrefs((s) => s.homeTestFailures);
  return useCallback((s: HomeSummary) => filterAttention(s.sections.attention, show), [show]);
}
/** 区画ごとの読めた・古い（全体は止めず、その場所だけに出す） */
export const selectHealth = (s: HomeSummary) => ({ errors: s.errors ?? [], stale: s.stale ?? [], staleAt: s.stale_at ?? {} });
export const selectApps = (s: HomeSummary) => s.sections.apps;
export const selectRuntimes = (s: HomeSummary) => s.sections.runtimes;
export const selectCloud = (s: HomeSummary) => s.sections.cloud;
export const selectJobs = (s: HomeSummary) => s.sections.jobs;
export const selectHost = (s: HomeSummary) => s.sections.host;
export const selectMachines = (s: HomeSummary) => s.sections.machines ?? null;
export const selectWork = (s: HomeSummary) => s.sections.work ?? null;
export const selectAddons = (s: HomeSummary) => s.sections.addons;
/** 区画が無い（権限が無い・作れなかった）ときは null、まだ届いていないときは undefined（data が無い）。 */
export const selectNews = (s: HomeSummary) => s.sections.news ?? null;

/** 承認の本文は要約に入らないので /system/approvals のまま。ホームを開いていて要約が届いている間は、その 30 秒ごとの
 *  取り直しを止め、要約の「承認待ち」の顔ぶれが変わったときだけ取り直す（殻の承認の二重取得をやめる・設計書 5.3）。 */
let approvalsDrivenBy = 0;
export const homeDrivesApprovals = (): boolean => approvalsDrivenBy > 0;

const selectApprovalKeys = (s: HomeSummary) =>
  (s.sections.attention?.items ?? []).filter((i) => i.key.startsWith("approval:")).map((i) => i.key).join(",");

export function useHomeApprovalsSync(): void {
  const qc = useQueryClient();
  const { data } = useHomeSummary(selectApprovalKeys);
  const seen = useRef<string | undefined>(undefined);
  const live = data !== undefined;
  useEffect(() => {
    if (!live) return;
    approvalsDrivenBy += 1;
    return () => { approvalsDrivenBy -= 1; };
  }, [live]);
  useEffect(() => {
    if (data === undefined) return;
    const changed = seen.current !== undefined && seen.current !== data;
    seen.current = data;
    if (changed) void qc.invalidateQueries({ queryKey: ["approvals"] });
  }, [data, qc]);
}
