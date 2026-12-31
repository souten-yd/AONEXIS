/** ほかの機械のフォルダかファイルを選ぶ面。中の一覧は、今ある FilePicker に機械を渡すだけ。 */
import { useEffect, useState, type ReactNode } from "react";
import { machineOf } from "../../api/machine";
import { FilePicker } from "../../components/FilePicker";
import { Skeleton } from "../../components/ui";
import { WakeButton } from "../machines/MachineParts";
import { useWakeMachine } from "../machines/machines";
import { useOtherMachines, useProjectRoot, type OtherMachine, type Place } from "./machines";

export function MachinePicker({ mode, project = false, title, confirmLabel, top, onPick, onClose }: {
  mode: "file" | "dir";
  /** プロジェクトの置き場から始める */
  project?: boolean;
  title: (machine: OtherMachine) => string;
  confirmLabel?: string;
  /** 一覧の上に出す物。機械の選択の下に並ぶ。 */
  top?: ReactNode;
  onPick: (place: Place, machine: OtherMachine) => void;
  onClose: () => void;
}) {
  const machines = useOtherMachines();
  const first = machines.find((item) => item.state === "ready") ?? machines[0];
  const [chosen, setChosen] = useState(first?.id ?? "");
  // 写し先は、開いたときの機械に決める。開いている間に寝た・起きた機械があっても、黙って別の機械へ替えない（替えるのは、選んだときだけ）。
  if (!chosen && first) setChosen(first.id);               // 一覧が後から届いた
  const machine = machines.find((item) => item.id === (chosen || first?.id));
  const { waking } = useWakeMachine(machine?.id ?? "");
  const ready = machine?.state === "ready";
  const root = useProjectRoot(machine?.id ?? "", project && ready);
  const gone = !!chosen && !machine;                       // 選んだ機械が一覧から消えた（許可の取り消し）。別の機械へは移さず、閉じる
  useEffect(() => { if (gone) onClose(); }, [gone]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!machine) return null;
  const last = `desk-last:${mode}:${machine.id}`;          // 前に選んだフォルダから始める
  return (
    <FilePicker key={`${machine.id}:${ready}:${root ?? "…"}`} mode={mode} title={title(machine)} confirmLabel={confirmLabel} onClose={onClose}
      machine={machineOf(machine.id)}
      initialPath={root || (localStorage.getItem(last) ?? undefined)}
      onSelect={(path) => { if (!project) localStorage.setItem(last, mode === "dir" ? path : path.slice(0, path.lastIndexOf("/")) || "/"); onPick({ machine: machine.id, path }, machine); }}
      top={(machines.length > 1 || top) && <>
        {machines.length > 1 && <select aria-label="機械" value={machine.id} onChange={(event) => setChosen(event.target.value)}
          className="h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-base dark:border-zinc-700 dark:bg-zinc-950 sm:text-sm">
          {machines.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>}
        {top}
      </>}
      blocked={ready ? root === undefined && <Skeleton className="m-4 h-24" /> : (
        <div className="px-4 py-8 text-center text-sm text-zinc-600 dark:text-zinc-300">
          <p role="status">{waking ? `${machine.name} を起こしています。1〜2 分かかることがあります。` : machine.message || `${machine.name} は、いま使えません`}</p>
          {machine.can_wake && !waking && <WakeButton id={machine.id} className="mt-4 min-h-11 rounded-xl bg-accent-600 px-5 text-sm font-medium text-white hover:bg-accent-700" onWake={() => setChosen(machine.id)} />}
        </div>
      )} />
  );
}

/** 会話の添付で選んだ、ほかの機械のファイル。名前・種類・大きさは File と同じ名前で持つ（大きさは、写すまで分からない）。 */
export interface MachineFile extends Place { name: string; type: string; size: number }

/** 会話の添付の「ほかの機械のファイル」。使える機械が無ければ label は空。 */
export function useMachineFile(onPick: (file: MachineFile) => void) {
  const machines = useOtherMachines();
  const [open, setOpen] = useState(false);
  return {
    label: machines.length === 0 ? "" : machines.length === 1 ? `${machines[0].name} のファイル` : "ほかの機械のファイル",
    open: () => setOpen(true),
    sheet: open && (
      <MachinePicker mode="file" title={(machine) => `${machine.name} のファイルを添付`} onClose={() => setOpen(false)}
        onPick={(place) => {
          setOpen(false);
          const name = place.path.slice(place.path.lastIndexOf("/") + 1);
          onPick({ ...place, name, type: /\.(png|jpe?g|webp|gif)$/i.test(name) ? "image/" : "", size: 0 });
        }} />
    ),
  };
}
