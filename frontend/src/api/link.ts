import type { LentThings } from "./addonLending";
import { api } from "./client";
import type { InferenceNode } from "./inferenceNodes";

/** ほかの AONEXIS につながせる窓（docs/connect-machines.md）。番号は、出した本人にだけ返る。 */
export interface LinkWindow {
  state: "closed" | "open" | "joining" | "linked" | "failed" | "wrong" | "expired";
  code: string;
  /** つながった相手の名前。 */
  name: string;
  /** 逆向き（この機械から、番号を入れた機械を使う）の様子。相手が選ばなければ空。 */
  back: "" | "waiting" | "linked" | "failed";
  expires_in: number;
}
export const linkKey = ["link-window"] as const;
export const fetchLinkWindow = () => api<LinkWindow>("/link/window");
export const openLinkWindow = (things: LentThings) => api<LinkWindow>("/link/window", { method: "POST", json: things });
export const closeLinkWindow = () => api<LinkWindow>("/link/window", { method: "DELETE" });

/** つないだ機械。back は、逆向き（相手から、この機械）の結果。failed と kept（前からの許しは残っている）なら message に理由と直し方。revoked は、切にしたので前の許しを取り消した。 */
export type LinkedNode = InferenceNode & { back?: { state: "linked" | "failed" | "kept" | "revoked"; message: string } };

/** 相手の画面に出た 6 桁でつなぐ。trust_ack は「自分の機械としてつなぐ」を押した印。back は、この機械も相手から使えるようにするときの、使わせる物（null なら、前に許した物を取り消す）。 */
export const linkMachine = (host: string, code: string, back: LentThings | null) =>
  api<LinkedNode>("/inference-nodes/pair/link", { method: "POST", json: { host, code, trust_ack: true, back } });
