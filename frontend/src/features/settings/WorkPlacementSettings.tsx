/** 設定 › AI を動かす場所 ›「仕事の配り方」（2026-12-28。docs/distributed-work.md の 1 節）。
 *  上に機械（今の様子と、任せられること）、下に仕事の種類ごとの「どこで動かすか」。選んだらその場で保存する。
 *  AI のモデルの作業ごとの割り当て（UsagePlacementSettings）と、ほかの機械の Add-on を借りる画面（BorrowedAddons）は、ここから開く詳しい設定。
 *  同じ値を変える部品を、ほかの画面には置かない（値と、ここへの行き先だけを出す）。 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { machineLabel, useWorkPlacement, useSavePlacement, type PlacementKind, type PlacementMachine, type PlacementSetting, type Spread } from "../../api/placement";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useAuth } from "../../stores";
import { BorrowSheet } from "../addons/BorrowedAddons";
import { UsagePlacementList } from "./UsagePlacementSettings";
import { ChoiceButtons, FoldButton, RelatedLinks, SettingsCard, SwitchRow, foldBodyClass, settingsHintClass } from "./primitives";

const quiet = "min-h-11 rounded-xl bg-zinc-100 px-4 text-sm font-medium hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:hover:bg-zinc-700";
const HINTS: Record<string, string> = {
  llm: "文章を作る AI のモデル。作業ごとにも決められます",
  team: "AI チーム（Nexarch）に任せた開発を、丸ごと動かす機械",
  check: "AI チームが書いたコードの試験や組み立て。合否を決めるコマンド",
  run: "ワークフローや会話から頼むコマンド",
};
const SPREADS: ReadonlyArray<readonly [Spread, string]> = [["auto", "自動"], ["one", "1 台で"], ["many", "並べて"]];
const SPREAD_NOW: Record<Spread, string> = { auto: "台数は自動", one: "1 台で", many: "並べて" };
const SPREAD_HINTS: Record<Spread, string> = {
  auto: "たくさん頼まれて、その方が速く終わるときだけ、何台かで同時に動かします。",
  one: "1 台を選び、全部をそこで動かします。",
  many: "使える機械の全部で同時に動かします。空いた機械から次を取ります。",
};
/** AI は 1 つの依頼を分けられないので、分けるのは依頼ごと。 */
const LLM_SPREAD_HINTS: Partial<Record<Spread, string>> = {
  auto: "この機械の AI が埋まっているか、まだ読み込んでいないときは、起きている機械の読み込み済みの AI も使います。会話の続きは同じ機械で動かします。",
  one: "この機械だけで動かし、埋まっていれば順番を待ちます。",
};
const isAddon = (kind: string) => kind.startsWith("addon:");

export function WorkPlacementSettings() {
  const { data, isError, refetch } = useWorkPlacement();
  const canEdit = useAuth((s) => s.can)("settings.manage");
  const [borrowing, setBorrowing] = useState<string | null>(null);      // 開いている機械の id。空の文字は一覧から
  if (!data) return isError
    ? <p role="alert" className="text-sm">読み込めませんでした。<button type="button" className="min-h-11 px-2 underline" onClick={() => void refetch()}>もう一度試す</button></p>
    : <p role="status" className={settingsHintClass}>読み込んでいます…</p>;
  const { machines, kinds } = data;
  const lastAddon = kinds.map((k) => isAddon(k.kind)).lastIndexOf(true);
  return (
    <div className="space-y-4" data-testid="work-placement">
      <SettingsCard title="使える機械" testId="placement-machines">
        <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {machines.map((m) => <MachineRow key={m.id} machine={m} kinds={kinds} onAsk={canEdit ? () => setBorrowing(m.id) : undefined} />)}
        </ul>
        {machines.every((m) => m.here) && (
          <p className={`mt-2 ${settingsHintClass}`}>いまは、この機械だけです。別の機械をつなぐと、仕事を任せられます。<Link to="/settings/nodes" className="ml-1 inline-flex min-h-11 items-center font-semibold underline">別の機械をつなぐ</Link></p>
        )}
        <ExpertHint className="mt-3" items={["CPU と道具の版"]} />
      </SettingsCard>
      <SettingsCard title="仕事ごとに、どこで動かすか" testId="placement-kinds"
        description="「自動」は、早く始められる機械をその都度選びます。機械を決めたときは、使えなくてもほかの機械へは回さず、理由を出して止まります。">
        <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {kinds.map((k, i) => (
            <KindRow key={k.kind} kind={k} machines={machines} canEdit={canEdit}
              onBorrow={canEdit && i === lastAddon ? () => setBorrowing("") : undefined} />
          ))}
          {lastAddon < 0 && (
            <li className="flex flex-wrap items-center justify-between gap-2 py-4 last:pb-0" data-placement-kind="addon">
              <div className="min-w-0 flex-1 basis-48"><p className="text-sm font-semibold">画像・音楽などの Add-on</p><p className={settingsHintClass}>この機械で使える Add-on はありません。</p></div>
              {canEdit && <button type="button" className={quiet} onClick={() => setBorrowing("")}>ほかの機械の Add-on を使う</button>}
            </li>
          )}
        </ul>
      </SettingsCard>
      <RelatedLinks items={[
        { label: "別の機械をつなぐ・この機械を貸す", where: "別の機械", to: "/settings/nodes" },
        { label: "作業ごとの AI の入・切とモデル", where: "AI の使い方 › 入り切り", to: "/settings/aitasks" },
      ]} />
      {borrowing !== null && <BorrowSheet machineId={borrowing} onClose={() => setBorrowing(null)} />}
    </div>
  );
}

const machineName = (m: PlacementMachine) => (m.here ? "この機械" : m.name);
const gb = (value: number) => (value >= 10 ? Math.round(value) : Math.round(value * 10) / 10);

function MachineRow({ machine: m, kinds, onAsk }: { machine: PlacementMachine; kinds: PlacementKind[]; onAsk?: () => void }) {
  const expert = useExpert();
  const state = m.awake ? "起きている" : m.wakeable ? `寝ている（使うときに起こします${m.wake_s ? `・約 ${Math.round(m.wake_s)} 秒` : ""}）` : "つながりません";
  const free = m.slots ? Math.max(0, m.slots.total - m.slots.busy) : null;
  const facts = m.awake ? [
    free !== null && <>空き枠 <b className="font-semibold">{free}</b> / {m.slots!.total}</>,
    m.load !== null && <>CPU の混み具合 {m.load.toFixed(1)}{m.cores ? ` / ${m.cores}` : ""}</>,
    m.memory_free_gb !== null && <>メモリの空き {gb(m.memory_free_gb)}{m.memory_total_gb ? ` / ${gb(m.memory_total_gb)}` : ""} GB</>,
  ].filter(Boolean) : [];
  const may = [m.allows.work && "コマンドと試験", m.allows.teams && "AI チーム",
    ...m.allows.addons.map((id) => kinds.find((k) => k.kind === `addon:${id}`)?.label ?? id)].filter(Boolean);
  const troubles = [...new Set([m.reason, m.allows.work && m.reasons?.work, m.allows.teams && m.reasons?.teams].filter(Boolean))];
  const tools = Object.entries(m.tools).map(([name, version]) => `${name} ${version}`).join("・");
  return (
    <li className="py-3 first:pt-0 last:pb-0" data-placement-machine={m.id}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
        <span className="flex min-w-0 items-center gap-2 text-sm font-semibold">
          <span aria-hidden className={`h-2 w-2 shrink-0 rounded-full ${m.awake ? "bg-emerald-500" : m.wakeable ? "border-2 border-zinc-400" : "bg-zinc-300 dark:bg-zinc-600"}`} />
          <span className="min-w-0 break-words">{machineLabel(m)}</span>
        </span>
        <span className={settingsHintClass}>{state}</span>
      </div>
      {facts.length > 0 && <p className="num mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-zinc-600 dark:text-zinc-300">{facts.map((fact, i) => <span key={i}>{fact}</span>)}</p>}
      {!m.here && <p className={`mt-1 ${settingsHintClass}`}>{may.length === 0 ? "任せられることは、まだありません"
        : <>任せられること: {may.join("・")}{!(m.allows.work && m.allows.teams) && `（増やすときは、${m.name} の「設定 › 別の機械」で選びます）`}</>}</p>}
      {troubles.map((reason) => <p key={String(reason)} className="mt-1 text-xs text-amber-800 dark:text-amber-300">{reason}</p>)}
      {!m.here && may.length === 0 && onAsk && <button type="button" className={`${quiet} mt-2`} onClick={onAsk}>任せてよいか、許可を頼む</button>}
      {expert && <p className={`mt-1 break-words ${settingsHintClass}`}>{[m.os === "mac" ? "macOS" : m.os === "linux" ? "Linux" : "", m.arch, m.cores ? `${m.cores} コア` : "", tools, m.hand ? "" : "手元とみなさない"].filter(Boolean).join("・")}</p>}
    </li>
  );
}

function KindRow({ kind: k, machines, canEdit, onBorrow }: { kind: PlacementKind; machines: PlacementMachine[]; canEdit: boolean; onBorrow?: () => void }) {
  const save = useSavePlacement(k.kind);
  const [open, setOpen] = useState(false);
  const expert = useExpert();
  const set = save.isPending ? save.variables : k.setting;              // 保存の途中は、選んだ方を見せる。失敗したら元の値へ戻る
  const name = (id: string) => { const m = machines.find((x) => x.id === id); return m ? machineName(m) : "登録の消えた機械"; };
  const put = (patch: Partial<PlacementSetting>) => save.mutate({ ...set, ...patch });
  const chosen = set.mode === "fixed" ? set.machines[0] ?? "" : "auto";
  const refused = k.now.machines.length || k.setting.mode === "fixed" ? k.choices.filter((c) => !c.ok) : [];      // 1 台も使えない自動では、「今頼むと」の行が全部の理由を言う
  const options: [string, string, string?][] = [...(k.modes.includes("auto") ? [["auto", "自動"] as [string, string]] : []), ...k.choices.map((c): [string, string, string?] => [c.machine, name(c.machine), c.ok ? undefined : c.reason])];
  const lost = chosen !== "auto" && !k.choices.some((c) => c.machine === chosen);
  const others = set.mode === "fixed" ? k.choices.filter((c) => c.ok && c.machine !== chosen) : [];
  const now = k.now.machines.map(name).join("・");
  const more = set.spread !== undefined || set.wake !== undefined;
  return (
    <li className="py-4 first:pt-0 last:pb-0" data-placement-kind={k.kind}>
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-2">
        <div className="min-w-0 flex-1 basis-56">
          <p className="break-words text-sm font-semibold">{k.label}</p>
          <p className={settingsHintClass}>{isAddon(k.kind) ? "画像・音声などを作る Add-on" : HINTS[k.kind]}</p>
        </div>
        <ChoiceButtons ariaLabel={`${k.label}を動かす場所`} value={chosen} options={options} disabled={!canEdit || save.isPending}
          onChange={(id) => put(id === "auto" ? { mode: "auto", machines: [] } : { mode: "fixed", machines: [id] })} />
      </div>
      <p className="mt-2 text-xs leading-relaxed" data-placement-now>
        <span className="text-zinc-500 dark:text-zinc-400">今頼むと </span>
        {now ? <><b className="font-semibold text-accent-800 dark:text-accent-200">{now}</b>{k.now.why && <span className="text-zinc-500 dark:text-zinc-400">（{k.now.why}）</span>}</>
          : <span className="text-amber-800 dark:text-amber-300">動かせません{k.now.why && `: ${k.now.why}`}</span>}
      </p>
      {lost && <p className="mt-1 text-xs text-amber-800 dark:text-amber-300">選んでいた機械の登録がありません。選び直してください。</p>}
      {refused.length > 0 && <ul className={`mt-1 ${settingsHintClass}`} data-placement-refused>{refused.map((c) => <li key={c.machine}>「{name(c.machine)}」は選べません: {c.reason}</li>)}</ul>}
      {save.isError && <p role="alert" className="mt-2 rounded-xl bg-red-50 p-3 text-xs text-red-700 dark:bg-red-950/40 dark:text-red-300">保存できませんでした。前の設定のままです。{save.error instanceof Error && save.error.message}</p>}
      {k.kind === "llm" && <UsagePlacementList />}
      {more && (
        <div className="mt-1">
          <FoldButton open={open} onToggle={() => setOpen((v) => !v)} label="動かし方" value={[
            set.spread && SPREAD_NOW[set.spread], set.wake !== undefined && (set.wake ? "寝ている機械は起こす" : "寝ている機械は起こさない"),
          ].filter(Boolean).join("・")} />
          {open && (
            <div className={`${foldBodyClass} space-y-3`}>
              {set.spread !== undefined && (
                <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
                  <div className="min-w-0 flex-1 basis-40"><p className="text-sm">何台で動かすか</p><p className={settingsHintClass}>{(k.kind === "llm" && LLM_SPREAD_HINTS[set.spread]) || SPREAD_HINTS[set.spread]}</p></div>
                  <ChoiceButtons ariaLabel={`${k.label}を何台で動かすか`} value={set.spread} options={k.spreads ? SPREADS.filter(([id]) => k.spreads!.includes(id)) : SPREADS} disabled={!canEdit || save.isPending} onChange={(spread) => put({ spread })} />
                </div>
              )}
              {set.spread !== undefined && set.spread !== "one" && others.length > 0 && (
                <div role="group" aria-label={`${k.label}に一緒に使う機械`}>
                  <p className="text-sm">一緒に使う機械</p>
                  {others.map((c) => (
                    <SwitchRow key={c.machine} label={name(c.machine)} ariaLabel={`${name(c.machine)} も使う`} checked={set.machines.includes(c.machine)} disabled={!canEdit || save.isPending}
                      onChange={(on) => put({ machines: on ? [...set.machines, c.machine] : set.machines.filter((id) => id !== c.machine) })} />
                  ))}
                </div>
              )}
              {set.wake !== undefined && (
                <SwitchRow label="寝ている機械を起こして使う" hint="切にすると、起きている機械だけを使います" ariaLabel={`${k.label}で、寝ている機械を起こす`}
                  checked={set.wake} disabled={!canEdit || save.isPending} onChange={(wake) => put({ wake })} />
              )}
              {expert && set.mode === "fixed" && set.machines.length > 1 && <p className={settingsHintClass}>使う順: {set.machines.map(name).join(" → ")}</p>}
            </div>
          )}
        </div>
      )}
      {onBorrow && <button type="button" className={`${quiet} mt-2`} onClick={onBorrow}>ほかの機械の Add-on を使う</button>}
    </li>
  );
}
