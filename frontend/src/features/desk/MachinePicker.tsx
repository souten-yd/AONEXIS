/** ほかの機械のフォルダかファイルを選ぶ面。中の一覧は、今ある FilePicker に相手の口（/at/<機械>/files）を渡すだけ。 */
import { useState, type ReactNode } from "react";
import { useMutation } from "@tanstack/react-query";
import { wakeNode } from "../../api/inferenceNodes";
import { FilePicker } from "../../components/FilePicker";
import { useToasts } from "../../stores";
import { useOtherMachines, type OtherMachine, type Place } from "./machines";

export function MachinePicker({ mode, title, confirmLabel, top, onPick, onClose }: {
  mode: "file" | "dir";
  title: (machine: OtherMachine) => string;
  confirmLabel?: string;
  /** 一覧の上に出す物。機械の選択の下に並ぶ。 */
  top?: ReactNode;
  onPick: (place: Place, machine: OtherMachine) => void;
  onClose: () => void;
}) {
  const show = useToasts((s) => s.show);
  const [waking, setWaking] = useState("");
  const machines = useOtherMachines(waking !== "");
  const [chosen, setChosen] = useState("");
  const machine = machines.find((item) => item.id === chosen) ?? machines.find((item) => item.state === "ready") ?? machines[0];
  const wake = useMutation({
    mutationFn: (id: string) => wakeNode(id),
    onMutate: (id) => { setChosen(id); setWaking(id); },
    onError: (error) => { setWaking(""); show(error instanceof Error ? error.message : "起こせませんでした", "error"); },
  });
  if (!machine) return null;
  const ready = machine.state === "ready";
  const files = `/at/${encodeURIComponent(machine.id)}/files`;
  const last = `desk-last:${mode}:${machine.id}`;          // 前に選んだフォルダから始める
  return (
    <FilePicker key={`${machine.id}:${ready}`} mode={mode} title={title(machine)} confirmLabel={confirmLabel} onClose={onClose}
      source={{ rootsUrl: `${files}/roots`, listUrl: `${files}/list`, mkdirUrl: `${files}/directory` }}
      initialPath={localStorage.getItem(last) ?? undefined}
      onSelect={(path) => { localStorage.setItem(last, mode === "dir" ? path : path.slice(0, path.lastIndexOf("/")) || "/"); onPick({ machine: machine.id, path }, machine); }}
      top={(machines.length > 1 || top) && <>
        {machines.length > 1 && <select aria-label="機械" value={machine.id} onChange={(event) => setChosen(event.target.value)}
          className="h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-base dark:border-zinc-700 dark:bg-zinc-950 sm:text-sm">
          {machines.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>}
        {top}
      </>}
      blocked={!ready && (
        <div className="px-4 py-8 text-center text-sm text-zinc-600 dark:text-zinc-300">
          <p role="status">{waking === machine.id ? `${machine.name} を起こしています。1〜2 分かかることがあります。` : machine.message || `${machine.name} は、いま使えません`}</p>
          {machine.can_wake && waking !== machine.id && (
            <button type="button" onClick={() => wake.mutate(machine.id)} className="mt-4 min-h-11 rounded-xl bg-accent-600 px-5 text-sm font-medium text-white hover:bg-accent-700">起こして開く</button>
          )}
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
