/** 作業（用途）ごとに「どの機械で動かすか」の部品（2026-12-21。設計: ~/ControlDeck-評価/計算の場所-設計-20261221.md）。
 *  モデルは、この PC でも別の機械（ゲーム PC・Mac mini など）でも使える。作業ごとに、どの機械で動かすか・だめなら次はどこか・どんな状況のときだけかを選ぶ。
 *  ふだんは 1 つの選択（自動・この PC だけ・機械を優先・機械だけ）。エキスパートで、候補の順番・条件・最後の手段を編集する。
 *  判断はゲートウェイ 1 か所（呼び手は用途を名乗るだけ）。守る資料・鍵の会話は手元の機械だけ（外部の機械では断る）。
 *  変える場所は「仕事の配り方」の AI の行から開く一覧だけ（UsagePlacementList）。入り切りの行（UsageRows.tsx）には、今の値と行き先を出す（UsageMachine）。
 *  機械の状態は「AI を動かす場所 › 別の機械」。 */
import { useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";
import { ExpertBadge, FoldButton, SettingsCard, foldBodyClass, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

type Mode = "auto" | "local" | "prefer" | "only" | "custom";
interface Candidate { node: string; model: string; when: string[] }
interface Placement { mode: Mode; node: string; model: string; chain: Candidate[]; last: string; effective_from?: string }
export interface PlacementUsage { id: string; parent: string; label: string; description: string; expert: boolean; group: string; placement: Placement }
interface NodeChoice { id: string; name: string; kind: string; hand: boolean; status: string; models: string[]; loaded?: string[]; note?: string }
interface Ledger { id: string; name: string; kind: string; status: string; game: boolean; busy_reason: string; slots_total: number; slots_busy: number; models: string[]; age_s: number | null; fresh: boolean; last_error: string; ema_ms: number | null; source?: string }
interface Listing { usages: PlacementUsage[]; nodes: NodeChoice[]; ledger: Ledger[]; conditions: { id: string; label: string }[]; lasts: string[] }

const KEY = ["models", "usage-placement"];
/** どの作業の指定も無いときの場所。「仕事の配り方」の AI の行がこれを変える。 */
const DEFAULT_USAGE = "other";
const LAST_LABEL: Record<string, string> = { auto: "今の動き（この PC を優先し、だめなら別の機械）", local: "この PC", wait: "待つ（あとで再試行・この PC へは回さない）", refuse: "断る（待たない）" };
const label = (n: NodeChoice) => `${n.name}${n.kind === "mac" ? "（Mac）" : ""}`;
const smallBtn = "min-h-11 min-w-11 rounded-xl border border-zinc-300 px-3 text-sm disabled:opacity-40 dark:border-zinc-700";

export function usePlacement(enabled = true) {
  return useQuery({ queryKey: KEY, queryFn: () => api<Listing>("/models/usage-placement"), refetchInterval: 15000, enabled });
}

<<<<<<< HEAD
/** まとめて選ぶときに書く用途。コード・子エージェント・調査は「親に従う」へ戻し、会話の機械と一緒に動かす。 */
const TOGETHER = ["assistant", "nexarch"];
const FOLLOWERS = ["opencode", "subagent", "research"];

/** 会話・コード・Nexarch・調査を、一度でまとめて 1 つの機械へ向ける。下の「作業ごと」の割り当てへ書くだけで、別の設定は持たない。 */
export function QuickPlacementCard({ data }: { data: Listing }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const of = (id: string) => data.usages.find((u) => u.id === id)?.placement;
  const save = useMutation({
    mutationFn: async ({ node, model }: { node: string; model: string }) => {
      const put = (id: string, body: Record<string, unknown>) => api(`/models/usage-placement/${encodeURIComponent(id)}`, { method: "PUT", json: body });
      for (const id of TOGETHER) await put(id, node ? { mode: "prefer", node, model } : { mode: "auto", node: "", model: "" });
      for (const id of FOLLOWERS) if (of(id)?.mode !== "auto") await put(id, { mode: "auto", node: "", model: "" });
    },
    onSuccess: () => show("まとめて切り替えました"),
    onError: (e) => show(e instanceof Error ? `途中で止まりました: ${e.message}` : "保存できませんでした", "error"),
    onSettled: () => { void qc.invalidateQueries({ queryKey: KEY }); void qc.invalidateQueries({ queryKey: ["model-choices"] }); },
  });
  const hands = data.nodes.filter((n) => n.hand && n.models.length > 0);
  if (hands.length === 0) return null;
  const main = of("assistant");
  const same = FOLLOWERS.every((id) => (of(id)?.mode ?? "auto") === "auto")
    && TOGETHER.every((id) => { const p = of(id); return p?.mode === main?.mode && p?.node === main?.node && p?.model === main?.model; });
  const value = same && main?.mode === "auto" ? "local" : same && main?.mode === "prefer" ? main.node : "";
  const node = hands.find((n) => n.id === value);
  const best = (n: NodeChoice) => n.loaded?.find((m) => n.models.includes(m)) ?? n.models[0];
  return (
    <SettingsCard title="まとめて機械を選ぶ" testId="quick-placement"
      description="AI アシスタント（会話・コード・調査）と Nexarch を、選んだ機械の LLM で動かします。使えないときはこの機械で動きます。道具とファイルはこの機械のままです。">
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="まとめて動かす機械" className={settingsSelectClass} value={value} disabled={save.isPending}
          onChange={(e) => { const n = hands.find((x) => x.id === e.target.value); save.mutate({ node: n?.id ?? "", model: n ? best(n) : "" }); }}>
          {value === "" && <option value="">作業ごとに違います（下の表）</option>}
          <option value="local">この機械（自動）</option>
          {hands.map((n) => <option key={n.id} value={n.id}>{label(n)}</option>)}
        </select>
        {node && (
          <select aria-label="まとめて使うモデル" className={settingsSelectClass} value={main?.model ?? ""} disabled={save.isPending}
            onChange={(e) => save.mutate({ node: node.id, model: e.target.value })}>
            <option value="">依頼のモデルのまま</option>
            {node.models.map((m) => <option key={m} value={m}>{m}{node.loaded?.includes(m) ? "（読み込み済み）" : ""}</option>)}
          </select>
        )}
      </div>
      {node && <p className={`mt-2 ${settingsHintClass}`} data-testid="quick-placement-status">{label(node)}: {node.note || (STATUS_LABEL[node.status] ?? node.status)}</p>}
    </SettingsCard>
=======
/** 「仕事の配り方」の AI の行から開く、作業ごとの一覧。入り切り・検索から、これを目当てに来たときは開いておく。 */
export function UsagePlacementList() {
  const { data } = usePlacement();
  const expert = useExpert();
  const sent = /usage-(row|placement)/.test((useLocation().state as { anchor?: string } | null)?.anchor ?? "");
  const [open, setOpen] = useState(sent);
  if (!data) return null;
  const set = data.usages.filter((u) => u.id !== DEFAULT_USAGE && u.placement.mode !== "auto");
  const shown = data.usages.filter((u) => u.id !== DEFAULT_USAGE && (expert || !u.expert || u.placement.mode !== "auto" || sent));
  return (
    <div className="mt-1" data-testid="usage-placement">
      <FoldButton open={open} onToggle={() => setOpen((v) => !v)} label="作業ごとに変える" value={set.length > 0 ? `${set.length} 件を指定中` : "指定なし"} />
      {open && (
        <div className={foldBodyClass}>
          <p className={settingsHintClass}>ここで決めた作業は、上の選び方より先に使います。「だけ」にした機械が使えないとき（ゲーム中・寝ている・モデルが無い）は、この PC へ回さず、理由を出して待ちます。</p>
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {shown.map((u) => <li key={u.id} className="py-3 last:pb-0"><p className="text-sm">{u.label}</p>{expert && <p className={settingsHintClass}>{u.description}</p>}<PlacementControl usage={u} data={data} /></li>)}
          </ul>
        </div>
      )}
    </div>
  );
}

/** 入り切りの行に出す、今の「動かす機械」と、変える場所への行き先。 */
export function UsageMachine({ usage: u, data }: { usage: PlacementUsage; data: Listing }) {
  const { mode, node, effective_from: from } = u.placement;
  const name = data.nodes.find((n) => n.id === node)?.name ?? "登録の消えた機械";
  const text = mode === "auto" ? (from && from !== u.id ? "親に従う" : "自動") : mode === "local" ? "この PC だけ" : mode === "prefer" ? `${name} を優先` : mode === "only" ? `${name} だけ` : "順番と条件を指定";
  return (
    <Link to="/settings/placement" state={{ anchor: `[data-usage-row='${u.id}']` }} data-usage-machine={u.id} aria-label={`${u.label}を動かす機械: ${text}。変える`}
      className="-mx-1 flex min-h-11 max-w-full items-center gap-2 rounded-lg px-1 text-xs hover:bg-zinc-100 dark:hover:bg-zinc-800/70">
      <span className="st-uplace-k shrink-0 text-zinc-500 dark:text-zinc-400">動かす機械</span>
      <span className="min-w-0 break-words font-medium text-zinc-700 dark:text-zinc-200">{text}</span>
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0 text-zinc-400" aria-hidden><path d="m9 6 6 6-6 6" /></svg>
    </Link>
>>>>>>> feat/work-uses
  );
}

/** 作業 1 つの「動かす機械」。選んだらその場で保存する。 */
function PlacementControl({ usage: u, data }: { usage: PlacementUsage; data: Listing }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const save = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Record<string, unknown> }) => api(`/models/usage-placement/${encodeURIComponent(id)}`, { method: "PUT", json: body }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: KEY }); show("割り当てを保存しました"); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  const p = u.placement;
  const value = p.mode === "prefer" || p.mode === "only" ? `${p.mode}:${p.node}` : p.mode;
  const node = data.nodes.find((n) => n.id === p.node);
  const inherited = p.mode === "auto" && u.parent && p.effective_from && p.effective_from !== u.id;
  const change = (next: string) => {
    const [mode, id = ""] = next.split(":");
    const first = data.nodes.find((n) => n.id === id)?.models[0] ?? "";
    save.mutate({ id: u.id, body: { mode, node: id, model: mode === "prefer" || mode === "only" ? first : "" } });
  };
  return (
    <div data-usage-row={u.id} className="mt-1">
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={`up-${u.id}`} className="min-w-0 flex-1 basis-24 text-xs text-zinc-500 dark:text-zinc-400">動かす機械</label>
        <select id={`up-${u.id}`} aria-label={`${u.label}の場所`} className={settingsSelectClass} value={value} disabled={save.isPending}
          onChange={(e) => change(e.target.value)}>
          <option value="auto">{inherited ? "親に従う" : "自動（この PC を優先）"}</option>
          <option value="local">この PC だけ</option>
          {data.nodes.map((n) => <option key={`p${n.id}`} value={`prefer:${n.id}`}>{label(n)} を優先（だめならこの PC）</option>)}
          {data.nodes.map((n) => <option key={`o${n.id}`} value={`only:${n.id}`}>{label(n)} だけ</option>)}
          {p.mode === "custom" && <option value="custom">細かい設定（下で編集）</option>}
        </select>
        {node && (p.mode === "prefer" || p.mode === "only") && (
          <select aria-label={`${u.label}のモデル`} className={settingsSelectClass} value={p.model} disabled={save.isPending}
            onChange={(e) => save.mutate({ id: u.id, body: { mode: p.mode, node: p.node, model: e.target.value } })}>
            <option value="">依頼のモデルのまま</option>
            {node.models.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        )}
      </div>
      {node && !node.hand && <p className={settingsHintClass}>外部の機械（守る資料・鍵の会話では使いません）</p>}
      {expert && <ChainEditor usage={u} data={data} busy={save.isPending} onSave={(chain, last) => save.mutate({ id: u.id, body: { chain, last } })} />}
    </div>
  );
}

/** 用途 1 つの「代わりの順番」の編集（エキスパート）。上から見て、条件に合い使える最初の機械へ送る。最後の手段は候補が全部だめなときの動き。 */
function ChainEditor({ usage, data, busy, onSave }: { usage: PlacementUsage; data: Listing; busy: boolean; onSave: (chain: Candidate[], last: string) => void }) {
  const [open, setOpen] = useState(false);
  const [chain, setChain] = useState<Candidate[]>(usage.placement.chain);
  const [last, setLast] = useState(usage.placement.last);
  const nodeOf = (id: string) => data.nodes.find((n) => n.id === id);
  const move = (i: number, d: number) => setChain((c) => { const n = [...c]; [n[i], n[i + d]] = [n[i + d], n[i]]; return n; });
  const patch = (i: number, p: Partial<Candidate>) => setChain((c) => c.map((x, k) => (k === i ? { ...x, ...p } : x)));
  const toggle = (i: number, id: string) => patch(i, { when: chain[i].when.includes(id) ? chain[i].when.filter((w) => w !== id) : [...chain[i].when, id] });
  return (
    <div className="mt-2">
      <button type="button" className="min-h-11 text-xs text-accent-700 underline dark:text-accent-300" aria-expanded={open} data-chain-toggle={usage.id}
        onClick={() => { setChain(usage.placement.chain); setLast(usage.placement.last); setOpen((v) => !v); }}>
        {open ? "順番と条件を閉じる" : `順番と条件（候補 ${usage.placement.chain.length} 件・最後は${LAST_LABEL[usage.placement.last]?.split("（")[0] ?? usage.placement.last}）`}
      </button>
      {open && (
        <div className="mt-2 space-y-2 rounded-2xl border border-zinc-200 p-3 dark:border-zinc-800" data-chain-editor={usage.id}>
          <p className={settingsHintClass}>上から順に、使える最初の機械へ送ります。条件に合わない・使えない候補は飛ばします。</p>
          {chain.map((c, i) => {
            const node = nodeOf(c.node);
            return (
              <div key={i} className="space-y-2 rounded-xl bg-zinc-50 p-2 dark:bg-zinc-900" data-chain-item>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs text-zinc-500">{i + 1}.</span>
                  <select aria-label={`候補 ${i + 1} の機械`} className={settingsSelectClass} value={c.node} onChange={(e) => patch(i, { node: e.target.value, model: "" })}>
                    {data.nodes.map((n) => <option key={n.id} value={n.id}>{label(n)}</option>)}
                  </select>
                  <select aria-label={`候補 ${i + 1} のモデル`} className={settingsSelectClass} value={c.model} onChange={(e) => patch(i, { model: e.target.value })}>
                    <option value="">依頼のモデルのまま</option>
                    {(node?.models ?? []).map((m) => <option key={m} value={m}>{m}</option>)}
                  </select>
                  <button type="button" className={smallBtn} aria-label={`候補 ${i + 1} を上へ`} disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
                  <button type="button" className={smallBtn} aria-label={`候補 ${i + 1} を下へ`} disabled={i === chain.length - 1} onClick={() => move(i, 1)}>↓</button>
                  <button type="button" className={smallBtn} aria-label={`候補 ${i + 1} を外す`} onClick={() => setChain((x) => x.filter((_, k) => k !== i))}>外す</button>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  {data.conditions.map((cond) => (
                    <label key={cond.id} className="flex min-h-11 items-center gap-2 text-xs">
                      <input type="checkbox" checked={c.when.includes(cond.id)} onChange={() => toggle(i, cond.id)} />{cond.label}だけ
                    </label>
                  ))}
                </div>
              </div>
            );
          })}
          <button type="button" className={smallBtn} disabled={data.nodes.length === 0 || chain.length >= 8}
            onClick={() => setChain((c) => [...c, { node: data.nodes[0].id, model: "", when: [] }])}>候補を足す</button>
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor={`last-${usage.id}`} className="text-xs">最後の手段（候補が全部だめなとき）</label>
            <select id={`last-${usage.id}`} className={settingsSelectClass} value={last} onChange={(e) => setLast(e.target.value)}>
              {data.lasts.map((l) => <option key={l} value={l}>{LAST_LABEL[l] ?? l}</option>)}
            </select>
          </div>
          <button type="button" disabled={busy} className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white disabled:opacity-40"
            onClick={() => onSave(chain, last)}>この順番で保存</button>
        </div>
      )}
    </div>
  );
}

const STATUS_LABEL: Record<string, string> = { up: "使える", busy: "使用中（ゲームなど）", down: "応答なし", asleep: "眠っている", waking: "起こしている", unknown: "未確認", cooldown: "一時的に外れている", disabled: "無効", blocked: "使えません", warming: "起動中" };

/** 機械の台帳（ゲートウェイが振り分けに使う値）と、この機械の固有の名前。ふだんは 1 行ずつの要点、細かい値はエキスパート。 */
export function MachinesCard() {
  const { data } = usePlacement();
  const expert = useExpert();
  return data ? <MachineList data={data} expert={expert} /> : null;
}

function MachineList({ data, expert }: { data: Listing; expert: boolean }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const self = data.ledger.find((m) => m.id === "local");
  const [name, setName] = useState(self?.name ?? "");
  const rename = useMutation({
    mutationFn: (n: string) => api("/models/machine-name", { method: "PUT", json: { name: n } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); show("名前を保存しました"); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  return (
    <SettingsCard title="機械の状態" testId="machine-ledger" description="振り分けの判断（ゲートウェイ）が使う、機械ごとの最近の状態です。値が古い（60 秒以上）ときは「分からない」として扱い、条件のある候補は使いません。">
      <ul className="space-y-2">
        {data.ledger.map((m) => (
          <li key={m.id} className="rounded-xl border border-zinc-200 p-3 text-sm dark:border-zinc-800" data-ledger-row={m.id}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium">{m.name}{m.kind === "mac" ? "（Mac）" : ""}</span>
              <span className={settingsHintClass}>{STATUS_LABEL[m.status] ?? m.status}{m.game ? `・${m.busy_reason}` : ""}・枠 {m.slots_busy}/{m.slots_total}{m.id !== "local" && !m.fresh ? "・値が古い" : ""}</span>
            </div>
            {expert && (
              <p className={`mt-1 ${settingsHintClass}`}>
                モデル {m.models.length} 件・応答 {m.ema_ms != null ? `${Math.round(m.ema_ms)}ms` : "—"}・{m.age_s != null ? `${Math.round(m.age_s)} 秒前の値` : "未取得"}・出どころ {m.source ?? "probe"}{m.last_error ? `・直近のエラー: ${m.last_error}` : ""}
              </p>
            )}
          </li>
        ))}
      </ul>
      {expert && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <label htmlFor="self-name" className="text-xs">この機械の名前（表示用） <ExpertBadge /></label>
          <input id="self-name" className={`${settingsInputClass} max-w-xs`} value={name} maxLength={40} placeholder="この機械" onChange={(e) => setName(e.target.value)} />
          <button type="button" className={smallBtn} disabled={rename.isPending} onClick={() => rename.mutate(name)}>保存</button>
        </div>
      )}
    </SettingsCard>
  );
}
