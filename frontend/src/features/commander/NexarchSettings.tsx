/** Nexarch の設定（歯車。案 E の段 3）: チームの設定の全体の既定と、アカウント・RunPod・コンソールの設定への入口。
 *
 * それまでは、設定 16 個のうち全体の既定を持つのは 2 個（チームリーダー・役割）だけで、ほかは新しいチームのたびに
 * チームの「…」から 1 つずつ変えていた。ここで一度決めれば、新しいチームはその既定で始まり、例外のチームだけ
 * チームの「設定」タブで変える（「このチームだけ」の印が付き、「既定へ戻す」で戻せる）。
 * 届き方（2026-12-04 利用者の判断）: 進め方・通知は動いているチームにもすぐ届く。守り・担い手・上限と並列は、次に頼むときから。 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  fetchCommanderSettings, fetchTeamDefaultValues, putTeamDefaultValues, putTeamMachine, TEAM_DEFAULT_VALUES_KEY, TEAM_MACHINES_KEY, type TeamDefaultValues,
} from "../../api/commander";
import { BottomSheet, ConfirmDialog, primaryButtonClass, secondaryButtonClass, Skeleton } from "../../components/ui";
import { IconChevronLeft } from "../../components/icons";
import { useToasts } from "../../stores";
import { MachineSelect, useTeamMachines } from "./TeamMachine";
import { endpointText } from "./TeamRoles";
import { SettingGroup, SettingRow, SwarmLimitsSheet, swarmLimitsText, Switch } from "./TeamSettings";

const editButton = `${secondaryButtonClass} shrink-0`;
const fieldLabel = "mb-1 mt-3 block text-xs font-medium text-zinc-600 dark:text-zinc-300";
const inputClass = "min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900";
const LIVE_HINT = "変えると、動いているチームにもすぐ届きます（このチームだけ変えた物は除く）。";
const ASK_HINT = "変えても、動いているチームはそのまま。次に頼むときから効きます。";

function ParallelDefaultsSheet({ values, onSave, onClose }: {
  values: TeamDefaultValues; onSave: (v: Partial<TeamDefaultValues>) => Promise<void>; onClose: () => void;
}) {
  const [max, setMax] = useState(values.max_parallel);
  const [local, setLocal] = useState(values.local_parallel);
  const [busy, setBusy] = useState(false);
  return (
    <BottomSheet title="同時並列の既定" onClose={onClose}>
      <label className={fieldLabel} htmlFor="def-par-max">同時に走らせる仕事の数（1〜8）</label>
      <input id="def-par-max" type="number" min={1} max={8} value={max} onChange={(e) => setMax(Number(e.target.value))} className={inputClass} />
      <label className={fieldLabel} htmlFor="def-par-local">ローカルの担い手の同時の数（1〜8）</label>
      <input id="def-par-local" type="number" min={1} max={8} value={local} onChange={(e) => setLocal(Number(e.target.value))} className={inputClass} />
      <p className="mt-1 text-[11px] text-zinc-500 dark:text-zinc-400">ローカル LLM は 1 枚の GPU を共有します。モデルの同時処理の枠に合わせてください。</p>
      <button type="button" disabled={busy || max < 1 || max > 8 || local < 1 || local > 8} className={`mt-4 w-full ${primaryButtonClass}`}
        onClick={() => { setBusy(true); void onSave({ max_parallel: max, local_parallel: local }).then(onClose, () => setBusy(false)); }}>保存</button>
    </BottomSheet>
  );
}

/** onBack を渡さなければ、戻るの見出し無しで画面の中に置く（設定 › AI の使い方 › AI チーム）。 */
export function NexarchSettings({ expert, onBack, open }: {
  expert: boolean; onBack?: () => void;
  open: { accounts: () => void; runpod: () => void; resume: () => void; restore: () => void; teamDefaults: () => void };
}) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const { data } = useQuery({ queryKey: TEAM_DEFAULT_VALUES_KEY, queryFn: fetchTeamDefaultValues });
  const { data: settings } = useQuery({ queryKey: ["commander-settings"], queryFn: fetchCommanderSettings });
  const [busy, setBusy] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [sheet, setSheet] = useState<"" | "parallel" | "swarm">("");
  const put = async (values: Partial<TeamDefaultValues>) => {
    setBusy(true);
    try {
      const next = await putTeamDefaultValues(values);
      qc.setQueryData(TEAM_DEFAULT_VALUES_KEY, next);
      void qc.invalidateQueries({ queryKey: ["commander-teams"] });
      const live = Object.keys(values).some((k) => next.live.includes(k));
      show(live ? `既定を変えました（${next.reached ?? 0} チームへ届けました）` : "既定を変えました（次に頼むときから効きます）");
    } catch (e) {
      show(e instanceof Error ? e.message : "変えられませんでした", "error");
      throw e;
    } finally {
      setBusy(false);
    }
  };
  const set = (values: Partial<TeamDefaultValues>) => { void put(values).catch(() => undefined); };
  const machines = useTeamMachines();
  const setMachine = async (id: string) => {
    setBusy(true);
    try {
      await putTeamMachine(id);
      await qc.invalidateQueries({ queryKey: TEAM_MACHINES_KEY });
      show("動かす機械の既定を変えました（次に頼むときから効きます）");
    } catch (e) { show(e instanceof Error ? e.message : "変えられませんでした", "error"); }
    setBusy(false);
  };

  return (
    <div data-nexarch-settings>
      {onBack && <div className="mb-3 flex min-w-0 items-center gap-2">
          <button type="button" data-settings-back onClick={onBack} aria-label="戻る" title="戻る"
            className="-ml-2 grid h-11 w-11 shrink-0 place-items-center rounded-full text-xl text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">
            <IconChevronLeft />
          </button>
          <h2 className="min-w-0 flex-1 truncate text-base font-semibold">Nexarch の設定</h2>
        </div>}
      <p className="mb-3 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
        ここで決めた値が、新しいチームの既定になります。例外のチームだけ、チームの「設定」で変えられます。
      </p>
      {!data ? <Skeleton className="h-40" /> : (
        <div className={`grid min-w-0 items-start gap-x-4 ${onBack ? "xl:grid-cols-2" : ""}`}>
          <div className="min-w-0">
            <SettingGroup id="way" title="進め方（全体の既定）" hint={LIVE_HINT}>
              <SettingRow id="autonomy" title="聞かずに最善で進める" help="切にすると、判断が要るたびに質問して待ちます。">
                <Switch label="聞かずに最善で進める" checked={data.values.autonomy !== "ask"} disabled={busy} onChange={(v) => set({ autonomy: v ? "high" : "ask" })} />
              </SettingRow>
              <SettingRow id="web_research" title="Web の調査" help="チームリーダーと担い手が、公開の Web を調べてよいか。">
                <Switch label="Web の調査" checked={data.values.web_research} disabled={busy} onChange={(v) => set({ web_research: v })} />
              </SettingRow>
              <SettingRow id="auto_resume" title="再起動の後に自動で再開" help="AONEXIS の再起動で中断されたとき、続きから自動で再開します。">
                <Switch label="再起動の後に自動で再開" checked={data.values.auto_resume} disabled={busy} onChange={(v) => set({ auto_resume: v })} />
              </SettingRow>
            </SettingGroup>
            <SettingGroup id="notify" title="通知（全体の既定）" hint={LIVE_HINT}>
              <SettingRow id="notify" title="チームの通知" help="質問・完了・止まったときに知らせます。"
                note={<Link to="/settings/notifications" className="font-semibold text-accent-700 underline dark:text-accent-300">通知する出来事を選ぶ（設定）</Link>}>
                <Switch label="チームの通知" checked={data.values.notify} disabled={busy} onChange={(v) => set({ notify: v })} />
              </SettingRow>
            </SettingGroup>
            <SettingGroup id="guard" title="守り（全体の既定）" hint={ASK_HINT}>
              <SettingRow id="local_only" title="閉じたチーム" help="ローカル LLM 以外の担い手・外部のモデル・Web の調査を使いません。入にすると、新しいチームは閉じたチームで始まります。">
                <Switch label="閉じたチーム" checked={data.values.local_only} disabled={busy} onChange={(v) => (v ? set({ local_only: true }) : setConfirmOpen(true))} />
              </SettingRow>
              <SettingRow id="git_init" title="git が無い作業場所は git init する" help="変更をブランチに分けて、終わってから取り込めるようにします。">
                <Switch label="git が無い作業場所は git init する" checked={data.values.git_init} disabled={busy} onChange={(v) => set({ git_init: v })} />
              </SettingRow>
            </SettingGroup>
          </div>
          <div className="min-w-0">
            <SettingGroup id="workers" title="担い手（全体の既定）" hint={ASK_HINT}>
              <SettingRow id="team_defaults" title="チームリーダー・役割・保存先" help="新しいチームのチームリーダーと、仕事の振り分け先、作業場所の親フォルダ。"
                note={`チームリーダー: ${endpointText(settings?.default_leader)}`}>
                <button type="button" onClick={open.teamDefaults} className={editButton}>変える</button>
              </SettingRow>
              {Boolean(machines?.machines.length) && (
                <li data-setting="machine" className="py-2">
                  <MachineSelect all={machines} value={machines!.default} onChange={(id) => void setMachine(id)} label="チームを動かす機械" disabled={busy} />
                  <p className="mt-0.5 break-words text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
                    ほかの機械に任せると、作業場所の中身を丸ごと渡し、変更だけを受け取ります。頼むときに 1 回ごとに変えられます。
                  </p>
                </li>
              )}
              {expert && (
                <SettingRow id="on_limit" title="上限で止まったら別の担い手へ引き継ぐ" help="切にすると、回復を待ちます。">
                  <Switch label="上限で止まったら別の担い手へ引き継ぐ" checked={data.values.on_limit !== "wait"} disabled={busy} onChange={(v) => set({ on_limit: v ? "handoff" : "wait" })} />
                </SettingRow>
              )}
            </SettingGroup>
            {expert && (
              <SettingGroup id="limits" title="上限と並列（全体の既定）" hint={`エキスパート。${ASK_HINT}`}>
                <SettingRow id="parallel" title="同時並列" note={`同時に ${data.values.max_parallel}・ローカル ${data.values.local_parallel}`}>
                  <button type="button" onClick={() => setSheet("parallel")} className={editButton}>変える</button>
                </SettingRow>
                <SettingRow id="swarm" title="スウォーム" help="担い手の自動の増減・仕事の分割・同じ仕事を複数で解く。">
                  <Switch label="スウォーム" checked={data.values.swarm} disabled={busy} onChange={(v) => set({ swarm: v })} />
                </SettingRow>
                <SettingRow id="swarm_limits" title="スウォームの上限" note={swarmLimitsText(data.values)}>
                  <button type="button" onClick={() => setSheet("swarm")} className={editButton}>変える</button>
                </SettingRow>
              </SettingGroup>
            )}
            <SettingGroup id="accounts" title="アカウント・接続">
              <SettingRow id="accounts" title="アカウントの管理" help="CLI のログイン・表示名・上限までの残り。チームにもコンソールにも効きます。">
                <button type="button" onClick={open.accounts} className={editButton}>開く</button>
              </SettingRow>
              <SettingRow id="runpod" title="RunPod の設定">
                <button type="button" onClick={open.runpod} className={editButton}>開く</button>
              </SettingRow>
            </SettingGroup>
            <SettingGroup id="consoles" title="コンソール">
              <SettingRow id="resume_message" title="自動再開の文言" help="上限から回復したコンソールへ送る文。" note={settings?.resume_message || undefined}>
                <button type="button" onClick={open.resume} className={editButton}>変える</button>
              </SettingRow>
              {expert && (
                <SettingRow id="auto_restore" title="自動で戻す" help="ロックしたコンソールが外から消えたとき、自動で開き直します。" note={settings ? (settings.auto_restore === false ? "切" : "入") : undefined}>
                  <button type="button" onClick={open.restore} className={editButton}>変える</button>
                </SettingRow>
              )}
            </SettingGroup>
            {!expert && <p data-setting-expert-hint className="mb-3 px-1 text-xs text-zinc-500 dark:text-zinc-400">上限と並列・細かい設定は、上の「エキスパート」で開きます。</p>}
          </div>
        </div>
      )}
      {confirmOpen && (
        <ConfirmDialog
          title="閉じたチームを既定からやめますか？"
          message="やめると、新しいチームと、次に頼むチーム（このチームだけ閉じた物は除く）が、ローカル LLM 以外の担い手・外部のモデル・Web の調査を使えるようになります。"
          confirmLabel="やめる" onConfirm={() => { setConfirmOpen(false); set({ local_only: false }); }} onClose={() => setConfirmOpen(false)}
        />
      )}
      {data && sheet === "parallel" && <ParallelDefaultsSheet values={data.values} onSave={put} onClose={() => setSheet("")} />}
      {data && sheet === "swarm" && <SwarmLimitsSheet values={data.values} onSave={put} onClose={() => setSheet("")} />}
    </div>
  );
}
