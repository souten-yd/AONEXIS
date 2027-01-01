import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** 仕事の配り方（docs/distributed-work.md の 1 節）。どの種類の仕事を、どの機械で動かすか。 */
export interface PlacementMachine {
  /** この機械は "local"。 */
  id: string; name: string; here: boolean; os: "linux" | "mac" | ""; arch: string;
  awake: boolean; wakeable: boolean; wake_s: number | null;
  cores: number | null; load: number | null; memory_free_gb: number | null; memory_total_gb: number | null;
  slots: { total: number; busy: number } | null;
  tools: Record<string, string>;
  /** その機械が、この機械に許していること（相手の画面で選ぶ）。 */
  allows: { work: boolean; teams: boolean; addons: string[]; desk?: boolean };
  hand: boolean;
  /** 相手の許可。lapsed は、待っているうちに番号の期限が過ぎた。llm_only は、AONEXIS が無く LLM だけを貸す機械（許可を頼めない）。 */
  permission?: "none" | "pending" | "lapsed" | "approved" | "revoked" | "llm_only";
  /** 今は使えない理由。空なら使える。reasons は種類（work・teams）ごと。 */
  reason: string; reasons?: Record<string, string>;
}
export type Spread = "auto" | "one" | "many";
/** machines は並び順 = 優先の順。spread・wake は、その種類に選ぶ意味があるときだけ入っている。 */
export type Unavailable = "here" | "here_api" | "refuse";
export interface PlacementSetting { mode: "auto" | "fixed"; machines: string[]; spread?: Spread; wake?: boolean;
  /** AI だけ: 選んだモデルの機械が使えないとき。here = この機械で答える / here_api = 外からの API の名指しも / refuse = 断る */
  unavailable?: Unavailable }
export interface PlacementKind {
  kind: string; label: string; setting: PlacementSetting;
  /** 選べる決め方。Add-on は 1 台に決める（"fixed" だけ）。 */
  modes: PlacementSetting["mode"][];
  /** 選べる台数の決め方。無ければ全部。 */
  spreads?: Spread[];
  now: { machines: string[]; why: string };
  choices: { machine: string; ok: boolean; reason: string }[];
  /** AI だけ: 前の設定「チャットの主の機械」の値（残っている人にだけ入る）。 */
  old_main?: string;
}
export interface Placement { machines: PlacementMachine[]; kinds: PlacementKind[] }

export const placementKey = ["placement"] as const;

export function useWorkPlacement() {
  return useQuery({ queryKey: placementKey, queryFn: () => api<Placement>("/placement"),
    refetchInterval: (q) => (q.state.data?.machines.some((m) => m.permission === "pending") ? 4_000 : 15_000) });      // 許可を待つ間だけ、短い間で
}

/** 1 つの種類の配り方を変える。Add-on と AI の割り当ても、サーバーが元の設定へ渡す。 */
export function useSavePlacement(kind: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (setting: PlacementSetting) => api<Placement>(`/placement/${encodeURIComponent(kind)}`, { method: "PUT", json: setting }),
    onSuccess: (now) => client.setQueryData(placementKey, now),
    onSettled: () => Promise.all([placementKey, ["models", "usage-placement"], ["addon-borrow"], ["addons"], ["addons-effective"]]
      .map((queryKey) => client.invalidateQueries({ queryKey }))),
  });
}

/** 機械の一覧に出す名前。この機械は「この機械（付けた名前）」（名前を付けていなければ「この機械」だけ）。 */
export const machineLabel = (m: PlacementMachine) => (m.here && m.name !== "この機械" ? `この機械（${m.name}）` : m.name);
