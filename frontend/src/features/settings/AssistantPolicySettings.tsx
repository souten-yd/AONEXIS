/** Settings →「機能ごとの AI」の「チャットと記憶」（名前・会話の自動圧縮）と「調査」（Deep Research の上限・モデルごとに入れる量）。
 *
 * 2026-11-29 利用者「Models と Settings の全項目の重複や見やすさを確認して…大きく改修して」。
 * これらは Models の「LLM 共通設定」にあったが、モデルの動かし方（ランタイム・GPU）ではなく AI アシスタントの
 * 振る舞いなので、記憶と同じカテゴリへ移した。保存先（runtime-policy）は変えていない。Models の共通設定からは
 * ここへ案内する。普段は名前と圧縮のオン／オフだけ。数値と表はエキスパートで開く。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useAuth, useToasts } from "../../stores";
import { Skeleton } from "../../components/ui";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { PresetOrCustom } from "../models/formControls";
import {
  DEFAULT_COMPACTION, RUNTIME_LABEL, compactionThreshold,
  type CompactionPolicy, type RuntimeEnvironment, type RuntimePolicy,
} from "../models/runtimePolicy";
import { ExpertBadge, SettingRow, SettingRows, SettingsCard, SwitchRow, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

type Draft = Pick<RuntimePolicy, "assistant_name" | "compaction" | "deep_research">;

function pick(policy: RuntimePolicy): Draft {
  return { assistant_name: policy.assistant_name, compaction: policy.compaction ?? DEFAULT_COMPACTION, deep_research: policy.deep_research };
}

/** part: 「チャットと記憶」には名前と圧縮、「調査」には Deep Research の上限とモデルごとの量を出す（2026-12-04 に面を分けた。
 *  保存先は同じ runtime-policy。それぞれの面は自分の項目だけを送る）。 */
export function AssistantPolicySettings({ part }: { part: "chat" | "research" }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const canEdit = useAuth((s) => s.can)("workflows.edit");
  const { data: env, isError } = useQuery({ queryKey: ["runtime-environment"], queryFn: () => api<RuntimeEnvironment>("/models/runtime-environment") });
  const [draft, setDraft] = useState<Draft | null>(null);
  const save = useMutation({
    mutationFn: (patch: Partial<Draft>) => api<RuntimeEnvironment>("/models/runtime-policy", { method: "PUT", json: patch }),
    onSuccess: (next) => {
      qc.setQueryData(["runtime-environment"], next);
      qc.invalidateQueries({ queryKey: ["llm-endpoints"] });
      setDraft(null);
      show(part === "chat" ? "チャットの設定を保存しました" : "調査の設定を保存しました");
    },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  if (isError) return <p className="text-sm text-zinc-500">{part === "chat" ? "チャット" : "調査"}の設定を読み込めませんでした。</p>;
  if (!env) return <Skeleton className="h-40 rounded-2xl" />;
  const saved = pick(env.policy);
  const value = draft ?? saved;
  const set = (patch: Partial<Draft>) => setDraft({ ...value, ...patch });
  const c = value.compaction;
  const setC = (patch: Partial<CompactionPolicy>) => set({ compaction: { ...c, ...patch } });
  const dr = value.deep_research;
  const setDr = (patch: Partial<Draft["deep_research"]>) => set({ deep_research: { ...dr, ...patch } });
  const auto = dr.auto_from_context ?? true;
  const changed: Partial<Draft> = {};
  if (value.assistant_name !== saved.assistant_name) changed.assistant_name = value.assistant_name;
  if (JSON.stringify(value.compaction) !== JSON.stringify(saved.compaction)) changed.compaction = value.compaction;
  if (JSON.stringify(value.deep_research) !== JSON.stringify(saved.deep_research)) changed.deep_research = value.deep_research;
  const modified = Object.keys(changed).length > 0;
  const windows = env.compaction_windows ?? [];
  const budgets = env.context_budgets ?? [];
  const compactionSummary = !c.enabled ? "切（あふれるまで全文を送ります）"
    : c.mode === "percent" ? `コンテキストの ${c.percent}% で圧縮`
    : `自動（コンテキストの長さに応じて 70〜85%${c.max_tokens ? `・上限 ${c.max_tokens.toLocaleString()} トークン` : ""}）`;

  return (
    <div className="space-y-6" data-assistant-policy={part}>
      {part === "chat" && <>
      <SettingsCard id="assistant-name-title" title="アシスタントの名前" description="会話の画面に出る AI アシスタントの呼び名です。">
        <input aria-label="アシスタントの名前" value={value.assistant_name} disabled={!canEdit} maxLength={40}
          onChange={(e) => set({ assistant_name: e.target.value })} className={`${settingsInputClass} max-w-sm`} />
      </SettingsCard>

      <SettingsCard id="assistant-compaction-title" title="会話の自動圧縮"
        description="会話が長くなったら、古いやり取りを要約して続けます。AI アシスタントと OpenCode の両方に効きます。">
        <SettingRows>
          <SwitchRow label="長くなったら自動で圧縮する" ariaLabel="会話を自動で圧縮する"
            hint={expert ? "切ると、あふれるまで全文を送り、あふれたときだけ OpenCode が畳みます" : `いまの設定: ${compactionSummary}`}
            checked={c.enabled} disabled={!canEdit} onChange={(enabled) => setC({ enabled })} />
          {expert && c.enabled && <>
            <SettingRow label="圧縮を始める大きさ" htmlFor="compaction-mode">
              <select id="compaction-mode" value={c.mode} disabled={!canEdit}
                onChange={(e) => setC({ mode: e.target.value as CompactionPolicy["mode"] })} className={settingsSelectClass}>
                <option value="auto">自動（コンテキストの長さに応じて・推奨）</option>
                <option value="percent">コンテキストに対する割合</option>
              </select>
            </SettingRow>
            {c.mode === "percent" ? (
              <SettingRow label="割合">
                <div className="w-48 max-w-full"><PresetOrCustom ariaLabel="圧縮を始める割合" value={c.percent} disabled={!canEdit}
                  presets={[60, 70, 75, 80, 85, 90].map((v) => ({ v, label: `${v}%` }))} placeholder="80"
                  onChange={(v) => setC({ percent: Math.max(40, Math.min(95, Number(v ?? 80))) })} /></div>
              </SettingRow>
            ) : (
              <SettingRow label="上限（トークン）" hint="窓が広くても、ここを超えたら畳みます（読み直しが遅くなり、精度も落ちるため）。自動の割合は 〜32K が 70%、〜128K が 75%、〜256K が 80%、それより広い窓は 85% です。">
                <div className="w-48 max-w-full"><PresetOrCustom ariaLabel="圧縮の上限" value={c.max_tokens} disabled={!canEdit}
                  presets={[65536, 131072, 262144, 524288, 0].map((v) => ({ v, label: v ? v.toLocaleString() : "上限なし" }))} placeholder="262144"
                  onChange={(v) => setC({ max_tokens: Math.max(0, Number(v ?? 262144)) })} /></div>
              </SettingRow>
            )}
          </>}
        </SettingRows>
        {expert && c.enabled && windows.length > 0 && (
          <ul className="mt-3 space-y-1 rounded-xl bg-zinc-50 p-3 text-xs text-zinc-600 dark:bg-zinc-800/50 dark:text-zinc-300" aria-label="モデルごとの圧縮を始める大きさ">
            {windows.map((w) => {
              const at = compactionThreshold(w.window, c);
              return (
                <li key={w.alias} className="flex flex-wrap justify-between gap-x-3">
                  <span className="min-w-0 break-all">{w.name || w.alias}<span className="ml-1 text-zinc-400">{RUNTIME_LABEL[w.runtime] ?? w.runtime}</span></span>
                  <span className="num">{at ? `${at.toLocaleString()} / ${w.window.toLocaleString()}（${Math.round((100 * at) / w.window)}%）` : "—"}</span>
                </li>
              );
            })}
          </ul>
        )}
      </SettingsCard>
      </>}

      {part === "research" && (
        <SettingsCard id="assistant-research-title" title="Deep Research の上限" testId="research-caps"
          description="根拠の量・レポートの長さ・かけてよい時間です。Deep Research 用のコンテキストの長さは、Models の各モデルの個別設定で決めます。モデルごとに選んだ「思考の深さ」は使わず、思考は切るか最短にします（思考が長いと、報告の章が欠けるため）。">
          <SettingRows>
            <SwitchRow label="量と長さをモデルに合わせて自動で決める（おすすめ）" ariaLabel="Deep Research の量を自動で決める"
              hint="使うモデルのコンテキストの長さから決めます。入にすると、根拠の文字数とレポートの長さの上限（エキスパート）は使いません"
              checked={auto} disabled={!canEdit} onChange={(v) => setDr({ auto_from_context: v })} />
            {expert && <SettingRow label="根拠の文字数の上限">
              <div className="w-48 max-w-full"><PresetOrCustom ariaLabel="根拠の文字数の上限" value={dr.evidence_context_chars} disabled={!canEdit || auto}
                presets={[30000, 60000, 90000, 150000, 300000].map((v) => ({ v, label: v.toLocaleString() }))} placeholder="90000"
                onChange={(v) => setDr({ evidence_context_chars: Number(v ?? 90000) })} /></div>
            </SettingRow>}
            {expert && <SettingRow label="レポートの長さの上限（トークン）">
              <div className="w-48 max-w-full"><PresetOrCustom ariaLabel="レポートの長さの上限" value={dr.max_report_tokens} disabled={!canEdit || auto}
                presets={[8192, 16384, 24576, 32768, 65536, 131072, 262144].map((v) => ({ v, label: v.toLocaleString() }))} placeholder="32768"
                onChange={(v) => setDr({ max_report_tokens: Number(v ?? 32768) })} /></div>
            </SettingRow>}
            <SettingRow label="制限時間">
              <div className="w-48 max-w-full"><PresetOrCustom ariaLabel="Deep Research の制限時間" value={dr.timeout_seconds} disabled={!canEdit}
                presets={[300, 600, 1200, 1800, 3600].map((v) => ({ v, label: `${v / 60} 分` }))} placeholder="1800"
                onChange={(v) => setDr({ timeout_seconds: Number(v ?? 1800) })} /></div>
            </SettingRow>
          </SettingRows>
        </SettingsCard>
      )}

      {part === "research" && expert && budgets.length > 0 && (
        <SettingsCard id="assistant-budgets-title" title="モデルごとに入れる量" badge={<ExpertBadge />}
          description="使うモデルのコンテキストの長さから、各機能が AI に渡す量を自動で決めています（見るだけ）。窓が広いほど多く入れますが、根拠の本文は約 39 万文字で止めます（長い入力ほど精度が落ちるため）。">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[34rem] text-left text-xs tabular-nums" aria-label="モデルごとの量">
              <thead className="text-zinc-500">
                <tr><th className="py-1 pr-2 font-medium">モデル</th><th className="pr-2 font-medium">窓</th>
                  <th className="pr-2 font-medium">Deep Research 根拠 / レポート</th><th className="pr-2 font-medium">調査の検索</th>
                  <th className="pr-2 font-medium">資料の検索</th><th className="font-medium">OpenCode への引き継ぎ</th></tr>
              </thead>
              <tbody>
                {budgets.map((b) => (
                  <tr key={b.alias} className="border-t border-zinc-100 dark:border-zinc-800">
                    <td className="py-1.5 pr-2">{b.name}</td>
                    <td className="pr-2">{(b.window / 1024).toLocaleString()}K</td>
                    <td className="pr-2">{Math.round(b.research_evidence_chars / 1000).toLocaleString()}千字 / {Math.round(b.research_report_tokens / 1024)}K・出典 {b.research_max_sources}</td>
                    <td className="pr-2">{b.investigate_calls} 回・{b.search_pages} 件</td>
                    <td className="pr-2">{b.rag_top_k} 件・{Math.round(b.rag_chars / 1000)}千字</td>
                    <td>{Math.round(b.handoff_chars / 1000)}千字</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </SettingsCard>
      )}

      <ExpertHint items={part === "chat" ? ["圧縮を始める大きさ"] : ["根拠の文字数とレポートの長さの上限", "モデルごとに入れる量"]} />
      {!canEdit && <p className={settingsHintClass}>この設定を変えるには、ワークフローを編集できる権限が要ります。</p>}

      {modified && (
        <div className="sticky bottom-0 z-10 flex flex-wrap items-center gap-2 rounded-2xl border border-zinc-200 bg-white/95 px-3 pt-3 shadow-lg backdrop-blur pb-[max(0.75rem,env(safe-area-inset-bottom))] dark:border-zinc-700 dark:bg-zinc-900/95">
          <p className="min-w-0 flex-1 basis-full text-xs text-amber-700 dark:text-amber-300 sm:basis-auto">保存していない変更があります。</p>
          <button type="button" onClick={() => setDraft(null)} disabled={save.isPending}
            className="min-h-11 flex-1 rounded-xl border border-zinc-300 px-4 text-sm font-medium hover:bg-zinc-50 disabled:opacity-40 dark:border-zinc-700 dark:hover:bg-zinc-800 sm:flex-none">元に戻す</button>
          <button type="button" onClick={() => save.mutate(changed)} disabled={save.isPending || (part === "chat" && !value.assistant_name.trim())}
            className="min-h-11 flex-1 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40 sm:flex-none">
            {save.isPending ? "保存中…" : "保存"}
          </button>
        </div>
      )}
    </div>
  );
}
