import { api } from "./client";
import type { NodeStatus } from "./inferenceNodes";

/** ほかの機械の Add-on を借りる口（docs/addon-lending.md）。秘密の値は返ってこない。 */
export interface BorrowMachine {
  id: string; name: string; status: NodeStatus; busy_reason: string; can_wake: boolean;
  /** 手元とみなす機械か。違えば、守る資料とファイルは渡せない。 */
  hand: boolean;
  permission: "none" | "pending" | "approved" | "revoked";
  /** 許可を待つ間だけの 6 桁。相手の画面の番号と見くらべる。 */
  code: string; expires_at: number | null;
  lender: { name?: string; version?: string };
}

export interface BorrowOverview {
  machines: BorrowMachine[];
  borrowed: { id: string; machine: string; installed_here: boolean }[];
}

export interface BorrowOffer extends BorrowMachine {
  offered?: { id: string; name: string; version: string; state: string }[];
}

/** 借りている Add-on の画面の代わりに出す案内。screen_url は、住所が登録から分かるときだけ。 */
export interface BorrowedScreen { machine: string; name: string; status: NodeStatus | "missing" | "here"; can_wake: boolean; screen_url: string }

const segment = encodeURIComponent;
export const borrowOverview = () => api<BorrowOverview>("/addon-borrow");
export const requestBorrow = (machine: string) => api<BorrowOffer>(`/addon-borrow/machines/${segment(machine)}/request`, { method: "POST" });
export const checkBorrow = (machine: string) => api<BorrowOffer>(`/addon-borrow/machines/${segment(machine)}`);
export const forgetBorrow = (machine: string) => api<void>(`/addon-borrow/machines/${segment(machine)}`, { method: "DELETE" });
/** Add-on を動かす機械を決める。machine が空なら、この機械へ戻す（入っていなければ、使うのをやめる）。 */
export const placeAddon = (addonId: string, machine: string) => api<unknown>(`/addon-borrow/addons/${segment(addonId)}`, { method: "PUT", json: { machine } });
export const borrowedScreen = (addonId: string) => api<BorrowedScreen>(`/addon-borrow/addons/${segment(addonId)}`);
