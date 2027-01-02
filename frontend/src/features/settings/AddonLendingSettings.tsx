/** Settings →「別の機械」→「ほかの機械へ貸す」: この機械の Add-on・Nexarch のチーム・計算の力を借りたいという頼みを、番号を見くらべて許可する
 *  （2026-12-27。docs/addon-lending.md・docs/remote-teams.md・docs/distributed-work.md の「許可」）。
 *  普段は待ちの頼みと、貸している相手だけ。許可した人と日はエキスパート。秘密の値は画面に出さない（サーバーも返さない）。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ConfirmDialog } from "../../components/ui";
import { useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";
import {
  type AddonBorrower, type AddonLending, type LendRequest, type LentThings, approveBorrower, changeBorrower, fetchLending, lendingKey, removeBorrower,
} from "../../api/addonLending";
import { agoText } from "./NodeCache";
import { AttentionMark, SettingsCard, SwitchRow, settingsHintClass } from "./primitives";

const btn = "min-h-11 whitespace-nowrap rounded-xl px-3.5 text-sm font-medium disabled:opacity-40";
const plain = `${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700`;
const main = `${btn} bg-accent-600 text-white hover:bg-accent-700`;

type Addons = AddonLending["addons"];
/** Add-on のほかに貸せる物: 項目・一覧での名前・選ぶ行の文・説明。 */
export const PERMITS = [
  ["teams", "Nexarch のチーム", "Nexarch のチームも任せられるようにする", "この機械の Claude・Codex のログインと計算の力を使い、頼まれた仕事のためにコマンドを動かします"],
  ["work", "コマンドの実行", "コマンドの実行も任せられるようにする", "この機械の計算の力で、頼まれたコマンドを箱の中で動かします"],
  ["desk", "ファイル・プロジェクト・会話", "この機械のファイル・プロジェクト・会話を、そのまま使わせる", "強い許可です。相手は、許した置き場のファイルを読む・書く・消す、プロジェクトのプログラムを動かす、GitHub へ出すことができます。自分の機械にだけ許してください"],
  ["shell", "端末と CLI", "この機械の端末と CLI も、相手の画面から使わせる", "切だと、相手の画面から、この機械の端末と Claude Code・Codex・OpenCode のコンソールを開けません。相手が使った会話の AI も、Nexarch のチームと、この機械の管理の道具を使えません。端末を使う人は、この機械の AONEXIS が読める物を、鍵をかけた会話も含めて全部読めます"],
  ["power", "電源", "電源も任せられるようにする", "使っていないときに、相手がこの機械を眠らせる・電源を切ることができます。だれかが使っている間は止めません"],
] as const;
export const NOTHING: LentThings = { addons: [], teams: false, work: false, desk: false, shell: false, power: false };
export const nothing = (things: LentThings) => things.addons.length === 0 && !PERMITS.some(([key]) => things[key]);
export const lentNames = (things: LentThings, addons: Addons) =>
  [...things.addons.map((id) => addons.find((addon) => addon.id === id)?.name ?? id), ...PERMITS.filter(([key]) => things[key]).map(([, name]) => name)].join("・");

/** 頼みと許可の操作。どれも新しい一覧が返るので、そのまま画面へ反映する。 */
function useLendingAction() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  return useMutation({
    mutationFn: ({ run }: { run: () => Promise<AddonLending>; done: string }) => run(),
    onSuccess: (next, { done }) => { qc.setQueryData(lendingKey, next); show(done); },
    onError: (e) => { qc.invalidateQueries({ queryKey: lendingKey }); show(e instanceof Error ? e.message : "操作できませんでした", "error"); },
  });
}

export const useLending = () => useQuery({ queryKey: lendingKey, queryFn: fetchLending, refetchInterval: 5000 }).data;

/** 許可を待っている頼み。10 分で消えるので、通知から開いたときにすぐ見える、ページの先頭に出す（無ければ何も出さない）。 */
export function LendRequests() {
  const data = useLending();
  if (!data?.pending.length) return null;
  return (
    <SettingsCard title="借りたいという頼み" testId="lend-requests">
      <ul className="space-y-2">{data.pending.map((row) => <PendingRow key={row.id} row={row} addons={data.addons} />)}</ul>
    </SettingsCard>
  );
}

export function AddonLendingSettings() {
  const data = useLending();
  if (!data) return null;
  return (
    <SettingsCard title="ほかの機械へ貸す" testId="addon-lending"
      description="この機械の Add-on（画像・音楽の生成など）・Nexarch のチーム・計算の力を、司令塔などのほかの AONEXIS から使えるようにします。作った物は、相手の機械が受け取ります。">
      <ul className="space-y-2">{data.borrowers.map((row) => <BorrowerRow key={row.id} row={row} addons={data.addons} />)}</ul>
      {data.borrowers.length === 0 && (
        <p className={settingsHintClass}>まだ貸している機械はありません。相手の機械で、この機械から借りる操作をすると、このページの先頭に確認の番号が出ます。</p>
      )}
    </SettingsCard>
  );
}

export function LendChoice({ addons, chosen, onChange }: { addons: Addons; chosen: LentThings; onChange: (next: LentThings) => void }) {
  return (
    <div className="space-y-2">
      {addons.length === 0 ? <p className={settingsHintClass}>この機械に Add-on が入っていません。Add-on を貸すときは、先に「機能と拡張」で入れてください。</p> : (
        <div role="group" aria-label="貸す Add-on" className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {addons.map((addon) => (
            <SwitchRow key={addon.id} label={addon.name} ariaLabel={`${addon.name} を貸す`} hint={addon.enabled ? undefined : "いまは無効です。有効にするまで使えません"}
              checked={chosen.addons.includes(addon.id)}
              onChange={(on) => onChange({ ...chosen, addons: on ? [...chosen.addons, addon.id] : chosen.addons.filter((id) => id !== addon.id) })} />
          ))}
        </div>
      )}
      <div className="border-t border-zinc-200 pt-2 dark:border-zinc-700">
        {PERMITS.map(([key, , label, hint]) => (
          <SwitchRow key={key} label={label} ariaLabel={label} hint={key === "shell" && !chosen.desk ? `${hint}。「ファイル・プロジェクト・会話」を入にすると選べます` : hint} checked={chosen[key]} disabled={key === "shell" && !chosen.desk}
            onChange={(on) => onChange({ ...chosen, [key]: on, ...(key === "desk" && !on ? { shell: false } : {}) })} />
        ))}
      </div>
    </div>
  );
}

function PendingRow({ row, addons }: { row: LendRequest; addons: Addons }) {
  const [chosen, setChosen] = useState(NOTHING);
  const act = useLendingAction();
  return (
    <li className="rounded-xl border border-amber-500/50 p-3" data-testid="lend-request">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 break-words text-sm font-medium">{row.name}</p>
        <AttentionMark label={row.expires_in >= 60 ? `あと ${Math.ceil(row.expires_in / 60)} 分` : `あと ${row.expires_in} 秒`} />
      </div>
      <p className="mt-2 font-mono text-3xl font-semibold tracking-[0.2em] tabular-nums" aria-label={`確認の番号 ${row.code}`}>{row.code}</p>
      <p className={`mt-1 ${settingsHintClass}`}>相手の画面に出ている番号と同じときだけ、貸す物を選んで許可してください。</p>
      <div className="mt-3"><LendChoice addons={addons} chosen={chosen} onChange={setChosen} /></div>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={main} disabled={nothing(chosen) || act.isPending}
          onClick={() => act.mutate({ run: () => approveBorrower(row.id, chosen), done: `${row.name} へ貸すことを許可しました` })}>許可する</button>
        <button type="button" className={plain} disabled={act.isPending}
          onClick={() => act.mutate({ run: () => removeBorrower(row.id), done: "断りました" })}>断る</button>
      </div>
    </li>
  );
}

function BorrowerRow({ row, addons }: { row: AddonBorrower; addons: Addons }) {
  const expert = useExpert();
  const act = useLendingAction();
  const [editing, setEditing] = useState<LentThings | null>(null);
  const [removing, setRemoving] = useState(false);
  const [dropping, setDropping] = useState(false);
  const { addons: lent, teams, work, desk, shell, power } = row;
  const now: LentThings = { addons: lent, teams, work, desk, shell, power };
  const ends = (open: Record<string, number>) => {
    const names = Object.entries(open).map(([name, count]) => `${name} ${count} つ`).join("・");
    return names ? `${row.name} が始めて、まだ動いている物も止まります（${names}）。` : "";
  };
  const closing = ends(row.desk_open), closingShell = ends(row.shell_open);
  return (
    <li className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-testid="addon-borrower">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 basis-48">
          <p className="break-words text-sm font-medium">{row.name}</p>
          <p className={`mt-0.5 break-words ${settingsHintClass}`}>貸している物: {lentNames(row, addons) || "モデルだけ"}</p>
          <p className={settingsHintClass}>最後に使った時: {agoText(row.last_used_at)}{row.active_runs > 0 ? `・いま ${row.active_runs} 件を実行中` : ""}</p>
          {expert && <p className={settingsHintClass}>許可した人: {row.approved_by || "（いない利用者）"}・{new Date(row.approved_at * 1000).toLocaleString("ja-JP")}</p>}
          {!row.owner_ok && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">許可した管理者が無効になったため、貸し出しは止まっています。取り消して、相手の機械から頼み直してください。</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={plain} aria-expanded={editing !== null} onClick={() => setEditing(editing ? null : now)}>{editing ? "閉じる" : "貸す物を変える"}</button>
          <button type="button" className={plain} onClick={() => setRemoving(true)}>取り消す</button>
        </div>
      </div>
      {row.carried && !editing && (
        <div className="mt-3 rounded-xl bg-amber-500/10 p-3" data-testid="lend-carried">
          <p className="break-words text-sm">{row.name} は、前からの許しで、この機械の端末と CLI も使えます。</p>
          <p className={`mt-1 ${settingsHintClass}`}>端末は、別に選べるようになりました。選ぶまでは、今までどおり使えます。</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" className={main} disabled={act.isPending} onClick={() => act.mutate({ run: () => changeBorrower(row.id, now), done: `${row.name} に、端末も続けて使わせます` })}>続ける</button>
            <button type="button" className={plain} disabled={act.isPending} onClick={() => setDropping(true)}>端末を外す</button>
          </div>
        </div>
      )}
      {editing && (
        <div className="mt-3 border-t border-zinc-100 pt-3 dark:border-zinc-800">
          <LendChoice addons={addons} chosen={editing} onChange={setEditing} />
          {row.desk && !editing.desk && closing && <p className="mt-3 break-words text-xs text-amber-700 dark:text-amber-300">保存すると、{closing}</p>}
          {row.shell && editing.desk && !editing.shell && closingShell && <p className="mt-3 break-words text-xs text-amber-700 dark:text-amber-300">保存すると、{closingShell}</p>}
          <button type="button" className={`${main} mt-3`} disabled={nothing(editing) || act.isPending}
            onClick={() => act.mutate({ run: () => changeBorrower(row.id, editing), done: "貸す物を変えました" }, { onSuccess: () => setEditing(null) })}>保存</button>
        </div>
      )}
      {dropping && (
        <ConfirmDialog title="端末を外しますか" confirmLabel="端末を外す" cancelLabel="やめる" busy={act.isPending}
          message={`${row.name} の画面から、この機械の端末と CLI を使えなくなります。${closingShell}ファイル・プロジェクト・会話は、今までどおり使えます。`}
          onConfirm={() => act.mutate({ run: () => changeBorrower(row.id, { ...now, shell: false }), done: `${row.name} から、端末を外しました` }, { onSettled: () => setDropping(false) })} onClose={() => setDropping(false)} />
      )}
      {removing && (
        <ConfirmDialog title="貸し出しを取り消しますか" confirmLabel="取り消す" cancelLabel="やめる" busy={act.isPending}
          message={`${row.name} は、この機械を使えなくなります。${row.active_runs > 0 ? `任されて動いている ${row.active_runs} 件も止まります。` : ""}${closing}まだ受け取っていない成果物も消えます。`}
          onConfirm={() => act.mutate({ run: () => removeBorrower(row.id), done: "取り消しました" }, { onSettled: () => setRemoving(false) })} onClose={() => setRemoving(false)} />
      )}
    </li>
  );
}
