/** 設定 › AI を動かす場所 › この機械。モデルの棚（Models の画面）への入口と、どのモデルにも共通の動かし方。
 *  共通の動かし方は Models の「LLM 共通設定」のシートと同じ部品（features/models/LlmCommonSettings）。 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { fetchNodes, nodesKey } from "../../api/inferenceNodes";
import { useAuth } from "../../stores";
import { LlmCommonSettings } from "../models/LlmCommonSettings";
import type { RuntimeEnvironment } from "../models/runtimePolicy";
import { GuideRow, SettingRows, SettingsCard } from "./primitives";

export default function ThisPcModels() {
  const can = useAuth((s) => s.can);
  const { data: env } = useQuery({ queryKey: ["runtime-environment"], queryFn: () => api<RuntimeEnvironment>("/models/runtime-environment") });
  const { data: nodes } = useQuery({ queryKey: nodesKey, queryFn: fetchNodes, enabled: can("settings.manage") });
  const selected = env?.runtimes.find((r) => r.selected);
  const startup = env?.startup_models?.find((m) => m.runtime === env.policy.selected_runtime);
  const local = nodes?.local;
  return <>
    <SettingsCard title="この機械 のモデル" testId="models-guide"
      description={`${env?.gpu ? `GPU: ${env.gpu}。` : ""}モデルの登録・ロード・個別の設定（コンテキストの長さ・思考の深さ）は Models の画面で行います。`}>
      <SettingRows>
        <GuideRow label="会話と画像を読むモデル" hint="LLM / VLM。チャット・調査・開発・ニュースの要約が使います"
          value={selected ? `${selected.label}${startup ? `・${startup.name}` : ""}` : undefined}
          attention={selected && !selected.available ? "使えません" : undefined} where="Models" to="/models" />
        <GuideRow label="検索に使うモデル" hint="埋め込み（資料を探す）と並べ替え（reranker）" where="Models › Embed / Reranker" to="/models?tab=embed" />
        <GuideRow label="声のモデル" hint="読み上げ（TTS）と聞き取り（ASR）・マイクの入力フィルター" where="Models › TTS / ASR" to="/models?tab=speech" />
        {local && <GuideRow label="いまの状態" hint="いま、あと何件を同時に受けられるか" value={`枠の空き ${Math.max(0, local.slots_total - local.slots_busy)} / ${local.slots_total}`} where="Models" to="/models" />}
      </SettingRows>
    </SettingsCard>
    {can("workflows.edit") && (
      <SettingsCard title="動かし方（LLM 共通設定）" testId="llm-common-card" description="どのモデルにも共通の、起動と停止・GPU の譲り方の決まりです。変えたら「保存」を押します。">
        <LlmCommonSettings />
      </SettingsCard>
    )}
  </>;
}
