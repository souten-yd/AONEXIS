/** 「機械を追加」の続き: 選んだ機械が AONEXIS のとき、相手の画面に出た 6 桁でつなぐ（docs/connect-machines.md）。
 *  1 回押すと、機械の登録・自分の機械としての扱い・貸し借りの許可・起こし方までが、両方向に入る。鍵はこの画面に来ない。 */
import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { LentThings } from "../../api/addonLending";
import { type InferenceNode, type PairFound, nodesKey } from "../../api/inferenceNodes";
import { type LinkedNode, linkMachine } from "../../api/link";
import { LendChoice, NOTHING, lentNames, nothing, useLending } from "./AddonLendingSettings";
import { PairHubWake } from "./NodePairing";
import { refusedPower } from "./NodeRemote";
import { PowerLimit } from "./NodeWake";
import { RelatedLinks, SwitchRow, settingsHintClass, settingsInputClass } from "./primitives";

const btn = "min-h-11 rounded-xl px-4 text-sm font-medium disabled:opacity-40";
const primary = `${btn} bg-accent-600 text-white`;
const ghost = `${btn} bg-zinc-100 dark:bg-zinc-800`;

export function LinkJoin({ target, onLinked, onBack }: { target: PairFound; onLinked: (node: LinkedNode, lent: string) => void; onBack: () => void }) {
  const qc = useQueryClient();
  const [code, setCode] = useState("");
  const [both, setBoth] = useState(true);
  const before = target.lent ?? null;                                            // つなぎ直し: いま、この相手に使わせている物から始める
  const [things, setThings] = useState<LentThings>(before ? { ...before, shell: false } : NOTHING);          // 端末は、つなぐたびに選ぶ
  const addons = useLending()?.addons ?? [];
  const names = (chosen: LentThings) => ["モデル", ...(nothing(chosen) ? [] : [lentNames(chosen, addons)])].join("・");
  const lent = names(things);
  const input = useRef<HTMLInputElement>(null);
  const join = useMutation({
    mutationFn: () => linkMachine(target.host, code, both ? things : null),
    onSuccess: (node) => { void qc.invalidateQueries({ queryKey: nodesKey }); onLinked(node, lent); },
    onError: () => { setCode(""); input.current?.focus(); },
  });
  useEffect(() => input.current?.focus(), []);
  return (
    <form className="space-y-3" data-testid="link-join" onSubmit={(e) => { e.preventDefault(); if (code.length === 6 && !join.isPending) join.mutate(); }}>
      <p className="text-sm"><b className="break-words">{target.name}</b> <span className="break-all font-mono text-xs text-zinc-500">{target.host}</span></p>
      {join.isError && <p role="alert" className="rounded-xl bg-red-500/10 p-2.5 text-xs text-red-700 dark:text-red-300" data-testid="link-error">{join.error.message}</p>}
      {target.pairing_open
        ? <p className="text-xs text-emerald-700 dark:text-emerald-400" role="status" data-testid="pair-window-open">相手の画面に、番号が出ています。</p>
        : <p className="rounded-xl bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-300" role="status" data-testid="pair-window-closed">
            {target.name} の画面で「設定 › まかせ方 › くわしく › 別の機械 › ほかの AONEXIS につながせる」の「つなぐ」を押してください。番号が出ると、この表示が変わります。</p>}
      <label className="block text-xs text-zinc-500">相手の画面に出ている 6 桁の番号
        <input ref={input} aria-label="つなぐ番号" inputMode="numeric" pattern="[0-9]*" autoComplete="one-time-code" maxLength={6} placeholder="000000"
          value={code} disabled={join.isPending} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
          className={`${settingsInputClass} mt-1 block w-full max-w-60 text-center font-mono text-2xl tracking-[0.35em] tabular-nums`} />
      </label>
      <div className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700" data-testid="link-both">
        <SwitchRow label={`こちらの機械も、${target.name} から使えるようにする`} ariaLabel="こちらの機械も使えるようにする" hint={both ? `使わせる物: ${lent}`
          : before ? `つなぐと、前から使わせている物（${names(before)}）を取り消します。${target.name} が始めて、まだ動いている物も止まります` : "あとから使えるようにするには、もう一度つなぎます"}
          checked={both} onChange={setBoth} disabled={join.isPending} />
        {both && before?.shell && !things.shell && <p className="mt-2 break-words rounded-xl bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-300" data-testid="link-shell-before">
          {target.name} は、いまこの機械の端末と CLI も使えます。つなぎ直すと、切になります。続けて使わせるなら、下の「使わせる物を足す」で入にしてください。</p>}
        {both && (
          <details className="mt-1">
            <summary className="flex min-h-11 cursor-pointer items-center text-sm text-accent-700 dark:text-accent-400">使わせる物を足す</summary>
            <LendChoice addons={addons} chosen={things} onChange={setThings} />
          </details>
        )}
      </div>
      <p className={settingsHintClass}>つなぐと{both ? "、お互いを" : ""}「自分の機械」として扱い、鍵をかけた会話などの守る資料も渡せる相手になります。</p>
      {target.relink && <p className={settingsHintClass} data-testid="link-again">登録してある同じ機械の、鍵と許可を入れ直します。名前と使い方の設定は残ります。{target.off && "いまは「無効」ですが、つなぐと有効に戻ります。"}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={primary} disabled={code.length !== 6 || join.isPending}>{join.isPending ? "つないでいます…" : "自分の機械としてつなぐ"}</button>
        <button type="button" className={ghost} disabled={join.isPending} onClick={onBack}>戻る</button>
      </div>
    </form>
  );
}

export function LinkDone({ node, lent, onNode, onClose }: { node: LinkedNode; lent: string; onNode: (n: InferenceNode) => void; onClose: () => void }) {
  const wol = node.power.wake === "wol";
  return (
    <div className="space-y-3" data-testid="link-joined">
      <p className="text-sm font-semibold text-emerald-700 dark:text-emerald-400" role="status">{node.name} につながりました</p>
      <p className={settingsHintClass}>
        モデル {node.models.length} 個が使えます。{wol ? "休んでいるときは、Wake-on-LAN で起こせます。" : node.power.wake === "none" && node.pair_auto?.wake_reason_text}
      </p>
      {node.back?.state === "linked" && <p className="break-words text-sm" data-testid="link-back">{node.name} からも、この機械の{lent}を使えます。<span className={`block ${settingsHintClass}`}>変える・取り消すのは「ほかの機械へ貸す」です。</span></p>}
      {node.back?.state === "revoked" && <p className="break-words text-sm" data-testid="link-back-revoked">{node.name} に前から使わせていた物は、取り消しました。</p>}
      {(node.back?.state === "failed" || node.back?.state === "kept") && (
        <p role="status" className="break-words rounded-xl bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-300" data-testid="link-back-failed">
          <b className="block text-sm">{node.back.state === "kept" ? `${node.name} に使わせる物は、前のままです` : `${node.name} からこちらは使えません`}</b>{node.back.message}</p>
      )}
      {refusedPower(node) && <PowerLimit node={node} />}
      {!wol && <PairHubWake node={node} onNode={onNode} />}
      <RelatedLinks title="次にすること" items={[{ label: `会話やほかの仕事を ${node.name} で動かす`, where: "仕事の配り方", to: "/settings/placement" }]} />
      <button type="button" className={primary} onClick={onClose}>完了</button>
    </div>
  );
}
