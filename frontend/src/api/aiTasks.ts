import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** AI を使う作業の入切（backend/app/models_mgmt/llm_tasks.py）。 */
export interface AiTask { id: string; label: string; description: string; enabled: boolean; model: string; model_key: string }
export interface AiUsage { id: string; label: string; description: string; expert: boolean; enabled: boolean; tasks: AiTask[] }
export interface AiTasksView { paused: boolean; usages: AiUsage[] }
export interface AiTasksPatch { paused?: boolean; usages?: Record<string, boolean>; tasks?: Record<string, boolean>; models?: Record<string, string> }

const TASKS = ["models", "ai-tasks"] as const;
const NEWS = "news";

export const useAiTasks = () => useQuery({ queryKey: TASKS, queryFn: () => api<AiTasksView>("/models/ai-tasks"), staleTime: 10_000 });
export function useSaveAiTasks() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: AiTasksPatch) => api<AiTasksView>("/models/ai-tasks", { method: "PUT", json: patch }),
    onMutate: (patch) => {      // 押した瞬間に見た目を変え、断られたら戻す
      const before = qc.getQueryData<AiTasksView>(TASKS);
      if (before) qc.setQueryData<AiTasksView>(TASKS, {
        paused: patch.paused ?? before.paused,
        usages: before.usages.map((u) => ({ ...u, enabled: patch.usages?.[u.id] ?? u.enabled,
          tasks: u.tasks.map((t) => ({ ...t, enabled: patch.tasks?.[t.id] ?? t.enabled, model: patch.models?.[t.model_key] ?? t.model })) })),
      });
      return { before };
    },
    onError: (_e, _p, ctx) => { if (ctx?.before) qc.setQueryData(TASKS, ctx.before); },
    onSuccess: (view) => { qc.setQueryData(TASKS, view); void qc.invalidateQueries({ queryKey: [NEWS, "settings"] }); },      // ニュースの分の値は news/settings と同じもの
  });
}

/** メインの Noesis（AONEXIS の LLM を使える 1 台）と、その AI の設定（backend/app/news/hub_main.py）。 */
export type NoesisRoute = "aonexis_first" | "openrouter_first" | "aonexis" | "openrouter";
export interface NoesisBrief { id: string; url: string; role: string; platform: string; version: string; reachable: boolean | null; gateway_key: boolean }
export interface NoesisAi {
  paused: boolean; route: NoesisRoute;
  aonexis: { base_url: string; model: string; key_set: boolean };
  openrouter: { model: string; key_set: boolean };
  tasks: { id: string; label: string; description: string; enabled: boolean; parent: string; blocked: boolean }[];
  today?: { openrouter: number; openrouter_limit: number; aonexis: number; failed: number };
}
export interface NoesisMainView { mode: string; main: NoesisBrief | null; links: NoesisBrief[]; two_primaries: boolean; ai: NoesisAi | null; error: string; warnings?: { id: string; error: string }[] }
export type NoesisAiPatch = Partial<{ paused: boolean; route: NoesisRoute; tasks: Record<string, boolean>; aonexis_model: string; openrouter_model: string }>;

const MAIN = [NEWS, "hub-ai"] as const;
export const useNoesisMain = () => useQuery({ queryKey: MAIN, queryFn: () => api<NoesisMainView>("/news/hub/ai"), staleTime: 10_000 });
export function useSaveNoesisAi() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: NoesisAiPatch) => api<NoesisMainView>("/news/hub/ai", { method: "PUT", json: patch }),
    onMutate: (patch) => {
      const before = qc.getQueryData<NoesisMainView>(MAIN);
      if (before?.ai) qc.setQueryData<NoesisMainView>(MAIN, { ...before, ai: { ...before.ai, paused: patch.paused ?? before.ai.paused, route: patch.route ?? before.ai.route,
        tasks: before.ai.tasks.map((t) => ({ ...t, enabled: patch.tasks?.[t.id] ?? t.enabled })) } });
      return { before };
    },
    onError: (_e, _p, ctx) => { if (ctx?.before) qc.setQueryData(MAIN, ctx.before); },
    onSuccess: (view) => qc.setQueryData(MAIN, view),
  });
}
export function useSetNoesisMain() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (linkId: string) => api<NoesisMainView>("/news/hub/main", { method: "PUT", json: { link_id: linkId } }),
    onSuccess: (view) => { qc.setQueryData(MAIN, view); void qc.invalidateQueries({ queryKey: [NEWS, "settings"] }); },
  });
}
