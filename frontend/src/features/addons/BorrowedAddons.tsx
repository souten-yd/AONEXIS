/** ほかの機械を使う画面（docs/addon-lending.md）: 許可（Add-on・チーム・コマンドで 1 つ）を頼む・待つ・頼み直すと Add-on を選ぶ面、一覧の札、
 *  借りている Add-on の画面（手元の枠に出す。出せない間は理由の 1 枚）。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { borrowOverview, borrowedScreen, checkBorrow, forgetBorrow, placeAddon, requestBorrow, type BorrowMachine, type BorrowedScreen } from "../../api/addonBorrow";
import { TEAM_MACHINES_KEY } from "../../api/commander";
import { wakeNode } from "../../api/inferenceNodes";
import { placementKey } from "../../api/placement";
import type { EffectiveAddon, EffectiveContribution } from "../../api/addons";
import { MOOD, WakeButton, moodOf, moodSentence, type Rest } from "../machines/MachineParts";
import { useRests, useWakeMachine } from "../machines/machines";
import { EmbeddedAddonView } from "./EmbeddedAddonView";
import { BottomSheet, ConfirmDialog } from "../../components/ui";
import { useAuth, useToasts } from "../../stores";

const OVERVIEW = ["addon-borrow"];
const POWER: Record<string, string> = {
  up: "起きている", busy: "使用中", asleep: MOOD.silent.word, waking: MOOD.waking.word, warming: "起動中", unknown: "未確認", missing: "登録が消えています", disabled: "無効",
};
const PERMISSION: Partial<Record<BorrowMachine["permission"], string>> = { pending: "許可待ち", lapsed: "番号の期限切れ", revoked: "取り消された", none: "許可がありません" };
/** 許可を頼むボタンの文（「仕事の配り方」の行と同じ）。 */
export const ASK: Record<string, string> = { none: "許可を頼む", pending: "番号を見る", lapsed: "もう一度頼む", revoked: "もう一度頼む", approved: "任せられることを見る・増やす" };
/** 相手の機械で、許可する所。 */
const LENDER_FACE = "設定 › まかせ方 › くわしく › 別の機械";
const primary = "min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white hover:bg-accent-700 disabled:opacity-40";
const quiet = "min-h-11 rounded-xl bg-zinc-100 px-4 text-sm font-medium hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:hover:bg-zinc-700";
/** 応答しない機械の言葉は、様子の表から（rest = 休ませた記録。無ければ「休んでいます」と言い切らない）。 */
const powerLabel = (status: string, rest?: Rest | null) => (["asleep", "down", "cooldown"].includes(status) ? MOOD[moodOf("asleep", rest)].word : POWER[status] ?? MOOD.silent.word);
const reason = (error: unknown, fallback: string) => (error instanceof Error ? error.message : fallback);

function Chip({ text, good }: { text: string; good: boolean }) {
  return <span className={`shrink-0 whitespace-nowrap rounded-full px-2 py-0.5 text-[10px] font-semibold ${good
    ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
    : "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300"}`}>{text}</span>;
}

/** 許可のことを先に言う（許可が無ければ、起きていても使えない）。 */
function MachineState({ machine }: { machine: BorrowMachine | undefined }) {
  const text = machine ? PERMISSION[machine.permission] ?? powerLabel(machine.status) : POWER.missing;
  return <Chip text={text} good={machine?.permission === "approved" && ["up", "asleep"].includes(machine.status)} />;
}

export function useBorrowOverview(enabled: boolean, refresh: number | false = false) {
  return useQuery({ queryKey: OVERVIEW, queryFn: borrowOverview, enabled, refetchInterval: refresh });
}

function useWake() {
  const queryClient = useQueryClient();
  const show = useToasts((state) => state.show);
  return useMutation({
    mutationFn: wakeNode,
    onSuccess: () => show("起こしています。1 分ほどかかることがあります"),
    onError: (error) => show(reason(error, "起こせませんでした"), "error"),
    onSettled: () => queryClient.invalidateQueries({ queryKey: OVERVIEW }),
  });
}

function usePlace() {
  const queryClient = useQueryClient();
  const show = useToasts((state) => state.show);
  return useMutation({
    mutationFn: ({ id, machine }: { id: string; machine: string; done: string }) => placeAddon(id, machine),
    onSuccess: (_result, { done }) => show(done),
    onError: (error) => show(reason(error, "動かす機械を変えられませんでした"), "error"),
    onSettled: () => Promise.all([OVERVIEW, placementKey, ["addons"], ["addons-effective"]].map((queryKey) => queryClient.invalidateQueries({ queryKey }))),
  });
}

/** 一覧の行の札: どの機械で動くかと、その様子。 */
export function BorrowedMachine({ machineId }: { machineId: string }) {
  const { data } = useBorrowOverview(true, 15_000);
  if (!data) return null;
  const machine = data.machines.find((item) => item.id === machineId);
  return <span className="flex min-w-0 max-w-full flex-wrap items-center gap-1.5" data-testid="borrowed-machine">
    <span className="min-w-0 truncate text-[11px] font-medium text-zinc-500 dark:text-zinc-400">{machine?.name ?? "ほかの機械"} で動きます</span><MachineState machine={machine} />
  </span>;
}

/** 借りている行の操作。この機械にも入っていれば、どちらで動かすかを選ぶ面（仕事の配り方）へ。無ければ使うのをやめる。 */
export function StopBorrowing({ id, name }: { id: string; name: string }) {
  const { data } = useBorrowOverview(true);
  const [asking, setAsking] = useState(false);
  const place = usePlace();
  if (!data) return null;
  if (data.borrowed.find((item) => item.id === id)?.installed_here) return <Link to="/settings/placement" state={{ anchor: `[data-placement-kind='addon:${id}']` }}
    className="flex min-h-11 items-center rounded-xl px-3 text-xs font-medium text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">動かす機械を変える</Link>;
  return <>
    <button type="button" disabled={place.isPending} onClick={() => setAsking(true)} className="rounded-xl px-3 py-2 text-xs font-medium text-zinc-600 hover:bg-zinc-100 disabled:opacity-40 dark:text-zinc-300 dark:hover:bg-zinc-800">使うのをやめる</button>
    {asking && <ConfirmDialog title={`${name} を使うのをやめますか？`} message="この機械の一覧から消えます。貸している機械の中身と、受け取り済みの物は消えません。" confirmLabel="やめる" onClose={() => setAsking(false)}
      onConfirm={() => { setAsking(false); place.mutate({ id, machine: "", done: "使うのをやめました" }); }} />}
  </>;
}

/** ほかの機械を使う手順（機械を選ぶ → 許可を頼む → 任されたことを見て、Add-on を選ぶ）。「仕事の配り方」から開く。machineId があれば、その機械から始める。 */
export function BorrowSheet({ machineId = "", onClose }: { machineId?: string; onClose: () => void }) {
  const [chosen, setChosen] = useState(machineId);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data, isError, error } = useBorrowOverview(true, 4_000);
  const machine = data?.machines.find((item) => item.id === chosen);
  const granted = JSON.stringify(data?.machines.map((item) => [item.id, item.permission, item.allows]));
  // 許可が変わったら、配り方と会話の「＋」（チームの入口）も読み直す
  useEffect(() => { if (granted) for (const queryKey of [placementKey, TEAM_MACHINES_KEY]) void queryClient.invalidateQueries({ queryKey }); }, [granted, queryClient]);
  return <BottomSheet title="ほかの機械を使う" onClose={onClose} stable>
    {!data ? <p role="status" className="text-sm text-zinc-500">{isError ? reason(error, "機械の一覧を読めませんでした") : "機械を確認しています…"}</p>
      : machine ? <MachineOffer key={machine.id} machine={machine} onBack={() => setChosen("")} /> : <div className="space-y-3">
        <p className="text-sm text-zinc-500 dark:text-zinc-400">画像や音楽の Add-on・AI チーム・コマンドを、別の機械に任せます。許可は機械ごとに 1 回です。できた物はこの機械へ届きます。</p>
        <ul className="space-y-2">{data.machines.map((item) => <li key={item.id}>
          <button type="button" onClick={() => setChosen(item.id)} className="flex min-h-12 w-full items-center gap-2 rounded-xl border border-zinc-200 px-3 text-left hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-800">
            <span className="min-w-0 flex-1 truncate text-sm font-medium">{item.name}</span>
            {item.permission === "none" ? <span className="shrink-0 text-xs text-zinc-500 dark:text-zinc-400">{powerLabel(item.status)}</span> : <MachineState machine={item} />}
          </button></li>)}</ul>
        {data.machines.length === 0 && <div className="space-y-3 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-950"><p className="text-sm text-zinc-500">登録した機械がありません。先に「別の機械」でつないでください。</p>
          <button type="button" className={primary} onClick={() => navigate("/settings/nodes")}>別の機械を開く</button></div>}
      </div>}
  </BottomSheet>;
}

function MachineOffer({ machine, onBack }: { machine: BorrowMachine; onBack: () => void }) {
  const queryClient = useQueryClient();
  const { data: overview } = useBorrowOverview(true);
  const rest = useRests(["asleep", "down", "cooldown"].includes(machine.status)).get(machine.id)?.rest;
  const approved = machine.permission === "approved";
  const waiting = machine.permission === "pending";      // 許可されたかは、一覧（4 秒おき）がサーバーで聞き直す
  const asked = waiting || approved;
  // 貸している物は、開いている間だけ聞き直す（相手で増やした物がすぐ出る）。寝ている機械へは聞かない（起こさない）
  const offer = useQuery({ queryKey: [...OVERVIEW, machine.id, machine.permission], queryFn: async () => {
    const view = await checkBorrow(machine.id);
    if (view.permission !== machine.permission || JSON.stringify(view.allows) !== JSON.stringify(machine.allows)) void queryClient.invalidateQueries({ queryKey: OVERVIEW, exact: true });
    return view;
  }, enabled: approved && machine.status !== "asleep", retry: false, refetchInterval: 10_000 });
  const request = useMutation({ mutationFn: () => requestBorrow(machine.id), onSettled: () => queryClient.invalidateQueries({ queryKey: OVERVIEW, exact: true }) });
  const forget = useMutation({ mutationFn: () => forgetBorrow(machine.id), onSettled: () => queryClient.invalidateQueries({ queryKey: OVERVIEW, exact: true }) });
  const place = usePlace();
  const wake = useWake();
  const failed = request.error ?? forget.error ?? offer.error;
  const mine = (id: string) => overview?.borrowed.some((item) => item.id === id && item.machine === machine.id);
  const allows = offer.data?.allows ?? machine.allows ?? {};
  const jobs: [string, boolean | undefined][] = [["Nexarch の AI チーム", allows.teams], ["試験・確認と、頼まれたコマンド", allows.work], ["ファイル・プロジェクト・会話", allows.desk], ["端末と CLI", allows.shell]];

  return <div className="space-y-4" data-testid="borrow-machine">
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" onClick={onBack} className={quiet}>戻る</button>
      <h3 className="min-w-0 flex-1 truncate text-sm font-semibold">{machine.name}</h3>
      <Chip text={powerLabel(machine.status, rest)} good={["up", "asleep"].includes(machine.status)} />
    </div>
    {["asleep", "down", "cooldown"].includes(machine.status) && <div className="space-y-2 rounded-xl bg-zinc-50 p-3 text-sm dark:bg-zinc-950">
      <p>{machine.can_wake ? `${moodSentence("この機械", moodOf("asleep", rest))}。頼む・選ぶ前に起こしてください。` : `${moodSentence("この機械", "silent")}。電源が入っているか確かめてください。`}</p>
      {machine.can_wake && <button type="button" className={primary} disabled={wake.isPending} onClick={() => wake.mutate(machine.id)}>{MOOD[moodOf("asleep", rest)].act}</button>}
    </div>}
    {!machine.hand && <p className="rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">{machine.name} は手元の機械とみなしていないので、ファイルと守る資料は渡せません（「別の機械」で変えられます）。</p>}
    {!asked && machine.llm_only && <p className="rounded-xl bg-zinc-50 p-3 text-sm text-zinc-600 dark:bg-zinc-950 dark:text-zinc-300" data-testid="borrow-llm-only">LLM だけ使えます（この機械には AONEXIS がありません）。Add-on・AI チーム・コマンドは任せられません。</p>}
    {!asked && !machine.llm_only && <div className="space-y-3">
      <p className="text-sm text-zinc-500 dark:text-zinc-400">{machine.permission === "none" ? "" : `${machine.why || "許可が取り消されています"}。`}使うには、{machine.name} の画面で許可が要ります。頼むと 6 桁の番号が出ます。何を任せるか（Add-on・AI チーム・コマンド）は、許可する人が選びます。</p>
      <button type="button" className={`${primary} w-full`} disabled={request.isPending} onClick={() => request.mutate()}>{request.isPending ? "頼んでいます…" : ASK[machine.permission]}</button>
    </div>}
    {waiting && <div className="space-y-2 rounded-2xl border border-zinc-200 p-4 text-center dark:border-zinc-700">
      <p className="text-sm">{machine.name} で AONEXIS を開き、同じ番号が出ているか見くらべて、任せることを選んで許可してください</p>
      <p className="num text-3xl font-semibold tracking-[0.2em]" aria-label={`番号 ${machine.code.split("").join(" ")}`}>{machine.code}</p>
      <p className="text-xs text-zinc-500" role="status">許可を待っています{machine.expires_at ? `（${new Date(machine.expires_at * 1000).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" })} まで）` : ""}</p>
      <p className="rounded-xl bg-zinc-50 p-3 text-left text-xs leading-relaxed text-zinc-600 dark:bg-zinc-950 dark:text-zinc-300" data-testid="borrow-where">{machine.name} で開く所: <b className="font-semibold">Home の「要対応」</b>、または<b className="font-semibold">「{LENDER_FACE}」</b>のいちばん上。この面は閉じてもかまいません。許可されると、ひとりでに使えるようになります。</p>
    </div>}
    {approved && jobs.some(([, on]) => on !== undefined) && <ul className="divide-y divide-zinc-100 rounded-xl border border-zinc-200 px-3 dark:divide-zinc-800 dark:border-zinc-700" aria-label="任せられること">{jobs.filter(([, on]) => on !== undefined).map(([label, on]) => <li key={label} className="flex min-h-11 items-center gap-2 py-2">
      <span className="min-w-0 flex-1 text-sm">{label}</span><Chip text={on ? "任せられます" : "許可されていません"} good={!!on} /></li>)}</ul>}
    {approved && offer.isFetching && !offer.data && <p role="status" className="text-sm text-zinc-500">貸している Add-on を確認しています…</p>}
    {approved && offer.data?.offered && <ul className="space-y-2" aria-label="使える Add-on">{offer.data.offered.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
      <p className="min-w-0 flex-1 truncate text-sm font-medium" title={item.name}>{item.name}<span className="num ml-2 text-[10px] font-normal text-zinc-400">v{item.version}</span></p>
      {mine(item.id) ? <Chip text="使っています" good /> : <button type="button" className={primary} disabled={place.isPending}
        onClick={() => place.mutate({ id: item.id, machine: machine.id, done: `${item.name} を ${machine.name} で動かします` })}>使う</button>}
    </li>)}{offer.data.offered.length === 0 && <li className="text-sm text-zinc-500">貸している Add-on はありません。</li>}</ul>}
    {approved && <p className="text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">増やす・減らすときは、{machine.name} の「{LENDER_FACE}」にある「ほかの機械へ貸す」で選びます。変えると、ここにもひとりでに出ます。</p>}
    {failed && <p role="alert" className="rounded-xl bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950/40 dark:text-red-300">{reason(failed, "うまくいきませんでした")}</p>}
    {asked && <button type="button" className="min-h-11 rounded-xl px-3 text-xs text-red-600 hover:bg-red-50 dark:hover:bg-red-950/40" disabled={forget.isPending} onClick={() => forget.mutate()}>{waiting ? "頼むのをやめる" : `${machine.name} の許可を手放す`}</button>}
  </div>;
}

const WHY: Record<BorrowedScreen["screen"], (name: string) => string> = {
  ready: () => "", asleep: (name) => moodSentence(name, "silent", { short: true }), not_allowed: (name) => `${name} で許可が要ります`, old_version: (name) => `${name} と AONEXIS の版が違います`,
  unreachable: (name) => moodSentence(name, "silent", { short: true }), gaming: (name) => `${name} はゲーム中です`, streaming: (name) => `${name} は配信中です`, forbidden: () => "管理者だけが開けます", missing: () => "機械の登録が見つかりません",
};
const HELP: Partial<Record<BorrowedScreen["screen"], string>> = {
  asleep: "起こすと、このまま画面が開きます。1〜2 分かかることがあります。", old_version: "両方が同じ版になると、ひとりでに開きます。",
  forbidden: "この機械では、会話・Workflow・Project Lab から使えます。",
  gaming: "ゲームが終わると、ひとりでに開きます。", streaming: "配信が終わると、ひとりでに開きます。",
};
/** 枠を外さずに待つ様子（一時の不通・ゲーム中）。寝た・許可が無くなった・版が違うときは、外して理由を出す。 */
const WAITS: BorrowedScreen["screen"][] = ["unreachable", "gaming", "streaming"];
/** 届いた知らせのうち、このブラウザでもう出した物。画面を開き直すたびに、同じ知らせを出さない。 */
const TOLD = "aonexis.borrowed.told";
function firstTime(id: string): boolean {
  let seen: string[] = [];
  try { seen = JSON.parse(localStorage.getItem(TOLD) ?? "[]") as string[]; } catch { /* 読めなければ、出す */ }
  if (!Array.isArray(seen)) seen = [];
  if (seen.includes(id)) return false;
  try { localStorage.setItem(TOLD, JSON.stringify([...seen, id].slice(-100))); } catch { /* 覚えられなくても、出す */ }
  return true;
}

/** 借りている Add-on の画面。動かしている機械につながれば、手元のログインのまま、この枠に本物の画面を出す（docs/one-desk.md「借りた Add-on の画面」）。
 *  出せない間は、理由と次の一手を 1 枚で出し、つながったらひとりでに画面へ替わる。寝ている機械を、開いただけでは起こさない。 */
export function BorrowedScreenView({ addon, contribution, routePath }: { addon: EffectiveAddon; contribution: EffectiveContribution; routePath: string }) {
  const navigate = useNavigate();
  const can = useAuth((state) => state.can);
  const show = useToasts((state) => state.show);
  const key = [...OVERVIEW, "screen", addon.id];
  const { data, isError } = useQuery({ queryKey: key, queryFn: () => borrowedScreen(addon.id), refetchInterval: (query) => (query.state.data?.screen === "ready" ? 10_000 : 4_000) });
  const { waking } = useWakeMachine(data?.machine ?? "");
  const rest = useRests(data?.screen === "asleep" || data?.screen === "unreachable").get(data?.machine ?? "")?.rest;
  const name = data?.name || "貸している機械";
  // 作業画面がデスクトップ向けの Add-on は、狭い画面では今までどおり案内だけ
  const fits = !(contribution.mobile === "companion" && window.matchMedia("(max-width: 767px)").matches);
  /* 開いている間の一時の不通では、枠を外さない（画面の中の作業を失わせない）。寝た・許可が無くなった・版が違うときは、外して理由を出す。 */
  const [shown, setShown] = useState(false);
  const state = data?.screen;
  /* 戻った回数。不通の間に読み直されて断りの答えが出たままの枠を、戻ったときに読み直させる。 */
  const [back, setBack] = useState(0);
  const before = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!state) return;
    if (state === "ready" && before.current && before.current !== "ready" && shown) setBack((value) => value + 1);
    before.current = state;
    setShown(state === "ready" || (WAITS.includes(state) && shown));
  }, [state]); // eslint-disable-line react-hooks/exhaustive-deps
  const told = useRef(new Set<string>());
  useEffect(() => {
    for (const note of data?.delivered ?? []) {
      const id = note.id ?? `${note.at}:${note.name}`;
      if (told.current.has(id)) continue;
      told.current.add(id);
      if (!firstTime(id)) continue;
      show(note.error ? `「${note.name}」を受け取れませんでした: ${note.error}` : `「${note.name}」を、この機械の「${note.folder}」へ受け取りました`, note.error ? "error" : "success");
    }
  }, [data?.delivered, show]);
  const away = useMemo(() => ({ id: data?.machine ?? "", name }), [data?.machine, name]);

  if (fits && shown && data) return <div className="flex h-full min-h-0 flex-col" data-testid="borrowed-screen">
    {state !== "ready" && <p role="status" className="shrink-0 bg-amber-50 px-4 py-2 text-center text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-300">{state === "gaming" ? `${name} はゲーム中です。終わると、このまま続けられます。` : state === "streaming" ? `${name} は配信中です。終わると、このまま続けられます。` : `${name} につながりません。つながると、このまま続けられます。`}</p>}
    <div className="min-h-0 flex-1"><EmbeddedAddonView key={`${addon.id}:${contribution.id}`} addon={addon} contribution={contribution} routePath={routePath} away={away} back={back} /></div>
  </div>;

  const why = !data ? "" : !fits ? "この画面はデスクトップ向けです" : (data.screen === "asleep" || data.screen === "unreachable") && rest ? moodSentence(name, rest, { short: true }) : WHY[data.screen](name);
  return <div className="mx-auto max-w-lg p-4" data-testid="borrowed-guide"><section className="rounded-2xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
    <div className="flex flex-wrap items-center gap-2"><h2 className="font-semibold">{addon.name}</h2>{data && <Chip text={`${name}・${powerLabel(data.status, rest)}`} good={["up", "asleep"].includes(data.status)} />}</div>
    <p className="mt-2 text-sm font-medium" role="status">{isError ? "機械の様子を確認できませんでした。" : !data ? `${name} の様子を確認しています…` : !fits ? why : waking && data.screen === "asleep" ? `${name} を${MOOD.waking.word}…` : data.screen === "ready" ? `${name} の画面を開いています…` : why}</p>
    {data && <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">{!fits ? "広い画面で開くと、ここに出ます。" : data.screen === "not_allowed" || data.screen === "missing" ? data.message
      : data.screen === "unreachable" ? `${data.message ? `${data.message.replace(/。$/, "")}。` : ""}つながると、ひとりでに開きます。` : HELP[data.screen]}</p>}
    <div className="mt-4 flex flex-wrap items-center gap-2">
      {data?.screen === "asleep" && data.can_wake && can("settings.manage") && <WakeButton id={data.machine} className={primary} />}
      {can("settings.manage") && <button type="button" className={quiet} onClick={() => navigate("/settings/placement", { state: { anchor: `[data-placement-kind='addon:${addon.id}']` } })}>動かす機械を変える</button>}
      {data?.screen_url && <a href={`${data.screen_url}/${encodeURIComponent(contribution.id)}`} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center px-2 text-xs text-zinc-500 underline underline-offset-2 dark:text-zinc-400">別タブで {name} を開く</a>}
    </div>
  </section></div>;
}
