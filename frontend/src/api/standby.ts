import { api } from "./client";

/** 時間のかかる仕事（写す・戻す・交代の支度）の様子。restart は、起動し直しを待っている。 */
export interface StandbyWork { state?: "running" | "done" | "failed" | "restart"; message?: string; at?: number }
export interface StandbySettings { interval_min: number; after_work: boolean; before_sleep: boolean; daily: string; projects: boolean }
export interface StandbyCopy { id: string; made_at: number; received_at: number; bytes: number; files: number; version: string; unknown?: string[] | null; skipped?: number | null; projects?: boolean | null }

export interface StandbyOverview {
  role: "active" | "standby";
  epoch: number;
  version: string;
  configured: boolean;
  /** この機械のデータを写せない理由（無ければ空）。 */
  problem: string;
  /** プロジェクトを写さずに引き継いだとき、置いてある機械の名前（この機械にあれば空）。 */
  projects_at: string;
  /** 司令塔の側（この機械が控えを持つ・持とうとしている）。 */
  commander: {
    peer: { node: string; name: string; state: "pending" | "approved" | "revoked"; code: string } | null;
    /** 代わりに表になっている間に、前の司令塔へ「これからは控えに」と頼んだ様子。許可されると peer に替わる。頼んでいなければ null。 */
    reverse?: { node: string; name: string; state: "pending" | "withdrawing" | "refused"; code: string; expires_at: number; message?: string } | null;
    seen: { at?: number; version?: string; copy?: StandbyCopy | null };
    work: StandbyWork;
    back: StandbyWork;
    last_copy: { made_at: number; at: number; bytes: number; files: number; sent: number } | null;
    settings: StandbySettings;
    candidates: { id: string; name: string; reason: string }[];
  };
  /** 控えの側。 */
  standby: {
    seen_at: number | null;
    /** 司令塔が最後の連絡で言った役（standby なら、いま控えになっている）。 */
    seen_role?: string;
    work: StandbyWork;
    copies: StandbyCopy[];
    receiving: { received: number; left: number } | null;
    /** 司令塔へ渡した後で、まだ次の写しが来ていない（いまのデータの方が新しい）。 */
    own_newer: boolean;
    /** この機械のデータが、表として使われていた物か。そういう控えは、相手が止まっているのを確かめないと、やめられない。 */
    led?: boolean;
    requests: { id: string; name: string; code: string; created_at: number }[];
    permit: { id: string; name: string } | null;
  };
  kept: { name: string; at: number | null; from: string | null; bytes: number }[];
  last_swap: { result?: "done" | "returned"; reason?: string; at?: number };
}
export interface LeftConversation { id: string; title: string; updated_at: string; messages: number; kind: "new" | "more" }
export interface StandbyBannerState {
  role: "active" | "standby"; active_name: string; frozen: boolean; projects_at: string;
  /** 代わりに表になったまま、写しがどこにも無い間の、前の司令塔の名前（決まったら空）。 */
  unmirrored?: string;
}

export const standbyKey = ["standby"] as const;
const post = (path: string, json: unknown = {}) => api<StandbyOverview>(`/standby${path}`, { method: "POST", json });
const remove = (path: string) => api<StandbyOverview>(`/standby${path}`, { method: "DELETE" });
export const fetchStandby = () => api<StandbyOverview>("/standby");
export const fetchStandbyBanner = () => api<StandbyBannerState>("/standby/banner");
export const askStandby = (node: string) => post("/request", { node });
export const lookStandby = () => post("/look");
export const forgetStandby = () => remove("/peer");
export const reverseStandby = (node: string) => post("/reverse", { node });
export const cancelReverse = () => remove("/reverse");
export const saveStandbySettings = (json: Partial<StandbySettings>) => api<StandbyOverview>("/standby/settings", { method: "PUT", json });
export const copyToStandby = () => post("/copy");
export const takeBack = (force: boolean) => post("/return", { force });
export const approveStandby = (id: string) => post(`/requests/${id}/approve`);
/** force は、相手が止まっているのを人が確かめた印（表だったデータを持つ控えをやめるとき）。 */
export const removePermit = (id: string, force = false) => remove(`/requests/${id}${force ? "?force=true" : ""}`);
export const takeOver = (copy_id: string, force: boolean) => post("/takeover", { copy_id, force });
export const resumeActive = (force: boolean) => post("/resume", { force });
export const dropKept = (name: string) => remove(`/kept/${name}`);
export const fetchLeft = (name: string) => api<{ conversations: LeftConversation[] }>(`/standby/kept/${name}/conversations`);
export const takeLeft = (name: string, ids: string[]) => api<{ taken: number; conversations: LeftConversation[] }>(`/standby/kept/${name}/conversations`, { method: "POST", json: { ids } });
