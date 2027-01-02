import { api } from "./client";
import type { AddonFileGrant } from "./addons";
import type { NodeStatus } from "./inferenceNodes";

/** ほかの機械を使う口（許可と、借りる Add-on。docs/addon-lending.md）。秘密の値は返ってこない。 */
export interface BorrowMachine {
  id: string; name: string; status: NodeStatus; busy_reason: string; can_wake: boolean;
  /** 手元とみなす機械か。違えば、守る資料とファイルは渡せない。 */
  hand: boolean;
  /** lapsed は、待っているうちに番号の期限が過ぎた。 */
  permission: "none" | "pending" | "lapsed" | "approved" | "revoked";
  /** AONEXIS が無く、LLM だけを貸す機械（許可を頼めない）。「仕事の配り方」が確かめた覚え。 */
  llm_only?: boolean;
  /** 許可を待つ間だけの 6 桁。相手の画面の番号と見くらべる。 */
  code: string; expires_at: number | null;
  /** 許可が無いときの短い理由（許可を待っています・取り消されています…）。 */
  why?: string;
  /** Add-on のほかに任されていること。相手の版が古ければ、その項目が無い。 */
  allows?: { teams?: boolean; work?: boolean; desk?: boolean; shell?: boolean };
  lender: { name?: string; version?: string };
}

export interface BorrowOverview {
  machines: BorrowMachine[];
  borrowed: { id: string; machine: string; installed_here: boolean }[];
}

export interface BorrowOffer extends BorrowMachine {
  offered?: { id: string; name: string; version: string; state: string }[];
}

/** 借りている Add-on の画面を出せるか（docs/one-desk.md「借りた Add-on の画面」）。screen が ready なら、手元の枠にそのまま出す。
 *  forbidden は管理者でない、missing は機械の登録が無い。screen_url は予備の道（その機械の画面）で、住所が登録から分かるときだけ。 */
export interface BorrowedScreen {
  machine: string; name: string; status: NodeStatus | "missing" | "here"; can_wake: boolean; screen_url: string;
  screen: "ready" | "asleep" | "not_allowed" | "old_version" | "unreachable" | "gaming" | "streaming" | "forbidden" | "missing"; message: string;
  /** この Add-on の書き出しで、手元へ届いた（error があれば、届かなかった）物。 */
  delivered: { id?: string; at: number; name: string; folder: string; error: string }[];
}

const segment = encodeURIComponent;
export const borrowOverview = () => api<BorrowOverview>("/addon-borrow");
export const requestBorrow = (machine: string) => api<BorrowOffer>(`/addon-borrow/machines/${segment(machine)}/request`, { method: "POST" });
export const checkBorrow = (machine: string) => api<BorrowOffer>(`/addon-borrow/machines/${segment(machine)}`);
export const forgetBorrow = (machine: string) => api<void>(`/addon-borrow/machines/${segment(machine)}`, { method: "DELETE" });
/** Add-on を動かす機械を決める。machine が空なら、この機械へ戻す（入っていなければ、使うのをやめる）。 */
export const placeAddon = (addonId: string, machine: string) => api<unknown>(`/addon-borrow/addons/${segment(addonId)}`, { method: "PUT", json: { machine } });
export const borrowedScreen = (addonId: string) => api<BorrowedScreen>(`/addon-borrow/addons/${segment(addonId)}`);
/** 手元で選んだファイル・書き出し先（手元の grant）を、動かしている機械の Add-on に通じる grant に替える。読む物は、送り終えてから返る。 */
export const passAddonGrant = (addonId: string, grantId: string) =>
  api<AddonFileGrant>(`/addon-borrow/addons/${segment(addonId)}/grants`, { method: "POST", json: { grant_id: grantId } });
