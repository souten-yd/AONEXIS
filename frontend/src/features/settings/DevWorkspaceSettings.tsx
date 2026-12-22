/** 設定 → 機能ごとの AI → 開発（OpenCode）。役割とモデルはまとめて保存し、スイッチは変更した項目だけを送る。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import { useAuth, useToasts } from "../../stores";
import { Toggle, primaryButton } from "../models/formControls";
import { RolesPanel } from "../opencode/RolesPanel";
import { useOpenCodeWorkflow, workflowQueryKey } from "../opencode/FeatureSetup";
import { WorkflowExtensions, type Workflow } from "../opencode/WorkflowExtensions";
import { TARGETS } from "../workflows/workspaceTargets";
import { formatBytes } from "../../lib/format";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { ConfirmDialog } from "../../components/ui";

interface OpenCodeStatus { settings: { base_url: string; model: string; project_path: string; runtime: string; workspace_min_free_gib?: number } }
type PermissionMode = "auto" | "ask";

const card = "rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5";
const sub = "mt-4 border-t border-zinc-100 pt-4 dark:border-zinc-800";

export function DevWorkspaceSettings() {
  const can = useAuth((s) => s.can);
  const expert = useExpert();
  const editable = can("settings.manage");
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const workflow = useOpenCodeWorkflow(true);
  const [draft, setDraft] = useState<Workflow | null>(null);
  const [rolesProblem, setRolesProblem] = useState<string | null>(null);
  const status = useQuery({ queryKey: ["opencode-status", "v2"], queryFn: () => api<OpenCodeStatus>("/opencode/status?runtime=v2"), staleTime: 30_000 });
  const mode = useQuery({ queryKey: ["opencode-permission-mode"], queryFn: () => api<{ mode: PermissionMode }>("/chat/opencode/permission-mode") });

  const saveWorkflow = useMutation({
    mutationFn: (patch: Partial<Workflow>) => api<Workflow>("/opencode/workflow", { method: "PUT", json: patch }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: workflowQueryKey });
      show("保存しました。次に開く作業から効きます");
    },
    onError: (error) => show(error instanceof Error ? error.message : "保存できませんでした", "error"),
  });
  const saveMode = useMutation({
    mutationFn: (next: PermissionMode) => api("/chat/opencode/permission-mode", { method: "PUT", json: { mode: next } }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["opencode-permission-mode"] }); show("保存しました。次の操作から効きます"); },
    onError: (error) => show(error instanceof Error ? error.message : "保存できませんでした", "error"),
  });
  // 接続先と空きの下限は同じ PUT で保存する。モデル・作業場所は読み込んだ値を保つ。
  const saved = status.data?.settings.workspace_min_free_gib ?? 15;
  const [diskDraft, setMinFree] = useState<string | null>(null);
  const minFree = diskDraft ?? String(saved);
  const minFreeNumber = Number(minFree);
  const minFreeValid = minFree.trim() !== "" && Number.isFinite(minFreeNumber) && minFreeNumber >= 0 && minFreeNumber <= 4096;
  const [endpoint, setEndpoint] = useState<string | null>(null);
  const baseUrl = endpoint ?? status.data?.settings.base_url ?? "";
  const saveSettings = useMutation({
    mutationFn: () => {
      const s = status.data!.settings;
      return api("/opencode/settings", { method: "PUT", json: { base_url: baseUrl.trim(), model: s.model, project_path: s.project_path, runtime: s.runtime, workspace_min_free_gib: minFreeNumber } });
    },
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ["opencode-status"] });
      setEndpoint(null);
      setMinFree(null);
      show("接続先とディスクの下限を保存しました");
    },
    onError: (error) => show(error instanceof Error ? error.message : "保存できませんでした", "error"),
  });

  // 画面の記録（撮影・操作テストの動画）の容量。容量を取るので、開発の後に消せる
  const media = useQuery({ queryKey: ["workspaces-media"], queryFn: () => api<{ count: number; total_size: number; workspaces: { name: string; count: number; total_size: number }[] }>("/opencode/workspaces-media"), staleTime: 15_000 });
  const [confirmMedia, setConfirmMedia] = useState(false);
  const clearMedia = useMutation({
    mutationFn: () => api<{ count: number; size: number }>("/opencode/workspaces-media", { method: "DELETE" }),
    onSuccess: (done) => {
      setConfirmMedia(false);
      void qc.invalidateQueries({ queryKey: ["workspaces-media"] });
      void qc.invalidateQueries({ queryKey: ["workspace-media"] });
      show(`${done.count} 件（${formatBytes(done.size)}）を消しました`);
    },
    onError: (error) => show(error instanceof Error ? error.message : "消せませんでした", "error"),
  });
  const w = workflow.data;
  const canEditWorkflow = editable && !saveWorkflow.isPending;
  function saveModels() {
    if (!draft) return;
    const { roles, child_mode, child_model, child_candidates, child_unavailable } = draft;
    saveWorkflow.mutate({ roles, child_mode, child_model, child_candidates, child_unavailable }, {
      onSuccess: () => setDraft(null),
    });
  }

  return (
    <>
      {!editable && <p className="text-xs text-amber-700 dark:text-amber-300">変更には管理者権限が必要です。</p>}
      {workflow.isPending && <p className="text-xs text-zinc-500">OpenCode の設定を読み込み中…</p>}
      {workflow.isError && <p className="text-xs text-zinc-500">OpenCode の設定を読めませんでした。OpenCode が導入済みか確かめてください。</p>}
      {w && <>
        <nav aria-label="OpenCode の設定" className="flex flex-wrap gap-x-4 text-xs text-accent-700 dark:text-accent-300">
          {[["dev-roles", "役割とモデル"], ["dev-workflow", "ワークフロー"], ["dev-workspace", "作業場"]].map(([id, label]) => (
            <button key={id} type="button" className="min-h-11 underline underline-offset-4"
              onClick={() => document.getElementById(id)?.scrollIntoView({ block: "start" })}>{label}</button>
          ))}
        </nav>
        <section id="dev-roles" className="space-y-2">
          <RolesPanel value={draft ?? w} onChange={setDraft} editable={canEditWorkflow} onProblem={setRolesProblem} />
          {editable && <div className="flex flex-wrap justify-end gap-2">
            {draft && <button className="min-h-11 px-3 text-sm" disabled={!canEditWorkflow} onClick={() => setDraft(null)}>変更を取り消す</button>}
            <button className={primaryButton} disabled={!draft || !canEditWorkflow || Boolean(rolesProblem)} onClick={saveModels}>役割とモデルを保存</button>
          </div>}
        </section>
        <section id="dev-workflow">
          <WorkflowExtensions value={w} onChange={(patch) => saveWorkflow.mutate(patch)} editable={canEditWorkflow} />
        </section>
      </>}
      <section id="dev-workspace" className={card} data-dev-workspace-settings>
        <h3 className="mb-3 text-sm font-semibold">作業場（AI が開発する場所）</h3>
        <label className="block rounded-xl border border-zinc-200 px-3 py-2 text-xs dark:border-zinc-700">AI アシスタントの権限モード
          <span className="block text-[11px] text-zinc-500">自動: 編集・読む・テストは任せ、危ない操作だけ確認 / 毎回確認: シェルや編集もすべて確認</span>
          <select aria-label="権限モード" value={mode.data?.mode ?? "auto"} disabled={!editable || saveMode.isPending || !mode.data}
            onChange={(e) => saveMode.mutate(e.target.value as PermissionMode)}
            className="mt-1 min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-900">
            <option value="auto">自動（危ない操作だけ確認）</option>
            <option value="ask">毎回確認</option>
          </select>
        </label>

        <section id="dev-connection" className={sub}>
          <h3 className="text-sm font-semibold">接続先とディスクの下限</h3>
          {status.isError && <p className="mt-2 text-xs text-zinc-500">接続先とディスクの下限を読めませんでした。</p>}
          {expert || endpoint !== null ? <label className="mt-2 block text-xs">接続先（LLM endpoint）
            <input type="url" value={baseUrl} disabled={!editable || !status.data || saveSettings.isPending}
              onChange={(e) => setEndpoint(e.target.value)}
              className="mt-1 min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 font-mono text-sm dark:border-zinc-700 dark:bg-zinc-900" />
          </label> : <ExpertHint className="mt-2" items={["接続先（LLM endpoint）"]} />}
          <p className="mt-1 text-xs text-zinc-500">作業場は、ターンの終わりごとに自動で保存されます（常に有効）。ディスクの空きが下限を下回ると、新しい作業場を作らず、自動保存も飛ばします（会話に「保存できません」と出ます）。下限の 2 倍に満たないときは注意が出ます。</p>
          <label className="mt-2 block text-xs">空きの下限（GiB）
            <div className="mt-1 flex flex-wrap gap-2">
              <input aria-label="ディスクの空きの下限" type="number" inputMode="decimal" min={0} max={4096} value={minFree} disabled={!editable || !status.data || saveSettings.isPending}
                onChange={(e) => setMinFree(e.target.value)}
                className="min-h-11 w-32 rounded-xl border border-zinc-300 bg-white px-3 text-sm disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-900" />
              <button type="button" disabled={!editable || !status.data || !minFreeValid || !baseUrl.trim() || (minFreeNumber === saved && baseUrl.trim() === status.data.settings.base_url) || saveSettings.isPending} onClick={() => saveSettings.mutate()}
                className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white disabled:opacity-40">{saveSettings.isPending ? "保存中…" : "保存"}</button>
            </div>
          </label>
          {!minFreeValid && <p className="mt-1 text-xs text-red-600 dark:text-red-400">0〜4096 の数を入れてください。</p>}
        </section>

        <div className={sub} data-media-settings>
          <h3 className="text-sm font-semibold">画面の記録の容量</h3>
          <p className="mt-1 text-xs text-zinc-500">画面の撮影・動画（E2E など）は、作業場の中（<code>.controldeck/media</code>・<code>test-results</code>）に残り、容量を取ります。開発が終わったら消せます。</p>
          {media.data && (
            <>
              <p className="num mt-2 text-sm">合計 {media.data.count} 件・{formatBytes(media.data.total_size)}</p>
              {media.data.workspaces.length > 0 && (
                <ul className="mt-1 space-y-0.5 text-xs">
                  {media.data.workspaces.map((ws) => <li key={ws.name} className="flex gap-2"><span className="min-w-0 flex-1 truncate">{ws.name}</span><span className="num shrink-0 text-zinc-500">{ws.count} 件・{formatBytes(ws.total_size)}</span></li>)}
                </ul>
              )}
              <button type="button" disabled={media.data.count === 0 || clearMedia.isPending} onClick={() => setConfirmMedia(true)}
                className="mt-2 min-h-11 rounded-xl border border-red-300 px-4 text-sm font-medium text-red-700 disabled:opacity-40 dark:border-red-900 dark:text-red-300">
                すべての作業場の記録を消す
              </button>
            </>
          )}
          {media.isError && <p className="mt-2 text-xs text-zinc-500">画面の記録の容量を読めませんでした。</p>}
          {w && (
            <div className="mt-2">
              <Toggle label="取り込み（PR）・マージの後に記録を自動で消す" value={w.workspace_media_auto_delete ?? false} disabled={!editable || saveWorkflow.isPending}
                hint="既定は切です。オンにすると、取り込みかマージが終わった作業場の撮影・動画を消します"
                onChange={(v) => saveWorkflow.mutate({ workspace_media_auto_delete: v })} />
            </div>
          )}
          {confirmMedia && media.data && (
            <ConfirmDialog title="画面の記録を消す" message={`すべての作業場の画面の記録 ${media.data.count} 件（${formatBytes(media.data.total_size)}）を消します。元には戻せません。`}
              confirmLabel="すべて消す" busy={clearMedia.isPending} onConfirm={() => clearMedia.mutate()} onClose={() => setConfirmMedia(false)} />
          )}
        </div>

        <div className={sub}>
          <h3 className="text-sm font-semibold">開発対象・関門・取り込み先</h3>
          <p className="mt-1 text-xs text-zinc-500">作業場を作るとき AI アシスタントの「＋」→「開発対象」で選びます。次は作業場の決まりで、設定では変えません。</p>
          <ul className="mt-2 space-y-2">
            {TARGETS.map((t) => (
              <li key={t.id} className="rounded-xl border border-zinc-200 px-3 py-2 text-xs dark:border-zinc-700">
                <span className="font-medium">{t.label}</span>
                <span className="block text-zinc-500">{t.note}</span>
                <span className="block text-zinc-500">取り込み先: {t.id === "controldeck" ? "GitHub の PR（main への取り込み）。マージは人が行います" : "元のリポジトリへ、ブランチとして（PR は作りません）"}</span>
              </li>
            ))}
          </ul>
          <p className="mt-2 text-xs text-zinc-500">関門: 取り込む前に <code>./deck.sh dev-check</code> と同じ検査を作業場の中で流し、合格して、その後に変更が無いときだけ取り込めます。main が進んでいれば取り込みの前に main を取り込み、ぶつかれば止まります。</p>
        </div>
      </section>
    </>
  );
}
