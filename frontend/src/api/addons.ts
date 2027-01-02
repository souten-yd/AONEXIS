import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type AddonStateName =
  | "installed_disabled" | "disable_pending" | "enabling" | "setup_required" | "healthy"
  | "degraded" | "unavailable" | "incompatible";

export interface AddonHealthAction {
  kind: "retry" | "open_route" | "open_logs" | "disable" | "documentation";
  route?: string | null;
}

export interface AddonAvailabilityDetail {
  state: "degraded" | "unavailable";
  reason_code: string;
  message: string;
  action: AddonHealthAction;
}

export interface AddonSetupItem {
  id: string;
  label: string;
  state: "ok" | "missing" | "error" | "checking";
  detail?: string | null;
  message?: string | null;
  action?: AddonHealthAction | null;
}

export interface AddonHealth {
  status: "healthy" | "degraded" | "unavailable" | "setup_required";
  contract_version: "2.0";
  reason_code?: string | null;
  message?: string | null;
  action?: AddonHealthAction | null;
  contributions: Record<string, "available" | "degraded" | "unavailable" | AddonAvailabilityDetail>;
  setup: AddonSetupItem[];
}

export type AddonLabel = string | { en?: string; ja?: string };

export interface EffectiveContribution {
  addon_id: string;
  id: string;
  label: AddonLabel;
  permission: string;
  availability: "available" | "degraded" | "unavailable";
  route?: string;
  path?: string;
  endpoint?: string;
  icon?: string | null;
  order?: number;
  mobile?: "embedded" | "companion" | "link_out";
  contexts?: Array<"file" | "project" | "workflow" | "job">;
}

export interface EffectiveAddon {
  id: string;
  name: string;
  state: AddonStateName;
  /** 更新で新しく要求され、まだ許可していない host 機能。 */
  pending_capabilities?: string[];
  /** 動かす機械（ノードの id）。空・無しなら、この機械。 */
  machine?: string;
  health: AddonHealth | null;
}

export interface EffectiveAddons {
  revision: number;
  etag: string;
  addons: EffectiveAddon[];
  contributions: Record<string, EffectiveContribution[]>;
}

/** manifest の delegations（別の Add-on の機能を呼ぶ宣言）。 */
export interface AddonDelegation {
  addon: string;
  kind: string;
  contribution: string;
  reason: string;
}

/** 名前だけでは、許すと何が起きるか分からない権限の説明。 */
export const CAPABILITY_NOTES: Record<string, string> = {
  "compute.wake": "重い計算のために、休んでいる別の機械を起こす（6 時間に 1 回まで。自動で起こす設定が入の機械だけ）",
};

export const delegationKey = (item: AddonDelegation) => `${item.addon}:${item.kind}:${item.contribution}`;

export interface InstalledAddon {
  api_version: "2";
  id: string;
  name: string;
  version?: string;
  description?: string;
  publisher?: string;
  installed: boolean;
  enabled: boolean;
  /** 動かす機械（ノードの id）。空・無しなら、この機械。 */
  machine?: string;
  state: AddonStateName;
  requested_capabilities?: string[];
  host_capabilities?: string[];
  granted_capabilities: string[];
  /** 呼ぶ宣言・管理者が許可した分・まだ許可していない分（"相手:種類:contribution"）。 */
  delegations?: AddonDelegation[];
  approved_delegations?: string[];
  pending_delegations?: string[];
  warnings: string[];
  health: AddonHealth | null;
  health_checked_at: number | null;
  contributions?: Record<string, Array<Partial<EffectiveContribution> & Pick<EffectiveContribution, "id" | "label">>>;
}

export interface AddonActivity {
  at: number;
  method: string;
  result: string;
  metadata: Record<string, number>;
}

export interface AddonBridgeSession {
  addon_id: string;
  view_id: string;
  bridge_version: "1.0";
  session_nonce: string;
  expires_in: number;
  allowed_methods: string[];
}

export function openAddonBridge(addonId: string, viewId: string) {
  return api<AddonBridgeSession>(`/addons/${encodeURIComponent(addonId)}/bridge/handshake`, {
    method: "POST",
    json: { bridge_version: "1.0", view_id: viewId },
  });
}

export function authorizeAddonBridgeCall(addonId: string, session: AddonBridgeSession, method: string, params: Record<string, unknown>) {
  return api<{ ok: true; method: string; has_permission?: boolean }>(`/addons/${encodeURIComponent(addonId)}/bridge/call`, {
    method: "POST",
    json: {
      bridge_version: "1.0",
      session_nonce: session.session_nonce,
      view_id: session.view_id,
      method,
      params,
    },
  });
}

export interface AddonFileGrant {
  grant_id: string;
  kind: "read" | "export";
  name: string;
  size: number | null;
  expires_at: number;
}

export function createAddonFileGrant(addonId: string, path: string, kind: "read" | "export") {
  return api<AddonFileGrant>(`/addons/${encodeURIComponent(addonId)}/file-grants`, {
    method: "POST",
    json: { path, kind },
  });
}

export interface AddonCommandResult {
  route: string | null;
  result: Record<string, unknown>;
}

/** 宣言された command / quick action を実行する。route が返れば host が遷移する。 */
export function invokeAddonCommand(
  addonId: string,
  contributionId: string,
  kind: "commands" | "quick_actions" = "quick_actions",
) {
  return api<AddonCommandResult>(
    `/addons/${encodeURIComponent(addonId)}/commands/${encodeURIComponent(contributionId)}/invoke`,
    { method: "POST", json: { kind, input: {} } },
  );
}

/** 拡張機能のラベル。shell の項目名は英語なので、英語を優先して混在を避ける。 */
export function addonLabel(label: AddonLabel): string {
  const resolved = typeof label === "string" ? label : label.en || label.ja || "拡張機能";
  const characters = Array.from(resolved.replace(/[\u0000-\u001f\u007f]/g, "").trim());
  return characters.length > 24 ? `${characters.slice(0, 23).join("")}…` : characters.join("") || "拡張機能";
}

export function useEffectiveAddons() {
  return useQuery({
    queryKey: ["addons-effective"],
    queryFn: () => api<EffectiveAddons>("/addons/effective"),
    staleTime: 30_000,
    refetchOnWindowFocus: true,
  });
}

/** 拡張機能が変わった知らせを受け続ける。土台の AppLayout だけが呼ぶ。
 *  HTTP/1.1 のブラウザーは同じ相手へ6本までしかつながない。1画面で3本を開いていた時は、タブ2つで何も読めなくなった。
 *  1画面に1本にし、隠れている間は閉じる。つなぎ直すと今の版がすぐ届くので、隠れていた間の変化も取りこぼさない。 */
export function useAddonChanges() {
  const queryClient = useQueryClient();
  useEffect(() => {
    let source: EventSource | undefined;
    const close = () => {
      source?.close();
      source = undefined;
    };
    const follow = () => {
      if (document.hidden) return close();
      if (source) return;
      source = new EventSource("/api/v1/addons/effective/events");
      source.addEventListener("addons.effective.changed", (event) => {
        try {
          const incoming = JSON.parse((event as MessageEvent<string>).data) as { etag?: string };
          const current = queryClient.getQueryData<EffectiveAddons>(["addons-effective"]);
          if (current && current.etag === incoming.etag) return;
        } catch {
          // 読めない知らせでも、変わった事は分かる。
        }
        void queryClient.invalidateQueries({ queryKey: ["addons-effective"] });
      });
    };
    follow();
    document.addEventListener("visibilitychange", follow);
    return () => {
      document.removeEventListener("visibilitychange", follow);
      close();
    };
  }, [queryClient]);
}

export function useInstalledAddons() {
  return useQuery({ queryKey: ["addons"], queryFn: () => api<InstalledAddon[]>("/addons") });
}
