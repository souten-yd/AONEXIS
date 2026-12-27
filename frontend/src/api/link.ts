import type { LentThings } from "./addonLending";
import { api } from "./client";
import type { InferenceNode } from "./inferenceNodes";

/** ほかの AONEXIS につながせる窓（docs/connect-machines.md）。番号は、出した本人にだけ返る。 */
export interface LinkWindow {
  state: "closed" | "open" | "joining" | "linked" | "failed" | "wrong" | "expired";
  code: string;
  /** つながった相手の名前。 */
  name: string;
  expires_in: number;
}
export const linkKey = ["link-window"] as const;
export const fetchLinkWindow = () => api<LinkWindow>("/link/window");
export const openLinkWindow = (things: LentThings) => api<LinkWindow>("/link/window", { method: "POST", json: things });
export const closeLinkWindow = () => api<LinkWindow>("/link/window", { method: "DELETE" });

/** 相手の画面に出た 6 桁でつなぐ。trust_ack は「自分の機械としてつなぐ」を押した印。 */
export const linkMachine = (host: string, code: string) =>
  api<InferenceNode>("/inference-nodes/pair/link", { method: "POST", json: { host, code, trust_ack: true } });
