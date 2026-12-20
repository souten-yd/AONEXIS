/** RunPod のお任せ（自動）の要約と、手動の作成・削除（エキスパート）。
 *  普段は 1 枚の要約だけ: いま動いている物・今日の使用額と上限・直近の自動操作（何を・なぜ・いくら）・「全部止める」・お任せの切り替え。
 *  GPU の選択・作成・削除は細かい操作なのでエキスパートで開く。費用の守り（上限・同時の数・見込み額）は backend が掛けるので、画面は見込み額を見せて確認を取るだけ。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useToasts } from "../../stores";
import { useExpert } from "../../components/ExpertSwitch";
import {
  createRunpodEndpoint, createRunpodPod, deleteRunpodEndpoint, deleteRunpodPod, fetchRunpodGpus, fetchRunpodOverview, runpodEmergencyStop,
  runpodGpusKey, runpodKey, runpodOverviewKey, runpodPodAction, saveRunpodSettings, type RunpodEstimate,
} from "../../api/runpod";
import { nodesKey } from "../../api/inferenceNodes";
import { RunpodCostBlock } from "./RunpodCost";
import { ExpertBadge, SettingRow, SettingRows, SettingsCard, SwitchRow, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

const btn = "min-h-10 whitespace-nowrap rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";
const usd = (n: number | null | undefined) => (n == null ? "-" : `${n.toFixed(2)} ドル`);

export function RunpodSummaryCard() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const { data } = useQuery({ queryKey: runpodOverviewKey, queryFn: fetchRunpodOverview, refetchInterval: 20_000, refetchIntervalInBackground: false });
  const refresh = () => { qc.invalidateQueries({ queryKey: runpodOverviewKey }); qc.invalidateQueries({ queryKey: runpodKey }); qc.invalidateQueries({ queryKey: nodesKey }); };
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "操作できませんでした", "error");
  const stopAll = useMutation({
    mutationFn: runpodEmergencyStop,
    onSuccess: (r) => { show(`止めました（Pod ${r.stopped.length} 個・endpoint ${r.scaled_down.length} 個）。お任せも切りました`); refresh(); },
    onError: fail,
  });
  const engines = useMutation({ mutationFn: (on: boolean) => saveRunpodSettings({ engines_enabled: on }), onSuccess: refresh, onError: fail });
  const auto = useMutation({ mutationFn: (on: boolean) => saveRunpodSettings({ auto_enabled: on }), onSuccess: refresh, onError: fail });
  if (!data || !data.configured) return null;
  const running = data.pods.filter((p) => !["EXITED", "TERMINATED"].includes(p.status));
  const live = data.endpoints.filter((e) => e.state === "running" || e.state === "warming");
  const limit = data.settings.daily_limit_usd;
  return (
    <SettingsCard title="いまの RunPod" testId="runpod-summary"
      description="お任せなら、仕事が GPU を要るとき AONEXIS が形・GPU・モデルを決めて、作る→使う→片付けるまで行います。RunPod の画面を触る必要はありません。">
      <RunpodCostBlock cost={data.cost} />
      <p className="mt-2 text-sm" data-runpod-spend>今日 {usd(data.spend_today)}{limit ? ` / 上限 ${usd(limit)}` : "（上限が未設定です）"}</p>
      {data.block_reason && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">{data.block_reason}</p>}
      <ul className="mt-2 space-y-1 text-xs" data-runpod-running>
        {running.map((p) => <li key={p.id} className="min-w-0 truncate">Pod {p.name}（{p.status}）{p.cost_per_hr != null ? `・${usd(p.cost_per_hr)}/時` : ""}</li>)}
        {live.map((e) => <li key={e.id} className="min-w-0 truncate">endpoint {e.name}（{e.state === "warming" ? "起動中" : "処理中"}）</li>)}
        {!running.length && !live.length && <li className="text-zinc-500">動いている物はありません（課金は止まっています）</li>}
      </ul>
      <h4 className="mt-3 text-xs font-semibold">直近の自動操作</h4>
      <ul className="mt-1 space-y-1.5 text-xs" data-runpod-autolog>
        {(data.auto_log ?? []).slice(0, 5).map((l, i) => (
          <li key={i} className="min-w-0 break-words"><span className="font-medium">{l.what}</span>{l.usd ? `（見込み ${usd(l.usd)}）` : ""}<br /><span className="text-zinc-500">{l.why}</span></li>
        ))}
        {!(data.auto_log ?? []).length && <li className="text-zinc-500">まだありません</li>}
      </ul>
      <div className="mt-3"><SwitchRow label="お任せを使う" hint="切ると AONEXIS は RunPod の物を自動では作りません（手元の GPU だけ）" checked={data.settings.auto_enabled !== false}
        onChange={(v) => auto.mutate(v)} ariaLabel="お任せを使う" /></div>
      <div className="mt-3"><SwitchRow label="エンジン（Strata）を使う（試作）" hint="大きなモデルを GPU 1 枚＋RAM で動かす行を使えるようにします。既定は使いません。重みを置くボリュームは消すまで課金が続きます"
        checked={data.settings.engines_enabled === true} onChange={(v) => engines.mutate(v)} ariaLabel="エンジンを使う" /></div>
      <div className="mt-3">
        <button type="button" data-runpod-emergency className={`${btn} bg-red-600 text-white`} disabled={stopAll.isPending}
          onClick={() => { if (window.confirm("AONEXIS の Pod を全部止め、endpoint の worker を 0 にして、お任せを切ります。よろしいですか？")) stopAll.mutate(); }}>全部止める</button>
      </div>
    </SettingsCard>
  );
}

/** 手動の作成・削除（エキスパート）。見込み額を確かめてから作る。 */
export function RunpodManualCard() {
  const expert = useExpert();
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const { data: gpuData } = useQuery({ queryKey: runpodGpusKey, queryFn: fetchRunpodGpus, enabled: expert, retry: false });
  const { data } = useQuery({ queryKey: runpodOverviewKey, queryFn: fetchRunpodOverview, enabled: expert });
  const [kind, setKind] = useState<"pod" | "endpoint">("endpoint");
  const [name, setName] = useState("");
  const [gpu, setGpu] = useState("");
  const [image, setImage] = useState("vllm/vllm-openai:latest");
  const [model, setModel] = useState("");
  const [hours, setHours] = useState("1");
  const [estimate, setEstimate] = useState<RunpodEstimate | null>(null);
  const refresh = () => { qc.invalidateQueries({ queryKey: runpodOverviewKey }); qc.invalidateQueries({ queryKey: nodesKey }); };
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "操作できませんでした", "error");
  const gpus = gpuData?.gpus ?? [];
  const run = async (dry: boolean) => {
    const expected_hours = Number(hours) || 1;
    return kind === "pod"
      ? createRunpodPod({ name, image, gpu_type_id: gpu, expected_hours, dry_run: dry })
      : createRunpodEndpoint({ name, model, gpu_id: gpu, expected_hours, dry_run: dry });
  };
  const check = useMutation({ mutationFn: () => run(true), onSuccess: setEstimate, onError: (e) => { setEstimate(null); fail(e); } });
  const create = useMutation({ mutationFn: () => run(false), onSuccess: () => { setEstimate(null); show("作成しました"); refresh(); }, onError: fail });
  const del = useMutation({
    mutationFn: ({ id, type, force }: { id: string; type: "pod" | "endpoint"; force: boolean }) => (type === "pod" ? deleteRunpodPod(id, force) : deleteRunpodEndpoint(id, force)),
    onSuccess: () => { show("削除しました"); refresh(); }, onError: fail,
  });
  const stop = useMutation({ mutationFn: (id: string) => runpodPodAction(id, "stop"), onSuccess: () => { show("止めました"); refresh(); }, onError: fail });
  if (!expert || !data?.configured) return null;
  const ready = name.trim() && gpu && (kind === "pod" ? image.trim() : model.trim());
  const remove = (id: string, label: string, type: "pod" | "endpoint", created: boolean) => {
    const msg = created ? `${label} を削除します。よろしいですか？` : `${label} は AONEXIS が作った物ではありません（RunPod の画面で作られた物です）。本当に削除しますか？`;
    if (window.confirm(msg)) del.mutate({ id, type, force: !created });
  };
  return (
    <SettingsCard title="手動で作る・消す" testId="runpod-manual" badge={<ExpertBadge />}
      description="GPU を選んで Pod・Serverless endpoint を作ります（名前の先頭に cd- が付きます）。作る前に見込み額を確かめ、1 日の上限を超える場合は作れません。">
      <SettingRows>
        <SettingRow label="種類" htmlFor="rp-kind">
          <select id="rp-kind" className={settingsSelectClass} value={kind} onChange={(e) => { setKind(e.target.value as "pod" | "endpoint"); setEstimate(null); }}>
            <option value="endpoint">Serverless endpoint（worker 最小 0）</option><option value="pod">Pod</option>
          </select>
        </SettingRow>
        <SettingRow label="名前" htmlFor="rp-name"><input id="rp-name" className={settingsInputClass} value={name} onChange={(e) => setName(e.target.value)} placeholder="例 qwen-test" /></SettingRow>
        <SettingRow label="GPU（時間単価）" htmlFor="rp-gpu">
          <select id="rp-gpu" className={`${settingsSelectClass} w-full`} value={gpu} onChange={(e) => { setGpu(e.target.value); setEstimate(null); }}>
            <option value="">選んでください</option>
            {gpus.filter((g) => g.available).map((g) => (
              <option key={g.id} value={g.id}>{g.name}・{g.vram_gb ?? "?"} GB・{usd(kind === "endpoint" ? (g.price_serverless ?? g.price_secure) : g.price_secure)}/時</option>
            ))}
          </select>
        </SettingRow>
        {kind === "endpoint"
          ? <SettingRow label="モデル（Hugging Face）" htmlFor="rp-model"><input id="rp-model" className={settingsInputClass} value={model} onChange={(e) => setModel(e.target.value)} placeholder="組織/モデル名" /></SettingRow>
          : <SettingRow label="イメージ" htmlFor="rp-image"><input id="rp-image" className={settingsInputClass} value={image} onChange={(e) => setImage(e.target.value)} /></SettingRow>}
        <SettingRow label="見込み時間（時間）" htmlFor="rp-hours" hint="この時間ぶんの費用が今日の残りに収まるときだけ作れます">
          <input id="rp-hours" inputMode="decimal" className={settingsInputClass} value={hours} onChange={(e) => { setHours(e.target.value); setEstimate(null); }} />
        </SettingRow>
      </SettingRows>
      {estimate && <p className="mt-2 text-xs" data-runpod-estimate>見込み {usd(estimate.est_usd)}（今日の残り {usd(estimate.remaining_usd)}）。よければ「作る」を押してください。</p>}
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={!ready || check.isPending} onClick={() => check.mutate()}>見込み額を確かめる</button>
        <button type="button" data-runpod-create className={`${btn} bg-accent-600 text-white`} disabled={!ready || !estimate || create.isPending} onClick={() => create.mutate()}>作る</button>
      </div>
      <h4 className="mt-4 text-xs font-semibold">一覧</h4>
      <ul className="mt-1 space-y-2" data-runpod-manual-list>
        {data.pods.map((p) => (
          <li key={p.id} className="flex min-w-0 flex-wrap items-center gap-2 rounded-xl border border-zinc-200 p-2 text-xs dark:border-zinc-800">
            <span className="min-w-0 flex-1 break-words">Pod {p.name}（{p.status}）{p.created && <b className="ml-1 text-emerald-600" data-runpod-mark="created">作成: AONEXIS</b>}</span>
            {!["EXITED", "TERMINATED"].includes(p.status) && <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} onClick={() => stop.mutate(p.id)}>停止</button>}
            <button type="button" data-runpod-delete className={`${btn} bg-zinc-100 text-red-600 dark:bg-zinc-800`} onClick={() => remove(p.id, `Pod ${p.name}`, "pod", !!p.created)}>削除</button>
          </li>
        ))}
        {data.endpoints.map((e) => (
          <li key={e.id} className="flex min-w-0 flex-wrap items-center gap-2 rounded-xl border border-zinc-200 p-2 text-xs dark:border-zinc-800">
            <span className="min-w-0 flex-1 break-words">endpoint {e.name}{e.created && <b className="ml-1 text-emerald-600" data-runpod-mark="created">作成: AONEXIS</b>}</span>
            <button type="button" data-runpod-delete className={`${btn} bg-zinc-100 text-red-600 dark:bg-zinc-800`} onClick={() => remove(e.id, `endpoint ${e.name}`, "endpoint", !!e.created)}>削除</button>
          </li>
        ))}
        {!data.pods.length && !data.endpoints.length && <li className={settingsHintClass}>RunPod に物はありません</li>}
      </ul>
    </SettingsCard>
  );
}
