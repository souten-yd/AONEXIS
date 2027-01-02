/** Settings →「別の機械」→「控えと交代」: もう 1 台の AONEXIS に写しを置き、この機械が止まったら引き継ぐ・直ったら戻す（docs/design-standby.md）。
 *  1 枚のカードが、この機械の役（決めていない・司令塔・控え・代わりに表）に合わせて変わる。細かい物はエキスパート。鍵と秘密の値は出さない（サーバーも返さない）。 */
import { type ReactNode, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ConfirmDialog } from "../../components/ui";
import { useExpert } from "../../components/ExpertSwitch";
import { formatBytes } from "../../lib/format";
import { useToasts } from "../../stores";
import {
  type StandbyCopy, type StandbyOverview, type StandbyWork, approveStandby, askStandby, cancelReverse, copyToStandby, dropKept, fetchLeft, fetchStandby, forgetStandby, lookStandby, removePermit,
  resumeActive, reverseStandby, saveStandbySettings, standbyKey, takeBack, takeLeft, takeOver,
} from "../../api/standby";
import { useWorkPlacement } from "../../api/placement";
import { agoText } from "../settings/NodeCache";
import { AttentionMark, SettingsCard, SwitchRow, settingsHintClass, settingsInputClass, settingsSelectClass } from "../settings/primitives";

const btn = "min-h-11 whitespace-nowrap rounded-xl px-3.5 text-sm font-medium disabled:opacity-40";
const plain = `${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700`;
const main = `${btn} bg-accent-600 text-white hover:bg-accent-700`;
const warn = "rounded-xl border border-amber-500/50 p-3 text-sm";
const when = (seconds: number | null | undefined) => (seconds ? new Date(seconds * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "不明");

const useStandby = () => useQuery({
  queryKey: standbyKey, queryFn: fetchStandby,
  refetchInterval: (query) => {
    const data = query.state.data;
    const running = data && [data.commander.work, data.commander.back, data.standby.work].some((work) => work.state === "running");
    return running || data?.standby.receiving ? 1500 : 5000;      // 向きを変える頼みを待つ間は、Leading が別に聞きに行く
  },
}).data;

/** 押した操作。どれも新しい様子が返るので、そのまま画面へ反映する。 */
function useAct() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  return useMutation({
    mutationFn: ({ run }: { run: () => Promise<StandbyOverview>; done?: string }) => run(),
    onSuccess: (next, { done }) => { qc.setQueryData(standbyKey, next); qc.invalidateQueries({ queryKey: [...standbyKey, "banner"] }); if (done) show(done); },
    onError: (e) => { qc.invalidateQueries({ queryKey: standbyKey }); show(e instanceof Error ? e.message : "操作できませんでした", "error"); },
  });
}
type Act = ReturnType<typeof useAct>;

/** 許可を待っている頼み。通知から開いたときにすぐ見える、ページの先頭に出す。 */
export function StandbyRequests() {
  const data = useStandby();
  const act = useAct();
  if (!data?.standby.requests.length) return null;
  // この機械が、表になった相手（前の控え）の司令塔のまま控えになっている: 許可すると、向きが変わる
  const turning = data.role === "standby" && data.commander.peer?.state === "approved" ? data.commander.peer.name : "";
  return (
    <SettingsCard title="控えにしたいという頼み" testId="standby-requests">
      <ul className="space-y-2">{data.standby.requests.map((row) => (
        <li key={row.id} className="rounded-xl border border-amber-500/50 p-3" data-testid="standby-request">
          <p className="break-words text-sm font-medium">{row.name}</p>
          <p className="mt-2 font-mono text-3xl font-semibold tracking-[0.2em] tabular-nums" aria-label={`確認の番号 ${row.code}`}>{row.code}</p>
          <p className={`mt-1 ${settingsHintClass}`}>
            {turning
              ? `相手の画面に出ている番号と同じときだけ、許可してください。いま表の ${turning} からの頼みなら、許可すると、${turning} がこのまま表を続け、この機械はその控えになります（${turning} から写しが届くようになります）。「こちらを表に戻す」は使えなくなります。この機械で書いて、まだ ${turning} へ写っていなかった会話は消えません。次にこの機械が表になったとき、「取り残された会話」から取り込めます。`
              : "相手の画面に出ている番号と同じときだけ、許可してください。許可すると、この機械は控えになり、予定した Workflow・ニュース・通知が止まります（AI と Add-on はそのまま使えます）。"}
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <button type="button" className={main} disabled={act.isPending} onClick={() => act.mutate({ run: () => approveStandby(row.id), done: `${row.name} の控えになりました` })}>許可する</button>
            <button type="button" className={plain} disabled={act.isPending} onClick={() => act.mutate({ run: () => removePermit(row.id), done: "断りました" })}>断る</button>
          </div>
        </li>
      ))}</ul>
    </SettingsCard>
  );
}

export function StandbySettings() {
  const data = useStandby();
  const act = useAct();
  if (!data) return null;
  const { peer } = data.commander;
  return (
    <SettingsCard title="控えと交代" testId="standby"
      description="会話・知識・Workflow の写しをもう 1 台に置いておき、この機械が止まったときに、そちらで続けられるようにします。">
      <div className="space-y-4">
        {data.last_swap.result === "returned" && Date.now() / 1000 - (data.last_swap.at ?? 0) < 3 * 86400 && <p className={warn}>前の入れ替えは取り消し、元のデータへ戻しました（{data.last_swap.reason}）。</p>}
        {data.standby.permit ? <StandbySide data={data} act={act} />
          : !peer || peer.state === "revoked" ? <Choose data={data} act={act} />
            : peer.state === "pending" ? <Waiting data={data} act={act} />
              : data.role === "standby" ? <Return data={data} act={act} /> : <Commander data={data} act={act} />}
        {data.kept.map((row) => <Kept key={row.name} row={row} act={act} />)}
      </div>
    </SettingsCard>
  );
}

function Progress({ work }: { work: StandbyWork }) {
  if (!work.state || work.state === "done") return null;
  if (work.state === "failed") return <p role="alert" className="break-words text-sm text-red-600 dark:text-red-400">{work.message}</p>;
  return <p role="status" className="break-words text-sm">{work.message}</p>;
}

/** 1. まだ決めていない。 */
function Choose({ data, act }: { data: StandbyOverview; act: Act }) {
  const { candidates, peer } = data.commander;
  const usable = candidates.filter((row) => !row.reason);
  const [chosen, setChosen] = useState("");
  const node = usable.some((row) => row.id === chosen) ? chosen : usable[0]?.id ?? "";
  if (data.problem) return <p className={settingsHintClass}>{data.problem}</p>;
  return (
    <div className="space-y-2">
      {peer?.state === "revoked" && <p className={warn}>{peer.name} の側で、控えをやめました。続けるなら、もう一度頼んでください。</p>}
      {usable.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="控えにする機械" className={settingsSelectClass} value={node} onChange={(e) => setChosen(e.target.value)}>
            {usable.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}
          </select>
          <button type="button" className={main} disabled={act.isPending} onClick={() => act.mutate({ run: () => askStandby(node) })}>控えにする</button>
        </div>
      ) : <p className={settingsHintClass}>控えにできる機械がありません。先に、AONEXIS が動いている別の機械を上の一覧に登録してください。</p>}
      {candidates.filter((row) => row.reason).map((row) => <p key={row.id} className={settingsHintClass}>{row.name}: {row.reason}</p>)}
    </div>
  );
}

/** 2. 番号を見くらべて、相手の画面で許可されるのを待つ。 */
function Waiting({ data, act }: { data: StandbyOverview; act: Act }) {
  const qc = useQueryClient();
  const peer = data.commander.peer!;
  useEffect(() => {
    const timer = setInterval(() => { lookStandby().then((next) => qc.setQueryData(standbyKey, next)).catch(() => undefined); }, 4000);
    return () => clearInterval(timer);
  }, [qc]);
  return (
    <div className={warn} data-testid="standby-waiting">
      <AttentionMark label="許可を待っています" />
      <p className="mt-2 font-mono text-3xl font-semibold tracking-[0.2em] tabular-nums" aria-label={`確認の番号 ${peer.code}`}>{peer.code}</p>
      <p className={`mt-1 ${settingsHintClass}`}>{peer.name} の AONEXIS で「設定 › まかせ方 › くわしく › 別の機械」を開き、同じ番号の頼みを許可してください。10 分で消えます。</p>
      <button type="button" className={`${plain} mt-3`} disabled={act.isPending} onClick={() => act.mutate({ run: forgetStandby })}>やめる</button>
    </div>
  );
}

/** 3. この機械が表で、控えがいる。 */
function Commander({ data, act }: { data: StandbyOverview; act: Act }) {
  const expert = useExpert();
  const [leaving, setLeaving] = useState(false);
  const { last_copy: last, work, seen } = data.commander;
  const name = data.commander.peer!.name;
  // ゲームをする機械は、写しのためには起こさない（その組み合わせの時だけ、一言）
  const games = useWorkPlacement().data?.machines.find((m) => m.id === data.commander.peer!.node)?.facts?.games === true;
  return (
    <div className="space-y-3" data-testid="standby-commander">
      <div>
        <p className="text-sm font-medium">{name} が控えです</p>
        <p className={settingsHintClass}>{last ? `最後に写した時刻: ${when(last.made_at)}（${agoText(last.made_at)}）・全部で ${formatBytes(last.bytes)}` : "まだ写していません。「いま写す」を押してください。"}</p>
        {expert && last && <p className={settingsHintClass}>{last.files.toLocaleString()} 件・送った量 {formatBytes(last.sent)}・表の番号 {data.epoch}・相手の版 {seen.version || "不明"}</p>}
        {games && <p className={settingsHintClass} data-standby-games>{name} はゲームをする機械なので、写しのためには起こしません。休んでいる間は、写しが止まります。</p>}
        <Notes copy={seen.copy} />
      </div>
      <Progress work={work} />
      <div className="flex flex-wrap gap-2">
        <button type="button" className={main} disabled={act.isPending || work.state === "running"} onClick={() => act.mutate({ run: copyToStandby })}>{work.state === "running" ? "写しています" : "いま写す"}</button>
        <button type="button" className={plain} onClick={() => setLeaving(true)}>控えをやめる</button>
      </div>
      <Rules data={data} act={act} />
      {leaving && (
        <ConfirmDialog title="控えをやめますか" confirmLabel="やめる" cancelLabel="続ける" busy={act.isPending}
          message={`これからは ${name} へ写しません。${name} は控えのまま置いておけます。${name} の画面で「控えをやめる」と、2 台とも表になり、予定と通知が二重に動きます。`}
          onConfirm={() => act.mutate({ run: forgetStandby, done: "控えをやめました" }, { onSettled: () => setLeaving(false) })} onClose={() => setLeaving(false)} />
      )}
    </div>
  );
}

function Notes({ copy }: { copy?: StandbyCopy | null }) {
  const unknown = copy?.unknown ?? [];
  if (!unknown.length && !copy?.skipped) return null;
  return (
    <p className={`break-words ${settingsHintClass}`}>
      {copy?.skipped ? `リンクなど、写せない物が ${copy.skipped} 件あります。` : ""}{unknown.length > 0 ? `写すか決まっていない物があります: ${unknown.join("・")}` : ""}
    </p>
  );
}

const INTERVALS = [[15, "15 分ごと"], [60, "1 時間ごと"], [360, "6 時間ごと"], [0, "時間では写さない"]] as const;

function Rules({ data, act }: { data: StandbyOverview; act: Act }) {
  const rules = data.commander.settings;
  const save = (next: Partial<typeof rules>) => act.mutate({ run: () => saveStandbySettings(next) });
  return (
    <details className="rounded-xl border border-zinc-200 px-3 dark:border-zinc-800">
      <summary className="flex min-h-11 cursor-pointer items-center text-sm">写す時の決まり</summary>
      <div className="divide-y divide-zinc-100 pb-3 dark:divide-zinc-800">
        <label className="flex min-h-11 flex-wrap items-center justify-between gap-2 py-2 text-sm">控えが起きている間
          <select className={settingsSelectClass} value={rules.interval_min} onChange={(e) => save({ interval_min: Number(e.target.value) })}>
            {INTERVALS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            {!INTERVALS.some(([value]) => value === rules.interval_min) && <option value={rules.interval_min}>{rules.interval_min} 分ごと</option>}
          </select>
        </label>
        <SwitchRow label="仕事が終わったとき" checked={rules.after_work} onChange={(after_work) => save({ after_work })} />
        <SwitchRow label="自動で眠らせる前" hint="写せなくても、眠るのは止めません" checked={rules.before_sleep} onChange={(before_sleep) => save({ before_sleep })} />
        <label className="flex min-h-11 flex-wrap items-center justify-between gap-2 py-2 text-sm">
          <span>決めた時刻<span className={`block ${settingsHintClass}`}>休んでいれば起こして写します。空なら使いません</span></span>
          <span className="w-32"><input type="time" className={settingsInputClass} value={rules.daily} onChange={(e) => save({ daily: e.target.value })} /></span>
        </label>
        <SwitchRow label="プロジェクトも写す" checked={rules.projects && !data.projects_at} disabled={Boolean(data.projects_at)} onChange={(projects) => save({ projects })}
          hint={data.projects_at ? `プロジェクトは ${data.projects_at} にあるので、写しません` : "切っている間は、交代してもプロジェクトを動かしません。入れると、交代したときに相手のプロジェクトと入れ替わります"} />
      </div>
    </details>
  );
}

/** 4. 控えが表になっている間の、司令塔。 */
function Return({ data, act }: { data: StandbyOverview; act: Act }) {
  const [asking, setAsking] = useState(false);
  const [alone, setAlone] = useState(false);
  const [force, setForce] = useState(false);
  const name = data.commander.peer!.name;
  const { back } = data.commander;
  const busy = back.state === "running" || back.state === "restart";
  return (
    <div className={`${warn} space-y-3`} data-testid="standby-return">
      <p className="font-medium">いまは {name} が表です</p>
      <p className={settingsHintClass}>この機械の予定・ニュース・通知は止まっています。戻すと、{name} で書いた物を受け取り、この機械が表になります。いまのデータは、消すまで残ります。</p>
      <Progress work={back} />
      <div className="flex flex-wrap gap-2">
        <button type="button" className={main} disabled={busy || act.isPending} onClick={() => setAsking(true)}>{busy ? "戻しています" : "こちらを表に戻す"}</button>
        <button type="button" className={plain} disabled={busy || act.isPending} onClick={() => setAlone(true)}>{name} が壊れたとき</button>
      </div>
      {alone && <Lead name={name} act={act} onClose={() => setAlone(false)} message={`${name} で書いた物は受け取らずに、この機械のいまのデータのまま表になります。${name} が動いていれば、先に控えにします。`} />}
      {asking && (
        <ConfirmDialog title="この機械を表に戻しますか" confirmLabel="戻す" cancelLabel="やめる" danger={false} busy={act.isPending}
          message={`終わるまでの数分、${name} では書き込めません。最後にこの機械の AONEXIS が起動し直します。`}
          onConfirm={() => act.mutate({ run: () => takeBack(force) }, { onSettled: () => setAsking(false) })} onClose={() => setAsking(false)}>
          <SwitchRow label="動いている仕事を待たない" hint="途中の仕事は、最後まで終わらずに写ることがあります" checked={force} onChange={setForce} />
        </ConfirmDialog>
      )}
    </div>
  );
}

/** 入れ替えずに、いまのデータのまま表になる。2 台が同時に表にならないよう、相手が控えなのを確かめられなければサーバーが断る。それでも進むには、危険を読んで印を付ける。 */
function Lead({ name, message, act, onClose }: { name: string; message: string; act: Act; onClose: () => void }) {
  const [force, setForce] = useState(false);
  return (
    <ConfirmDialog title="いまのデータのまま、この機械を表にしますか" confirmLabel="表にする" cancelLabel="やめる" busy={act.isPending} message={message}
      onConfirm={() => act.mutate({ run: () => resumeActive(force), done: "この機械が表になりました" }, { onSuccess: onClose })} onClose={onClose}>
      <Checked name={name} checked={force} onChange={setForce} />
    </ConfirmDialog>
  );
}

/** 相手が控えか、止まっているかを確かめられないときに、人が危険を読んで付ける印。 */
function Checked({ name, checked, onChange }: { name: string; checked: boolean; onChange: (value: boolean) => void }) {
  return (
    <SwitchRow label={`${name} が止まっているのを、自分で確かめた`} checked={checked} onChange={onChange}
      hint={`${name} と連絡が取れないときだけ要ります。まだ動いていると 2 台が同時に表になり、予定や通知が二重に動き、書いた物が 2 つに分かれます。`} />
  );
}

/** 5. 控えの側（控えの間と、代わりに表になっている間）。 */
function StandbySide({ data, act }: { data: StandbyOverview; act: Act }) {
  const expert = useExpert();
  const [asking, setAsking] = useState<StandbyCopy | "own" | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [force, setForce] = useState(false);
  const [sure, setSure] = useState(false);
  const { copies, work, receiving, seen_at: seen, own_newer: own, led } = data.standby;
  const permit = data.standby.permit!;
  const busy = work.state === "running" || work.state === "restart";
  const alive = seen !== null && Date.now() / 1000 - seen < 180;
  const start = own ? "own" as const : copies[0];
  if (data.role === "active") return <Leading data={data} act={act} />;
  return (
    <div className="space-y-3" data-testid="standby-side">
      <div>
        <p className="text-sm font-medium">この機械は {permit.name} の控えです</p>
        <p className={settingsHintClass}>予定した Workflow・ニュース・通知は止まっています。{permit.name} からの最後の連絡: {seen ? agoText(seen) : "まだありません"}</p>
        {receiving && <p role="status" className="text-sm">写しを受け取っています（{formatBytes(receiving.received)}）</p>}
        {led && <p className={settingsHintClass} data-testid="standby-left-note">この機械が表だった間に書いて、{permit.name} へ写っていなかった会話は、消えていません。次にこの機械が表になったとき、「取り残された会話」から取り込めます。</p>}
      </div>
      {copies.length === 0 && !own ? <p className={settingsHintClass}>使える写しはまだありません。{permit.name} の画面で「いま写す」を押すと届きます。</p> : (
        <ul className="space-y-1">
          {own && <li className="text-sm">いまのデータ（{permit.name} へ渡した後の、いちばん新しい物）</li>}
          {copies.map((copy) => (
            <li key={copy.id} className="text-sm" data-testid="standby-copy">{when(copy.made_at)} の写し（{formatBytes(copy.bytes)}）
              {expert && <span className={`block break-all ${settingsHintClass}`}>{copy.files.toLocaleString()} 件・版 {copy.version || "不明"}・{copy.id}</span>}
            </li>
          ))}
        </ul>
      )}
      <Notes copy={copies[0]} />
      <Progress work={work} />
      <div className="flex flex-wrap gap-2">
        {start && <button type="button" className={main} disabled={busy || act.isPending} onClick={() => { setForce(false); setAsking(start); }}>{busy ? "入れ替えています" : "こちらを表にする"}</button>}
        <button type="button" className={plain} disabled={busy} onClick={() => { setSure(false); setLeaving(true); }}>控えをやめる</button>
      </div>
      {asking === "own" && <Lead name={permit.name} act={act} onClose={() => setAsking(null)} message={`入れ替えはしません。いまのデータのまま、この機械が表になります。${permit.name} が表の間は、できません。`} />}
      {asking && asking !== "own" && (
        <ConfirmDialog title="この機械を表にしますか" confirmLabel="表にする" cancelLabel="やめる" busy={act.isPending}
          message={`${when(asking.made_at)} の写しで続けます。それより後に ${permit.name} で書いた物は、入っていません（後から取り込めます）。${asking.projects === false ? "プロジェクトは入っていないので、どちらの機械の物もそのままです。" : ""}AONEXIS が起動し直したら、${permit.name} の利用者名とパスワードでログインしてください。`}
          onConfirm={() => act.mutate({ run: () => takeOver(asking.id, force) }, { onSuccess: () => setAsking(null) })} onClose={() => setAsking(null)}>
          {alive && <p className={warn}>{permit.name} から {agoText(seen)}に連絡がありました。まだ動いているなら、先に止めてください。</p>}
          <Checked name={permit.name} checked={force} onChange={setForce} />
        </ConfirmDialog>
      )}
      {leaving && (
        <ConfirmDialog title="控えをやめますか" confirmLabel="やめる" cancelLabel="続ける" busy={act.isPending}
          message={led
            ? `${permit.name} から届いた写しは消え、この機械も表になります。${permit.name} も表のままなので、予定・通知・ニュースが二重に動き、書いた物が 2 つに分かれます。この機械を表にしたいときは、ふつうは、${permit.name} を止めてから「こちらを表にする」を押します（届いた写しの続きから始まります）。${permit.name} が動いている間は、やめられません。`
            : `${permit.name} から届いた写しは消え、この機械の予定・ニュース・通知が動き始めます。`}
          onConfirm={() => act.mutate({ run: () => removePermit(permit.id, led && sure), done: "控えをやめました" }, { onSettled: () => setLeaving(false) })} onClose={() => setLeaving(false)}>
          {led && alive && <p className={warn}>{permit.name} から {agoText(seen)}に連絡がありました。まだ動いているなら、やめられません。</p>}
          {led && <Checked name={permit.name} checked={sure} onChange={setSure} />}
        </ConfirmDialog>
      )}
    </div>
  );
}

/** 5b. 代わりに表になっている間。元へ戻す（相手の画面で押す）か、このまま表を続ける（相手を新しい控えにする）かを選ぶ。
 *  続ける方は、相手が許可するまで何も変えない（断られた・切れたら、前の形のまま。相手の「こちらを表に戻す」も使える）。 */
function Leading({ data, act }: { data: StandbyOverview; act: Act }) {
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  const [chosen, setChosen] = useState("");
  const name = data.standby.permit!.name;
  const reverse = data.commander.reverse ?? null;
  const waiting = reverse?.state === "pending";
  const usable = data.commander.candidates.filter((row) => !row.reason);
  const node = usable.some((row) => row.id === chosen) ? chosen : (usable.find((row) => row.name === name) ?? usable[0])?.id ?? "";
  const old = data.standby.copies;
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => { lookStandby().then((next) => { qc.setQueryData(standbyKey, next); qc.invalidateQueries({ queryKey: [...standbyKey, "banner"] }); }).catch(() => qc.invalidateQueries({ queryKey: standbyKey })); }, 4000);
    return () => clearInterval(timer);
  }, [qc, waiting]);
  return (
    <div className={`${warn} space-y-3`} data-testid="standby-leading">
      <div>
        <p className="font-medium">{name} の代わりに、この機械が表です</p>
        <p className={`mt-1 ${settingsHintClass}`}>いま、ここで書いた物の写しはどこにもありません。この機械は自動では休みません。どちらかを選んでください。</p>
        {data.projects_at && <p className={`mt-1 ${settingsHintClass}`}>プロジェクトは {data.projects_at} にあります（写していません）。</p>}
      </div>
      <div>
        <p className="text-sm font-medium">元へ戻す</p>
        <p className={settingsHintClass}>{name} の画面の「設定 › まかせ方 › くわしく › 別の機械」で「こちらを表に戻す」を押します。ここで書いた物は {name} が受け取ります。</p>
      </div>
      <div className="space-y-2" data-testid="standby-reverse">
        <p className="text-sm font-medium">このまま、この機械を表にし続ける</p>
        {waiting ? (
          <>
            <AttentionMark label={`${reverse.name} の許可を待っています`} />
            <p className="font-mono text-3xl font-semibold tracking-[0.2em] tabular-nums" aria-label={`確認の番号 ${reverse.code}`}>{reverse.code}</p>
            <p className={settingsHintClass}>{reverse.name} の AONEXIS で「設定 › まかせ方 › くわしく › 別の機械」を開き、同じ番号の頼みを許可してください。10 分で消えます。許可されるまで、何も変わりません。</p>
            {reverse.message && <p role="alert" className="break-words text-sm text-red-600 dark:text-red-400" data-testid="standby-reverse-stuck">{reverse.message}。この画面を開いている間、続きを確かめ直します。{reverse.name} でもう許可されていれば、「やめる」を押しても向きを替え終えます。</p>}
            <button type="button" className={plain} disabled={act.isPending} onClick={() => act.mutate({ run: cancelReverse, done: "頼みを取り下げました" })}>やめる</button>
          </>
        ) : (
          <>
            <p className={settingsHintClass}>{name} を、この機械の新しい控えにします。{name} の画面で許可すると、ここから {name} へ写し始めます。</p>
            {reverse?.state === "refused" && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{reverse.name} で断られたか、10 分たって消えました。何も変わっていません。もう一度頼めます。</p>}
            {reverse?.state === "withdrawing" && <p role="status" className="text-sm">{reverse.name} に届いたら、前の頼みを取り下げます。</p>}
            {usable.length > 0 ? (
              <div className="flex flex-wrap items-center gap-2">
                <select aria-label="新しい控えにする機械" className={settingsSelectClass} value={node} onChange={(e) => setChosen(e.target.value)}>
                  {usable.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}
                </select>
                <button type="button" className={main} disabled={act.isPending} onClick={() => setAsking(true)}>{name} を控えにする</button>
              </div>
            ) : <p className={settingsHintClass}>先に、上の一覧に {name} を登録してください（この機械から {name} へつなぐ道が要ります）。</p>}
            {data.commander.candidates.filter((row) => row.reason).map((row) => <p key={row.id} className={settingsHintClass}>{row.name}: {row.reason}</p>)}
          </>
        )}
      </div>
      {asking && (
        <ConfirmDialog title="この機械を表にし続けますか" confirmLabel="頼む" cancelLabel="やめる" danger={false} busy={act.isPending}
          message={`${name} へ、この機械の控えになるよう頼みます。${name} の画面で、人が番号を見くらべて許可するまで、何も変わりません。`}
          onConfirm={() => act.mutate({ run: () => reverseStandby(node) }, { onSettled: () => setAsking(false) })} onClose={() => setAsking(false)}>
          <ul className={`list-disc space-y-1 pl-5 ${settingsHintClass}`} data-testid="standby-reverse-effects">
            <li>消える物: {name} から前に届いていた写し{old.length > 0 ? `（${old.length} 件・${formatBytes(old.reduce((sum, copy) => sum + copy.bytes, 0))}。入れ替える前の古い物）` : "（いまはありません）"}と、{name} への前の許可。</li>
            <li>消えない物: いまのデータ。入れ替える前のこの機械のデータと、取り残された会話{data.kept.length > 0 ? `（${data.kept.length} 件）` : ""}。</li>
            <li>許可された後は、{name} の「こちらを表に戻す」は使えなくなります（戻すときは、{name} の画面の「こちらを表にする」で交代します）。</li>
          </ul>
        </ConfirmDialog>
      )}
    </div>
  );
}

/** 6. 入れ替えのときに退けた、この機械の元のデータ。 */
function Kept({ row, act }: { row: StandbyOverview["kept"][number]; act: Act }) {
  const [open, setOpen] = useState(false);
  const [dropping, setDropping] = useState(false);
  return (
    <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-testid="standby-kept">
      <p className="text-sm">入れ替える前のデータ（{when(row.at)}・{formatBytes(row.bytes)}）</p>
      <div className="mt-2 flex flex-wrap gap-2">
        <button type="button" className={plain} aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "閉じる" : "取り残された会話を見る"}</button>
        <button type="button" className={plain} onClick={() => setDropping(true)}>消す</button>
      </div>
      {open && <Left name={row.name} />}
      {dropping && (
        <ConfirmDialog title="入れ替える前のデータを消しますか" confirmLabel="消す" cancelLabel="残す" busy={act.isPending} message="取り込んでいない会話とファイルも消え、元に戻せません。"
          onConfirm={() => act.mutate({ run: () => dropKept(row.name), done: "消しました" }, { onSettled: () => setDropping(false) })} onClose={() => setDropping(false)} />
      )}
    </div>
  );
}

function Left({ name }: { name: string }): ReactNode {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const key = [...standbyKey, "left", name];
  const { data, error } = useQuery({ queryKey: key, queryFn: () => fetchLeft(name) });
  const [chosen, setChosen] = useState<string[]>([]);
  const take = useMutation({
    mutationFn: () => takeLeft(name, chosen),
    onSuccess: (next) => { qc.setQueryData(key, next); setChosen([]); show(`会話を ${next.taken} 件取り込みました`); },
    onError: (e) => show(e instanceof Error ? e.message : "取り込めませんでした", "error"),
  });
  if (error) return <p role="alert" className="mt-2 text-sm text-red-600 dark:text-red-400">{error.message}</p>;
  if (!data) return <p className={`mt-2 ${settingsHintClass}`}>読んでいます</p>;
  if (!data.conversations.length) return <p className={`mt-2 ${settingsHintClass}`}>取り残された会話はありません。</p>;
  return (
    <div className="mt-3 border-t border-zinc-100 pt-3 dark:border-zinc-800">
      <p className={settingsHintClass}>いまの会話は変えません。発言が足りない会話は、別の会話「〜（取り残し）」として足します。</p>
      <div role="group" aria-label="取り残された会話" className="mt-2 max-h-80 divide-y divide-zinc-100 overflow-y-auto dark:divide-zinc-800">
        {data.conversations.map((row) => (
          <SwitchRow key={row.id} label={<span className="break-words">{row.title}</span>} ariaLabel={`${row.title} を取り込む`}
            hint={`${new Date(row.updated_at).toLocaleString("ja-JP")}・${row.kind === "new" ? "この会話はいまありません" : `足りない発言 ${row.messages} 件`}`}
            checked={chosen.includes(row.id)} onChange={(on) => setChosen(on ? [...chosen, row.id] : chosen.filter((id) => id !== row.id))} />
        ))}
      </div>
      <button type="button" className={`${main} mt-3`} disabled={!chosen.length || take.isPending} onClick={() => take.mutate()}>選んだ会話を取り込む</button>
    </div>
  );
}
