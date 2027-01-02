/** Settings →「別の機械」: ゲートウェイが振り分け先にできる別の機械（Mac mini・ゲーム用 PC など）の登録（2026-12-03）。
 *  普段は一覧と状態だけ。宛先・信頼の詳細・枠・遅延・直近の振り分けはエキスパートで開く。鍵は暗号化して保存し、画面には出さない。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ConfirmDialog, Skeleton } from "../../components/ui";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";
import {
  type HubView, type InferenceNode, type NodeGpu, type NodeCreateBody, type NodeStatus, createNode, deleteNode, fetchNodes, nodesKey, patchNode, probeNode,
} from "../../api/inferenceNodes";
import { Link } from "react-router-dom";
import { NodePairing } from "./NodePairing";
import { NodeFetchLine } from "./NodeCache";
import { RemoteExpert, RemoteMarks, RemotePowerMenu, isRemoteReady } from "./NodeRemote";
import { HomeHubSettings, PowerLimit, WakeButton, WakeFailure, WakeFields, WakeSettings } from "./NodeWake";
import { MOOD, MoodDot, moodOf, moodText } from "../machines/MachineParts";
import { usePrefs } from "../../api/placement";
import { ExpertBadge, RelatedLinks, SettingRow, SettingRows, SettingsCard, SwitchRow, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

const STATUS: Record<NodeStatus, { label: string; tone: string }> = {
  // 応答しない機械（asleep・down）と、起こしている機械の言葉と形は、様子の表（features/machines/mood.ts）から。ここは色だけ
  asleep: { label: MOOD.silent.word, tone: "bg-sky-500/15 text-sky-700 dark:text-sky-300" },
  waking: { label: MOOD.waking.word, tone: "bg-amber-500/15 text-amber-700 dark:text-amber-300" },
  up: { label: "使える", tone: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" },
  busy: { label: "使用中（外れています）", tone: "bg-amber-500/15 text-amber-700 dark:text-amber-300" },
  down: { label: MOOD.silent.word, tone: "bg-amber-500/15 text-amber-700 dark:text-amber-300" },
  cooldown: { label: "一時的に外れています", tone: "bg-amber-500/15 text-amber-700 dark:text-amber-300" },
  unknown: { label: "未確認", tone: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300" },
  warming: { label: "起動中…（冷えた起動を待っています）", tone: "bg-amber-500/15 text-amber-700 dark:text-amber-300" },
  blocked: { label: "使えません（上限・鍵）", tone: "bg-amber-500/15 text-amber-700 dark:text-amber-300" },
  disabled: { label: "無効", tone: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300" },
};
const TRUST: Record<string, string> = { local: "この機械", home_lan: "手元（自分の機械）", external: "外部扱い" };
const btn = "min-h-10 whitespace-nowrap rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";
const BLANK: NodeCreateBody = { name: "", base_url: "", api_key: "", kind: "linux", trust: "external", trust_ack: false, on_demand: false, slots: 0 };

export function InferenceNodesSettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const { data, isError } = useQuery({ queryKey: nodesKey, queryFn: fetchNodes, refetchInterval: (q) => (q.state.data?.nodes.some((n) => n.status === "waking") ? 3000 : 15000) });
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState<NodeCreateBody>(BLANK);
  const refresh = () => qc.invalidateQueries({ queryKey: nodesKey });
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "操作できませんでした", "error");
  const create = useMutation({
    mutationFn: () => createNode({ ...form, trust: form.trust_ack ? "home_lan" : "external" }),
    onSuccess: (n) => { refresh(); setAdding(false); setForm(BLANK); show(`${n.name} を登録しました`); },
    onError: fail,
  });

  if (isError) return <p className="text-sm text-zinc-500">別の機械の一覧を読み込めませんでした。</p>;
  if (!data) return <Skeleton className="h-48 rounded-2xl" />;
  const all = [data.local, ...data.nodes];
  const set = (patch: Partial<NodeCreateBody>) => setForm((f) => ({ ...f, ...patch }));
  return (
    <div className="space-y-4" data-testid="inference-nodes">
      <SettingsCard title="別の機械" description="この機械のほかに、AI ゲートウェイが仕事を振り分けられる機械（Mac mini・ゲーム用 PC など）を登録します。鍵はこの機械に暗号化して保存し、画面には出しません。"
        action={<button type="button" className={`${btn} bg-accent-600 text-white`} onClick={() => setAdding((v) => !v)}>{adding ? "閉じる" : "機械を追加"}</button>}>
        <ul className="space-y-2">
          {all.map((n) => <NodeRow key={n.id} node={n} expert={expert} onChanged={refresh} hub={data.homehub} />)}
        </ul>
        {data.nodes.length === 0 && <p className={`mt-3 ${settingsHintClass}`} data-node-power>まだ別の機械は登録されていません。今は、この機械のモデルだけを使っています。起こす・眠らせる・電源を切るは、機械をつなぐと、その機械の所に出ます。</p>}
      </SettingsCard>
      {adding && (
        <SettingsCard title="機械を追加" testId="inference-node-form" description="相手の機械の画面で「つなぐ」を押して出る、6 桁の番号を入れるだけです。">
          <NodePairing onDone={() => setAdding(false)} />
        </SettingsCard>
      )}
      {adding && expert && (
        <SettingsCard title="手で入力して登録" testId="inference-node-manual" badge={<ExpertBadge />} description="6 桁でつなげない機械（Mac mini の llama-server など）を、宛先と鍵を直接入れて登録します。">
          <SettingRows>
            <SettingRow label="名前" htmlFor="node-name"><input id="node-name" className={settingsInputClass} value={form.name} onChange={(e) => set({ name: e.target.value })} placeholder="Mac mini" /></SettingRow>
            <SettingRow label="宛先（OpenAI 互換）" htmlFor="node-url" hint="https://… か Tailscale の住所。設定 egress.lan_allowed_hosts に書いた LAN の宛先だけ受けます">
              <input id="node-url" className={settingsInputClass} value={form.base_url} onChange={(e) => set({ base_url: e.target.value })} placeholder="https://mac-mini.tailnet:8080/v1" />
            </SettingRow>
            <SettingRow label="鍵（Bearer）" htmlFor="node-key"><input id="node-key" type="password" autoComplete="off" className={settingsInputClass} value={form.api_key} onChange={(e) => set({ api_key: e.target.value })} /></SettingRow>
            {expert && (
              <SettingRow label="証明書のピン（sha256）" htmlFor="node-pin" hint="自己署名の https（ノードの代理）のとき、代理が表示する値。空なら CA の検証。ピンも CA の検証も無い https は手元に数えません">
                <input id="node-pin" className={settingsInputClass} value={form.tls_fingerprint ?? ""} onChange={(e) => set({ tls_fingerprint: e.target.value })} />
              </SettingRow>
            )}
            <SettingRow label="種類" htmlFor="node-kind">
              <select id="node-kind" className={settingsSelectClass} value={form.kind} onChange={(e) => set({ kind: e.target.value as "linux" | "mac" })}>
                <option value="linux">Linux</option><option value="mac">Mac</option>
              </select>
            </SettingRow>
            <SwitchRow label="使えるときだけ使う（ゲーム用 PC など）" hint="応答が無い・使用中・遅すぎるときは、すぐ外します" checked={form.on_demand} onChange={(v) => set({ on_demand: v })} ariaLabel="使えるときだけ" />
            <SwitchRow label="自分の機械として使う（守る資料も扱う）" checked={form.trust_ack} onChange={(v) => set({ trust_ack: v })} ariaLabel="自分の機械"
              hint="家の LAN にある自分の機械だけ。鍵と暗号化した通信が無いときは、チェックしても外部扱いのままです" />
          </SettingRows>
          {expert && <div className="mt-3"><WakeFields value={form.power ?? {}} onChange={(power) => set({ power })} idPrefix="node-new" hub={data.homehub} /></div>}
          <button type="button" className={`${btn} mt-3 bg-accent-600 text-white`} disabled={!form.name.trim() || !form.base_url.trim() || create.isPending} onClick={() => create.mutate()}>登録して確かめる</button>
        </SettingsCard>
      )}
      {expert && (
        <SettingsCard title="家のハブ（QnapHomeHub）" testId="homehub-card" badge={<ExpertBadge />}
          description="ハブの SwitchBot が機械の電源ボタンを押して起こします。Wi-Fi だけで Wake-on-LAN が効かない機械も、電源を切った状態から起こせます。設定に 1 回つなぐだけです。">
          <HomeHubSettings hub={data.homehub} onChanged={refresh} />
        </SettingsCard>
      )}
      <RelatedLinks items={[{ label: "会話やほかの仕事を、どの機械で動かすか・ほかの機械に許可を頼む", where: "仕事の配り方", to: "/settings/placement" }]} />
      {expert && data.decisions.length > 0 && (
        <SettingsCard title="直近の振り分け" badge={<ExpertBadge />}>
          <ul className="space-y-0.5 font-mono text-[11px] text-zinc-500">
            {data.decisions.slice(-10).reverse().map((d, i) => (
              <li key={i}>{d.at} {d.model} → {d.chosen ?? `（${d.skipped} は使えず次へ）`}{d.confidential ? " ・守る資料" : ""}</li>
            ))}
          </ul>
        </SettingsCard>
      )}
      <p className={settingsHintClass} data-runpod-link>
        RunPod（外部の GPU）の API キー・1 日の上限は <Link className="font-semibold text-accent-700 underline dark:text-accent-400" to="/settings/runpod">外部の GPU（RunPod）</Link> の設定で。
      </p>
      <ExpertHint items={["手で入力して登録（宛先・鍵・ピン）・宛先・信頼の詳細・枠・遅延・起こし方の設定（Wake-on-LAN・家のハブ・MAC・送り先・自動の起こし）・家のハブのつなぎ・直近の振り分け"]} />
    </div>
  );
}

const gb = (mb: number) => (mb / 1024).toFixed(1);

/** GPU・VRAM の空き・読み込み済みのモデルを 1 〜 2 行で出す（普段の画面）。ノードが何も返さなければ何も出さない。 */
function NodeGpuLine({ gpu, loaded }: { gpu?: NodeGpu | null; loaded?: string[] | null }) {
  const hasVram = typeof gpu?.vram_total_mb === "number" && gpu.vram_total_mb > 0 && typeof gpu.vram_used_mb === "number";
  const free = hasVram ? (gpu.vram_free_mb ?? Math.max(0, (gpu.vram_total_mb as number) - (gpu.vram_used_mb as number))) : null;
  const parts = [
    gpu?.name ?? gpu?.vendor ?? (hasVram ? "GPU" : null),
    hasVram ? `VRAM ${gb(gpu.vram_used_mb as number)}/${gb(gpu.vram_total_mb as number)} GB（空き ${gb(free as number)} GB）` : null,
    typeof gpu?.busy_percent === "number" ? `使用率 ${gpu.busy_percent}%` : null,
    typeof gpu?.temperature_c === "number" ? `${Math.round(gpu.temperature_c)}℃` : null,
  ].filter(Boolean);
  if (parts.length === 0 && !loaded) return null;
  return (
    <div className="mt-1 space-y-0.5 text-xs text-zinc-500" data-testid="node-gpu-line">
      {parts.length > 0 && <p className="break-words">{parts.join("・")}</p>}
      {loaded && <p className="break-words">読み込み済み: {loaded.join(", ") || "なし"}</p>}
    </div>
  );
}

function NodeRow({ node, expert, onChanged, hub }: { node: InferenceNode; expert: boolean; onChanged: () => void | Promise<void>; hub?: HubView }) {
  const show = useToasts((s) => s.show);
  const [removing, setRemoving] = useState(false);
  const isLocal = node.id === "local";
  const status = STATUS[node.status];
  // 応答しない・起こしている機械は、休ませた記録（rest）で言い分ける。使える機械は、今までどおりの札
  const mood = moodOf(node.status === "asleep" || node.status === "down" || node.status === "waking" ? node.status : "", node.rest);
  const seen = { rest_text: node.rest_text, seen_at: node.seen_at, now: Date.now() / 1000 };
  const chosen = usePrefs().data?.chosen.wake;
  const keep = useMutation({ mutationFn: (on: boolean) => patchNode(node.id, { power: { keep_asleep: on } }), onSuccess: onChanged, onError: (e) => show(e instanceof Error ? e.message : "操作できませんでした", "error") });
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "操作できませんでした", "error");
  const probe = useMutation({ mutationFn: () => probeNode(node.id), onSuccess: onChanged, onError: fail });
  const remove = useMutation({ mutationFn: () => deleteNode(node.id), onSuccess: () => { setRemoving(false); onChanged(); show(`${node.name} を削除しました`); }, onError: fail });
  const trust = useMutation({
    mutationFn: (ack: boolean) => patchNode(node.id, { trust: ack ? "home_lan" : "external", trust_ack: ack }),
    onSuccess: onChanged, onError: fail,
  });
  const enable = useMutation({ mutationFn: () => patchNode(node.id, { enabled: !node.enabled }), onSuccess: onChanged, onError: fail });
  return (
    <li className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700" data-testid={`node-${node.id}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <p className="min-w-0 grow basis-48 text-sm font-semibold">
          {node.name}
          <span data-node-state={mood === "ready" ? node.status : mood} title={mood === "ready" ? undefined : moodText(mood, seen)}
            className={`ml-2 inline-flex max-w-full items-center gap-1 rounded-full px-2 py-0.5 align-middle text-[11px] font-normal ${mood === "resting" ? STATUS.asleep.tone : status.tone}`}>
            {mood !== "ready" && <MoodDot mood={mood} />}{mood === "ready" ? status.label : moodText(mood, { short: true })}</span>
          <RemoteMarks node={node} />
          {node.busy_reason && node.status === "busy" && !node.remote?.agent && <span className="ml-2 text-[11px] font-normal text-zinc-500">（{node.busy_reason === "gaming" ? "ゲーム中" : node.busy_reason}）</span>}
        </p>
        {!isLocal && (
          <div className="flex flex-wrap gap-2">
            <WakeButton node={node} onChanged={onChanged} />
            {isRemoteReady(node) && <RemotePowerMenu node={node} onChanged={onChanged} />}
            <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} onClick={() => probe.mutate()} disabled={probe.isPending}>今すぐ確認</button>
            {expert && <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} onClick={() => enable.mutate()}>{node.enabled ? "無効にする" : "有効にする"}</button>}
            <button type="button" className={`${btn} bg-zinc-100 text-red-600 dark:bg-zinc-800`} onClick={() => setRemoving(true)}>削除</button>
          </div>
        )}
      </div>
      <p className="mt-1 text-xs text-zinc-500">
        {isLocal ? "この機械のモデル" : node.kind === "mac" ? "Mac" : "Linux"}・モデル {node.models.length} 個・枠の空き {Math.max(0, node.slots_total - node.slots_busy)} / {node.slots_total}
        {node.effective_trust === "external" && !isLocal && <span className="ml-1 text-amber-700 dark:text-amber-300">・守る資料には使いません</span>}
      </p>
      <NodeGpuLine gpu={node.gpu} loaded={node.loaded} />
      <NodeFetchLine fetch={node.fetch} />
      {(mood === "silent" || mood === "unreachable") && <p className="mt-1 text-xs text-zinc-600 dark:text-zinc-300" data-node-rest>{moodText(mood, seen)}</p>}
      {/* 休ませた機械が応答しないのは、思ったとおりの事（失敗の色で出さない） */}
      {node.last_error && node.status !== "up" && node.status !== "waking" && mood !== "resting" && <p className="mt-1 text-xs text-red-600">{node.last_error}</p>}
      <WakeFailure node={node} />
      {expert && !isLocal && (
        <div className="mt-2 space-y-1 border-t border-zinc-100 pt-2 text-xs text-zinc-500 dark:border-zinc-800">
          <p className="break-all font-mono">{node.base_url}</p>
          <p>区分: {TRUST[node.effective_trust]}{node.trust_reason ? `（${node.trust_reason}）` : ""}・鍵 {node.has_key ? "あり" : "なし"}・通信 {node.secure_transport ? (node.tls_pinned ? "暗号化（ピン留め）" : "暗号化") : "暗号化なし"}
            ・遅延 {node.latency_ms ?? "-"} ms{node.on_demand ? "・使えるときだけ" : ""}</p>
          {node.switching && <p>モデルを切り替え中です。</p>}
          {node.info && <p>機械: {[node.info.name, node.info.os, node.info.version, node.info.roles?.join("・")].filter(Boolean).join(" / ")}</p>}
          {node.model_info && node.model_info.length > 0 && (
            <ul className="font-mono text-[11px]">
              {node.model_info.map((m) => <li key={m.id} className="break-all">{m.id}（{m.kind}{m.loaded ? "・読み込み済み" : ""}{m.context_length ? `・ctx ${m.context_length}` : ""}{m.embedding_dim ? `・${m.embedding_dim} 次元` : ""}）</li>)}
            </ul>
          )}
          <SwitchRow label="自分の機械として使う（守る資料も扱う）" checked={node.trust === "home_lan"} onChange={(v) => trust.mutate(v)} ariaLabel={`${node.name} を自分の機械にする`}
            hint="宛先か鍵を変えると取り消されます" />
          <section data-node-power aria-label={`${node.name} の電源`} className="rounded-xl">
            <p className="pt-2 text-xs font-semibold text-zinc-700 dark:text-zinc-300">電源（起こす・眠らせる・切る）</p>
            <PowerLimit node={node} />
            {/* 「まかせ方」を選んだ後だけに効く、機械ごとの例外（選ぶ前は、下の「休んでいたら自動で起こす」が効く） */}
            {chosen && node.power.wake !== "none" && <SwitchRow label="この機械は、自動では起こさない" ariaLabel={`${node.name} は、自動では起こさない`} checked={!!node.power.keep_asleep} disabled={keep.isPending} onChange={(on) => keep.mutate(on)}
              hint={<>人が頼んだ仕事でも、起こす前に聞きます。予約した仕事と、控えへの写しでは起こします。ほかの機械は <Link className="font-semibold text-accent-700 underline dark:text-accent-400" to="/settings/prefs">まかせ方</Link> の「休んでいる機械」のとおりです。</>} />}
            <WakeSettings node={node} onChanged={onChanged} hub={hub} />
          </section>
          <RemoteExpert node={node} />
        </div>
      )}
      {removing && <ConfirmDialog title={`${node.name} を削除しますか`} message="登録だけを消します。機械そのものには何もしません。" confirmLabel="削除" busy={remove.isPending} onConfirm={() => remove.mutate()} onClose={() => setRemoving(false)} />}
    </li>
  );
}
