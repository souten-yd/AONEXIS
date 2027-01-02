import { useId } from "react";
import { useMachine } from "../../api/machine";
import { MOOD, moodOf } from "../machines/mood";
import { useRests } from "../machines/machines";
import { machineLabel, useWorkPlacement, type PlacementMachine } from "../../api/placement";

/** コマンドを動かせる、ほかの機械（仕事の配り方の「頼まれたコマンド」で使える物）。選んである機械は、使えなくなっても残す。 */
function useOthers(value: string): { here?: PlacementMachine; others: PlacementMachine[]; fixed: boolean } {
  const { data } = useWorkPlacement();
  const run = data?.kinds.find((kind) => kind.kind === "run");
  const able = run?.choices.filter((choice) => choice.ok).map((choice) => choice.machine) ?? [];
  return { fixed: run?.setting.mode === "fixed", here: data?.machines.find((m) => m.here), others: data?.machines.filter((m) => !m.here && (able.includes(m.id) || m.id === value)) ?? [] };
}

/** 「実行」を動かす機械の選択。使える機械がこの機械だけなら、何も出さない。この機械でしか動かせない物には、選択の代わりに理由を出す。 */
export function RunMachine({ stays = "", value, onChange, className = "" }: {
  /** この機械でしか動かせない理由（動かせるなら空） */
  stays?: string;
  value: string; onChange: (machine: string) => void; className?: string;
}) {
  const id = useId();
  const place = useMachine();
  const { here, others, fixed } = useOthers(value);
  const rests = useRests(others.some((m) => !m.awake));
  // ほかの機械のプロジェクトは、その機械で動かす（手元の配り方は使わない）
  if (!place.here || !here || !others.length) return null;
  if (stays) return <p data-run-stays className={`break-words text-xs text-zinc-500 dark:text-zinc-400 ${className}`}>{stays}</p>;
  return (
    <div data-run-machine className={`min-w-0 ${className}`}>
      <div className="flex min-w-0 items-center gap-2 text-xs">
        <label htmlFor={id} className="shrink-0 font-semibold text-zinc-600 dark:text-zinc-300">動かす機械</label>
        <select id={id} value={value} onChange={(event) => onChange(event.target.value)}
          className="min-h-11 w-0 min-w-0 flex-1 rounded-xl border border-zinc-300 bg-white px-2 text-xs dark:border-zinc-700 dark:bg-zinc-900">
          {/* 決めてなければこの機械（作ったファイルが相手の写しに残るので、自動では送らない） */}
          <option value="">{fixed ? "仕事の配り方のとおり" : machineLabel(here)}</option>
          {fixed && <option value={here.id}>{machineLabel(here)}</option>}
          {others.map((m) => <option key={m.id} value={m.id}>{m.name}{m.awake ? "" : `（${MOOD[moodOf("asleep", rests.get(m.id)?.rest)].word}。起こしてから始めます）`}</option>)}
        </select>
      </div>
      {others.some((m) => m.id === value) && (
        <p className="mt-1 break-words text-[11px] text-zinc-500 dark:text-zinc-400">コードの写しを送って動かします。作ったファイルは、このプロジェクトには入りません。</p>
      )}
    </div>
  );
}
