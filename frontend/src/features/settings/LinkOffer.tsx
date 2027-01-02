/** Settings →「別の機械」→「ほかの AONEXIS につながせる」: 使わせる物を選んで「つなぐ」→ 6 桁 → つながった相手（docs/connect-machines.md）。
 *  番号はサーバーのメモリだけにあり、出した本人の画面にだけ出る。つながったあとの変更・取り消しは「ほかの機械へ貸す」。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type LentThings, lendingKey } from "../../api/addonLending";
import { nodesKey } from "../../api/inferenceNodes";
import { type LinkWindow, closeLinkWindow, fetchLinkWindow, linkKey, openLinkWindow } from "../../api/link";
import { useToasts } from "../../stores";
import { LendChoice, NOTHING, PERMITS, lentNames, nothing, useLending } from "./AddonLendingSettings";
import { AttentionMark, ChoiceButtons, SettingsCard, SwitchRow, settingsHintClass } from "./primitives";

const btn = "min-h-11 whitespace-nowrap rounded-xl px-4 text-sm font-medium disabled:opacity-40";
const main = `${btn} bg-accent-600 text-white hover:bg-accent-700`;
const plain = `${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700`;

const ENDED: Partial<Record<LinkWindow["state"], string>> = {
  expired: "番号の期限（10 分）が過ぎました。もう一度「つなぐ」を押すと、新しい番号が出ます。",
  wrong: "番号の間違いが続いたので、受け付けをやめました。もう一度「つなぐ」を押すと、新しい番号が出ます。",
  failed: "相手の機械が、つなぐのを終えられませんでした。新しい許可は残していません。もう一度「つなぐ」を押してください。",
};

/** 逆向き（この機械から、番号を入れた機械を使う）の様子。 */
const BACK: Record<LinkWindow["back"], (name: string) => string> = {
  "": () => "", waiting: (name) => `この機械からも ${name} を使えるようにしています…`, linked: (name) => `この機械からも ${name} を使えます。何をどの機械で動かすかは「仕事の配り方」で決めます。`,
  failed: (name) => `この機械から ${name} を使えるようにはできませんでした。理由は、番号を入れた機械の画面に出ています。`,
};

export function LinkOffer() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const lending = useLending();
  const [mode, setMode] = useState<"all" | "some">("all");
  const [some, setSome] = useState<LentThings>(NOTHING);
  const { data: view } = useQuery({
    queryKey: linkKey, queryFn: fetchLinkWindow,
    refetchInterval: (q) => (["open", "joining"].includes(q.state.data?.state ?? "") || q.state.data?.back === "waiting" ? 3000 : false),
  });
  const act = useMutation({
    mutationFn: (run: () => Promise<LinkWindow>) => run(),
    onSuccess: (next) => qc.setQueryData(linkKey, next),
    onError: (e) => show(e instanceof Error ? e.message : "操作できませんでした", "error"),
  });
  const linked = view?.state === "linked";
  useEffect(() => {
    if (!linked) return;
    void qc.invalidateQueries({ queryKey: lendingKey });
    setSome((before) => ({ ...before, shell: false }));          // 次につなぐ機械へ、選びを持ち越さない
  }, [linked, qc]);
  const back = view?.back;
  useEffect(() => { if (back === "linked") void qc.invalidateQueries({ queryKey: nodesKey }); }, [back, qc]);
  if (!view || !lending) return null;

  const all: LentThings = { addons: lending.addons.map((addon) => addon.id), teams: true, work: true, desk: true, shell: some.shell, power: true };          // 端末だけは、どちらの選び方でも選んでもらう
  const things = mode === "all" ? all : some;
  const using = lending.borrowers.filter((row) => row.shell).map((row) => row.name);
  const [, , shellLabel, shellHint] = PERMITS.find(([key]) => key === "shell")!;
  return (
    <SettingsCard title="ほかの AONEXIS につながせる" testId="link-offer"
      description="手元の AONEXIS（司令塔）から、この機械を使えるようにします。ここで出した 6 桁の番号を、手元の「設定 › まかせ方 › くわしく › 別の機械 › 機械を追加」に入れます。">
      {view.state === "open" || view.state === "joining" ? (
        <div className="space-y-3" data-testid="link-open">
          {view.state === "joining" ? <p role="status" className="text-sm">{view.name} とつないでいます…</p> : view.code ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm">手元の AONEXIS に、この番号を入れてください</p>
                <AttentionMark label={view.expires_in >= 60 ? `あと ${Math.ceil(view.expires_in / 60)} 分` : `あと ${view.expires_in} 秒`} />
              </div>
              <p className="font-mono text-4xl font-semibold tracking-[0.2em] tabular-nums" aria-label={`つなぐ番号 ${view.code}`} data-testid="link-code">{view.code}</p>
              <p className={settingsHintClass}>自分の機械にだけ入れてください。1 回使うと、番号は消えます。</p>
            </>
          ) : <p className={settingsHintClass}>ほかの管理者が番号を出しています。番号は、出した人の画面にだけ出ます。</p>}
          <button type="button" className={plain} disabled={act.isPending} onClick={() => act.mutate(closeLinkWindow)}>やめる</button>
        </div>
      ) : (
        <div className="space-y-3">
          {linked && (
            <p role="status" className="rounded-xl bg-emerald-500/10 p-3 text-sm text-emerald-800 dark:text-emerald-300" data-testid="link-done">
              <b className="break-words">{view.name} とつながりました</b>{view.back && <span className="mt-0.5 block text-xs" data-testid="link-done-back">{BACK[view.back](view.name)}</span>}<span className="mt-0.5 block text-xs">使わせる物を変える・取り消すのは、下の「ほかの機械へ貸す」です。</span>
            </p>
          )}
          {ENDED[view.state] && <p role="alert" className="rounded-xl bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-300" data-testid="link-ended">{ENDED[view.state]}</p>}
          <ChoiceButtons ariaLabel="使わせる物" value={mode} onChange={setMode} options={[["all", "自分の機械に使わせる"], ["some", "選んで使わせる"]]} />
          {mode === "some" && <LendChoice addons={lending.addons} chosen={some} onChange={setSome} />}
          <p className={`break-words ${settingsHintClass}`} data-testid="link-things">使わせる物: {["モデル", ...(nothing(things) ? [] : [lentNames(things, lending.addons)])].join("・")}</p>
          {mode === "all" && <p className={`break-words ${settingsHintClass}`} data-testid="link-strong">{PERMITS.find(([key]) => key === "desk")![3]}。</p>}
          {mode === "all" && <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700"><SwitchRow label={shellLabel} ariaLabel={shellLabel} hint={shellHint} checked={some.shell}
            onChange={(shell) => setSome((before) => ({ ...before, shell, desk: before.desk || shell }))} /></div>}
          {using.length > 0 && !things.shell && <p className="break-words rounded-xl bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-300" data-testid="link-shell-before">{using.join("・")} は、いま端末と CLI も使えます。同じ機械をつなぎ直すと、切になります。続けて使わせるなら、入にしてからつないでください。</p>}
          <p className={settingsHintClass}>番号を入れた機械が許せば、この機械からも、その機械を「自分の機械」として使えます（守る資料も渡せる相手になります）。</p>
          <button type="button" className={main} disabled={act.isPending} onClick={() => act.mutate(() => openLinkWindow(things))}>{act.isPending ? "番号を出しています…" : "つなぐ"}</button>
        </div>
      )}
    </SettingsCard>
  );
}
