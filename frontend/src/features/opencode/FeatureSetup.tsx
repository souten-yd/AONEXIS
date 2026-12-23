/** オプション機能では初期設定の状態だけを表示し、変更は「開発（OpenCode）」に集約する。 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { type ExtensionKey, type Workflow } from "./WorkflowExtensions";

/** オプション機能の id → OpenCode の設定の項目。 */
export const OPENCODE_SETUP_KEYS: Record<string, ExtensionKey> = {
  "opencode-superpowers": "superpowers",
  "context7-mcp": "context7",
};

export const workflowQueryKey = ["opencode-workflow"];

export function useOpenCodeWorkflow(enabled: boolean) {
  return useQuery({
    queryKey: workflowQueryKey,
    queryFn: () => api<Workflow>("/opencode/workflow"),
    enabled,
    staleTime: 10_000,
  });
}

/** 導入済みなのに OpenCode で使う設定がオフ（初期設定が済んでいない）か。 */
export function setupPending(featureId: string, workflow: Workflow | undefined): boolean {
  const key = OPENCODE_SETUP_KEYS[featureId];
  if (!key || !workflow) return false;
  // 外部へ送る道具は、オフのままが既定。未設定として促さない。
  if (key === "context7") return false;
  return !workflow[key];
}
