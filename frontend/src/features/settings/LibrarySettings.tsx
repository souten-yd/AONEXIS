/** 設定 › AI の使い方 › 資料。値を変える部品は Knowledge の画面と同じ物を呼ぶ（取り込み品質の既定・調査の自動保存・翻訳の待避）。
 *  資料集ごとの取り込みの設定は Knowledge の画面。 */
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useAuth } from "../../stores";
import { QualityDefault } from "../knowledge/QualityTierPicker";
import { AutoSaveToggle } from "../knowledge/library/ResearchView";
import { TranslateQueueSettings } from "../knowledge/TranslateQueue";
import { ExpertBadge, RelatedLinks, SettingsCard, settingsHintClass } from "./primitives";

export default function LibrarySettings() {
  const can = useAuth((s) => s.can);
  const expert = useExpert();
  return <>
    <SettingsCard title="資料の読み取りと検索" testId="usage-library" description="資料（PDF など）を取り込むときと、調べた答えを残すときの決まりです。">
      <div className="space-y-3">
        <QualityDefault disabled={!can("settings.manage")} />
        {!can("settings.manage") && <p className={settingsHintClass}>取り込み品質の既定を変えるには管理の権限が要ります。</p>}
        <AutoSaveToggle canEdit={can("workflows.edit")} />
      </div>
    </SettingsCard>
    {expert && (
      <SettingsCard title="翻訳の順番待ち" testId="library-translate" badge={<ExpertBadge />} description="会話がモデルを使う間の翻訳の扱いです。">
        <TranslateQueueSettings />
      </SettingsCard>
    )}
    <ExpertHint items={["翻訳の待避の設定"]} />
    <RelatedLinks items={[
      { label: "資料集と、資料集ごとの取り込みの設定", where: "Knowledge", to: "/knowledge" },
      { label: "検索に使うモデル（埋め込み・並べ替え）", where: "Models › Embed / Reranker", to: "/models?tab=embed" },
      ...(can("settings.manage") ? [{ label: "どの資料を AI に渡してよいか（規格・未公開の特許・自分のアイデアは手元の AI だけ）", where: "守りと費用", to: "/settings/guard" }] : []),
    ]} />
  </>;
}
