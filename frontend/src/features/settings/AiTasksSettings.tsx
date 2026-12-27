import { useAiTasks, useSaveAiTasks } from "../../api/aiTasks";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { useAuth, useToasts } from "../../stores";
import { NoesisMainCard } from "../news/NoesisMainCard";
import { QuickPlacementCard, usePlacement } from "./UsagePlacementSettings";
import { UsageItem } from "./UsageRows";
import { RelatedLinks, SettingsCard, SwitchRow, settingsHintClass } from "./primitives";

/** AI の使い方 › 入り切り。AONEXIS の AI を使う作業の入切・モデル・動かす機械を 1 枚で変える（2026-12-23・12-26 利用者）。
 *  上から: 自動の作業をまとめて止める → 会話・コード・Nexarch・調査の機械をまとめて選ぶ（2026-12-28）→ 用途ごとの行（UsageRows.tsx）→ メインの Noesis。押したらその場で保存する。 */
export function AiTasksSettings() {
  const q = useAiTasks();
  const save = useSaveAiTasks();
  const expert = useExpert();
  const toast = useToasts((s) => s.show);
  const canEdit = useAuth((s) => s.can)("settings.manage");
  const placement = usePlacement(canEdit).data;
  // 広い幅（1360px〜）は表の形: 1 つの作業＝1 行で、入切・自動の作業とモデル・機械が横に並ぶ。それより狭い幅は縦の並びのまま
  const table = useMediaQuery("(min-width: 1360px)");
  if (!q.data) return q.isError ? <p role="alert" className="text-sm">読み込めませんでした。<button type="button" className="min-h-11 px-2 underline" onClick={() => void q.refetch()}>もう一度試す</button></p> : <p role="status" className={settingsHintClass}>読み込んでいます…</p>;
  const { paused, usages } = q.data;
  const custom = (id: string) => placement?.usages.some((p) => (p.id === id || (id === "addon" && p.parent === "addon")) && p.placement.mode !== "auto");
  // 切にした物・機械を指定した物は、エキスパートの切でも隠さない
  const shown = usages.filter((u) => expert || !u.expert || !u.enabled || custom(u.id));
  return (
    <div className="space-y-4" data-testid="ai-tasks">
      <SettingsCard title="自動で動く作業">
        <SwitchRow label={paused ? "まとめて止めています" : "動かしています"} hint="切にすると、予定や取得のあとに自動で動く作業（ニュース・翻訳）と、Noesis が AONEXIS の AI を使うことを止めます。会話など、あなたが頼んだことは止まりません。個別の入・切は覚えています。"
          ariaLabel="自動で動く作業" checked={!paused} disabled={!canEdit || save.isPending} onChange={(on) => save.mutate({ paused: !on }, { onError: (e) => toast(e instanceof Error ? e.message : "保存できませんでした", "error") })} data-testid="ai-auto-power" />
      </SettingsCard>
      {placement && canEdit && <QuickPlacementCard data={placement} />}
      <SettingsCard title="作業ごとの入・切と機械" description="切にした作業は、この PC の AI も OpenRouter などの外の AI も使いません。「動かす機械」を「だけ」にした機械が使えないとき（ゲーム中・眠っている・モデルが無い）は、この PC へ落とさず、理由つきで「あとで再試行」を返します。">
        {table && <div className="st-uhead" aria-hidden><span>作業</span><span>自動の作業とモデル</span><span>動かす機械</span><span /></div>}
        <ul className={table ? "st-utable" : "divide-y divide-zinc-100 dark:divide-zinc-800"} data-testid="ai-usage-list" data-layout={table ? "table" : "column"}>{shown.map((u) => <UsageItem key={u.id} usage={u} paused={paused} table={table} />)}</ul>
        {placement && placement.nodes.length === 0 && <p className={`mt-3 ${settingsHintClass}`}>別の機械がまだ登録されていません。登録すると、機械を選べます（AI を動かす場所 › 別の機械）。</p>}
        {!expert && <div className="mt-3"><ExpertHint items={["ワークフローなど、ふだん変えない作業", "機械の順番と条件"]} /></div>}
      </SettingsCard>
      <NoesisMainCard />
      <RelatedLinks items={[
        { label: "機械の状態・別の機械の登録", where: "AI を動かす場所", to: "/settings/nodes" },
        { label: "OpenRouter のモデルを選ぶ・足す", where: "クラウドの AI", to: "/settings/cloud" },
        { label: "外の AI へ送ってよい機能・費用の上限", where: "守りと費用", to: "/settings/guard" },
      ]} />
    </div>
  );
}
