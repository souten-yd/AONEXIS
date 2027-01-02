import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** 仕事の配り方（docs/distributed-work.md の 1 節）。どの種類の仕事を、どの機械で動かすか。 */
import type { Rest, WakeFacts } from "../features/machines/mood";

export interface PlacementMachine {
  /** この機械は "local"。 */
  id: string; name: string; here: boolean; os: "linux" | "mac" | ""; arch: string;
  awake: boolean; wakeable: boolean; wake_s: number | null;
  /** 応答しない機械の見分け（起きていれば ""）と、起こしてよいかに効く事。 */
  rest?: Rest; rest_text?: string; seen_at?: number | null; facts?: WakeFacts;
  /** 休んでいる機械を人が使うとどうなるかの一言（起こす・聞く・起こさない訳。サーバーの言葉）。 */
  wake_note?: string;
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
  /** ask = 聞けば使える機械（「聞いてから」の間。使う前に問いが出る）。 */
  now: { machines: string[]; why: string; ask?: string[] };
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

// ---- まかせ方（docs/design-one-computer.md の 3 節。サーバーは backend/app/placement/prefs.py・pins.py・asks.py） ----
export type WakePref = "auto" | "ask" | "never";
export type OutsidePref = "never" | "ask" | "auto";
/** chosen が false の間は、まだ選んでいない（前の版のとおりに動いている。wake・outside は、その動きを読み替えた値）。
 *  outside_available が false なら、家の外の AI の鍵が 1 つも無い（行を出さない）。outside_limit.where は、上限を決める設定の場所。 */
export interface PlacementPrefs {
  wake: WakePref; outside: OutsidePref; chosen: { wake: boolean; outside: boolean };
  outside_available: boolean; outside_limit: { set: boolean; where: string };
  /** 機械ごとに、24 時間に起こす回数の上限。 */
  wake_limit?: number;
}
/** 既定から変えてある指定の 1 行。reset は、おまかせに戻す口（path は /api/v1 の下）。null なら、where の設定で人が決め直す。 */
export interface PlacementPin { id: string; title: string; text: string; where: string; reset: { method: string; path: string; body: unknown } | null }

export const prefsKey = ["placement", "prefs"] as const;
export const pinsKey = ["placement", "pins"] as const;

/** 読むのは workflows.run、変えるのは settings.manage。 */
export function usePrefs(enabled = true) {
  return useQuery({ queryKey: prefsKey, queryFn: () => api<PlacementPrefs>("/placement/prefs"), enabled, staleTime: 30_000, retry: false });
}

/** 渡した設定だけを選ぶ。断り（422・prefs_refused）は ApiError の detail に {message, where}。 */
export function useSavePrefs() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { wake?: WakePref; outside?: OutsidePref }) => api<PlacementPrefs>("/placement/prefs", { method: "PUT", json: body }),
    onSuccess: (now) => client.setQueryData(prefsKey, now),
    // 家の外の AI は、RunPod の「お任せ」とクラウドの「外部への送信」そのものを変える。種類ごとの「起こす」も読み替わる
    onSettled: () => client.invalidateQueries({ predicate: (query) => query.queryKey !== prefsKey }),
  });
}

export function usePins(enabled = true) {
  return useQuery({ queryKey: pinsKey, queryFn: async () => (await api<{ pins: PlacementPin[] }>("/placement/pins")).pins, enabled, staleTime: 5_000 });
}

/** 1 行を、おまかせに戻す（その設定の今ある口を、そのまま呼ぶ）。 */
export function useResetPin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (pin: PlacementPin) => api(pin.reset!.path, { method: pin.reset!.method, json: pin.reset!.body }),
    onSettled: () => client.invalidateQueries(),      // 戻した先の設定は種類がいろいろ（用途・配り方・機械・モデル・開発）。見えている面を読み直す
  });
}

export const WAKE_LABEL: Record<WakePref, string> = { auto: "自動で起こす", ask: "聞いてから", never: "起こさない" };
export const OUTSIDE_LABEL: Record<OutsidePref, string> = { never: "使わない", ask: "聞いてから", auto: "上限まで自動" };
