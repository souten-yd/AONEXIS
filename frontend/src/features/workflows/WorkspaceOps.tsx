/** 作業場へ渡す「本番の道具（ops_*）」の段階の切り替え（管理者だけ。既定は付けない）。
 *  付けない / 読むだけ（状態・ログ・履歴など） / 読む + 操作（再起動・更新・戻しなど）。
 *  強制は backend（中継・agent_mcp）が行う。箱の中の AI は変えられない。見た目の仕上げは Claude が後で行う。 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMachine } from "../../api/machine";
import { useAuth, useToasts } from "../../stores";

export type OpsLevel = "none" | "read" | "write";
const OPTIONS: { id: OpsLevel; label: string }[] = [
  { id: "none", label: "付けない" },
  { id: "read", label: "読むだけ（状態・ログ・履歴）" },
  { id: "write", label: "読む + 操作（再起動・更新・戻し）" },
];

export function WorkspaceOps({ name, level, hasTools }: { name: string; level: OpsLevel; hasTools: boolean }) {
  const { api, here } = useMachine();
  const can = useAuth((s) => s.can);
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const save = useMutation({
    mutationFn: (next: OpsLevel) => api(`/opencode/workspaces/${encodeURIComponent(name)}/ops`, { method: "PUT", json: { level: next } }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["opencode-workspaces"] }); show("本番の道具の段階を保存しました（次に箱を使うときから）"); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  if (!here || !can("settings.manage") || !hasTools) return null;
  return (
    <label data-testid="workspace-ops" className="flex min-h-11 min-w-0 flex-wrap items-center gap-2">
      <span className="shrink-0">本番の道具</span>
      <select value={level} disabled={save.isPending} onChange={(e) => save.mutate(e.target.value as OpsLevel)}
        className="min-h-9 min-w-0 flex-1 rounded-lg border border-zinc-300 bg-transparent px-2 dark:border-zinc-700">
        {OPTIONS.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
      </select>
    </label>
  );
}
