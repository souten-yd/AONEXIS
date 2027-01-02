/** 設定の「AI › 守りと費用」（2026-12-04）。
 *
 * 守りの設定は 3 つの画面（Models › Frontier の外部への送信と月の上限・RunPod の 1 日の上限・Knowledge の判定シート）に
 * 分かれていて、「いま何が外へ出るか・いくらまで使うか」を 1 か所で見られなかった。ここは 1 枚で見渡す面。
 * 値は見るだけ（変える場所は 1 つのまま）で、押すと変える場所が開く。要対応（上限なし・上限に達した・止まった）は印で出す。
 * 守る資料の扱いは判定シート（backend/app/knowledge/policy_sheet.py）が決め、切り替えは置かない。 */
import { moodSentence } from "../machines/mood";
import { useQuery } from "@tanstack/react-query";
import { CLOUD_QUERY_KEY, cloudCost, getCloudState, type CloudDataPolicy, type CloudState } from "../../api/cloudModels";
import { fetchNodes, nodesKey, type InferenceNodesState } from "../../api/inferenceNodes";
import { fetchRunpod, runpodKey, type RunpodSettings } from "../../api/runpod";
import { AccessCategories } from "./AccessCategories";
import { AttentionMark, GuideRow, SettingRows, SettingsCard, settingsHintClass } from "./primitives";
import type { Can, FaceId } from "./registry";

const usd = (n: number) => `${n.toFixed(2)} ドル`;
const DATA_POLICY: Record<CloudDataPolicy, string> = {
  zdr: "保存しない提供元だけ", deny: "学習に使う提供元へは送らない", allow: "制限しない",
};

function useGuardData(enabled: boolean) {
  const cloud = useQuery({ queryKey: CLOUD_QUERY_KEY, queryFn: getCloudState, enabled, staleTime: 15_000 });
  const runpod = useQuery({ queryKey: runpodKey, queryFn: fetchRunpod, enabled, staleTime: 15_000 });
  const nodes = useQuery({ queryKey: nodesKey, queryFn: fetchNodes, enabled, staleTime: 15_000 });
  return { cloud: cloud.data, runpod: runpod.data, nodes: nodes.data };
}

/** 面ごとの要対応（理由の文）。左の一覧と面の切り替えに印を出すのに使う。設定を管理できる人だけが読む。 */
export function attentionOf(cloud?: CloudState, runpod?: RunpodSettings, nodes?: InferenceNodesState): Partial<Record<FaceId, string[]>> {
  const out: Partial<Record<FaceId, string[]>> = {};
  const add = (face: FaceId, reason: string) => { (out[face] ??= []).push(reason); };
  const sending = cloud ? Object.values(cloud.egress).some(Boolean) : false;
  for (const p of cloud?.providers ?? []) {
    if (!p.enabled || !p.configured) continue;
    if (p.monthly_budget_usd > 0 && p.spent_this_month_usd >= p.monthly_budget_usd) {
      add("cloud", `${p.name} が月の上限に達しました`); add("guard", `${p.name} が月の上限に達しました`);
    } else if (p.monthly_budget_usd <= 0 && sending) add("guard", `${p.name} に月の上限がありません`);
  }
  if (runpod?.key_set) {
    if (runpod.blocked) { add("runpod", runpod.block_reason || "RunPod は止まっています"); add("guard", runpod.block_reason || "RunPod は止まっています"); }
    else if (!runpod.daily_limit_usd) { add("runpod", "RunPod に 1 日の上限がありません"); add("guard", "RunPod に 1 日の上限がありません"); }
  }
  for (const n of nodes?.nodes ?? []) {
    if (n.enabled && !n.provider && !n.on_demand && n.status === "down") add("nodes", moodSentence(n.name, n.rest || "silent", { short: true }));
  }
  return out;
}

export function useSettingsAttention(can: Can): Partial<Record<FaceId, string[]>> {
  const { cloud, runpod, nodes } = useGuardData(can("settings.manage"));
  return attentionOf(cloud, runpod, nodes);
}

export function GuardSettings() {
  const { cloud, runpod, nodes } = useGuardData(true);
  const attention = attentionOf(cloud, runpod, nodes).guard ?? [];
  const callers = cloud ? Object.keys(cloud.egress) : [];
  const sending = callers.filter((c) => cloud!.egress[c]);
  const active = (cloud?.providers ?? []).filter((p) => p.enabled && p.configured);
  const trusted = (nodes?.nodes ?? []).filter((n) => n.effective_trust === "home_lan");
  const others = (nodes?.nodes ?? []).filter((n) => n.effective_trust === "external");
  return <>
    {attention.length > 0 && (
      <div role="status" data-testid="guard-attention" className="rounded-2xl border border-amber-300 bg-amber-50/70 p-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/20 dark:text-amber-200">
        <p className="flex items-center gap-2 font-medium"><AttentionMark />確かめてください</p>
        <ul className="mt-1 list-disc pl-5 text-xs leading-relaxed">{attention.map((a) => <li key={a}>{a}</li>)}</ul>
      </div>
    )}

    <SettingsCard title="外の AI へ送ってよい機能" testId="guard-egress"
      description="クラウドの AI へ送ってよいのは、ここで「送る」になっている機能だけです。既定はすべて「送らない」。特許の AI 支援と、手元だけで動くアドオンは、設定に関係なく送りません。">
      <p className="text-sm" data-guard-egress-summary>
        {!cloud ? "読み込み中…" : active.length === 0 ? "クラウドの AI は使っていません。外へは何も送りません。"
          : sending.length === 0 ? "クラウドの AI は使う設定ですが、送ってよい機能がありません。外へは何も送りません。"
          : `${sending.length} 個の機能が、クラウドの AI へ送れます。`}
      </p>
      {cloud && (
        <ul className="mt-2 divide-y divide-zinc-100 dark:divide-zinc-800" aria-label="機能ごとの送信">
          {callers.map((c) => (
            <li key={c} className="flex items-center justify-between gap-3 py-2 text-sm" data-guard-caller={c}>
              <span className="min-w-0">{cloud.caller_labels[c] ?? c}</span>
              <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] ${cloud.egress[c]
                ? "bg-amber-500/15 font-medium text-amber-700 dark:text-amber-300" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"}`}>
                {cloud.egress[c] ? "送る" : "送らない"}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="mt-2">
        <SettingRows>
          {(cloud?.providers ?? []).filter((p) => p.data_policy && (p.enabled || p.configured)).map((p) => (
            <GuideRow key={p.id} label={`送った内容の扱い（${p.name}）`} hint="送った文を保存・学習に使う提供元を避けるかどうか"
              value={DATA_POLICY[p.data_policy!]} attention={p.enabled && p.data_policy === "allow" ? "制限なし" : undefined}
              where="AI を動かす場所 › クラウドの AI" to="/settings/cloud" />
          ))}
          <GuideRow label="送ってよい機能を変える" where="AI を動かす場所 › クラウドの AI" to="/settings/cloud" testId="guard-egress-edit" />
        </SettingRows>
      </div>
    </SettingsCard>

    <SettingsCard title="守る資料" testId="guard-protected"
      description="規格・未公開の特許・自分のアイデアなどの守る資料は、クラウドの AI・外部の GPU・外部扱いの機械へ送りません。">
      <p className={settingsHintClass}>
        資料を登録したときに、1 枚の決まりの表（判定シート）が守る資料かどうかを決めます。そのあと、どの区分として出すかは、下の「資料の区分」で変えられます（判定は資料の関所 1 か所）。
      </p>
      <div className="mt-2">
        <SettingRows>
          <GuideRow label="守る資料を扱える別の機械" hint="自分の機械として登録し、鍵と暗号化した通信がそろった機械だけです"
            value={nodes ? (trusted.length ? trusted.map((n) => n.name).join("・") : "この機械だけ") : undefined}
            where="まかせ方 › くわしく › 別の機械" to="/settings/nodes" />
          {others.length > 0 && <GuideRow label="外部扱いの機械" hint="守る資料の仕事は振りません" value={`${others.length} 台`} where="まかせ方 › くわしく › 別の機械" to="/settings/nodes" />}
          <GuideRow label="会話をまたぐ記憶・秘密の会話" hint="覚えてよいこと・外の AI に渡さない記憶" where="AI の使い方 › チャットと記憶" to="/settings/usage" />
          <GuideRow label="資料ごとの扱いを見る" where="Knowledge" to="/knowledge" />
        </SettingRows>
      </div>
    </SettingsCard>

    <AccessCategories />

    <SettingsCard title="費用の上限" testId="guard-cost" description="お金がかかるのは、クラウドの AI と外部の GPU（RunPod）だけです。手元の AI は無料です。">
      <SettingRows>
        {active.map((p) => {
          const over = p.monthly_budget_usd > 0 && p.spent_this_month_usd >= p.monthly_budget_usd;
          return <GuideRow key={p.id} label={`${p.name}（月）`} hint={`今月 ${cloudCost(p.month, usd(p.spent_this_month_usd))}`}
            value={p.monthly_budget_usd > 0 ? `アプリの上限 ${usd(p.monthly_budget_usd)}` : "アプリの上限未設定"}
            attention={over ? "上限に達しました" : p.monthly_budget_usd <= 0 && sending.length > 0 ? "上限なし" : undefined}
            where="AI を動かす場所 › クラウドの AI" to="/settings/cloud" />;
        })}
        {cloud && active.length === 0 && <GuideRow label="クラウドの AI" value="使っていません" where="AI を動かす場所 › クラウドの AI" to="/settings/cloud" />}
        <GuideRow label="RunPod（1 日）" hint={runpod?.key_set ? `今日 ${usd(runpod.spend_today ?? 0)}` : undefined}
          value={!runpod ? undefined : !runpod.key_set ? "使っていません" : runpod.daily_limit_usd ? `上限 ${usd(runpod.daily_limit_usd)}` : "上限なし"}
          attention={runpod?.key_set ? (runpod.blocked ? "止まっています" : !runpod.daily_limit_usd ? "上限なし" : undefined) : undefined}
          where="AI を動かす場所 › 外部の GPU" to="/settings/runpod" testId="guard-runpod" />
        <GuideRow label="調査が使う量" hint="Deep Research が読むページ数・かけてよい時間" where="AI の使い方 › 調査" to="/settings/research" />
        <GuideRow label="AI チームのトークンの上限" hint="定額のアカウントの使いすぎを防ぎます（チームごと）" where="Nexarch" to="/commander" />
      </SettingRows>
    </SettingsCard>
  </>;
}
