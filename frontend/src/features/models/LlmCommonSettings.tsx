import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { useToasts } from "../../stores";
import { ExpertHint, ExpertSwitch, useExpert } from "../../components/ExpertSwitch";
import { PresetOrCustom, SettingsGroup, SheetActions, Toggle, primaryButton } from "./formControls";
import { ModelLibraryPanel } from "./ModelLibraryPanel";
import {
  DEFAULT_ADDON_GPU, DEFAULT_SWAP_SCHEDULER, RELOAD_SECONDS, RUNTIME_LABEL,
  type AddonGpuPolicy, type RuntimeEnvironment, type RuntimePolicy, type SwapSchedulerPolicy,
} from "./runtimePolicy";

/** LLM 共通設定。モデルの「動かし方」だけを置く（どのランタイムを使うか・いつ止めるか・GPU をどう譲るか）。
 *
 *  Models の「LLM 共通設定」のシートと、設定 › AI を動かす場所 › この PC で同じ部品を使う。
 *
 *  2026-11-29 利用者「Models と Settings の全項目の重複や見やすさを確認して…大きく改修して」:
 *   - 11 個の枠が 1 列に並んでいたのを、普段使う 3 つ（既定のランタイム・起動と停止・GPU の譲り方）に絞った。
 *     数値の調整（同時にロードする数・VRAM マージン・載せ直しの時間・載せ替えの順番・保存場所）はエキスパートで開く。
 *   - モデルの動かし方ではない設定（アシスタントの名前・会話の自動圧縮・Deep Research の上限・モデルごとに入れる量）は
 *     Settings →「AI の使い方」（チャットと記憶・調査）へ移した。ここからは案内だけ（同じことを 2 か所で設定させない）。 */
export function LlmCommonSettings({ sheet = false, onSaved }: { sheet?: boolean; onSaved?: () => void }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const expert = useExpert();
  const { data: runtimeEnv } = useQuery({ queryKey: ["runtime-environment"], queryFn: () => api<RuntimeEnvironment>("/models/runtime-environment") });
  const [policyCfg, setPolicyCfg] = useState<RuntimePolicy | null>(null);
  const policy = policyCfg ?? runtimeEnv?.policy ?? null;
  const savePolicy = useMutation({
    mutationFn: (patch: Partial<RuntimePolicy>) => api<RuntimeEnvironment>("/models/runtime-policy", { method: "PUT", json: patch }),
    onSuccess: (next) => {
      setPolicyCfg(next.policy);
      qc.setQueryData(["runtime-environment"], next);
      qc.invalidateQueries({ queryKey: ["llama-status"] });
      // AI アシスタントなどが Models の選択へすぐ追従するように。
      qc.invalidateQueries({ queryKey: ["llm-endpoints"] });
      show("共通設定を保存しました");
      // 画面の中に置くときは下書きを捨てて保存済みの値を出し直し、シートのときは閉じる。
      if (onSaved) onSaved(); else setPolicyCfg(null);
    },
    onError: (e) => show(e instanceof Error ? e.message : "ランタイム設定の適用に失敗", "error"),
  });
  const input = "min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  if (!policy || !runtimeEnv) return null;
  const saveButton = <button onClick={() => savePolicy.mutate(sheetPatch(policy))} disabled={savePolicy.isPending} className={primaryButton}>{savePolicy.isPending ? "保存中…" : "保存"}</button>;
  const chooseRuntime = (item: RuntimeEnvironment["runtimes"][number]) => {
    if (!item.installed) return;
    // Draft only: one 保存 button applies everything, so nothing typed above is lost.
    setPolicyCfg({
      ...policy,
      selected_runtime: item.runtime,
      // 「同じランタイム内のどのビルドか」を backend に持たせる（llama.cpp は rocm/vulkan）。
      selected_backend: item.backend as RuntimePolicy["selected_backend"],
    });
  };
  const exclusiveRuntime = runtimeEnv.runtimes.find((item) => item.selected)?.coexist === false;
  const hidden = [
    ...(exclusiveRuntime ? [] : ["同時にロードする数"]),
    "VRAM マージン", "載せ直しの時間", "モデルの載せ替えの順番", "モデルの保存場所",
  ];
  return (
      <div className="space-y-3" data-testid="llm-common">
      {sheet && <div className="flex flex-wrap items-center justify-between gap-x-3">
        <p className="min-w-0 flex-1 basis-56 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">どのモデルにも共通の動かし方です。モデルごとの設定は、一覧のモデルを押して開きます。</p>
        <ExpertSwitch />
      </div>}
      <SettingsGroup title="既定のランタイム" description="モデルを指定しない要求が使うランタイムです。モデル名を指定した要求は、そのモデルのランタイムへ自動で切り替わります">
        <div className="grid gap-2 sm:grid-cols-3">
          {runtimeEnv.runtimes.filter((r) => r.available || r.installed).map((item) => {
            const selected = policy.selected_runtime === item.runtime && policy.selected_backend === item.backend;
            const models = (runtimeEnv.startup_models ?? []).filter((m) => m.runtime === item.runtime);
            const model = policy.preferred_models?.[item.runtime] ?? "";
            return (
              <div key={item.id} role="group" aria-label={`${item.label} のランタイム設定`}
                className={`min-w-0 rounded-xl border ${selected ? "border-accent-500 bg-accent-50/60 ring-1 ring-accent-500 dark:bg-accent-600/10" : "border-zinc-200 dark:border-zinc-700"}`}>
                <button type="button" onClick={() => chooseRuntime(item)} disabled={!item.installed || savePolicy.isPending} aria-pressed={selected}
                  className="min-h-11 w-full rounded-xl p-3 text-left disabled:opacity-50">
                  <span className="flex flex-wrap items-center gap-1.5 text-sm font-semibold">
                    {item.label}
                    {item.experimental && (
                      <span className="shrink-0 whitespace-nowrap rounded bg-amber-100 px-1.5 py-0.5 text-[11px] font-medium text-amber-700 dark:bg-amber-900/50 dark:text-amber-300">実験的</span>
                    )}
                  </span>
                  <span className={`mt-1 block text-[11px] ${selected ? "text-accent-700 dark:text-accent-300" : "text-zinc-500 dark:text-zinc-400"}`}>
                    {selected ? "● 選択中" : !item.installed ? "導入が必要" : item.running ? "稼働中 · 選択する" : "利用可能 · 選択する"}
                  </span>
                  {/* ホストROCmとビルドのメジャー不一致など、選ぶ前に知るべきことをその場に出す。 */}
                  {item.warning && (
                    <span className="mt-1.5 block rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] leading-relaxed text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">
                      {item.warning}
                    </span>
                  )}
                </button>
                {models.length > 1 && <div className="px-3 pb-3">
                  <label className="block text-[11px] text-zinc-500 dark:text-zinc-400">
                    起動するモデル
                    <select aria-label={`${item.label} の起動するモデル`} className={`${input} mt-1 min-w-0 text-xs`}
                      disabled={!item.installed || savePolicy.isPending} value={model}
                      onChange={(e) => setPolicyCfg({ ...policy,
                        preferred_models: { ...policy.preferred_models, [item.runtime]: e.target.value } })}>
                      <option value="">自動</option>
                      {model && !models.some((m) => m.alias === model) && <option value={model}>登録解除済み: {model}</option>}
                      {models.map((m) => <option key={m.alias} value={m.alias} disabled={!m.ready}>
                        {m.name}{m.ready ? "" : "（初回起動の確認が必要）"}
                      </option>)}
                    </select>
                  </label>
                </div>}
              </div>
            );
          })}
        </div>
        {(runtimeEnv.startup_models ?? []).length > 1 && (
          <p className="text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">モデルを複数登録したランタイムでは、起動するモデルを選べます（初めは「自動」）。モデルが止まっているときの次の利用から効きます。</p>
        )}
        {runtimeEnv.runtimes.some((item) => !item.installed && item.addon_id) && (
          <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
            未導入のランタイムは <Link to="/settings/features?kind=runtime" className="text-accent-600 underline dark:text-accent-400">設定 → 機能と拡張</Link> から導入・更新します。
          </p>
        )}
      </SettingsGroup>
      <SettingsGroup title="起動と停止" description="使われたときに自動で起動します。モデルごとの例外は、各モデルの個別設定で決めます">
        <Toggle label="使っていないモデルを自動で止める" hint="しばらく使われていないモデルを止めて、GPU と RAM を空けます"
          value={policy.idle_unload_enabled} onChange={(v) => setPolicyCfg({ ...policy, idle_unload_enabled: v })} />
        {policy.idle_unload_enabled && <L label="止めるまでの時間"><PresetOrCustom ariaLabel="止めるまでの時間" value={policy.idle_unload_minutes} presets={[5, 15, 30, 60, 240].map((v) => ({ v, label: `${v}分` }))} placeholder="30" onChange={(v) => setPolicyCfg({ ...policy, idle_unload_minutes: Number(v ?? 30) })} /></L>}
        {exclusiveRuntime ? (
          <p className="text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
            {RUNTIME_LABEL[policy.selected_runtime] ?? policy.selected_runtime} は GPU を占有するため、他のモデルと同時にはロードしません（起動時に他のモデルを止めます）。
          </p>
        ) : expert && <div className="grid gap-2 sm:grid-cols-2">
          <L label="同時にロードするか">
            <select aria-label="同時にロードするか" value={policy.coexistence} onChange={(e) => setPolicyCfg({ ...policy, coexistence: e.target.value as RuntimePolicy["coexistence"] })} className={input}>
              <option value="exclusive">1 つずつ（推奨・VRAM の取り合いを防ぐ）</option>
              <option value="coexist">複数を同時に（VRAM に余裕があるとき）</option>
            </select>
          </L>
          {policy.coexistence === "coexist" && <L label="同時にロードできるモデル数">
            <PresetOrCustom ariaLabel="同時にロードできるモデル数" value={policy.max_loaded_models} presets={[1, 2, 3, 4, 8].map((v) => ({ v, label: `${v}モデル` }))} placeholder="1" onChange={(v) => setPolicyCfg({ ...policy, max_loaded_models: Number(v ?? 1) })} />
          </L>}
        </div>}
      </SettingsGroup>
      <AddonGpuSettingsGroup policy={policy} state={runtimeEnv.addon_gpu_state} expert={expert}
        onChange={(addon_gpu) => setPolicyCfg({ ...policy, addon_gpu })} />
      {expert && <>
        <SettingsGroup title="GPU メモリ" description="LLM ランタイム共通。次回のモデル起動から適用します">
          <L label="VRAM マージン（GiB）">
            <input aria-label="VRAM マージン（GiB）" type="number" min="0" max="256" step="0.25"
              value={policy.vram_margin_gib ?? 3} className={input}
              onChange={(e) => setPolicyCfg({ ...policy, vram_margin_gib: Number(e.target.value) })} />
          </L>
          <p className="text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">デスクトップや他の GPU 処理のために空けておく目安です。RAM の余裕とは別です。Strata・Maya・Radiance・llama.cpp の起動に自動で使い、モデルごとにもっと大きな予約があればそちらを使います。llama.cpp は GPU 層数を自動（999）にしたときだけ効きます。実際の空きを保証するものではありません。</p>
        </SettingsGroup>
        <SwapSchedulerSettingsGroup policy={policy}
          onChange={(swap_scheduler) => setPolicyCfg({ ...policy, swap_scheduler })} />
        <SettingsGroup title="モデルの保存場所" description="モデルのファイルを探すフォルダ" collapsible defaultOpen={false}>
          <ModelLibraryPanel />
        </SettingsGroup>
      </>}
      <ExpertHint items={hidden} />
      {sheet && <nav aria-label="ほかの場所にある設定" data-models-moved-settings className="rounded-xl border border-dashed border-zinc-300 p-2 dark:border-zinc-700">
        <p className="px-1 text-[11px] font-medium text-zinc-500 dark:text-zinc-400">ほかの場所にある設定</p>
        {[
          { label: "アシスタントの名前・会話の自動圧縮・記憶", where: "設定 › AI の使い方 › チャットと記憶", to: "/settings/usage" },
          { label: "Deep Research の上限・調査の動かし方", where: "設定 › AI の使い方 › 調査", to: "/settings/research" },
          { label: "GPU の電力・静音・クロック・ファン", where: "設定 › 静かさと電力", to: "/settings/gpu" },
          { label: "ランタイムの導入・更新", where: "設定 › 機能と拡張", to: "/settings/features?kind=runtime" },
        ].map((item) => (
          <Link key={item.to} to={item.to} className="flex min-h-11 flex-wrap items-center gap-x-2 rounded-lg px-1 py-1 text-xs hover:bg-zinc-100 dark:hover:bg-zinc-800/70">
            <span className="min-w-0 flex-1 basis-40">{item.label}</span>
            <span className="shrink-0 text-[11px] text-zinc-500 dark:text-zinc-400">{item.where} ›</span>
          </Link>
        ))}
      </nav>}
      {sheet ? <SheetActions>{saveButton}</SheetActions> : <div className="flex justify-end">{saveButton}</div>}
      </div>
  );
}

/** この部品が持つ項目だけを送る。GPU の電力・静音（設定 →「静かさと電力」）と、AI アシスタントの名前・圧縮・
 *  Deep Research（設定 →「AI の使い方」）は別の画面で変えるので、ここから古い値で上書きしない。 */
function sheetPatch(policy: RuntimePolicy): Partial<RuntimePolicy> {
  const { amd_gpu: _gpu, assistant_name: _name, compaction: _compaction, deep_research: _research, chat: _chat, ...rest } = policy;
  return rest;
}

export function L({ label, children }: { label: string; children: React.ReactNode }) {
  return <label className="block"><span className="mb-1 block text-xs font-medium text-zinc-500">{label}</span>{children}</label>;
}

const ADDON_GPU_MODES: Array<{ v: AddonGpuPolicy["mode"]; label: string; hint: string }> = [
  { v: "auto", label: "自動（推奨）", hint: "LLM が推論していなければ降ろして GPU で生成し、終わったら載せ直します。推論中（OpenCode のサブエージェントなど）は待たずに RAM で生成します。" },
  { v: "swap", label: "GPU 優先（入れ替え）", hint: "必ず GPU で生成します。走っている推論が終わるのを待って LLM を降ろし、生成中に来た LLM の要求は終わるまで待たせます。" },
  { v: "llm_first", label: "LLM 優先（降ろさない）", hint: "LLM は降ろしません。画像・音楽は RAM（CPU）で生成するか、GPU が空くまで待ちます。会話は止まりませんが生成は遅くなります。" },
];

/** MediaForge / SonicForge が GPU を要るとき、常駐 LLM をどう譲るか。 */
function AddonGpuSettingsGroup({ policy, state, expert, onChange }: {
  policy: RuntimePolicy;
  state: RuntimeEnvironment["addon_gpu_state"];
  expert: boolean;
  onChange: (value: AddonGpuPolicy) => void;
}) {
  const g = policy.addon_gpu ?? DEFAULT_ADDON_GPU;
  const input = "min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
  const set = (patch: Partial<AddonGpuPolicy>) => onChange({ ...g, ...patch });
  const mode = ADDON_GPU_MODES.find((m) => m.v === g.mode) ?? ADDON_GPU_MODES[0];
  const reload = RELOAD_SECONDS[policy.selected_runtime];
  return (
    <SettingsGroup title="Add-on への GPU の譲り方" description="画像（MediaForge）や音楽（SonicForge）の生成が GPU を要るとき、常駐している LLM をどうするか">
      <L label="方針">
        <select aria-label="方針" value={g.mode} onChange={(e) => set({ mode: e.target.value as AddonGpuPolicy["mode"] })} className={input}>
          {ADDON_GPU_MODES.map((m) => <option key={m.v} value={m.v}>{m.label}</option>)}
        </select>
      </L>
      <p className="text-[11px] leading-relaxed text-zinc-500">{mode.hint}どの方針でも、走っている推論は切りません。</p>
      {expert && g.mode !== "llm_first" && (
        <>
          <Toggle label="生成が終わったら LLM を載せ直す" hint="切ると、次に LLM を使うときに載せ直します"
            value={g.restore} onChange={(v) => set({ restore: v })} />
          <div className="grid gap-2 sm:grid-cols-2">
            <L label="載せ直すまでの間">
              <PresetOrCustom value={g.restore_delay_sec} presets={[0, 15, 30, 60, 120].map((v) => ({ v, label: `${v}秒` }))} placeholder="15"
                onChange={(v) => set({ restore_delay_sec: Math.max(0, Math.min(600, Number(v ?? 15))) })} />
            </L>
            <L label="貸す時間の上限">
              <PresetOrCustom value={g.max_lend_sec} presets={[600, 1800, 3600, 7200].map((v) => ({ v, label: `${v / 60}分` }))} placeholder="1800"
                onChange={(v) => set({ max_lend_sec: Math.max(60, Math.min(7200, Number(v ?? 1800))) })} />
            </L>
          </div>
        </>
      )}
      {expert && <>
      <ul className="space-y-0.5 text-[11px] text-zinc-600 dark:text-zinc-300">
        <li>画像 1 枚（FLUX.2 Klein）: GPU を借りて約11秒 ／ LLM が載ったままだと 14〜235 秒</li>
        <li>{RUNTIME_LABEL[policy.selected_runtime] ?? policy.selected_runtime} の載せ直し: {reload ?? "—"}</li>
      </ul>
      <p className="text-[11px] leading-relaxed text-zinc-500">
        目安: 音楽や枚数の多い画像は「自動」か「GPU 優先」が速い。載せ直しが重い Strata / Maya で画像を数枚だけ作るなら、「LLM 優先」の方が全体では早く済みます（画像の差は数秒、載せ直しは約1分）。
      </p>
      </>}
      {state?.lending && (
        <p className="rounded-lg bg-amber-50 px-2 py-1 text-[11px] text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          いま Add-on へ GPU を貸しています（{state.lent.map((x) => x.alias).join("、")}）{state.waiting_llm_requests ? `。LLM の要求 ${state.waiting_llm_requests} 件が待っています` : ""}
        </p>
      )}
    </SettingsGroup>
  );
}

/** モデルの載せ替えの調停。別のモデルの要求がどれだけ早く優先されるか・次のモデルの先読み。 */
function SwapSchedulerSettingsGroup({ policy, onChange }: {
  policy: RuntimePolicy;
  onChange: (value: SwapSchedulerPolicy) => void;
}) {
  const g = policy.swap_scheduler ?? DEFAULT_SWAP_SCHEDULER;
  const set = (patch: Partial<SwapSchedulerPolicy>) => onChange({ ...g, ...patch });
  return (
    <SettingsGroup title="モデルの載せ替え" description="別々のモデルの要求が重なったときの順番。要求は断らず、待たせてから載せ替えます">
      <L label="優先度の上がる速さ（秒）">
        <PresetOrCustom value={g.aging_seconds} presets={[10, 30, 60, 120, 300].map((v) => ({ v, label: `${v}秒` }))} placeholder="30"
          onChange={(v) => set({ aging_seconds: Math.max(5, Math.min(600, Number(v ?? 30))) })} />
      </L>
      <p className="text-[11px] leading-relaxed text-zinc-500">
        いま載っているモデルを続ける点数と、待っている別のモデルの点数（待っている数 ＋ 最も古い待ち秒 ÷ この秒数、を載せ替えの見込み秒で割る）を比べます。
        小さいほど、少ない待ちでも早く載せ替えます。実行中の要求は切りません。
      </p>
      <Toggle label="次のモデルの重みを先に読む" hint="メモリに余裕（重み ＋ 8 GiB）があるときだけ、載せ替えの待ちを短くします"
        value={g.prefetch} onChange={(v) => set({ prefetch: v })} />
    </SettingsGroup>
  );
}
