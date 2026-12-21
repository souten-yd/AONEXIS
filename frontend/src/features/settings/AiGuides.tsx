/** 設定の「AI」の面のうち、値を変える画面がほかにある物の「いまの値と行き先」（2026-12-04）。
 *
 * モデル（Models）・この PC の計算・クラウドの AI（Models › Frontier）・資料（Knowledge）・AI チーム（Nexarch）は、
 * それぞれの画面が設定を持つ。Settings には同じ編集の部品を置かず（同じ値を 2 か所で編集させない）、
 * いまの値を 1 行で見せて、変える場所へ送る。API は既存の読み取りだけを使う。 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useMeta } from "../../api/hooks";
import { useAuth } from "../../stores";
import { CLOUD_QUERY_KEY, cloudCost, getCloudState } from "../../api/cloudModels";
import { fetchNodes, nodesKey } from "../../api/inferenceNodes";
import { fetchCommanderSettings } from "../../api/commander";
import { knowledgeApi } from "../../api/knowledge";
import type { RuntimeEnvironment } from "../models/runtimePolicy";
import { GuideRow, SettingRows, SettingsCard } from "./primitives";

function useRuntimeEnvironment() {
  return useQuery({ queryKey: ["runtime-environment"], queryFn: () => api<RuntimeEnvironment>("/models/runtime-environment") });
}

/** AI › モデル。 */
export function ModelsGuide() {
  const { data: env } = useRuntimeEnvironment();
  const selected = env?.runtimes.find((r) => r.selected);
  const startup = env?.startup_models?.find((m) => m.runtime === env.policy.selected_runtime);
  const policy = env?.policy;
  return <>
    <SettingsCard title="使うモデル" testId="models-guide"
      description="モデルの登録・ロード・個別の設定（コンテキストの長さ・思考の深さ）は Models の画面で行います。">
      <SettingRows>
        <GuideRow label="会話と画像を読むモデル" hint="LLM / VLM。チャット・調査・開発・ニュースの要約が使います"
          value={selected ? `${selected.label}${startup ? `・${startup.name}` : ""}` : undefined}
          attention={selected && !selected.available ? "使えません" : undefined} where="Models" to="/models" />
        <GuideRow label="検索に使うモデル" hint="埋め込み（資料を探す）と並べ替え（reranker）" where="Models › Embed / Reranker" to="/models?tab=embed" />
        <GuideRow label="声のモデル" hint="読み上げ（TTS）と聞き取り（ASR）・マイクの入力フィルター" where="Models › TTS / ASR" to="/models?tab=speech" />
      </SettingRows>
    </SettingsCard>
    <SettingsCard title="動かし方" testId="models-runtime-guide" description="どのモデルにも共通の、起動と停止の決まりです。">
      <SettingRows>
        <GuideRow label="既定のランタイム" hint="モデルを動かすエンジン。ランタイムごとに「起動するモデル」を選べます"
          value={selected?.label} where="Models › LLM 共通設定" to="/models?settings=1" />
        <GuideRow label="使っていないモデルを自動で止める" hint="GPU のメモリを空けます"
          value={policy ? (policy.idle_unload_enabled ? `入（${policy.idle_unload_minutes} 分）` : "切") : undefined}
          where="Models › LLM 共通設定" to="/models?settings=1" />
      </SettingRows>
    </SettingsCard>
  </>;
}

const ADDON_GPU: Record<string, string> = { auto: "お任せ", swap: "GPU 優先（入れ替え）", llm_first: "LLM 優先（降ろさない）" };

/** AI › 計算の場所 › この PC。 */
export function LocalComputeGuide() {
  const can = useAuth((s) => s.can);
  const manage = can("settings.manage");
  const { data: env } = useRuntimeEnvironment();
  const { data: nodes } = useQuery({ queryKey: nodesKey, queryFn: fetchNodes, enabled: manage });
  const local = nodes?.local;
  const mode = env?.policy.addon_gpu?.mode;
  return (
    <SettingsCard title="この PC" testId="compute-local"
      description={env?.gpu ? `GPU: ${env.gpu}。AI は、まずこの PC の GPU で動きます。` : "AI は、まずこの PC の GPU で動きます。"}>
      <SettingRows>
        {local && <GuideRow label="いまの状態" hint="同時に受けられる数と、いま使っている数"
          value={`${local.slots_busy} / ${local.slots_total} 枠を使用中`} where="Models" to="/models" />}
        <GuideRow label="画像・音楽の生成へ GPU を譲る" hint="アドオン（MediaForge・SonicForge）が GPU を使うときの譲り方"
          value={mode ? (ADDON_GPU[mode] ?? mode) : undefined} where="Models › LLM 共通設定" to="/models?settings=1" />
        {(manage || can("workflows.edit")) && <GuideRow label="GPU の性能・電力・静音" hint="発熱を抑えるクロックと電圧、電力の上限" where="GPU とファン" to="/settings/gpu" />}
        {manage && <GuideRow label="ファンと温度" where="GPU とファン › ファンと温度" to="/settings/hardware" />}
        {manage && <GuideRow label="サーバーモード" hint="画面表示を止めて、AI に使える RAM を増やします" where="機能と拡張 › この PC の動き" to="/settings/machine" />}
      </SettingRows>
    </SettingsCard>
  );
}

const usd = (n: number) => `${n.toFixed(2)} ドル`;

/** AI › 計算の場所 › クラウドの AI。 */
export function CloudComputeGuide() {
  const { data: state, isError } = useQuery({ queryKey: CLOUD_QUERY_KEY, queryFn: getCloudState });
  if (isError) return <p className="text-sm text-zinc-500">クラウドの AI の状態を読み込めませんでした。</p>;
  const providers = state?.providers ?? [];
  const used = providers.filter((p) => p.enabled && p.configured);
  const sending = state ? Object.keys(state.egress).filter((c) => state.egress[c]) : [];
  return <>
    <SettingsCard title="クラウドの AI" testId="compute-cloud"
      description="外の会社の AI（OpenRouter など）です。鍵を入れ、使うと決めたプロバイダとモデルだけが使われます。既定では、どの機能も外へ送りません。">
      <p className="text-sm" data-cloud-summary>
        {!state ? "読み込み中…" : used.length === 0 ? "いまは使っていません（すべて手元の AI で動きます）。"
          : `使う設定のプロバイダ: ${used.map((p) => p.name).join("・")}。${sending.length === 0 ? "ただし、送ってよい機能がまだ選ばれていません。" : `送ってよい機能: ${sending.map((c) => state.caller_labels[c] ?? c).join("・")}`}`}
      </p>
      <div className="mt-2">
        <SettingRows>
          {providers.filter((p) => p.configured || p.enabled).map((p) => (
            <GuideRow key={p.id} label={p.name} hint={p.enabled ? `使うモデル ${p.models.length} 個` : "鍵はありますが、使う設定は切です"}
              value={p.enabled ? `今月 ${cloudCost(p.month, usd(p.spent_this_month_usd))}${p.monthly_budget_usd > 0 ? ` / 上限 ${usd(p.monthly_budget_usd)}` : ""}` : "切"}
              attention={p.enabled && p.monthly_budget_usd > 0 && p.spent_this_month_usd >= p.monthly_budget_usd ? "上限に達しました" : undefined}
              where="Models › Frontier" to="/models?tab=frontier" />
          ))}
          <GuideRow label="プロバイダと使うモデルを選ぶ" hint="使う・使わないの切り替え、モデルの選択、残高" where="Models › Frontier" to="/models?tab=frontier" />
          <GuideRow label="鍵を入れる" where="API キー" to="/settings/keys" />
          <GuideRow label="送ってよい機能と費用の上限" where="守りと費用" to="/settings/guard" />
        </SettingRows>
      </div>
    </SettingsCard>
  </>;
}

/** AI › 機能ごとの AI › 資料（Knowledge）。 */
export function LibraryGuide() {
  const { data: quality } = useQuery({ queryKey: ["knowledge-ingest-quality"], queryFn: knowledgeApi.ingestQuality, retry: false });
  const tier = quality?.tiers.find((t) => t.name === quality.default);
  return (
    <SettingsCard title="資料の読み取りと検索" testId="usage-library"
      description="資料（PDF など）を取り込むときの AI の使い方です。設定は Knowledge の画面で、資料集ごとに持ちます。">
      <SettingRows>
        <GuideRow label="取り込みの品質の既定" hint={tier?.summary ?? "速さと、図表を AI で読む範囲の釣り合いです（速い・標準・高品質・最高）"}
          value={tier?.label} where="Knowledge › 設定" to="/knowledge" testId="library-quality" />
        <GuideRow label="翻訳の順番待ち" hint="会話が AI を使う間は翻訳を待たせるか・使うモデル" where="Knowledge" to="/knowledge" />
        <GuideRow label="検索に使うモデル" hint="埋め込みと並べ替え（reranker）" where="Models › Embed / Reranker" to="/models?tab=embed" />
        <GuideRow label="どの資料を AI に渡してよいか" hint="規格・未公開の特許・自分のアイデアは手元の AI だけが読みます" where="守りと費用" to="/settings/guard" />
      </SettingRows>
    </SettingsCard>
  );
}

/** AI › 機能ごとの AI › AI チーム（Nexarch）。 */
export function TeamGuide() {
  const { data: settings } = useQuery({ queryKey: ["commander-settings"], queryFn: fetchCommanderSettings, retry: false });
  const leader = settings?.default_leader as { cli?: string; model?: string; account?: string } | null | undefined;
  return (
    <SettingsCard title="AI チームの既定" testId="usage-team"
      description="複数の AI（Claude・Codex・OpenCode など）をチームで動かすときの決まりです。設定は Nexarch の画面で、チームごとに持ちます。">
      <SettingRows>
        <GuideRow label="既定のチームリーダーと役割" hint="新しいチームを作るときの始めの形"
          value={leader ? [leader.cli, leader.model].filter(Boolean).join("・") || undefined : settings ? "未設定" : undefined}
          where="Nexarch › チーム" to="/commander" testId="team-leader" />
        <GuideRow label="同時に動かす数・上限で止まったときの動き" hint="チームごとの設定です" where="Nexarch › チーム" to="/commander" />
        <GuideRow label="アカウント・自動で戻す・再開の文言" value={settings ? `自動で戻す: ${settings.auto_restore === false ? "切" : "入"}` : undefined}
          where="Nexarch" to="/commander" />
        <GuideRow label="外部の GPU（RunPod）を使う" where="計算の場所 › 外部の GPU" to="/settings/runpod" />
      </SettingRows>
    </SettingsCard>
  );
}

/** OpenCode の画面（機能が無効なら null）。 */
export function useOpenCodePath(): string | null {
  const { data: meta } = useMeta();
  return meta?.enabled_features.includes("opencode-v2") ? "/opencode-v2" : null;
}
