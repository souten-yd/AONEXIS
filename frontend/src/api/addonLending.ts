import { api } from "./client";

/** この機械の Add-on を借りたいという頼み（許可を待っている間だけ）。 */
export interface LendRequest { id: string; name: string; code: string; expires_in: number }

/** 相手に貸す物。Nexarch のチーム（docs/remote-teams.md）・コマンドの実行（docs/distributed-work.md）・
 *  この機械のファイル・プロジェクト・会話（desk。docs/one-desk.md）・端末（shell。desk がある時だけ）・電源（docs/connect-machines.md）は、Add-on とは別に選ぶ。 */
export interface LentThings { addons: string[]; teams: boolean; work: boolean; desk: boolean; shell: boolean; power: boolean }

/** 許可した相手。 */
export interface AddonBorrower extends LentThings {
  id: string;
  name: string;
  approved_at: number;
  approved_by: string;
  /** 許可した管理者がいまも有効か。偽なら貸し出しは止まっている。 */
  owner_ok: boolean;
  last_used_at?: number | null;
  active_runs: number;
  /** 相手がこの機械の画面の API で始めて、まだ動いている物の名前と数（端末・プログラムなど）。取り消すか desk を切ると止まる。 */
  desk_open: Record<string, number>;
  /** そのうち、端末の許可だけを外したときに止まる分。 */
  shell_open: Record<string, number>;
  /** 端末を別に選べるようになる前からの許しで、続けるか外すかをまだ選んでいない。 */
  carried: boolean;
}

export interface AddonLending {
  pending: LendRequest[];
  borrowers: AddonBorrower[];
  /** この機械に入っている、貸せる Add-on。 */
  addons: { id: string; name: string; enabled: boolean }[];
}

export const lendingKey = ["addon-lending"] as const;
export const fetchLending = () => api<AddonLending>("/addon-lending");
export const approveBorrower = (id: string, things: LentThings) => api<AddonLending>(`/addon-lending/${id}/approve`, { method: "POST", json: things });
export const changeBorrower = (id: string, things: LentThings) => api<AddonLending>(`/addon-lending/${id}`, { method: "PUT", json: things });
/** 待ちの頼みを断る・許可を取り消す（動いている貸し出しも止まる）。 */
export const removeBorrower = (id: string) => api<AddonLending>(`/addon-lending/${id}`, { method: "DELETE" });
