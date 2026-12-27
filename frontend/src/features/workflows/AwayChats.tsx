/** 今は読めない機械の会話。最後に見た題名を薄く出し、寝ているだけなら「起こして開く」を添える。 */
import { useNavigate } from "react-router-dom";
import { machineOf } from "../../api/machine";
import { stateLabel, WakeButton } from "../machines/MachineParts";
import type { MachineView } from "../machines/machines";
import { recall } from "../machines/seen";

const MAX = 6;

export function AwayChats({ machines, onLeave }: { machines: MachineView[]; onLeave: () => void }) {
  const navigate = useNavigate();
  return <>{machines.map((view) => {
    const rows = recall(view.id, "chats")?.rows ?? [];
    return <section key={view.id} aria-label={`${view.name} の会話`} data-history-away={view.id} className="mt-3 border-t border-zinc-200 px-3 pt-2 dark:border-zinc-800">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <h3 className="min-w-0 flex-1 truncate text-xs font-medium text-zinc-500">{view.name}（{stateLabel(view)}）</h3>
        {view.state === "asleep" && view.can_wake && <WakeButton id={view.id}
          className="min-h-11 shrink-0 rounded-xl border border-zinc-300 px-3 text-xs font-medium disabled:opacity-60 dark:border-zinc-700"
          onWake={() => { onLeave(); navigate(machineOf(view.id).link("/assistant")); }} />}
      </div>
      {rows.length > 0 && <ul className="opacity-50">
        {rows.slice(0, MAX).map((row) => <li key={row.id} className="truncate py-2 text-sm">{row.name}</li>)}
      </ul>}
    </section>;
  })}</>;
}
