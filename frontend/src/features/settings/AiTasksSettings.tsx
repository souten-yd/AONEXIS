import { useAiTasks, useSaveAiTasks, type AiTasksPatch, type AiUsage } from "../../api/aiTasks";
import { useLlmOptions, useNewsSettings } from "../../api/news";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useAuth, useToasts } from "../../stores";
import { ModelNote, ModelSelect } from "../news/ModelSelect";
import { NoesisMainCard } from "../news/NoesisMainCard";
import { RelatedLinks, SettingsCard, SwitchRow, settingsHintClass } from "./primitives";

/** AI › AI を使う作業。AONEXIS の AI を使う作業の入切を 1 枚で変える（2026-12-23 利用者）。
 *  上から: 自動の作業をまとめて止める → 用途ごとの入切（ニュースと翻訳は、その下の自動の作業も）→ メインの Noesis。押したらその場で保存する。 */
export function AiTasksSettings() {
  const q = useAiTasks();
  const save = useSaveAiTasks();
  const options = useLlmOptions().data;
  const cpu = useNewsSettings().data?.cpu_llm;
  const expert = useExpert();
  const toast = useToasts((s) => s.show);
  const canEdit = useAuth((s) => s.can)("settings.manage");
  if (!q.data) return q.isError ? <p role="alert" className="text-sm">読み込めませんでした。<button type="button" className="min-h-11 px-2 underline" onClick={() => void q.refetch()}>もう一度試す</button></p> : <p role="status" className={settingsHintClass}>読み込んでいます…</p>;
  const { paused, usages } = q.data;
  const busy = !canEdit || save.isPending;
  const put = (patch: AiTasksPatch) => save.mutate(patch, { onError: (e) => toast(e instanceof Error ? e.message : "保存できませんでした", "error") });
  const shown = usages.filter((u) => expert || !u.expert || !u.enabled);      // 切にした物は、エキスパートの切でも隠さない
  const row = (u: AiUsage) => (
    <li key={u.id} className="py-3 first:pt-0 last:pb-0" data-testid={`ai-usage-${u.id}`}>
      <SwitchRow label={<span className="font-medium">{u.label}</span>} hint={u.enabled ? u.description : "切にしています。使おうとすると、理由を出して断ります"} ariaLabel={u.label} checked={u.enabled} disabled={busy} onChange={(on) => put({ usages: { [u.id]: on } })} data-testid={`ai-usage-switch-${u.id}`} />
      {u.tasks.length > 0 && u.enabled && (
        <ul className={`mt-1 space-y-1 border-l-2 border-zinc-200 pl-3 dark:border-zinc-700 ${paused ? "opacity-60" : ""}`}>
          {u.tasks.map((t, i) => {
            const same = u.tasks.slice(0, i).some((x) => x.model_key && x.model_key === t.model_key && x.enabled);      // 日刊と週刊はモデルが共通。欄は 1 つだけ
            return (
              <li key={t.id} className="py-1">
                <SwitchRow label={t.label} hint={t.description} ariaLabel={t.label} checked={t.enabled} disabled={busy} onChange={(on) => put({ tasks: { [t.id]: on } })} data-testid={`ai-task-${t.id}`} />
                {t.enabled && t.model_key && !same && <div className="space-y-1.5 pb-2 sm:max-w-md">
                  <ModelSelect name={`${t.label}のモデル`} testId={`ai-model-${t.id}`} value={t.model} options={options} disabled={busy} cpu={t.id === "news_prep" && cpu ? { id: cpu.id, label: cpu.label } : undefined} onChange={(v) => put({ models: { [t.model_key]: v } })} />
                  <ModelNote model={t.model} options={options} cpu={cpu} />
                </div>}
              </li>
            );
          })}
        </ul>
      )}
    </li>
  );
  return (
    <div className="space-y-4" data-testid="ai-tasks">
      <SettingsCard title="自動で動く作業">
        <SwitchRow label={paused ? "まとめて止めています" : "動かしています"} hint="切にすると、予定や取得のあとに自動で動く作業（ニュース・翻訳）と、Noesis が AONEXIS の AI を使うことを止めます。会話など、あなたが頼んだことは止まりません。個別の入・切は覚えています。"
          ariaLabel="自動で動く作業" checked={!paused} disabled={busy} onChange={(on) => put({ paused: !on })} data-testid="ai-auto-power" />
      </SettingsCard>
      <SettingsCard title="作業ごとの入・切" description="切にした作業は、この PC の AI も OpenRouter などの外の AI も使いません。">
        <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">{shown.map(row)}</ul>
        {!expert && <div className="mt-3"><ExpertHint items={["ワークフローなど、ふだん変えない作業"]} /></div>}
      </SettingsCard>
      <NoesisMainCard />
      <RelatedLinks items={[
        { label: "作業ごとに、どの機械で動かすか", where: "計算の場所", to: "/settings/placement" },
        { label: "OpenRouter のモデルを選ぶ・足す", where: "計算の場所", to: "/settings/cloud" },
        { label: "外の AI へ送ってよい機能・費用の上限", where: "守りと費用", to: "/settings/guard" },
      ]} />
    </div>
  );
}
