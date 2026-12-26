/** 作業（用途）1 つ分の行: 入・切、その下の自動の作業とモデル、動かす機械。
 *  「AI の使い方 › 入り切り」の一覧と、会話・調査・資料・開発・AI チームの面の頭で、同じ行を使う（2026-12-26）。押したらその場で保存する。 */
import { Link } from "react-router-dom";
import { useAiTasks, useSaveAiTasks, type AiTasksPatch, type AiUsage } from "../../api/aiTasks";
import { useLlmOptions, useNewsSettings } from "../../api/news";
import { useExpert } from "../../components/ExpertSwitch";
import { useAuth, useToasts } from "../../stores";
import { ModelNote, ModelSelect } from "../news/ModelSelect";
import { PlacementControl, usePlacement } from "./UsagePlacementSettings";
import { SettingsCard, SwitchRow, settingsHintClass } from "./primitives";

function useUsageEditor() {
  const save = useSaveAiTasks();
  const toast = useToasts((s) => s.show);
  const canEdit = useAuth((s) => s.can)("settings.manage");
  const put = (patch: AiTasksPatch) => save.mutate(patch, { onError: (e) => toast(e instanceof Error ? e.message : "保存できませんでした", "error") });
  return { put, busy: !canEdit || save.isPending };
}

/** 自動の作業 1 つの入・切（日刊・週刊は「自動の予定」にも同じ部品を出す）。 */
export function AiTaskSwitch({ taskId, label }: { taskId: string; label?: string }) {
  const q = useAiTasks();
  const { put, busy } = useUsageEditor();
  const t = q.data?.usages.flatMap((u) => u.tasks).find((x) => x.id === taskId);
  if (!t) return null;
  return <SwitchRow label={label ?? t.label} hint={t.description} ariaLabel={label ?? t.label} checked={t.enabled} disabled={busy} onChange={(on) => put({ tasks: { [t.id]: on } })} data-testid={`ai-task-${t.id}`} />;
}

export function UsageItem({ usage: u, paused }: { usage: AiUsage; paused: boolean }) {
  const { put, busy } = useUsageEditor();
  const options = useLlmOptions().data;
  const cpu = useNewsSettings().data?.cpu_llm;
  const expert = useExpert();
  const canEdit = useAuth((s) => s.can)("settings.manage");
  const placement = usePlacement(canEdit).data;
  const own = placement?.usages.find((p) => p.id === u.id);
  // Add-on ごとの指定は「Add-on（全部）」の下に並べる（機械の指定だけがある）。
  const children = u.id === "addon" ? (placement?.usages.filter((p) => p.parent === "addon") ?? []) : [];
  return (
    <li className="py-3 first:pt-0 last:pb-0" data-testid={`ai-usage-${u.id}`}>
      <SwitchRow label={<span className="font-medium">{u.label}</span>} hint={u.enabled ? u.description : "切にしています。使おうとすると、理由を出して断ります"} ariaLabel={u.label} checked={u.enabled} disabled={busy} onChange={(on) => put({ usages: { [u.id]: on } })} data-testid={`ai-usage-switch-${u.id}`} />
      <div className="border-l-2 border-zinc-200 pl-3 dark:border-zinc-700">
        {u.tasks.length > 0 && u.enabled && (
          <ul className={`mt-1 space-y-1 ${paused ? "opacity-60" : ""}`}>
            {u.tasks.map((t, i) => {
              const same = u.tasks.slice(0, i).some((x) => x.model_key && x.model_key === t.model_key && x.enabled);      // 日刊と週刊はモデルが共通。欄は 1 つだけ
              return (
                <li key={t.id} className="py-1">
                  <AiTaskSwitch taskId={t.id} />
                  {t.enabled && t.model_key && !same && <div className="space-y-1.5 pb-2 sm:max-w-md">
                    <ModelSelect name={`${t.label}のモデル`} testId={`ai-model-${t.id}`} value={t.model} options={options} disabled={busy} cpu={t.id === "news_prep" && cpu ? { id: cpu.id, label: cpu.label } : undefined} onChange={(v) => put({ models: { [t.model_key]: v } })} />
                    <ModelNote model={t.model} options={options} cpu={cpu} />
                  </div>}
                </li>
              );
            })}
          </ul>
        )}
        {placement && own && (u.enabled || own.placement.mode !== "auto") && <PlacementControl usage={own} data={placement} />}
        {placement && children.filter((c) => expert || !c.expert || c.placement.mode !== "auto").map((c) => (
          <div key={c.id} className="mt-3"><p className="text-sm">{c.label}</p><PlacementControl usage={c} data={placement} /></div>
        ))}
      </div>
    </li>
  );
}

/** 面の頭に出す、その用事の作業の行。入り切りと同じ行。設定の管理権限が無い人には出さない（入り切りの面と同じ）。 */
export function UsageRows({ ids }: { ids: string[] }) {
  const manage = useAuth((s) => s.can)("settings.manage");
  return manage ? <UsageRowsCard ids={ids} /> : null;
}

function UsageRowsCard({ ids }: { ids: string[] }) {
  const q = useAiTasks();
  if (!q.data) return null;
  const rows = q.data.usages.filter((u) => ids.includes(u.id));
  if (rows.length === 0) return null;
  return (
    <SettingsCard title="この作業の AI" testId="usage-rows">
      <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">{rows.map((u) => <UsageItem key={u.id} usage={u} paused={q.data!.paused} />)}</ul>
      <p className={`mt-3 ${settingsHintClass}`}><Link to="/settings/aitasks" className="font-semibold underline">全部の作業を見る</Link></p>
    </SettingsCard>
  );
}
