/** ほかの機械の Add-on を借りる画面（docs/addon-lending.md）: 「仕事の配り方」から開く借りる手順、一覧の札、借り物の画面の代わりの案内。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { borrowOverview, borrowedScreen, checkBorrow, forgetBorrow, placeAddon, requestBorrow, type BorrowMachine } from "../../api/addonBorrow";
import { wakeNode } from "../../api/inferenceNodes";
import { placementKey } from "../../api/placement";
import type { EffectiveAddon } from "../../api/addons";
import { BottomSheet, ConfirmDialog } from "../../components/ui";
import { useAuth, useToasts } from "../../stores";

const OVERVIEW = ["addon-borrow"];
const POWER: Record<string, string> = {
  up: "起きている", busy: "使用中", asleep: "寝ている", waking: "起こしています", warming: "起動中", unknown: "未確認", missing: "登録が消えています", disabled: "無効",
};
const PERMISSION: Partial<Record<BorrowMachine["permission"], string>> = { pending: "許可待ち", revoked: "取り消された", none: "許可がありません" };
const primary = "min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white hover:bg-accent-700 disabled:opacity-40";
const quiet = "min-h-11 rounded-xl bg-zinc-100 px-4 text-sm font-medium hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:hover:bg-zinc-700";
const powerLabel = (status: string) => POWER[status] ?? "応答がありません";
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

/** 借りる手順（機械を選ぶ → 許可を頼む → 使う物を選ぶ）。「仕事の配り方」から開く。machineId があれば、その機械から始める。 */
export function BorrowSheet({ machineId = "", onClose }: { machineId?: string; onClose: () => void }) {
  const [chosen, setChosen] = useState(machineId);
  const navigate = useNavigate();
  const { data, isError, error } = useBorrowOverview(true, 4_000);
  const machine = data?.machines.find((item) => item.id === chosen);
  return <BottomSheet title="ほかの機械の Add-on を使う" onClose={onClose} stable>
    {!data ? <p role="status" className="text-sm text-zinc-500">{isError ? reason(error, "機械の一覧を読めませんでした") : "機械を確認しています…"}</p>
      : machine ? <MachineOffer key={machine.id} machine={machine} onBack={() => setChosen("")} /> : <div className="space-y-3">
        <p className="text-sm text-zinc-500 dark:text-zinc-400">別の機械の AONEXIS に入っている Add-on を、この機械の会話や Workflow から使います。できた物はこの機械へ届きます。</p>
        <ul className="space-y-2">{data.machines.map((item) => <li key={item.id}>
          <button type="button" onClick={() => setChosen(item.id)} className="flex min-h-12 w-full items-center gap-2 rounded-xl border border-zinc-200 px-3 text-left hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-800">
            <span className="min-w-0 flex-1 truncate text-sm font-medium">{item.name}</span>
            {item.permission === "none" ? <span className="shrink-0 text-xs text-zinc-500 dark:text-zinc-400">{powerLabel(item.status)}</span> : <MachineState machine={item} />}
          </button></li>)}</ul>
        {data.machines.length === 0 && <div className="space-y-3 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-950"><p className="text-sm text-zinc-500">登録した機械がありません。先に「推論の機械」でつないでください。</p>
          <button type="button" className={primary} onClick={() => navigate("/settings/nodes")}>推論の機械を開く</button></div>}
      </div>}
  </BottomSheet>;
}

function MachineOffer({ machine, onBack }: { machine: BorrowMachine; onBack: () => void }) {
  const queryClient = useQueryClient();
  const { data: overview } = useBorrowOverview(true);
  const waiting = machine.permission === "pending";
  const asked = waiting || machine.permission === "approved";
  // 許可されるまでは 3 秒ごとに聞く。寝ている機械へは、押されるまで聞かない（起こさない）
  const offer = useQuery({ queryKey: [...OVERVIEW, machine.id, machine.permission], queryFn: async () => {
    const view = await checkBorrow(machine.id);
    if (view.permission !== machine.permission) void queryClient.invalidateQueries({ queryKey: OVERVIEW, exact: true });
    return view;
  }, enabled: asked && machine.status !== "asleep", retry: false, refetchInterval: waiting ? 3_000 : false });
  const request = useMutation({ mutationFn: () => requestBorrow(machine.id), onSettled: () => queryClient.invalidateQueries({ queryKey: OVERVIEW, exact: true }) });
  const forget = useMutation({ mutationFn: () => forgetBorrow(machine.id), onSettled: () => queryClient.invalidateQueries({ queryKey: OVERVIEW, exact: true }) });
  const place = usePlace();
  const wake = useWake();
  const failed = request.error ?? forget.error ?? offer.error;
  const mine = (id: string) => overview?.borrowed.some((item) => item.id === id && item.machine === machine.id);

  return <div className="space-y-4" data-testid="borrow-machine">
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" onClick={onBack} className={quiet}>戻る</button>
      <h3 className="min-w-0 flex-1 truncate text-sm font-semibold">{machine.name}</h3>
      <Chip text={powerLabel(machine.status)} good={["up", "asleep"].includes(machine.status)} />
    </div>
    {["asleep", "down", "cooldown"].includes(machine.status) && <div className="space-y-2 rounded-xl bg-zinc-50 p-3 text-sm dark:bg-zinc-950">
      <p>{machine.can_wake ? "この機械は寝ています。頼む・選ぶ前に起こしてください。" : "この機械が応答しません。電源が入っているか確かめてください。"}</p>
      {machine.can_wake && <button type="button" className={primary} disabled={wake.isPending} onClick={() => wake.mutate(machine.id)}>起こす</button>}
    </div>}
    {!machine.hand && <p className="rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">この機械は手元とみなしていないので、ファイルと守る資料は渡せません（「推論の機械」で変えられます）。</p>}
    {!asked && <div className="space-y-3">
      <p className="text-sm text-zinc-500 dark:text-zinc-400">{machine.permission === "revoked" ? "許可が取り消されたか、番号の期限が切れています。使うには、もう一度頼んでください。" : "使うには、その機械の画面で許可が要ります。頼むと 6 桁の番号が出ます。"}</p>
      <button type="button" className={`${primary} w-full`} disabled={request.isPending} onClick={() => request.mutate()}>{request.isPending ? "頼んでいます…" : "使いたいと頼む"}</button>
    </div>}
    {waiting && <div className="space-y-2 rounded-2xl border border-zinc-200 p-4 text-center dark:border-zinc-700">
      <p className="text-sm">{machine.name} の画面に、同じ番号が出ているか見くらべて、許可してください</p>
      <p className="num text-3xl font-semibold tracking-[0.2em]" aria-label={`番号 ${machine.code.split("").join(" ")}`}>{machine.code}</p>
      <p className="text-xs text-zinc-500" role="status">許可を待っています{machine.expires_at ? `（${new Date(machine.expires_at * 1000).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" })} まで）` : ""}</p>
    </div>}
    {machine.permission === "approved" && offer.isFetching && !offer.data && <p role="status" className="text-sm text-zinc-500">貸している Add-on を確認しています…</p>}
    {machine.permission === "approved" && offer.data?.offered && <ul className="space-y-2">{offer.data.offered.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
      <p className="min-w-0 flex-1 truncate text-sm font-medium" title={item.name}>{item.name}<span className="num ml-2 text-[10px] font-normal text-zinc-400">v{item.version}</span></p>
      {mine(item.id) ? <Chip text="使っています" good /> : <button type="button" className={primary} disabled={place.isPending}
        onClick={() => place.mutate({ id: item.id, machine: machine.id, done: `${item.name} を ${machine.name} で動かします` })}>使う</button>}
    </li>)}{offer.data.offered.length === 0 && <li className="text-sm text-zinc-500">貸している Add-on がありません。{machine.name} の画面で、貸す物を選んでください。</li>}</ul>}
    {failed && <p role="alert" className="rounded-xl bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950/40 dark:text-red-300">{reason(failed, "うまくいきませんでした")}</p>}
    {asked && <button type="button" className="min-h-11 rounded-xl px-3 text-xs text-red-600 hover:bg-red-50 dark:hover:bg-red-950/40" disabled={forget.isPending} onClick={() => forget.mutate()}>{waiting ? "頼むのをやめる" : "この機械の許可を手放す"}</button>}
  </div>;
}

/** 借りている Add-on の画面の代わりの 1 枚（画面はその機械でだけ動く）。 */
export function BorrowedGuide({ addon, viewId }: { addon: EffectiveAddon; viewId: string }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const can = useAuth((state) => state.can);
  const wake = useWake();
  const key = [...OVERVIEW, "screen", addon.id];
  const { data, isError } = useQuery({ queryKey: key, queryFn: () => borrowedScreen(addon.id), refetchInterval: 5_000 });
  const name = data?.name || "貸している機械";
  const sleeping = !!data?.can_wake && ["asleep", "down", "cooldown"].includes(data.status);
  return <div className="mx-auto max-w-lg p-4" data-testid="borrowed-guide"><section className="rounded-2xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900">
    <div className="flex flex-wrap items-center gap-2"><h2 className="font-semibold">{addon.name}</h2>{data && <Chip text={powerLabel(data.status)} good={["up", "asleep"].includes(data.status)} />}</div>
    <p className="mt-2 text-sm text-zinc-500 dark:text-zinc-400" role="status">{isError ? "機械の様子を確認できませんでした。" : `${name} の画面で開きます。この機械では、会話・Workflow・Project Lab から使えます。`}</p>
    {addon.health?.message && <p className="mt-3 rounded-xl bg-zinc-50 p-3 text-xs text-zinc-500 dark:bg-zinc-950 dark:text-zinc-400">{addon.health.message}</p>}
    <div className="mt-4 flex flex-wrap gap-2">
      {data?.screen_url && <a href={`${data.screen_url}/${encodeURIComponent(viewId)}`} target="_blank" rel="noopener noreferrer" className={`${primary} inline-flex items-center`}>{name} で開く</a>}
      {sleeping && can("settings.manage") && <button type="button" className={data.screen_url ? quiet : primary} disabled={wake.isPending} onClick={() => wake.mutate(data.machine, { onSettled: () => queryClient.invalidateQueries({ queryKey: key }) })}>起こす</button>}
      {can("settings.manage") && <button type="button" className={quiet} onClick={() => navigate("/settings/placement", { state: { anchor: `[data-placement-kind='addon:${addon.id}']` } })}>動かす機械を変える</button>}
    </div>
  </section></div>;
}
