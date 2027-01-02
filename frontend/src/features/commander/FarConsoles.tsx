/** ほかの機械で動いているコンソール（その機械の Claude Code・Codex・OpenCode）を、手元の一覧の下に並べる（docs/design-board-and-cli.md 3.1）。
 *
 * 読むのは、許可をもらって起きている機械だけ（寝ている機械は起こさない）。端末だけを許されていない機械は、聞かずに理由を 1 行で出す。
 * どちらも無ければ、画面には何も足さない。
 * 開いてつなぐのは、端末の機械の切り替え（docs/one-desk.md）が受け持つ。ここは様子を見るだけ。 */
import { useQueries } from "@tanstack/react-query";
import { api } from "../../api/client";
import { STATE_LABEL, type CommanderConsole, type CommanderState } from "../../api/commander";
import { useOtherMachines } from "../desk/machines";

const DOT: Record<CommanderState, string> = {
  working: "bg-accent-500", waiting: "bg-emerald-500", limited: "bg-amber-500", error: "bg-red-500", exited: "bg-slate-400",
};

export function FarConsoles({ cliName }: { cliName: (id: string) => string }) {
  const others = useOtherMachines();
  const refused = others.filter((machine) => machine.shell_refusal);
  const machines = others.filter((machine) => machine.state === "ready" && !machine.shell_refusal);
  const lists = useQueries({
    queries: machines.map((machine) => ({
      queryKey: ["commander-consoles", "at", machine.id],
      queryFn: async () => (await api<{ consoles: CommanderConsole[] }>(`/at/${encodeURIComponent(machine.id)}/commander/consoles`)).consoles,
      refetchInterval: 15_000, retry: false, staleTime: 10_000,
    })),
  });
  const rows = machines.flatMap((machine, index) => (lists[index]?.data ?? []).map((item) => ({ machine, item })));
  if (rows.length === 0 && refused.length === 0) return null;
  return (
    <section className="mt-4" aria-label="ほかの機械のコンソール" data-testid="far-consoles">
      <h2 className="mb-2 text-sm font-semibold text-slate-600 dark:text-slate-300">ほかの機械のコンソール</h2>
      {refused.map((machine) => <p key={machine.id} data-testid="far-console-refusal" className="mb-2 break-words text-xs leading-relaxed text-slate-500 dark:text-slate-400">{machine.shell_refusal}</p>)}
      <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
        {rows.map(({ machine, item }) => {
          const state: CommanderState = item.commander_state ?? "waiting";
          return (
            <li key={`${machine.id}:${item.id}`} data-testid="far-console"
              className="min-w-0 rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-900">
              <div className="flex min-w-0 items-center gap-2">
                <span aria-hidden className={`h-2.5 w-2.5 shrink-0 rounded-full ${DOT[state]}`} />
                <span className="min-w-0 truncate font-medium">{item.commander_label || cliName(item.commander_cli)}</span>
                <span className="shrink-0 rounded-md bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300">{machine.name}</span>
                <span className="ml-auto shrink-0 text-xs text-slate-500">{STATE_LABEL[state]}</span>
              </div>
              <div className="mt-1 truncate text-xs text-slate-500">{item.commander_workdir_name || item.cwd.split("/").filter(Boolean).pop() || ""}</div>
              {item.commander_last_line && <div className="mt-0.5 truncate font-mono text-xs text-slate-400">{item.commander_last_line}</div>}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
